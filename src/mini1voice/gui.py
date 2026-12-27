"""Tkinter desktop launcher for Mini1 Voice Kit.

It deliberately wraps the same tested functions as the CLI: the GUI only adds
local discovery, folder selection and background progress reporting.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import queue
import threading
import traceback
import webbrowser
from dataclasses import replace
from pathlib import Path
from tkinter import StringVar, Tk, filedialog, messagebox, ttk
import tkinter as tk

from . import __version__
from .activitylog import ActivityLog
from .bootstrap import BootstrapError, bootstrap_server
from .discovery import discover, group_by_device
from .flashing import FlashError, launch_root_tool
from .provision import apply_bluetooth_pin, provision_local, provision_local_only
from .server import (
    app_home,
    docker_available,
    init_server,
    load_settings,
    normalize_bluetooth_pin,
    run_compose,
    save_settings,
)


STEPS = [
    ("folder", "Папка с музыкой", "Выбираете папку; она монтируется в Music Assistant как /media (только чтение)."),
    ("discover", "Поиск колонки", "mDNS находит IP, ESPHome :6053, Sendspin :8928 и версию Pulsar."),
    ("containers", "Контейнеры", "Docker запускает Home Assistant, Music Assistant, Whisper и Piper."),
    ("voice", "Голосовой конвейер", "HA создаёт владельца, подключает Whisper/Piper и конвейер Mini1 Voice."),
    ("pulsar", "Pulsar в HA", "Устанавливается интеграция Pulsar и создаётся её запись в HA."),
    ("ma", "Music Assistant", "Создаётся админ MA, папка /media сканируется в библиотеку."),
    ("maplayer", "Плеер в MA", "IP колонки передаётся в MA Sendspin; MA видит её как плеер."),
    ("hamusic", "Связка HA ↔ MA", "Home Assistant подключается к Music Assistant через OAuth."),
    ("esphome", "Колонка в HA", "Ключ ESPHome читается по SSH/ADB; колонка добавлена в локальный HA."),
    ("roommusic", "Комната и музыка", "Колонке и плееру назначается Гостиная; включён навык «включи музыку»."),
    ("gestures", "Жесты громкости", "На колонку ставится обработчик: ±10% за каждые 3 см, автозапуск."),
]

STATUS_LABEL = {
    "pending": "ожидает",
    "running": "выполняется…",
    "done": "готово",
    "error": "ошибка",
}


class QueueWriter(io.TextIOBase):
    """Send text printed by bootstrap/CLI functions into the GUI log."""

    def __init__(self, q: "queue.Queue[tuple]") -> None:
        self.q = q

    def write(self, text: str) -> int:
        if text:
            self.q.put(("log", text))
        return len(text)

    def flush(self) -> None:
        pass


class App:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.home = app_home()
        self.settings = load_settings(self.home)
        self.device_host = self.settings.device_host if self.settings else ""
        self.activity = ActivityLog(self.home)
        self.activity.session_start("gui")
        if self.settings:
            self.activity.write(
                "CONFIG",
                f"music_dir={self.settings.music_dir!r}; device_host={self.settings.device_host!r}; "
                f"ha_port={self.settings.ha_port}; ma_port={self.settings.ma_port}; tz={self.settings.tz}",
            )
        self.busy = False
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.buttons: list[ttk.Button] = []
        self.steps_path = self.home / "steps.json"
        self.step_status = {sid: "pending" for sid, _title, _desc in STEPS}
        if self.settings:
            if self.settings.music_dir and Path(self.settings.music_dir).expanduser().is_dir():
                self.step_status["folder"] = "done"
            if self.device_host:
                self.step_status["discover"] = "done"
        try:
            saved = json.loads(self.steps_path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                for sid in self.step_status:
                    if saved.get(sid) in STATUS_LABEL:
                        self.step_status[sid] = saved[sid]
        except (OSError, ValueError):
            pass

        root.title(f"Mini1 Voice Kit {__version__}")
        root.geometry("1060x880")
        root.minsize(880, 700)
        try:
            ttk.Style(root).theme_use("vista")
        except tk.TclError:
            pass

        outer = ttk.Frame(root, padding=18)
        outer.pack(fill="both", expand=True)

        ttk.Label(
            outer,
            text="Mini1 Voice Kit",
            font=("Segoe UI", 22, "bold"),
        ).pack(anchor="w")
        ttk.Label(
            outer,
            text=(
                "Локальный голосовой ассистент для Яндекс Станции Мини 1. "
                "Без облака и без языковой модели (LLM)."
            ),
            wraplength=790,
        ).pack(anchor="w", pady=(2, 10))
        ttk.Label(
            outer,
            text=(
                "Выберите: полный сервер (Wi-Fi + HA) или только колонка "
                "(Bluetooth, без сервера)"
            ),
            foreground="#31506b",
        ).pack(anchor="w", pady=(0, 10))

        music_box = ttk.LabelFrame(outer, text="1. Где лежит музыка", padding=10)
        music_box.pack(fill="x", pady=(0, 8))
        self.music_var = StringVar(
            value=(self.settings.music_dir if self.settings else "")
        )
        self.entry_music = ttk.Entry(music_box, textvariable=self.music_var)
        self.entry_music.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.btn_folder = ttk.Button(
            music_box, text="Выбрать папку…", command=self.choose_folder
        )
        self.btn_folder.pack(side="left")
        self.buttons.append(self.btn_folder)

        device_box = ttk.LabelFrame(outer, text="2. Колонка в сети", padding=10)
        device_box.pack(fill="x", pady=(0, 8))
        self.device_var = StringVar(
            value=(
                f"Сохранённая колонка: {self.device_host}. Нажмите «Найти колонку»."
                if self.device_host
                else "Нажмите «Найти колонку» — программа поищет её в локальной сети."
            )
        )
        ttk.Label(device_box, textvariable=self.device_var, wraplength=610).pack(
            side="left", fill="x", expand=True, padx=(0, 8)
        )
        self.btn_find = ttk.Button(
            device_box, text="Найти колонку", command=self.find_speaker
        )
        self.btn_find.pack(side="left")
        self.buttons.append(self.btn_find)

        bt_box = ttk.LabelFrame(outer, text="Дополнительно: PIN Bluetooth", padding=10)
        bt_box.pack(fill="x", pady=(0, 8))
        bt_row = ttk.Frame(bt_box)
        bt_row.pack(fill="x")
        ttk.Label(bt_row, text="PIN:").pack(side="left")
        self.pin_var = StringVar(
            value=(self.settings.bluetooth_pin if self.settings else "1410")
        )
        self.pin_required_var = tk.BooleanVar(
            value=bool(self.settings.bluetooth_require_pin) if self.settings else False
        )
        self.entry_pin = ttk.Entry(bt_row, textvariable=self.pin_var, width=12)
        self.entry_pin.pack(side="left", padx=(4, 8))
        self.btn_pin = ttk.Button(
            bt_row, text="Применить PIN", command=self.apply_bluetooth_pin
        )
        self.btn_pin.pack(side="left")
        ttk.Checkbutton(
            bt_row,
            text="Требовать PIN (legacy SSP off)",
            variable=self.pin_required_var,
        ).pack(side="left", padx=(8, 0))
        ttk.Label(
            bt_box,
            text=(
                "PIN используется только при выключенном SSP. Для iPhone оставляйте SSP "
                "включённым: он видит колонку без PIN; PIN-режим может скрыть её из поиска."
            ),
            foreground="#6a3d00",
            wraplength=980,
        ).pack(anchor="w", pady=(4, 0))
        self.buttons.append(self.btn_pin)

        action_box = ttk.LabelFrame(outer, text="3. Как использовать колонку", padding=10)
        action_box.pack(fill="x", pady=(0, 8))
        self.btn_start = ttk.Button(
            action_box,
            text="Запустить сервер",
            command=self.start_server,
        )
        self.btn_start.pack(side="left", padx=(0, 6))
        self.btn_local = ttk.Button(
            action_box,
            text="Только колонка (без сервера)",
            command=self.setup_local,
        )
        self.btn_local.pack(side="left", padx=(0, 6))
        self.btn_stop = ttk.Button(
            action_box, text="Остановить", command=self.stop_server
        )
        self.btn_stop.pack(side="left", padx=(0, 6))
        self.btn_open = ttk.Button(
            action_box, text="Открыть Home Assistant", command=self.open_home_assistant
        )
        self.btn_open.pack(side="left", padx=(0, 6))
        self.btn_flash = ttk.Button(
            action_box, text="Прошить колонку…", command=self.flash_speaker
        )
        self.btn_flash.pack(side="right")
        self.buttons += [self.btn_start, self.btn_local, self.btn_stop, self.btn_flash]

        steps_box = ttk.LabelFrame(outer, text="Порядок настройки сервера — сверху вниз", padding=6)
        steps_box.pack(fill="both", expand=False, pady=(0, 8))
        self.steps_tree = ttk.Treeview(
            steps_box,
            columns=("num", "title", "desc", "state"),
            show="headings",
            height=11,
            selectmode="none",
        )
        self.steps_tree.heading("num", text="№")
        self.steps_tree.heading("title", text="Шаг")
        self.steps_tree.heading("desc", text="Что делается")
        self.steps_tree.heading("state", text="Статус")
        self.steps_tree.column("num", width=32, anchor="center", stretch=False)
        self.steps_tree.column("title", width=175, anchor="w", stretch=False)
        self.steps_tree.column("desc", width=625, anchor="w", stretch=True)
        self.steps_tree.column("state", width=125, anchor="center", stretch=False)
        self.steps_tree.tag_configure("done", foreground="#137333")
        self.steps_tree.tag_configure("running", foreground="#1558b0")
        self.steps_tree.tag_configure("error", foreground="#b3261e")
        self.steps_tree.tag_configure("pending", foreground="#6b7280")
        self.steps_tree.pack(fill="x")

        log_box = ttk.LabelFrame(outer, text="Журнал", padding=6)
        log_box.pack(fill="both", expand=True)
        self.log_text = tk.Text(
            log_box,
            height=8,
            wrap="word",
            font=("Consolas", 9),
            bg="#f7f8fa",
            state="disabled",
        )
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll = ttk.Scrollbar(log_box, orient="vertical", command=self.log_text.yview)
        scroll.pack(side="right", fill="y")
        self.log_text.configure(yscrollcommand=scroll.set)

        self.status_var = StringVar(value="Готово к настройке")
        bottom = ttk.Frame(outer)
        bottom.pack(fill="x", pady=(8, 0))
        ttk.Label(bottom, textvariable=self.status_var, anchor="w").pack(
            side="left", fill="x", expand=True
        )
        ttk.Button(
            bottom, text="Открыть TXT для ИИ", command=self.open_activity_log
        ).pack(side="right")
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self._poll_queue)
        self._render_steps()
        self._append(
            "Выберите папку с музыкой, затем нажмите «Найти колонку».\n"
            "После этого нажмите «Запустить сервер». Первый запуск скачает образы и модели.\n"
        )
        self._append(f"TXT-журнал для ИИ: {self.activity.path}\n")
        if not docker_available()[0]:
            self._append("Внимание: Docker Desktop не запущен. Для кнопки «Запустить сервер» запустите его.\n")

    def _append(self, text: str) -> None:
        self.activity.write("LOG", text)
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_step(self, step: str, status: str) -> None:
        self.step_status[step] = status
        title = next((t for sid, t, _desc in STEPS if sid == step), step)
        self.activity.write("STEP", f"{step} ({title}) -> {status}")
        self._render_steps()
        self._save_steps()

    def _save_steps(self) -> None:
        try:
            self.steps_path.parent.mkdir(parents=True, exist_ok=True)
            self.steps_path.write_text(
                json.dumps(self.step_status, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass

    def _render_steps(self) -> None:
        for item in self.steps_tree.get_children():
            self.steps_tree.delete(item)
        for number, (sid, title, desc) in enumerate(STEPS, 1):
            status = self.step_status.get(sid, "pending")
            self.steps_tree.insert(
                "", "end", iid=sid,
                values=(number, title, desc, STATUS_LABEL[status]),
                tags=(status,),
            )

    def _set_busy(self, busy: bool, status: str | None = None) -> None:
        self.busy = busy
        for button in self.buttons:
            button.configure(state="disabled" if busy else "normal")
        self.entry_music.configure(state="disabled" if busy else "normal")
        self.entry_pin.configure(state="disabled" if busy else "normal")
        if status:
            self.status_var.set(status)

    def _background(self, action: str, name: str, fn) -> None:
        if self.busy:
            return
        self.activity.write("ACTION", f"{action}: {name}")
        self._set_busy(True, name)

        def run() -> None:
            try:
                writer = QueueWriter(self.q)
                with contextlib.redirect_stdout(writer), contextlib.redirect_stderr(writer):
                    result = fn()
                self.q.put(("done", action, result))
            except Exception as exc:
                self.q.put(("log", traceback.format_exc()))
                self.q.put(("error", action, str(exc)))

        threading.Thread(target=run, daemon=True).start()

    def _poll_queue(self) -> None:
        try:
            while True:
                item = self.q.get_nowait()
                kind = item[0]
                if kind == "log":
                    self._append(item[1])
                elif kind == "step":
                    _kind, step, status = item
                    self._set_step(step, status)
                elif kind == "done":
                    _kind, action, result = item
                    self.activity.write("RESULT", f"{action}: ok")
                    self._set_busy(False)
                    if action == "discover":
                        self._show_devices(result)
                    elif action == "start":
                        self._server_started(result)
                    elif action == "stop":
                        self.status_var.set("Сервер остановлен")
                        self._append("Сервер остановлен.\n")
                    elif action == "flash":
                        self.status_var.set("Station Mini Root запущен")
                    elif action == "bluepin":
                        self.status_var.set("Bluetooth PIN применён")
                        self._append("Bluetooth PIN применён.\n")
                    elif action == "local":
                        self.status_var.set("Локальный режим установлен")
                        self._append(
                            "Готово: колонка настроена для работы без сервера HA. "
                            "Bluetooth, жесты громкости, Pulsar и подсветка работают локально.\n"
                        )
                elif kind == "error":
                    _kind, action, message = item
                    self.activity.write("ERROR", f"{action}: {message}")
                    for sid, status in list(self.step_status.items()):
                        if status == "running":
                            self.step_status[sid] = "error"
                    self._render_steps()
                    self._save_steps()
                    self._set_busy(False, "Ошибка")
                    self._append(f"\nОшибка: {message}\n")
                    if action in ("discover", "start", "stop", "bluepin", "local"):
                        messagebox.showerror("Mini1 Voice Kit", message, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def setup_local(self) -> None:
        """Install only the speaker-side pieces; no Docker, HA or music folder."""
        if not self.device_host:
            messagebox.showwarning(
                "Mini1 Voice Kit",
                "Сначала нажмите «Найти колонку» или запустите сервер.",
                parent=self.root,
            )
            return
        self.activity.write("ACTION", f"local: {self.device_host}")
        self._append(
            "\nУстанавливаю локальные функции колонки "
            "(без Docker, Home Assistant и папки с музыкой)…\n"
        )
        self._background(
            "local",
            "Настраиваю колонку без сервера…",
            lambda: provision_local_only(self.device_host),
        )

    def apply_bluetooth_pin(self) -> None:
        """Write the PIN to the speaker's pairing agent and restart it."""
        if not self.device_host:
            messagebox.showwarning(
                "Mini1 Voice Kit",
                "Сначала нажмите «Найти колонку» или запустите сервер.",
                parent=self.root,
            )
            return
        try:
            pin = normalize_bluetooth_pin(self.pin_var.get())
        except ValueError as exc:
            messagebox.showerror("Mini1 Voice Kit", str(exc), parent=self.root)
            return
        require = bool(self.pin_required_var.get())
        if self.settings is not None:
            self.settings = replace(
                self.settings,
                bluetooth_pin=pin,
                bluetooth_require_pin=require,
            )
            save_settings(self.home, self.settings)
        self.activity.write(
            "ACTION",
            f"apply_bluetooth_pin: digits={len(pin)}; require_pin={require}",
        )

        def task():
            apply_bluetooth_pin(self.device_host, pin, require)
            return pin

        self._background("bluepin", "Применяю Bluetooth PIN…", task)

    def choose_folder(self) -> None:
        initial = self.music_var.get().strip() or str(Path.home())
        result = filedialog.askdirectory(
            parent=self.root, title="Где лежит музыка?", initialdir=initial
        )
        if result:
            self.music_var.set(result)
            self.status_var.set("Папка с музыкой выбрана")
            self._append(f"Папка с музыкой выбрана: {result}\n")
            if result != (self.settings.music_dir if self.settings else ""):
                for sid, _title, _desc in STEPS:
                    if sid not in ("folder", "discover"):
                        self.step_status[sid] = "pending"
            self._set_step("folder", "done")
        else:
            self.activity.write("ACTION", "choose_folder: отменено")

    def find_speaker(self) -> None:
        self._append("\nИщу колонку в локальной сети (mDNS, до 4 секунд)…\n")

        def task():
            return group_by_device(discover(4.0))

        self._set_step("discover", "running")
        self._background("discover", "Ищу колонку…", task)

    def _show_devices(self, groups: list[dict]) -> None:
        candidates = [
            g for g in groups
            if any(getattr(s, "kind", "") == "esphome" for s in g.get("services", []))
            and g.get("addresses")
        ]
        if not candidates:
            self._set_step("discover", "error")
            self.device_var.set("Колонка не найдена. Проверьте, что ПК и Мини в одной сети.")
            self.status_var.set("Колонка не найдена")
            self._append("Колонка не найдена. Проверьте одну Wi-Fi/LAN-сеть и Pulsar.\n")
            messagebox.showwarning(
                "Mini1 Voice Kit",
                "Колонка не найдена. Проверьте, что ПК и Мини в одной сети и Pulsar запущен.",
                parent=self.root,
            )
            return
        g = candidates[0]
        addresses = [a for a in g["addresses"] if ":" not in a] or g["addresses"]
        self.device_host = str(addresses[0])
        esphome = next(s for s in g["services"] if s.kind == "esphome")
        version = esphome.txt.get("project_version", "")
        name = g.get("name") or g.get("instance") or "Яндекс Станция"
        extra = f" · Pulsar {version}" if version else ""
        suffix = f"  (найдено устройств: {len(candidates)})" if len(candidates) > 1 else ""
        self.device_var.set(f"Найдено: {name} · {self.device_host}{extra}{suffix}")
        self._set_step("discover", "done")
        self.status_var.set("Колонка найдена")
        self._append(f"Колонка найдена: {name}, {self.device_host}{extra}\n")

    def start_server(self) -> None:
        music = self.music_var.get().strip()
        if not music or not Path(music).expanduser().is_dir():
            self.activity.write("WARN", "start_server: не выбрана существующая папка с музыкой")
            messagebox.showwarning(
                "Mini1 Voice Kit",
                "Сначала выберите существующую папку с музыкой.",
                parent=self.root,
            )
            return
        if not self.device_host:
            self.activity.write("WARN", "start_server: IP колонки не найден")
            messagebox.showwarning(
                "Mini1 Voice Kit",
                "Сначала нажмите «Найти колонку».",
                parent=self.root,
            )
            return
        if not docker_available()[0]:
            self.activity.write("WARN", "start_server: Docker Desktop не запущен")
            messagebox.showerror(
                "Mini1 Voice Kit",
                "Docker Desktop не запущен. Запустите его и повторите.",
                parent=self.root,
            )
            return

        for sid, _title, _desc in STEPS:
            if sid not in ("folder", "discover"):
                self.step_status[sid] = "pending"
        self._render_steps()
        self._save_steps()

        def task():
            def progress(step: str, status: str) -> None:
                self.q.put(("step", step, status))

            progress("containers", "running")
            settings, _srv = init_server(
                self.home,
                music,
                device_host=self.device_host,
                bluetooth_pin=self.pin_var.get(),
                bluetooth_require_pin=bool(self.pin_required_var.get()),
            )
            print(f"Настройки сохранены. Запускаю контейнеры для {music}…", flush=True)
            result = run_compose(
                self.home, ["up", "-d", "--quiet-pull"], capture=True
            )
            if result.stdout:
                print(result.stdout, end="")
            if result.stderr:
                print(result.stderr, end="")
            if result.returncode != 0:
                raise RuntimeError("docker compose up завершился с ошибкой")
            progress("containers", "done")
            print("Контейнеры запущены. Настраиваю Home Assistant…", flush=True)
            progress("voice", "running")
            bootstrap_server(self.home, settings, timeout=300)
            progress("voice", "done")
            print("Настраиваю Music Assistant и подключаю колонку…", flush=True)
            provision_local(self.home, settings, timeout=300, progress=progress)
            print("Готово. Сервер запущен.", flush=True)
            return settings

        self._append("\nНачинаю запуск сервера…\n")
        self.activity.write(
            "CONFIG",
            f"start_server: music_dir={music!r}; device_host={self.device_host!r}; "
            f"version={__version__}",
        )
        self._background("start", "Запускаю сервер…", task)

    def _server_started(self, settings) -> None:
        self.settings = settings
        self.status_var.set("Сервер запущен")
        self._append(f"Home Assistant: http://127.0.0.1:{settings.ha_port}\n")
        self._append(f"Music Assistant: http://127.0.0.1:{settings.ma_port}\n")
        if not os.environ.get("MINI1VOICE_GUI_SELFTEST"):
            if messagebox.askyesno(
                "Mini1 Voice Kit",
                "Сервер запущен. Открыть Home Assistant в браузере?\n"
                "Логин и пароль владельца HA — выше в журнале.",
                parent=self.root,
            ):
                webbrowser.open(f"http://127.0.0.1:{settings.ha_port}")

    def stop_server(self) -> None:
        if self.settings is None:
            self.activity.write("WARN", "stop_server: сервер ещё не настраивался")
            messagebox.showinfo("Mini1 Voice Kit", "Сервер ещё не настраивался.", parent=self.root)
            return
        self._background("stop", "Останавливаю сервер…", lambda: run_compose(self.home, ["down"], capture=True))

    def open_home_assistant(self) -> None:
        port = self.settings.ha_port if self.settings else 8123
        self.activity.write("ACTION", f"open_home_assistant: http://127.0.0.1:{port}")
        webbrowser.open(f"http://127.0.0.1:{port}")

    def open_activity_log(self) -> None:
        self.activity.write("ACTION", "open_activity_log")
        path = self.activity.path
        try:
            if hasattr(os, "startfile"):
                os.startfile(str(path))
            else:
                webbrowser.open(path.as_uri())
        except OSError as exc:
            self.activity.write("ERROR", f"open_activity_log: {exc}")
            messagebox.showerror("Mini1 Voice Kit", f"Не удалось открыть журнал:\n{path}\n{exc}", parent=self.root)

    def flash_speaker(self) -> None:
        if not messagebox.askyesno(
            "Прошивка Мини 1",
            "Будет скачан и открыт Station Mini Root. Он делает root и ставит Homebrew.\n\n"
            "Подключите колонку USB-кабелем с передачей данных напрямую к заднему USB-порту ПК "
            "(не через хаб). Продолжить?",
            parent=self.root,
        ):
            self.activity.write("ACTION", "flash_speaker: отменено")
            return

        def task():
            return launch_root_tool(self.home)

        self._append("\nЗапускаю Station Mini Root…\n")
        self._background("flash", "Запускаю Station Mini Root…", task)

    def on_close(self) -> None:
        if self.busy:
            if not messagebox.askyesno(
                "Mini1 Voice Kit",
                "Операция ещё выполняется. Выйти всё равно?",
                parent=self.root,
            ):
                return
        self.activity.write("SESSION END", "gui")
        self.root.destroy()


def main() -> None:
    root = Tk()
    App(root)
    if os.environ.get("MINI1VOICE_GUI_SELFTEST"):
        root.after(700, root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
