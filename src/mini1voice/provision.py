"""Finish the local server setup without opening Home Assistant or MA.

After bootstrap_server() has configured the voice pipeline, this module
connects the already-configured Mini 1 to the local stack: it obtains the
ESPHome key from Pulsar, adds the speaker and Music Assistant to HA, connects
MA to the chosen music folder and enables Pulsar's music skill.
"""

from __future__ import annotations

import json
import os
import secrets
import socket
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any, Callable

import requests

from .bootstrap import BootstrapError, HA
from .server import Settings, install_pulsar_integration, normalize_bluetooth_pin, run_compose, server_dir


class ProvisionError(RuntimeError):
    pass


class MA:
    """Minimal local Music Assistant API client."""

    def __init__(self, home: Path, port: int = 8095):
        self.home = home
        self.base = f"http://127.0.0.1:{port}"
        self.session = requests.Session()
        self.session.trust_env = False
        self.admin_path = home / "ma-admin.json"
        self.session_path = home / "ma-session.json"
        self.admin: dict[str, Any] = {}
        self.token = ""

    def _wait(self, timeout: float) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            try:
                r = self.session.get(self.base + "/", timeout=5)
                if r.status_code == 200:
                    return
                last = f"HTTP {r.status_code}"
            except requests.RequestException as exc:
                last = exc.__class__.__name__
            time.sleep(2)
        raise ProvisionError(f"Music Assistant не ответил за {timeout:.0f} с: {last}")

    def connect(self, timeout: float = 120.0) -> None:
        self._wait(timeout)
        created = False
        if self.admin_path.is_file():
            self.admin = json.loads(self.admin_path.read_text(encoding="utf-8"))
            r = self.session.post(
                self.base + "/auth/login",
                json={
                    "provider_id": "builtin",
                    "credentials": {
                        "username": self.admin["username"],
                        "password": self.admin["password"],
                    },
                    "device_name": "Mini1 Voice Kit",
                },
                timeout=30,
            )
            if r.status_code != 200:
                raise ProvisionError(f"вход в Music Assistant: HTTP {r.status_code}: {r.text[:200]}")
            self.token = r.json()["token"]
        else:
            password = secrets.token_urlsafe(22)
            r = self.session.post(
                self.base + "/setup",
                json={
                    "username": "admin",
                    "password": password,
                    "display_name": "OrionLab",
                    "device_name": "Mini1 Voice Kit",
                },
                timeout=30,
            )
            if r.status_code != 200:
                raise ProvisionError(
                    "Music Assistant уже настроен, но локальный ma-admin.json отсутствует "
                    f"(HTTP {r.status_code}). Пересоздайте локальный стек или укажите пароль администратора MA."
                )
            self.token = r.json()["token"]
            self.admin = {"username": "admin", "password": password, "base_local": self.base}
            self.admin_path.write_text(
                json.dumps(self.admin, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            try:
                os.chmod(self.admin_path, 0o600)
            except OSError:
                pass
            created = True

        self.session_path.write_text(
            json.dumps({"base_local": self.base, "token": self.token}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        if created:
            try:
                self.api("config/onboard_complete")
            except ProvisionError:
                pass

    def api(self, command: str, args: dict[str, Any] | None = None, timeout: float = 60.0) -> Any:
        r = self.session.post(
            self.base + "/api",
            headers={"Authorization": "Bearer " + self.token},
            json={"message_id": "mini1voice", "command": command, "args": args or {}},
            timeout=timeout,
        )
        if r.status_code >= 300:
            raise ProvisionError(f"MA {command}: HTTP {r.status_code}: {r.text[:300]}")
        try:
            data = r.json()
        except ValueError as exc:
            raise ProvisionError(f"MA {command}: не JSON: {r.text[:200]}") from exc
        if isinstance(data, dict) and data.get("error_code"):
            raise ProvisionError(f"MA {command}: {data}")
        return data


def _wait_ha(ha: HA, timeout: float) -> None:
    """Wait for HA after a restart (the onboarding URL is 404 after setup)."""
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        try:
            r = ha.session.get(
                ha.base + "/api/config/config_entries/entry",
                headers=ha.headers(),
                timeout=7,
            )
            if r.status_code == 200:
                return
            if r.status_code == 401:
                ha._refresh()
                last = "токен обновлён"
            else:
                last = f"HTTP {r.status_code}"
        except requests.RequestException as exc:
            last = exc.__class__.__name__
        except BootstrapError as exc:
            last = str(exc)[:120]
        time.sleep(2)
    raise ProvisionError(f"локальный Home Assistant не поднялся за {timeout:.0f} с: {last}")


def _ensure_pulsar_integration(ha: HA, home: Path, timeout: float) -> None:
    comp = server_dir(home) / "ha-config" / "custom_components" / "pulsar"
    if (comp / "manifest.json").is_file():
        return
    print("Устанавливаю интеграцию Pulsar в локальный HA…")
    try:
        install_pulsar_integration(home)
    except Exception as exc:
        raise ProvisionError(f"не удалось скачать интеграцию Pulsar: {exc}") from exc
    result = run_compose(home, ["restart", "homeassistant"], capture=True)
    if result.returncode != 0:
        raise ProvisionError("не удалось перезапустить HA после установки Pulsar")
    _wait_ha(ha, timeout)


def _ensure_pulsar_entry(ha: HA, timeout: float) -> str:
    entry = next((e for e in ha.entries() if e.get("domain") == "pulsar"), None)
    if entry:
        return str(entry["entry_id"])
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        r = ha.session.post(
            ha.base + "/api/config/config_entries/flow",
            headers=ha.headers(),
            json={"handler": "pulsar"},
            timeout=30,
        )
        if r.status_code == 200:
            flow = r.json()
            if flow.get("type") == "form":
                r = ha.session.post(
                    ha.base + f"/api/config/config_entries/flow/{flow['flow_id']}",
                    headers=ha.headers(),
                    json={},
                    timeout=30,
                )
            if r.status_code == 200 and r.json().get("type") == "create_entry":
                entry = next(e for e in ha.entries() if e.get("domain") == "pulsar")
                print("Интеграция Pulsar добавлена")
                return str(entry["entry_id"])
            last = r.text[:200]
        else:
            last = f"HTTP {r.status_code}: {r.text[:200]}"
        time.sleep(3)
    raise ProvisionError(f"не удалось добавить интеграцию Pulsar: {last}")


def _speaker_key(home: Path, host: str) -> str:
    cached = home / "pulsar-api-key.secret"
    if cached.is_file():
        key = cached.read_text(encoding="utf-8").strip()
        if key:
            return key

    # Pulsar normally starts Dropbear with root access. This is the same
    # /data/pulsar/api_key file that the ESPHome handshake uses.
    ssh = subprocess.run(
        [
            "ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={os.devnull}",
            f"root@{host}", "cat /data/pulsar/api_key",
        ],
        capture_output=True, text=True, timeout=20,
    )
    key = (ssh.stdout or "").strip()
    if ssh.returncode == 0 and key:
        cached.write_text(key + "\n", encoding="utf-8")
        try:
            os.chmod(cached, 0o600)
        except OSError:
            pass
        return key

    try:
        devices = subprocess.run(["adb", "devices"], capture_output=True, text=True, timeout=15)
        serials = [line.split()[0] for line in devices.stdout.splitlines() if "\tdevice" in line]
        for serial in serials:
            r = subprocess.run(
                ["adb", "-s", serial, "shell", "cat", "/data/pulsar/api_key"],
                capture_output=True, text=True, timeout=15,
            )
            key = (r.stdout or "").strip()
            if r.returncode == 0 and key:
                cached.write_text(key + "\n", encoding="utf-8")
                return key
    except (OSError, subprocess.SubprocessError):
        pass

    raise ProvisionError(
        "Не удалось получить ключ ESPHome с колонки. Нужен SSH root@<IP> колонки "
        "или ADB-доступ к ней; подключите колонку и повторите."
    )


def _ensure_esphome(ha: HA, host: str, key: str) -> bool:
    if any(e.get("domain") == "esphome" for e in ha.entries()):
        return False
    r = ha.session.post(
        ha.base + "/api/config/config_entries/flow",
        headers=ha.headers(), json={"handler": "esphome"}, timeout=30,
    )
    if r.status_code != 200:
        raise ProvisionError(f"ESPHome flow: HTTP {r.status_code}: {r.text[:200]}")
    flow = r.json()
    fid = flow["flow_id"]
    r = ha.session.post(
        ha.base + f"/api/config/config_entries/flow/{fid}",
        headers=ha.headers(),
        json={"host": host, "port": 6053},
        timeout=70,
    )
    step = r.json() if r.status_code == 200 else {}
    if step.get("step_id") != "encryption_key":
        raise ProvisionError(f"ESPHome не перешёл к ключу: {r.text[:300]}")
    r = ha.session.post(
        ha.base + f"/api/config/config_entries/flow/{fid}",
        headers=ha.headers(),
        json={"noise_psk": key},
        timeout=100,
    )
    if r.status_code != 200 or r.json().get("type") != "create_entry":
        raise ProvisionError(f"не удалось подключить колонку к локальному HA: {r.text[:300]}")
    print("Колонка подключена к локальному Home Assistant (ESPHome)")
    time.sleep(2)
    return True


def _ensure_filesystem(ma: MA) -> None:
    providers = ma.api("config/providers")
    if any(p.get("domain") == "filesystem_local" for p in providers):
        return
    setup = ma.api("config/providers/setup", {"provider_domain": "filesystem_local"})
    flow_id = setup.get("flow_id")
    if not flow_id:
        raise ProvisionError(f"MA не начал настройку локальной папки: {setup}")
    result = ma.api(
        "config/flows/submit",
        {"flow_id": flow_id, "values": {"content_type": "music", "path": "/media"}},
    )
    if result.get("errors"):
        raise ProvisionError(f"MA не принял папку /media: {result['errors']}")
    print("Папка из --music добавлена в Music Assistant как /media")


def _wait_tracks(ma: MA, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        tracks = ma.api("music/tracks/library_items", {"limit": 1})
        if tracks:
            return
        time.sleep(3)
    raise ProvisionError(
        "Music Assistant не нашёл треки в выбранной папке. Убедитесь, что там есть поддерживаемые аудиофайлы."
    )


def _manual_sendspin(ma: MA, host: str, timeout: float) -> None:
    ma.api(
        "config/providers/save",
        {
            "provider_domain": "sendspin",
            "instance_id": "sendspin",
            "values": {"manual_discovery_ip_addresses": [host]},
        },
    )
    deadline = time.monotonic() + timeout
    last = ""
    while time.monotonic() < deadline:
        players = ma.api("players/all")
        if isinstance(players, list) and players:
            print("Music Assistant увидел колонку:", players[0].get("name", host))
            return
        last = str(players)[:200]
        time.sleep(3)
    raise ProvisionError(f"Music Assistant не увидел колонку {host} как Sendspin-плеер: {last}")


def _ensure_ha_music_assistant(ha: HA, ma: MA, timeout: float) -> None:
    if any(e.get("domain") == "music_assistant" for e in ha.entries()):
        return
    r = ha.session.post(
        ha.base + "/api/config/config_entries/flow",
        headers=ha.headers(), json={"handler": "music_assistant"}, timeout=30,
    )
    if r.status_code != 200:
        raise ProvisionError(f"Music Assistant flow: HTTP {r.status_code}: {r.text[:200]}")
    fid = r.json()["flow_id"]
    r = ha.session.post(
        ha.base + f"/api/config/config_entries/flow/{fid}",
        headers=ha.headers(),
        json={"url": "http://music-assistant-server:8095"},
        timeout=70,
    )
    if r.status_code != 200 or r.json().get("type") != "external":
        raise ProvisionError(f"Music Assistant OAuth не начался: {r.text[:300]}")
    login_url = r.json()["url"]
    return_url = urllib.parse.parse_qs(urllib.parse.urlparse(login_url).query)["return_url"][0]
    login = ma.session.post(
        ma.base + "/auth/login",
        json={
            "provider_id": "builtin",
            "credentials": {"username": ma.admin["username"], "password": ma.admin["password"]},
            "return_url": return_url,
            "device_name": "Home Assistant local",
        },
        timeout=40,
    )
    if login.status_code != 200:
        raise ProvisionError(f"MA OAuth login: HTTP {login.status_code}: {login.text[:200]}")
    redirect = login.json().get("redirect_to", "")
    q = urllib.parse.parse_qs(urllib.parse.urlparse(redirect).query)
    if "code" not in q or "state" not in q:
        raise ProvisionError("MA не вернул OAuth-код")
    callback = ha.base + "/auth/external/callback?" + urllib.parse.urlencode(
        {"code": q["code"][0], "state": q["state"][0]}
    )
    cb = ha.session.get(callback, timeout=40, allow_redirects=False)
    if cb.status_code >= 400:
        raise ProvisionError(f"OAuth callback HA: HTTP {cb.status_code}: {cb.text[:200]}")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        fr = ha.session.get(ha.base + "/api/config/config_entries/flow/" + fid, headers=ha.headers(), timeout=20)
        if fr.status_code == 200 and fr.json().get("type") == "create_entry":
            print("Music Assistant подключён к Home Assistant")
            return
        time.sleep(2)
    raise ProvisionError("OAuth завершился, но интеграция Music Assistant не создалась")


def _choose_area_and_assign(ha: HA, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        entries = ha.entries()
        esphome_id = next((e["entry_id"] for e in entries if e.get("domain") == "esphome"), None)
        ma_id = next((e["entry_id"] for e in entries if e.get("domain") == "music_assistant"), None)
        if esphome_id and ma_id:
            break
        if time.monotonic() >= deadline:
            raise ProvisionError("в HA не появились интеграции ESPHome/Music Assistant для назначения комнаты")
        time.sleep(2)
    areas = ha.ws("config/area_registry/list")
    area = next((a for a in areas if a.get("name") == "Гостиная"), None)
    if area is None and areas:
        area = areas[0]
    if area is None:
        area = ha.ws("config/area_registry/create", {"name": "Гостиная"})
    if not isinstance(area, dict) or not area.get("area_id"):
        raise ProvisionError(f"не удалось выбрать комнату: {area}")
    area_id = area["area_id"]
    devices = ha.ws("config/device_registry/list")
    chosen = []
    for eid in (esphome_id, ma_id):
        d = next((d for d in devices if eid in (d.get("config_entries") or [])), None)
        if d is None:
            raise ProvisionError(f"не найдено устройство для интеграции {eid}")
        chosen.append(d["id"])
    for did in chosen:
        ha.ws("config/device_registry/update", {"device_id": did, "area_id": area_id})
    print("Колонка и её плеер Music Assistant привязаны к комнате:", area.get("name"))


def _music_status(ha: HA, entry_id: str, timeout: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        result = ha.ws("pulsar/music_status", {"entry_id": entry_id})
        last = result
        if isinstance(result, dict):
            if any(
                s.get("status") == "ready" and (s.get("player") or s.get("candidates"))
                for s in result.get("speakers", [])
            ):
                return result
        time.sleep(2)
    raise ProvisionError(f"Pulsar не связал колонку с Music Assistant: {str(last)[:500]}")


def _enable_pulsar_music(ha: HA, ma: MA, pulsar_id: str, ma_id: str, timeout: float) -> None:
    status = _music_status(ha, pulsar_id, timeout)
    playlist_uri = None
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        playlists = ma.api("music/playlists/library_items", {"limit": 100})
        if isinstance(playlists, list) and playlists:
            p = next((p for p in playlists if "Random tracks" in p.get("name", "")), None)
            p = p or next((p for p in playlists if p.get("supported_mediatypes") and "track" in p["supported_mediatypes"]), None)
            if p:
                playlist_uri = p.get("uri")
                break
        time.sleep(2)
    if not playlist_uri:
        raise ProvisionError("в Music Assistant нет плейлиста для музыкального навыка")

    values = {
        "enabled": True, "agent_context": False, "like": False, "feedback": False,
        "wave": None, "favorites": None, "default": playlist_uri, "everywhere": None,
        "wave_server": None, "favorites_server": None, "default_server": ma_id,
    }
    snap = ha.ws("pulsar/get", {"entry_id": pulsar_id})
    if snap.get("settings", {}).get("music_setup") == values:
        print("Музыкальный навык Pulsar уже настроен")
        return
    result = ha.ws(
        "pulsar/save",
        {"entry_id": pulsar_id, "revision": snap["revision"], "action": "music_setup", "values": values},
    )
    if not result.get("applied"):
        raise ProvisionError(f"Pulsar не применил настройки музыки: {result}")
    print("Музыкальный навык Pulsar включён; плейлист:", playlist_uri)


def _local_ip(host: str) -> str:
    """Local address of the interface that reaches the speaker."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 9))
        return str(s.getsockname()[0])
    finally:
        s.close()


def _ssh_options() -> list[str]:
    return [
        "-o", "BatchMode=yes", "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", f"UserKnownHostsFile={os.devnull}",
    ]


def _esphome_media_player(ha: HA) -> str:
    entries = ha.entries()
    entry = next((e for e in entries if e.get("domain") == "esphome"), None)
    if entry is None:
        raise ProvisionError("в локальном HA нет интеграции ESPHome")
    entities = ha.ws("config/entity_registry/list")
    ids = [
        e["entity_id"] for e in entities
        if e.get("config_entry_id") == entry["entry_id"]
        and str(e.get("entity_id", "")).startswith("media_player.")
    ]
    if not ids:
        raise ProvisionError("у ESPHome-колонки не найдена сущность media_player")
    return ids[0]


def _upload(host: str, local_path: Path, remote_path: str) -> None:
    r = subprocess.run(
        ["scp", *_ssh_options(), "-O", str(local_path), f"root@{host}:{remote_path}"],
        capture_output=True, text=True, timeout=90,
    )
    if r.returncode != 0:
        raise ProvisionError(
            f"не удалось скопировать {local_path.name} на колонку: {(r.stderr or r.stdout)[-300:]}"
        )


def _install_gesture_volume(ha: HA, home: Path, settings: Settings) -> None:
    """Install the continuous 3 cm / 10% gesture helper on the speaker."""
    host = settings.device_host
    entity = _esphome_media_player(ha)
    local_ip = _local_ip(host)
    base = f"http://{local_ip}:{settings.ha_port}"

    # The helper gets its own long-lived token; the short-lived setup token
    # from ha-admin.json must never be put onto the speaker.
    token = ha.ws(
        "auth/long_lived_access_token",
        {"client_name": "Pulsar Mini1 gesture volume (Mini1 Voice Kit)", "lifespan": 3650},
    )
    if not isinstance(token, str) or not token:
        raise ProvisionError("HA не выдал долгоживущий токен для жестов")

    token_path = home / "gesture-token.txt"
    base_path = home / "gesture-volume.ha"
    entity_path = home / "gesture-volume.entity"
    token_path.write_text(token + "\n", encoding="utf-8")
    base_path.write_text(base + "\n", encoding="utf-8")
    entity_path.write_text(entity + "\n", encoding="utf-8")
    for p in (token_path, base_path, entity_path):
        try:
            os.chmod(p, 0o600)
        except OSError:
            pass

    asset = Path(__file__).with_name("assets") / "gesture-volume-linux-arm"
    if not asset.is_file():
        raise ProvisionError("в поставке отсутствует бинарник обработчика жестов")
    # /data is tiny: stage the 6 MB helper on tmpfs, then replace the old file.
    _upload(host, asset, "/tmp/gesture-volume.new")
    _upload(host, token_path, "/data/pulsar/gesture-volume.token.new")
    _upload(host, base_path, "/data/pulsar/gesture-volume.ha.new")
    _upload(host, entity_path, "/data/pulsar/gesture-volume.entity.new")

    # Локальный мост громкости (ESPHome API Pulsar) для helper v8. На колонках,
    # где chroot с aioesphomeapi ещё не установлен, helper сам использует HA.
    bridge = Path(__file__).with_name("assets") / "volume_bridge.py"
    if bridge.is_file():
        mk = subprocess.run(
            ["ssh", *_ssh_options(), f"root@{host}",
             "if [ -d /data/alpine/opt/mini1-aio ]; then mkdir -p /data/alpine/opt/mini1-aio && echo READY; fi"],
            capture_output=True, text=True, timeout=20,
        )
        if mk.returncode == 0 and "READY" in (mk.stdout or ""):
            try:
                _upload(host, bridge, "/tmp/volume-bridge.new")
            except ProvisionError as exc:
                print(f"Локальный мост громкости не установлен: {exc}")

    boot_line = "[ -x /data/pulsar/gesture-volume ] && /data/pulsar/gesture-volume >> /tmp/gesture-volume.log 2>&1 &"
    script = (
        "grep -q 'gesture-volume' /data/pulsar/boot.sh 2>/dev/null || "
        "echo '" + boot_line + "' >> /data/pulsar/boot.sh; "
        "pkill -f '^/usr/bin/python3 /opt/mini1-aio/volume_bridge.py' 2>/dev/null || true; "
        "killall gesture-volume 2>/dev/null || true; sleep 1; "
        "rm -f /data/pulsar/gesture-volume.new; "
        "rm -f /data/pulsar/gesture-volume; "
        "mv /tmp/gesture-volume.new /data/pulsar/gesture-volume; "
        "[ -f /tmp/volume-bridge.new ] && mv /tmp/volume-bridge.new /data/alpine/opt/mini1-aio/volume_bridge.py; "
        "mv /data/pulsar/gesture-volume.token.new /data/pulsar/gesture-volume.token; "
        "mv /data/pulsar/gesture-volume.ha.new /data/pulsar/gesture-volume.ha; "
        "mv /data/pulsar/gesture-volume.entity.new /data/pulsar/gesture-volume.entity; "
        "chmod 700 /data/pulsar/gesture-volume; "
        "chmod 600 /data/pulsar/gesture-volume.token /data/pulsar/gesture-volume.ha /data/pulsar/gesture-volume.entity; "
        "setsid /data/pulsar/gesture-volume </dev/null >> /tmp/gesture-volume.log 2>&1 & "
        "sleep 2; ps -eo pid,args | grep gesture-volume | grep -v grep; tail -n 2 /tmp/gesture-volume.log"
    )
    r = subprocess.run(
        ["ssh", *_ssh_options(), f"root@{host}", script],
        capture_output=True, text=True, timeout=90,
    )
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 or "gesture-volume" not in out:
        raise ProvisionError(f"не удалось запустить обработчик жестов: {out[-400:]}")
    print("Жесты громкости установлены: +10% / -10% на каждые 3 см, автозапуск при загрузке")


def provision_local_only(host: str) -> None:
    """Установить локальные функции колонки без Home Assistant и Docker.

    Обновляет обработчик жестов и локальный мост громкости Pulsar. Bluetooth-
    стек, Pulsar и среда aioesphomeapi в chroot должны уже быть установлены
    (см. docs/BLUETOOTH.md). Токен HA и сервер на этом ПК не нужны.
    """
    host = host.strip()
    if not host:
        raise ProvisionError("не указан IP колонки: сначала найдите колонку")
    asset = Path(__file__).with_name("assets") / "gesture-volume-linux-arm"
    bridge = Path(__file__).with_name("assets") / "volume_bridge.py"
    if not asset.is_file() or not bridge.is_file():
        raise ProvisionError("в поставке отсутствует локальный обработчик жестов")

    check = subprocess.run(
        ["ssh", *_ssh_options(), f"root@{host}",
         "if [ -d /data/pulsar ] && [ -f /data/pulsar/boot.sh ] && "
         "[ -d /data/alpine/opt/mini1-aio/site-packages/aioesphomeapi ]; "
         "then echo READY; fi"],
        capture_output=True, text=True, timeout=30,
    )
    if check.returncode != 0 or "READY" not in (check.stdout or ""):
        detail = ((check.stderr or "") + (check.stdout or "")).strip()[-300:]
        raise ProvisionError(
            "локальный режим требует установленного Pulsar, Bluetooth-стека и "
            "aioesphomeapi в /data/alpine/opt/mini1-aio (см. docs/BLUETOOTH.md)"
            + (f": {detail}" if detail else "")
        )

    _upload(host, asset, "/tmp/gesture-volume.new")
    _upload(host, bridge, "/tmp/volume-bridge.new")
    boot_line = "[ -x /data/pulsar/gesture-volume ] && /data/pulsar/gesture-volume >> /tmp/gesture-volume.log 2>&1 &"
    script = (
        "grep -q 'gesture-volume' /data/pulsar/boot.sh 2>/dev/null || "
        "echo '" + boot_line + "' >> /data/pulsar/boot.sh; "
        "killall gesture-volume 2>/dev/null || true; "
        "pkill -f '^/usr/bin/python3 /opt/mini1-aio/volume_bridge.py' 2>/dev/null || true; "
        "sleep 1; "
        "rm -f /data/pulsar/gesture-volume.new /data/alpine/opt/mini1-aio/volume_bridge.new; "
        "rm -f /data/pulsar/gesture-volume /data/alpine/opt/mini1-aio/volume_bridge.py; "
        "mv /tmp/gesture-volume.new /data/pulsar/gesture-volume; "
        "mv /tmp/volume-bridge.new /data/alpine/opt/mini1-aio/volume_bridge.py; "
        "chmod 700 /data/pulsar/gesture-volume; "
        "chmod 755 /data/alpine/opt/mini1-aio/volume_bridge.py; "
        "setsid /data/pulsar/gesture-volume </dev/null >> /tmp/gesture-volume.log 2>&1 & "
        "sleep 3; "
        "if pidof gesture-volume >/dev/null 2>&1; then echo GESTURE_OK; "
        "else echo GESTURE_NOT_RUNNING; exit 4; fi; "
        "tail -n 3 /tmp/gesture-volume.log"
    )
    r = subprocess.run(
        ["ssh", *_ssh_options(), f"root@{host}", script],
        capture_output=True, text=True, timeout=90,
    )
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 or "GESTURE_OK" not in out:
        raise ProvisionError(f"не удалось запустить локальный обработчик жестов: {out[-400:]}")
    print("Локальный режим установлен: жесты громкости и мост Pulsar работают без Wi-Fi и HA.")
    print("Bluetooth и Pulsar должны быть установлены заранее; сервер на этом ПК не требуется.")


def apply_bluetooth_pin(host: str, pin: str, require_pin: bool = False) -> None:
    """Apply the legacy Bluetooth PIN to the pairing agent on the speaker.

    With SSP enabled (the default) modern phones pair without a PIN. Setting
    ``require_pin`` switches SSP off, which enables the legacy PIN prompt but
    also prevented the iPhone used during testing from seeing the station.
    """
    pin = normalize_bluetooth_pin(pin)
    if not host:
        raise ProvisionError("не указан IP колонки: сначала найдите колонку")
    ssp = "off" if require_pin else "on"
    script = (
        "set -e; "
        "AGENT=/data/alpine/usr/local/bin/bt-agent.py; "
        'if [ ! -f "$AGENT" ]; then echo "bluetooth agent not found: $AGENT" >&2; exit 3; fi; '
        "for f in \"$AGENT\" /data/bt-agent.py; do "
        f"if [ -f \"$f\" ]; then sed -i 's/^PAIR_PIN = .*/PAIR_PIN = \"{pin}\"/' \"$f\"; fi; "
        "done; "
        f"grep -q '^PAIR_PIN = \"{pin}\"' \"$AGENT\"; "
        "pkill -f '^/usr/bin/python3 /usr/local/bin/bt-agent.py' 2>/dev/null || true; "
        "sleep 1; "
        "setsid /usr/sbin/chroot /data/alpine /usr/bin/python3 /usr/local/bin/bt-agent.py "
        ">> /tmp/bt-agent.log 2>&1 < /dev/null & "
        "sleep 1; "
        "PIDS=\"$(pidof python3)\"; FIRST=\"${PIDS%% *}\"; "
        "if [ -n \"$FIRST\" ] && tr '\\000' ' ' < \"/proc/$FIRST/cmdline\" | grep -q 'bt-agent.py'; "
        "then echo AGENT_OK; else echo AGENT_NOT_RUNNING; exit 4; fi; "
        f"chroot /data/alpine btmgmt ssp {ssp} 2>&1 | tail -2; "
        "chroot /data/alpine btmgmt info 2>&1 | grep 'current settings' | head -1"
    )
    r = subprocess.run(
        ["ssh", *_ssh_options(), f"root@{host}", script],
        capture_output=True, text=True, timeout=60,
    )
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0 or "AGENT_OK" not in out or "current settings" not in out:
        raise ProvisionError(f"не удалось применить Bluetooth PIN: {out[-500:]}")
    print(f"Bluetooth PIN обновлён: {pin}; SSP: {'выключен (PIN требуется)' if require_pin else 'включён'}.")
    if require_pin:
        print("Внимание: с выключенным SSP iPhone может не видеть колонку в поиске.")


def provision_local(home: Path, settings: Settings, timeout: float = 240.0,
                    progress: Callable[[str, str], None] | None = None) -> None:
    """Configure everything after bootstrap_server, using the selected folder."""
    if not settings.device_host:
        raise ProvisionError("не указан IP колонки: сначала найдите колонку кнопкой «Найти колонку»")
    ha = HA(f"http://127.0.0.1:{settings.ha_port}", home)
    ha.ensure_admin(name="OrionLab", username="admin", password=None)
    _wait_ha(ha, timeout)
    local_ip = _local_ip(settings.device_host)
    ha.ws("config/core/update", {"internal_url": f"http://{local_ip}:{settings.ha_port}"})

    def step(name: str, status: str) -> None:
        if progress:
            progress(name, status)

    step("pulsar", "running")
    _ensure_pulsar_integration(ha, home, timeout)
    pulsar_id = _ensure_pulsar_entry(ha, timeout)
    step("pulsar", "done")

    ma = MA(home, settings.ma_port)
    step("ma", "running")
    ma.connect(timeout)
    _ensure_filesystem(ma)
    _wait_tracks(ma, timeout)
    step("ma", "done")
    step("maplayer", "running")
    _manual_sendspin(ma, settings.device_host, timeout)
    step("maplayer", "done")

    step("hamusic", "running")
    _ensure_ha_music_assistant(ha, ma, timeout)
    step("hamusic", "done")
    step("esphome", "running")
    key = _speaker_key(home, settings.device_host)
    _ensure_esphome(ha, settings.device_host, key)
    step("esphome", "done")
    step("roommusic", "running")
    _choose_area_and_assign(ha, timeout)
    entries = ha.entries()
    ma_id = next((e["entry_id"] for e in entries if e.get("domain") == "music_assistant"), None)
    if not ma_id:
        raise ProvisionError("интеграция Music Assistant не найдена в HA")
    _enable_pulsar_music(ha, ma, pulsar_id, str(ma_id), timeout)
    step("roommusic", "done")
    step("gestures", "running")
    _install_gesture_volume(ha, home, settings)
    step("gestures", "done")
    print("Локальный сервер полностью подключён к колонке.")
