"""Command line entry point for Mini1 Voice Kit."""

from __future__ import annotations

import argparse
import json
import os
import sys
import traceback
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .activitylog import ActivityLog, TeeStream
from .bootstrap import BootstrapError, bootstrap_server
from .provision import ProvisionError, provision_local, provision_local_only
from .discovery import SERVICE_TYPES, discover, group_by_device
from .flashing import FlashError, launch_root_tool
from .server import (
    app_home,
    describe,
    docker_available,
    init_server,
    install_pulsar_integration,
    load_settings,
    print_next_steps,
    run_compose,
    server_status,
)


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass


def _get_home(args: argparse.Namespace) -> Path:
    return app_home(getattr(args, "home", None))


def cmd_discover(args: argparse.Namespace) -> int:
    services = discover(args.timeout)
    groups = group_by_device(services)
    if args.json:
        print(json.dumps({
            "services": [asdict(s) for s in services],
            "devices": [
                {**d, "services": [asdict(s) for s in d["services"]]} for d in groups
            ],
        }, ensure_ascii=False, indent=2))
        return 0 if services else 1
    if not services:
        print("Колонка не найдена через mDNS.")
        print("Проверьте: ПК и Мини в одной сети, устройство включено и Pulsar запущен;")
        print("попробуйте указать IP вручную в `server init --device-host 192.168.1.50`.")
        return 1
    for device in groups:
        print(f"\n{device['name']}  [{device['instance']}]")
        print("  IP:", ", ".join(device["addresses"]) or "не получен")
        for svc in device["services"]:
            label = "ESPHome" if svc.kind == "esphome" else "Sendspin"
            print(f"  {label}: порт {svc.port}")
        if device["services"][0].txt.get("project_version"):
            print("  Pulsar:", device["services"][0].txt["project_version"])
    return 0


def cmd_server_init(args: argparse.Namespace) -> int:
    try:
        settings, srv = init_server(
            _get_home(args),
            args.music,
            device_host=args.device_host or "",
            ha_port=args.ha_port,
            ma_port=args.ma_port,
            tz=args.timezone,
            whisper_model=args.whisper_model,
            whisper_library=args.whisper_library,
            piper_voice=args.piper_voice,
            bluetooth_pin=args.bluetooth_pin,
            bluetooth_require_pin=args.bluetooth_require_pin,
        )
    except ValueError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    print(f"Конфигурация сервера записана: {srv}")
    describe(settings, _get_home(args))
    print("\nЗапуск: mini1-voice server up")
    return 0


def cmd_server_up(args: argparse.Namespace) -> int:
    ok, detail = docker_available()
    if not ok:
        print("Docker Compose недоступен:", detail, file=sys.stderr)
        print("Установите и запустите Docker Desktop, затем повторите команду.", file=sys.stderr)
        return 1
    settings = load_settings(_get_home(args))
    if settings is None:
        print("Сначала выполните `mini1-voice server init --music <папка>`.", file=sys.stderr)
        return 2
    print("Запускаю контейнеры (первый запуск скачает образы и модели)…")
    result = run_compose(_get_home(args), ["up", "-d"])
    if result.returncode != 0:
        print("Docker Compose завершился с ошибкой.", file=sys.stderr)
        return result.returncode
    print_next_steps(settings)
    return 0


def cmd_server_down(args: argparse.Namespace) -> int:
    return run_compose(_get_home(args), ["down"]).returncode


def cmd_server_logs(args: argparse.Namespace) -> int:
    command = ["logs", "--tail", str(args.tail)]
    if args.service:
        command.append(args.service)
    return run_compose(_get_home(args), command).returncode


def cmd_server_status(args: argparse.Namespace) -> int:
    return server_status(_get_home(args))


def cmd_server_info(args: argparse.Namespace) -> int:
    home = _get_home(args)
    settings = load_settings(home)
    if settings is None:
        print("Сервер ещё не настроен.", file=sys.stderr)
        return 2
    describe(settings, home)
    return 0


def cmd_server_integration(args: argparse.Namespace) -> int:
    home = _get_home(args)
    try:
        dest, tag = install_pulsar_integration(home, ref=args.ref, force=args.force)
    except RuntimeError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    print(f"Интеграция Pulsar {tag} скопирована в {dest}")
    print("Перезапустите Home Assistant: mini1-voice server restart")
    return 0


def cmd_server_restart(args: argparse.Namespace) -> int:
    service = args.service or "homeassistant"
    return run_compose(_get_home(args), ["restart", service]).returncode


