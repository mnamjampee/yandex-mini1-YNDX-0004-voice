"""Tkinter desktop launcher for Mini1 Voice Kit.

It deliberately wraps the same tested functions as the CLI: the GUI only adds
local discovery, folder selection and background progress reporting.
"""

from __future__ import annotations

import contextlib
import io
import os
import queue
import threading
import traceback
import webbrowser
from pathlib import Path
from tkinter import StringVar, Tk, filedialog, messagebox, ttk
import tkinter as tk

from . import __version__
from .bootstrap import BootstrapError, bootstrap_server
from .discovery import discover, group_by_device
from .flashing import FlashError, launch_root_tool
from .provision import provision_local
from .server import (
    app_home,
    docker_available,
    init_server,
    load_settings,
    run_compose,
)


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
        self.busy = False
        self.q: "queue.Queue[tuple]" = queue.Queue()
        self.buttons: list[ttk.Button] = []

        root.title(f"Mini1 Voice Kit {__version__}")
        root.geometry("860x660")
        root.minsize(760, 580)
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
            text="Порядок: 1) папка с музыкой   2) найти колонку   3) запустить сервер",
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

        action_box = ttk.LabelFrame(outer, text="3. Сервер", padding=10)
        action_box.pack(fill="x", pady=(0, 8))
        self.btn_start = ttk.Button(
            action_box,
            text="Запустить сервер",
            command=self.start_server,
        )
        self.btn_start.pack(side="left", padx=(0, 6))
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
        self.buttons += [self.btn_start, self.btn_stop, self.btn_flash]

        log_box = ttk.LabelFrame(outer, text="Журнал", padding=6)
        log_box.pack(fill="both", expand=True)
        self.log_text = tk.Text(
            log_box,
            height=12,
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
        ttk.Label(outer, textvariable=self.status_var, anchor="w").pack(
            fill="x", pady=(8, 0)
        )
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self._poll_queue)
        self._append(
            "Выберите папку с музыкой, затем нажмите «Найти колонку».\n"
            "После этого нажмите «Запустить сервер». Первый запуск скачает образы и модели.\n"
        )
        if not docker_available()[0]:
            self._append("Внимание: Docker Desktop не запущен. Для кнопки «Запустить сервер» запустите его.\n")

    def _append(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_busy(self, busy: bool, status: str | None = None) -> None:
        self.busy = busy
        for button in self.buttons:
            button.configure(state="disabled" if busy else "normal")
        self.entry_music.configure(state="disabled" if busy else "normal")
        if status:
            self.status_var.set(status)

    def _background(self, action: str, name: str, fn) -> None:
        if self.busy:
            return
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
                elif kind == "done":
                    _kind, action, result = item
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
                elif kind == "error":
                    _kind, action, message = item
                    self._set_busy(False, "Ошибка")
                    self._append(f"\nОшибка: {message}\n")
                    if action in ("discover", "start", "stop"):
                        messagebox.showerror("Mini1 Voice Kit", message, parent=self.root)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def choose_folder(self) -> None:
        initial = self.music_var.get().strip() or str(Path.home())
        result = filedialog.askdirectory(
            parent=self.root, title="Где лежит музыка?", initialdir=initial
        )
        if result:
            self.music_var.set(result)
            self.status_var.set("Папка с музыкой выбрана")

    def find_speaker(self) -> None:
        self._append("\nИщу колонку в локальной сети (mDNS, до 4 секунд)…\n")

        def task():
            return group_by_device(discover(4.0))

        self._background("discover", "Ищу колонку…", task)

    def _show_devices(self, groups: list[dict]) -> None:
        candidates = [
            g for g in groups
            if any(getattr(s, "kind", "") == "esphome" for s in g.get("services", []))
            and g.get("addresses")
        ]
        if not candidates:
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
        self.status_var.set("Колонка найдена")
        self._append(f"Колонка найдена: {name}, {self.device_host}{extra}\n")

    def start_server(self) -> None:
        music = self.music_var.get().strip()
        if not music or not Path(music).expanduser().is_dir():
            messagebox.showwarning(
                "Mini1 Voice Kit",
                "Сначала выберите существующую папку с музыкой.",
                parent=self.root,
            )
            return
        if not self.device_host:
            messagebox.showwarning(
                "Mini1 Voice Kit",
                "Сначала нажмите «Найти колонку».",
                parent=self.root,
            )
            return
        if not docker_available()[0]:
            messagebox.showerror(
                "Mini1 Voice Kit",
                "Docker Desktop не запущен. Запустите его и повторите.",
                parent=self.root,
            )
            return

        def task():
            settings, _srv = init_server(
                self.home, music, device_host=self.device_host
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
            print("Контейнеры запущены. Настраиваю Home Assistant…", flush=True)
            bootstrap_server(self.home, settings, timeout=300)
            print("Настраиваю Music Assistant и подключаю колонку…", flush=True)
            provision_local(self.home, settings, timeout=300)
            print("Готово. Сервер запущен.", flush=True)
            return settings

        self._append("\nНачинаю запуск сервера…\n")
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
            messagebox.showinfo("Mini1 Voice Kit", "Сервер ещё не настраивался.", parent=self.root)
            return
        self._background("stop", "Останавливаю сервер…", lambda: run_compose(self.home, ["down"], capture=True))

    def open_home_assistant(self) -> None:
        port = self.settings.ha_port if self.settings else 8123
        webbrowser.open(f"http://127.0.0.1:{port}")

    def flash_speaker(self) -> None:
        if not messagebox.askyesno(
            "Прошивка Мини 1",
            "Будет скачан и открыт Station Mini Root. Он делает root и ставит Homebrew.\n\n"
            "Подключите колонку USB-кабелем с передачей данных напрямую к заднему USB-порту ПК "
            "(не через хаб). Продолжить?",
            parent=self.root,
        ):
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
        self.root.destroy()


def main() -> None:
    root = Tk()
    App(root)
    if os.environ.get("MINI1VOICE_GUI_SELFTEST"):
        root.after(700, root.destroy)
    root.mainloop()


if __name__ == "__main__":
    main()
