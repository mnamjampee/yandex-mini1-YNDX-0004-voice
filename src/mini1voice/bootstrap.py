"""Automated first-run bootstrap for Home Assistant inside the local stack."""

from __future__ import annotations

import asyncio
import json
import os
import secrets
import time
from pathlib import Path
from typing import Any

import requests
import websockets

from .server import Settings


class BootstrapError(RuntimeError):
    pass


class HA:
    def __init__(self, base: str, home: Path):
        self.base = base.rstrip("/")
        self.home = home
        self.session = requests.Session()
        self.session.trust_env = False
        self.admin_path = home / "ha-admin.json"
        self.admin: dict[str, Any] = {}
        self.access_token = ""

    def wait_ready(self, timeout: float = 180.0) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            try:
                r = self.session.get(self.base + "/api/onboarding", timeout=5)
                # HA removes this endpoint after onboarding; 404 still means
                # the HTTP API is up (e.g. when bootstrap is run again later).
                if r.status_code in (200, 404):
                    return
                last = f"HTTP {r.status_code}"
            except requests.RequestException as exc:
                last = exc.__class__.__name__
            time.sleep(2)
        raise BootstrapError(f"Home Assistant не ответил за {timeout:.0f} с: {last}")

    def onboarding(self) -> list[dict[str, Any]]:
        r = self.session.get(self.base + "/api/onboarding", timeout=15)
        if r.status_code != 200:
            raise BootstrapError(f"GET /api/onboarding: HTTP {r.status_code}: {r.text[:200]}")
        return r.json()

    def _save(self) -> None:
        self.admin_path.write_text(json.dumps(self.admin, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        try:
            os.chmod(self.admin_path, 0o600)
        except OSError:
            pass

    def _set_tokens(self, tokens: dict[str, Any]) -> None:
        self.admin["tokens"] = tokens
        self.access_token = tokens["access_token"]
        self._save()

    def _refresh(self) -> None:
        tokens = self.admin.get("tokens") or {}
        refresh = tokens.get("refresh_token")
        client_id = self.admin.get("client_id")
        if not refresh or not client_id:
            raise BootstrapError("в ha-admin.json нет refresh_token/client_id")
        r = self.session.post(
            self.base + "/auth/token",
            data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id},
            timeout=20,
        )
        if r.status_code != 200:
            raise BootstrapError(f"не удалось обновить токен HA: HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
        tokens["access_token"] = data["access_token"]
        if data.get("refresh_token"):
            tokens["refresh_token"] = data["refresh_token"]
        self._set_tokens(tokens)

    def headers(self) -> dict[str, str]:
        if not self.access_token:
            raise BootstrapError("нет токена HA")
        return {"Authorization": "Bearer " + self.access_token}

    def ensure_admin(self, *, name: str, username: str, password: str | None) -> tuple[str, str] | None:
        """Return generated login credentials if a new owner was created."""
        if self.admin_path.is_file():
            try:
                self.admin = json.loads(self.admin_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise BootstrapError(f"не читается {self.admin_path}: {exc}") from exc
            self._refresh()
            return None

        status = self.onboarding()
        done = {step["step"]: step["done"] for step in status}
        if done.get("user"):
            raise BootstrapError(
                "Home Assistant уже имеет владельца, но локальный файл ha-admin.json отсутствует. "
                "Укажите существующие учётные данные вручную или пересоздайте тестовый сервер."
            )
        password = password or secrets.token_urlsafe(18)
        client_id = self.base + "/"
        r = self.session.post(
            self.base + "/api/onboarding/users",
            json={"name": name, "username": username, "password": password, "client_id": client_id, "language": "ru"},
            timeout=20,
        )
        if r.status_code not in (200, 201):
            raise BootstrapError(f"создание владельца HA: HTTP {r.status_code}: {r.text[:300]}")
        auth_code = r.json()["auth_code"]
        r = self.session.post(
            self.base + "/auth/token",
            data={"grant_type": "authorization_code", "code": auth_code, "client_id": client_id},
            timeout=20,
        )
        if r.status_code != 200:
            raise BootstrapError(f"получение токена HA: HTTP {r.status_code}: {r.text[:300]}")
        self.admin = {"name": name, "username": username, "password": password, "client_id": client_id}
        self._set_tokens(r.json())
        return username, password

    def finish_onboarding(self) -> None:
        r = self.session.get(self.base + "/api/onboarding", timeout=15)
        if r.status_code == 404:
            return  # already onboarded
        if r.status_code != 200:
            raise BootstrapError(f"GET /api/onboarding: HTTP {r.status_code}: {r.text[:200]}")
        status = r.json()
        done = {step["step"]: step["done"] for step in status}
        if not done.get("user"):
            raise BootstrapError("владелец HA ещё не создан")
        h = self.headers()
        if not done.get("core_config"):
            r = self.session.post(self.base + "/api/onboarding/core_config", headers=h, json={}, timeout=30)
            if r.status_code >= 300:
                raise BootstrapError(f"onboarding/core_config: HTTP {r.status_code}: {r.text[:200]}")
        if not done.get("analytics"):
            r = self.session.post(self.base + "/api/onboarding/analytics", headers=h, json={}, timeout=30)
            if r.status_code >= 300:
                raise BootstrapError(f"onboarding/analytics: HTTP {r.status_code}: {r.text[:200]}")
        if not done.get("integration"):
            # Same-origin redirect passes Home Assistant's IndieAuth check.
            r = self.session.post(
                self.base + "/api/onboarding/integration",
                headers=h,
                json={"client_id": self.admin["client_id"], "redirect_uri": self.base + "/"},
                timeout=30,
            )
            if r.status_code >= 300:
                raise BootstrapError(f"onboarding/integration: HTTP {r.status_code}: {r.text[:200]}")

    def entries(self) -> list[dict[str, Any]]:
        r = self.session.get(self.base + "/api/config/config_entries/entry", headers=self.headers(), timeout=30)
        if r.status_code != 200:
            # An expired access token is worth one refresh if onboarding was resumed later.
            if r.status_code == 401:
                self._refresh()
                r = self.session.get(self.base + "/api/config/config_entries/entry", headers=self.headers(), timeout=30)
            if r.status_code != 200:
                raise BootstrapError(f"список интеграций HA: HTTP {r.status_code}: {r.text[:300]}")
        return r.json()

    def ensure_wyoming(self, title: str, host: str, port: int, timeout: float = 180.0) -> bool:
        if any(e.get("domain") == "wyoming" and e.get("title") == title for e in self.entries()):
            return False
        deadline = time.monotonic() + timeout
        flow_id: str | None = None
        last = ""
        while time.monotonic() < deadline:
            if flow_id is None:
                r = self.session.post(
                    self.base + "/api/config/config_entries/flow",
                    headers=self.headers(),
                    json={"handler": "wyoming"},
                    timeout=30,
                )
                if r.status_code != 200:
                    raise BootstrapError(f"запуск flow Wyoming: HTTP {r.status_code}: {r.text[:300]}")
                flow_id = r.json()["flow_id"]
            r = self.session.post(
                self.base + f"/api/config/config_entries/flow/{flow_id}",
                headers=self.headers(),
                json={"host": host, "port": port},
                timeout=120,
            )
            try:
                data = r.json()
            except json.JSONDecodeError:
                raise BootstrapError(f"ответ flow Wyoming: HTTP {r.status_code}: {r.text[:300]}")
            if data.get("type") == "create_entry":
                return True
            last = str(data.get("errors") or data)
            if "cannot_connect" not in last and "not ready" not in last:
                # A form with an unrelated error is not retried forever.
                raise BootstrapError(f"не удалось добавить {title} ({host}:{port}): {last}")
            time.sleep(4)
        raise BootstrapError(f"{title} не стал доступен за {timeout:.0f} с: {last}")

    async def _ws_request(self, msg_type: str, extra: dict[str, Any] | None = None) -> Any:
        ws_url = self.base.replace("http://", "ws://").replace("https://", "wss://") + "/api/websocket"
        async with websockets.connect(ws_url, max_size=20_000_000) as ws:
            await ws.recv()
            await ws.send(json.dumps({"type": "auth", "access_token": self.access_token}))
            auth = json.loads(await ws.recv())
            if auth.get("type") != "auth_ok":
                raise BootstrapError(f"WebSocket-авторизация HA: {auth}")
            await ws.send(json.dumps({"id": 1, "type": msg_type, **(extra or {})}))
            while True:
                message = json.loads(await ws.recv())
                if message.get("id") == 1:
                    if not message.get("success"):
                        raise BootstrapError(f"{msg_type}: {message.get('error')}")
                    return message.get("result")

    def ws(self, msg_type: str, extra: dict[str, Any] | None = None) -> Any:
        return asyncio.run(self._ws_request(msg_type, extra))


async def _ws_sequence(ha: HA, requests_spec: list[tuple[str, dict[str, Any]]]) -> list[Any]:
    ws_url = ha.base.replace("http://", "ws://").replace("https://", "wss://") + "/api/websocket"
    results: list[Any] = []
    async with websockets.connect(ws_url, max_size=20_000_000) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type": "auth", "access_token": ha.access_token}))
        auth = json.loads(await ws.recv())
        if auth.get("type") != "auth_ok":
            raise BootstrapError(f"WebSocket-авторизация HA: {auth}")
        for index, (msg_type, extra) in enumerate(requests_spec, 1):
            await ws.send(json.dumps({"id": index, "type": msg_type, **extra}))
            while True:
                message = json.loads(await ws.recv())
                if message.get("id") == index:
                    if not message.get("success"):
                        raise BootstrapError(f"{msg_type}: {message.get('error')}")
                    results.append(message.get("result"))
                    break
    return results


def _choose_engines(ha: HA, preferred_voice: str) -> tuple[str, str, str, str]:
    stt_result, tts_result = asyncio.run(_ws_sequence(ha, [
        ("stt/engine/list", {}),
        ("tts/engine/list", {}),
    ]))
    stt_provider = next(
        (p for p in stt_result.get("providers", []) if "ru" in p.get("supported_languages", [])),
        None,
    )
    tts_provider = next(
        (p for p in tts_result.get("providers", []) if "ru_RU" in p.get("supported_languages", [])),
        None,
    )
    if not stt_provider or not tts_provider:
        raise BootstrapError("HA не видит русские движки STT/TTS (Whisper/Piper)")
    tts_engine = tts_provider["engine_id"]
    voices = asyncio.run(_ws_sequence(ha, [
        ("tts/engine/voices", {"engine_id": tts_engine, "language": "ru_RU"}),
    ]))[0].get("voices", [])
    voice_ids = [v["voice_id"] for v in voices]
    voice = preferred_voice if preferred_voice in voice_ids else (voice_ids[0] if voice_ids else None)
    if not voice:
        raise BootstrapError("у Piper нет русских голосов")
    return stt_provider["engine_id"], "ru", tts_engine, voice


def bootstrap_server(home: Path, settings: Settings, *, admin_name: str = "OrionLab", username: str = "admin", password: str | None = None, timeout: float = 180.0) -> None:
    """Onboard HA, add Whisper/Piper via Wyoming and create the Russian pipeline.

    This does not add ESPHome, Music Assistant or Pulsar config entries: those
    need a speaker and are intentionally left to FIRST_RUN.md / the Home
    Assistant UI.
    """
    ha = HA(f"http://127.0.0.1:{settings.ha_port}", home)
    print("Жду Home Assistant…")
    ha.wait_ready(timeout=timeout)
    created = ha.ensure_admin(name=admin_name, username=username, password=password)
    ha.finish_onboarding()
    if created:
        user, pwd = created
        print(f"Создан владелец HA: {user} / {pwd}")
        print(f"Данные входа сохранены в {ha.admin_path}")

    try:
        ha.ws("config/core/update", {"time_zone": settings.tz})
        print(f"Часовой пояс Home Assistant: {settings.tz}")
    except BootstrapError as exc:
        print(f"Предупреждение: не удалось установить часовой пояс: {exc}")

    added_whisper = ha.ensure_wyoming("faster-whisper", "wyoming-whisper", 10300, timeout=timeout)
    added_piper = ha.ensure_wyoming("piper", "wyoming-piper", 10200, timeout=timeout)
    print(f"Whisper: {'добавлен' if added_whisper else 'уже был'}; Piper: {'добавлен' if added_piper else 'уже был'}")

    deadline = time.monotonic() + timeout
    while True:
        try:
            stt_engine, stt_language, tts_engine, voice = _choose_engines(ha, settings.piper_voice)
            break
        except BootstrapError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(4)

    pipelines = ha.ws("assist_pipeline/pipeline/list").get("pipelines", [])
    pipeline = next((p for p in pipelines if p.get("name") == "Mini1 Voice"), None)
    if pipeline is None:
        pipeline = ha.ws("assist_pipeline/pipeline/create", {
            "name": "Mini1 Voice",
            "language": "ru",
            "conversation_engine": "conversation.home_assistant",
            "conversation_language": "ru",
            "stt_engine": stt_engine,
            "stt_language": stt_language,
            "tts_engine": tts_engine,
            "tts_language": "ru_RU",
            "tts_voice": voice,
            "wake_word_entity": None,
            "wake_word_id": None,
            "prefer_local_intents": False,
        })
        print("Создан голосовой конвейер «Mini1 Voice»")
    else:
        print("Голосовой конвейер «Mini1 Voice» уже существует")
    pipeline_id = pipeline.get("id") if isinstance(pipeline, dict) else None
    if pipeline_id:
        ha.ws("assist_pipeline/pipeline/set_preferred", {"pipeline_id": pipeline_id})
    print(f"STT: {stt_engine}/{stt_language}; TTS: {tts_engine}/{voice}")

    # A quick API-level smoke check of the conversation agent (no audio output).
    r = ha.session.post(
        ha.base + "/api/conversation/process",
        headers=ha.headers(),
        json={"text": "Который час?", "language": "ru", "agent_id": "conversation.home_assistant"},
        timeout=30,
    )
    if r.status_code == 200:
        speech = r.json().get("response", {}).get("speech", {}).get("plain", {}).get("speech")
        if speech:
            print("Проверка разговорного агента:", speech)
    print("Готово. Home Assistant:", ha.base)