def cmd_server_bootstrap(args: argparse.Namespace) -> int:
    home = _get_home(args)
    settings = load_settings(home)
    if settings is None:
        print("Сначала выполните `mini1-voice server init --music <папка>`.", file=sys.stderr)
        return 2
    try:
        bootstrap_server(
            home,
            settings,
            admin_name=args.admin_name,
            username=args.username,
            password=args.password,
            timeout=args.timeout,
        )
        if settings.device_host:
            provision_local(home, settings, timeout=args.timeout)
        else:
            print("IP колонки не указан — пропускаю автоматическое подключение колонки.")
    except (BootstrapError, ProvisionError) as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_local(args: argparse.Namespace) -> int:
    """Install speaker-side features without any server on this PC."""
    host = (getattr(args, "device_host", None) or "").strip()
    if not host:
        settings = load_settings(_get_home(args))
        if settings and settings.device_host:
            host = settings.device_host
    if not host:
        print("Ищу колонку в локальной сети (mDNS, до 4 секунд)…")
        groups = group_by_device(discover(4.0))
        candidate = next(
            (g for g in groups
             if g.get("addresses")
             and any(getattr(s, "kind", "") == "esphome" for s in g.get("services", []))),
            None,
        )
        if candidate:
            addresses = [a for a in candidate["addresses"] if ":" not in a]
            host = str((addresses or candidate["addresses"])[0])
            print(f"Колонка найдена: {host}")
    if not host:
        print("Колонка не найдена. Укажите IP: mini1-voice local --device-host 192.168.1.50")
        return 2
    try:
        provision_local_only(host)
    except ProvisionError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    print(f"mini1-voice {__version__}")
    print(f"Python: {sys.version.split()[0]}")
    print(f"Платформа: {sys.platform}")
    ok, detail = docker_available()
    print("Docker Compose:", detail if ok else f"ошибок — {detail}")
    home = _get_home(args)
    settings = load_settings(home)
    if settings:
        music = Path(settings.music_dir)
        print("Музыкальная папка:", "OK" if music.is_dir() else "НЕ НАЙДЕНА", music)
        print("Колонка:", settings.device_host or "не указана")
    else:
        print("Сервер ещё не настроен.")
    print("mDNS-запросы идут на 224.0.0.251:5353 по локальным интерфейсам (UDP).")
    return 0 if ok else 1


def cmd_flash(args: argparse.Namespace) -> int:
    try:
        launch_root_tool(_get_home(args), tool=args.tool, download_only=args.download_only)
        return 0
    except FlashError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 2


