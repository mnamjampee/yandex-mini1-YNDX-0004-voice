"""Configuration and Docker Compose management for the local voice server."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any


def normalize_bluetooth_pin(value: Any) -> str:
    """Validate the numeric legacy Bluetooth PIN stored in settings."""
    pin = str(value).strip()
    if not 4 <= len(pin) <= 16 or not pin.isdigit():
        raise ValueError("Bluetooth PIN: нужно от 4 до 16 цифр")
    return pin


COMPOSE_YAML = """name: mini1voice

services:
  homeassistant:
    image: ghcr.io/home-assistant/home-assistant:2026.12.3
    restart: unless-stopped
    environment:
      TZ: "${MINI1VOICE_TZ:-Europe/Moscow}"
    ports:
      # The speaker must fetch TTS and call HA volume services over LAN.
      - "${HA_BIND:-0.0.0.0}:${HA_PORT:-8123}:8123"
    volumes:
      - ./ha-config:/config

  music-assistant-server:
    image: ghcr.io/music-assistant/server:2.11.2
    restart: unless-stopped
    ports:
      - "127.0.0.1:${MA_PORT:-8095}:8095"
    volumes:
      - ./ma-data:/data
      - type: bind
        source: ${MUSIC_DIR}
        target: /media
        read_only: true

  wyoming-whisper:
    image: rhasspy/wyoming-whisper:latest
    restart: unless-stopped
    environment:
      WYO_WHISPER_MODEL: ${WHISPER_MODEL:-auto}
      WYO_WHISPER_LANGUAGE: ru
      WYO_WHISPER_URI: tcp://0.0.0.0:10300
      WYO_WHISPER_STT_LIBRARY: ${WHISPER_LIBRARY:-onnx-asr}
      WYO_WHISPER_ONNX_QUANTIZATION: ${WHISPER_ONNX_QUANTIZATION:-int8}
      # Some networks reset TLS to Hugging Face's xet CDN (us.aws.cdn.hf.co).
      # Plain HTTPS downloads work there, so avoid the xet transport.
      HF_HUB_DISABLE_XET: "1"
    volumes:
      - ./whisper-data:/data

  wyoming-piper:
    image: rhasspy/wyoming-piper:latest
    restart: unless-stopped
    command:
      - --voice
      - ${PIPER_VOICE:-ru_RU-dmitri-medium}
      - --uri
      - tcp://0.0.0.0:10200
      - --data-dir
      - /data
    volumes:
      - ./piper-data:/data