def cmd_wizard(args: argparse.Namespace) -> int:
    print("Mini1 Voice Kit — мастер настройки\n")
    print("1. Найти колонку в сети")
    print("2. Только колонка: Bluetooth, без сервера и HA")
    print("3. Настроить папку с музыкой и локальный сервер HA")
    print("4. Запустить сервер HA")
    print("5. Установить root / Homebrew на Мини 1")
    print("6. Выйти")
    choice = input("\nВыбор [1-6]: ").strip()
    if choice == "1":
        return cmd_discover(argparse.Namespace(timeout=4.0, json=False))
    if choice == "2":
        return cmd_local(argparse.Namespace(home=args.home, device_host=None))
    if choice in ("3", "4"):
        if choice == "3":
            path = input("Папка с музыкой: ").strip().strip('"')
            if not path:
                print("Папка не указана.")
                return 2
            ip = input("IP колонки (можно оставить пустым): ").strip()
            ns = argparse.Namespace(home=args.home, music=path, device_host=ip or None,
                                    ha_port=8123, ma_port=8095, timezone=None,
                                    whisper_model="auto", whisper_library="onnx-asr",
                                    piper_voice="ru_RU-dmitri-medium")
            rc = cmd_server_init(ns)
            if rc != 0:
                return rc
        return cmd_server_up(argparse.Namespace(home=args.home))
    if choice == "5":
        return cmd_flash(argparse.Namespace(home=args.home, tool=None, download_only=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mini1-voice",
        description="Локальный голосовой сервер, музыка и первичная настройка Яндекс Станции Мини 1 (YNDX-0004).",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--home", help="Папка состояния (по умолчанию ~/.mini1voice)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("discover", help="Найти Pulsar/ESPHome колонки в локальной сети")
    p.add_argument("--timeout", type=float, default=4.0, help="Время ожидания mDNS, сек")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("doctor", help="Проверить Docker и конфигурацию")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("wizard", help="Пошаговый мастер в терминале")
    p.set_defaults(func=cmd_wizard)

    p = sub.add_parser("flash", help="Скачать и запустить Station Mini Root для рутирования Мини 1")
    p.add_argument("--tool", help="Путь к уже скачанному StationMiniRoot.exe")
    p.add_argument("--download-only", action="store_true", help="Только скачать, не запускать")
    p.set_defaults(func=cmd_flash)

    p = sub.add_parser("local", help="Только колонка: локальные жесты и громкость без сервера HA/Docker")
    p.add_argument("--device-host", help="IP колонки (иначе из сохранённых настроек или mDNS)")
    p.set_defaults(func=cmd_local)

    p = sub.add_parser("server", help="Локальный Docker-сервер HA + Music Assistant + Whisper + Piper")
    ss = p.add_subparsers(dest="server_command", required=True)
    si = ss.add_parser("init", help="Выбрать папку с музыкой и сгенерировать compose")
    si.add_argument("--music", required=True, help="Папка с локальными треками")
    si.add_argument("--device-host", help="IP колонки для документации/настройки")
    si.add_argument("--ha-port", type=int, default=8123)
    si.add_argument("--ma-port", type=int, default=8095)
    si.add_argument("--timezone", default=None, help="IANA-пояс (по умолчанию пояс компьютера)")
    si.add_argument("--whisper-model", default="auto")
    si.add_argument("--whisper-library", default="onnx-asr")
    si.add_argument("--piper-voice", default="ru_RU-dmitri-medium")
    si.add_argument("--bluetooth-pin", default="1410", help="PIN старого Bluetooth-сопряжения (4–16 цифр)")
    si.add_argument(
        "--bluetooth-require-pin",
        action="store_true",
        help="Требовать PIN: выключить SSP (iPhone может не видеть колонку)",
    )
    si.set_defaults(func=cmd_server_init)
    su = ss.add_parser("up", help="Запустить контейнеры")
    su.set_defaults(func=cmd_server_up)
    sd = ss.add_parser("down", help="Остановить контейнеры")
    sd.set_defaults(func=cmd_server_down)
    sl = ss.add_parser("logs", help="Показать журнал контейнеров")
    sl.add_argument("service", nargs="?")
    sl.add_argument("--tail", type=int, default=120)
    sl.set_defaults(func=cmd_server_logs)
    st = ss.add_parser("status", help="Статус контейнеров и HTTP-портов")
    st.set_defaults(func=cmd_server_status)
    sinfo = ss.add_parser("info", help="Показать сохранённую конфигурацию")
    sinfo.set_defaults(func=cmd_server_info)
    si = ss.add_parser("integration", help="Скачать и установить интеграцию Pulsar в Home Assistant")
    si.add_argument("--ref", default="latest", help="Тег релиза Pulsar или latest")
    si.add_argument("--force", action="store_true", help="Заменить установленную копию")
    si.set_defaults(func=cmd_server_integration)
    sr = ss.add_parser("restart", help="Перезапустить сервис (по умолчанию homeassistant)")
    sr.add_argument("service", nargs="?")
    sr.set_defaults(func=cmd_server_restart)
    sb = ss.add_parser(
        "bootstrap",
        help="Первичная настройка HA: владелец, Whisper/Piper и русский Assist-конвейер",
    )
    sb.add_argument("--admin-name", default="OrionLab")
    sb.add_argument("--username", default="admin")
    sb.add_argument("--password", help="Пароль нового владельца HA; без него будет сгенерирован")
    sb.add_argument("--timeout", type=float, default=180.0)
    sb.set_defaults(func=cmd_server_bootstrap)
    return parser


def main(argv: list[str] | None = None) -> int:
    _utf8_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    activity = ActivityLog(app_home(getattr(args, "home", None)))
    activity.session_start("cli")
    activity.command(list(sys.argv[1:] if argv is None else argv))
    old_stdout, old_stderr = sys.stdout, sys.stderr
    sys.stdout = TeeStream(old_stdout, activity, "OUTPUT")
    sys.stderr = TeeStream(old_stderr, activity, "STDERR")
    exit_code: int | None = None
    try:
        try:
            exit_code = int(args.func(args))
        except KeyboardInterrupt:
            print("\nПрервано.")
            exit_code = 130
        except RuntimeError as exc:
            print(f"Ошибка: {exc}", file=sys.stderr)
            exit_code = 2
        except Exception:
            activity.write("TRACEBACK", traceback.format_exc())
            raise
    finally:
        sys.stdout, sys.stderr = old_stdout, old_stderr
        activity.write("EXIT", str(exit_code if exit_code is not None else "exception"))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