"""


@dataclass
class Settings:
    music_dir: str
    device_host: str = ""
    ha_port: int = 8123
    ma_port: int = 8095
    tz: str = "UTC"
    whisper_model: str = "auto"
    whisper_library: str = "onnx-asr"
    piper_voice: str = "ru_RU-dmitri-medium"
    # Legacy Bluetooth PIN. It is only requested with SSP disabled; with the
    # default SSP on, the iPhone sees the station without a PIN.
    bluetooth_pin: str = "1410"
    bluetooth_require_pin: bool = False


def app_home(override: str | Path | None = None) -> Path:
    if override:
        return Path(override).expanduser().resolve()
    env = os.environ.get("MINI1VOICE_HOME")
    return Path(env).expanduser().resolve() if env else (Path.home() / ".mini1voice")


def config_path(home: Path) -> Path:
    return home / "config.json"


def load_settings(home: Path) -> Settings | None:
    path = config_path(home)
    if not path.is_file():
        return None
    raw = json.loads(path.read_text(encoding="utf-8"))
    fields = {f for f in Settings.__dataclass_fields__}
    return Settings(**{k: v for k, v in raw.items() if k in fields})


def save_settings(home: Path, settings: Settings) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "config.json").write_text(
        json.dumps(asdict(settings), ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def server_dir(home: Path) -> Path:
    return home / "server"


def local_timezone_name() -> str:
    """Best-effort IANA timezone of the local computer."""
    try:
        from tzlocal import get_localzone_name

        name = get_localzone_name()
        if name:
            return str(name)
    except Exception:
        pass
    return os.environ.get("TZ") or "UTC"


def _quoted(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError("newlines are not allowed in settings")
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render_env(settings: Settings) -> str:
    music = Path(settings.music_dir).expanduser().resolve().as_posix()
    values = {
        "MUSIC_DIR": music,
        "HA_PORT": str(settings.ha_port),
        "MA_PORT": str(settings.ma_port),
        "MINI1VOICE_TZ": settings.tz,
        "WHISPER_MODEL": settings.whisper_model,
        "WHISPER_LIBRARY": settings.whisper_library,
        "PIPER_VOICE": settings.piper_voice,
    }
    return "\n".join(f"{k}={_quoted(v)}" for k, v in values.items()) + "\n"


def init_server(
    home: Path,
    music_dir: str | Path,
    *,
    device_host: str = "",
    ha_port: int = 8123,
    ma_port: int = 8095,
    tz: str | None = None,
    whisper_model: str = "auto",
    whisper_library: str = "onnx-asr",
    piper_voice: str = "ru_RU-dmitri-medium",
    bluetooth_pin: str = "1410",
    bluetooth_require_pin: bool = False,
) -> tuple[Settings, Path]:
    """Create settings, compose file and persistent server directories."""
    music = Path(music_dir).expanduser().resolve()
    if not music.is_dir():
        raise ValueError(f"папка с музыкой не найдена: {music}")
    for name, port in (("HA_PORT", ha_port), ("MA_PORT", ma_port)):
        if not (1 <= port <= 65535):
            raise ValueError(f"{name} вне диапазона 1..65535")
    if ha_port == ma_port:
        raise ValueError("HA_PORT и MA_PORT должны различаться")
    if tz is None:
        tz = local_timezone_name()
    bluetooth_pin = normalize_bluetooth_pin(bluetooth_pin)
    settings = Settings(
        music_dir=str(music),
        device_host=device_host.strip(),
        ha_port=ha_port,
        ma_port=ma_port,
        tz=tz,
        whisper_model=whisper_model,
        whisper_library=whisper_library,
        piper_voice=piper_voice,
        bluetooth_pin=bluetooth_pin,
        bluetooth_require_pin=bool(bluetooth_require_pin),
    )
    srv = server_dir(home)
    srv.mkdir(parents=True, exist_ok=True)
    for directory in ("ha-config", "ma-data", "whisper-data", "piper-data"):
        (srv / directory).mkdir(exist_ok=True)
    (srv / "compose.yaml").write_text(COMPOSE_YAML, encoding="utf-8")
    (srv / ".env").write_text(render_env(settings), encoding="utf-8")
    save_settings(home, settings)
    return settings, srv


def ensure_server_files(home: Path) -> tuple[Settings, Path]:
    settings = load_settings(home)
    srv = server_dir(home)
    if settings is None or not (srv / "compose.yaml").is_file():
        raise RuntimeError("сервер ещё не настроен: выполните `mini1-voice server init --music <папка>`")
    return settings, srv


def docker_available() -> tuple[bool, str]:
    exe = shutil.which("docker")
    if not exe:
        return False, "docker не найден в PATH"
    try:
        result = subprocess.run(
            [exe, "compose", "version"], capture_output=True, text=True, timeout=15
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"docker compose не запускается: {exc}"
    if result.returncode != 0:
        return False, (result.stderr or result.stdout).strip()[:500]
    return True, (result.stdout or result.stderr).strip()


def run_compose(home: Path, args: list[str], *, timeout: int | None = None, capture: bool = False) -> subprocess.CompletedProcess[str]:
    _settings, srv = ensure_server_files(home)
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("Docker не установлен или не находится в PATH. Установите Docker Desktop.")
    try:
        return subprocess.run(
            [docker, "compose", *args],
            cwd=str(srv),
            text=True,
            capture_output=capture,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise RuntimeError(f"Docker не найден: {exc}") from exc


def _http_probe(url: str, timeout: float = 2.0) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as resp:
            return f"HTTP {resp.status}"
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}"
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return f"нет ответа ({exc.__class__.__name__})"


def server_status(home: Path) -> int:
    settings, _srv = ensure_server_files(home)
    result = run_compose(home, ["ps"])
    print()
    print(f"Home Assistant: http://127.0.0.1:{settings.ha_port} — {_http_probe(f'http://127.0.0.1:{settings.ha_port}/')}")
    print(f"Music Assistant: http://127.0.0.1:{settings.ma_port} — {_http_probe(f'http://127.0.0.1:{settings.ma_port}/')}")
    return 0 if result.returncode == 0 else result.returncode


def print_next_steps(settings: Settings) -> None:
    print()
    print("Сервисы запущены. Первый запуск может скачивать образы и модели несколько минут.")
    print(f"Home Assistant: http://127.0.0.1:{settings.ha_port}")
    print(f"Music Assistant: http://127.0.0.1:{settings.ma_port}")
    print(f"Музыка на хосте: {settings.music_dir} → /media (только чтение) в Music Assistant")
    print()
    print("Дальше один раз настройте Home Assistant и Music Assistant по docs/FIRST_RUN.md.")
    print("Внутри Docker-сети адреса сервисов: wyoming-whisper:10300, wyoming-piper:10200,")
    print("music-assistant-server:8095.")
    print("Кастомная интеграция Pulsar: mini1-voice server integration")


def describe(settings: Settings, home: Path) -> None:
    print(f"Домашняя папка: {home}")
    print(f"Папка сервера: {server_dir(home)}")
    print(f"Музыка: {settings.music_dir}")
    print(f"Колонка: {settings.device_host or 'не указана'}")
    print(f"Home Assistant: http://127.0.0.1:{settings.ha_port}")
    print(f"Music Assistant: http://127.0.0.1:{settings.ma_port}")
    print(f"Whisper: {settings.whisper_library}, модель {settings.whisper_model}")
    print(f"Piper: {settings.piper_voice}")


def install_pulsar_integration(home: Path, *, ref: str = "latest", force: bool = False) -> tuple[Path, str]:
    """Download the custom Pulsar integration from its official GitHub repo.

    It is copied into ``ha-config/custom_components/pulsar``.  No code from the
    integration is bundled with Mini1 Voice Kit.
    """
    import io

    if ref == "latest":
        api = "https://api.github.com/repos/Morvex885/pulsar/releases/latest"
    else:
        api = f"https://api.github.com/repos/Morvex885/pulsar/releases/tags/{ref}"
    req = urllib.request.Request(api, headers={"User-Agent": "mini1-voice-kit"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            release = json.load(response)
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"не удалось получить релиз Pulsar ({ref}): {exc}") from exc
    tag = release.get("tag_name", ref)
    url = release.get("zipball_url") or f"https://github.com/Morvex885/pulsar/archive/refs/tags/{tag}.zip"
    request = urllib.request.Request(url, headers={"User-Agent": "mini1-voice-kit"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = response.read()
    except (OSError, urllib.error.URLError) as exc:
        raise RuntimeError(f"не удалось скачать Pulsar {tag}: {exc}") from exc
    dest_root = home / "server" / "ha-config" / "custom_components"
    dest = dest_root / "pulsar"
    if dest.exists() and not force:
        raise RuntimeError(f"{dest} уже существует; используйте --force для замены")
    with tempfile.TemporaryDirectory(prefix="mini1voice-pulsar-") as tmp:
        with zipfile.ZipFile(io.BytesIO(payload)) as zf:
            for member in zf.infolist():
                target = (Path(tmp) / member.filename).resolve()
                root = Path(tmp).resolve()
                if target != root and root not in target.parents:
                    raise RuntimeError("небезопасный путь в архиве Pulsar")
            zf.extractall(tmp)
        manifests = list(Path(tmp).rglob("custom_components/pulsar/manifest.json"))
        if not manifests:
            raise RuntimeError("в архиве Pulsar не найден custom_components/pulsar")
        source = manifests[0].parent
        dest_root.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            backup = dest.with_name("pulsar.bak")
            if backup.exists():
                shutil.rmtree(backup)
            dest.rename(backup)
        shutil.copytree(source, dest)
    return dest, tag
