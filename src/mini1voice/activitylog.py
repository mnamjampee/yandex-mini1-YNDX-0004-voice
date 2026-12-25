"""Plain-text activity log that is safe to attach to an AI conversation.

Only actions, outputs and errors are recorded; passwords/tokens/keys are
redacted by :func:`redact` before anything is written to disk.
"""

from __future__ import annotations

import datetime as dt
import os
import platform
import re
import sys
import threading
from pathlib import Path

from . import __version__


_OWNER_PASSWORD = re.compile(r"(Создан владелец HA:\s*\S+\s*/\s*)\S+")
_CLI_PASSWORD = re.compile(r"(?i)(--(?:admin-)?password(?:\s+|=))(\S+)")
_BEARER = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/-]+=*")
_KEY_VALUE = re.compile(
    r"(?i)\b(password|passwd|pwd|token|access_token|refresh_token|secret|"
    r"client_secret|api_key|noise_psk)([\"'\s]*[:=]\s*[\"']?)[^\s\"',}]+"
)
_URL_PASSWORD = re.compile(r"(://[^/\s:@]+:)[^@\s/]+@")


def redact(text: str) -> str:
    """Remove secrets before text is written to the AI-readable log."""
    text = _CLI_PASSWORD.sub(r"\1[скрыто]", text)
    text = _BEARER.sub(r"\1[скрыто]", text)
    text = _OWNER_PASSWORD.sub(r"\1[скрыто]", text)
    text = _KEY_VALUE.sub(lambda m: m.group(1) + m.group(2) + "[скрыто]", text)
    text = _URL_PASSWORD.sub(r"\1[скрыто]@", text)
    return text


class ActivityLog:
    """Append-only UTF-8 text log shared by GUI and CLI."""

    def __init__(self, home: Path):
        self.home = Path(home)
        self.path = self.home / "logs" / "mini1voice.txt"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def write(self, category: str, text: object = "") -> None:
        stamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        body = redact(str(text)).rstrip("\r\n")
        body = body.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\n    ")
        line = f"[{stamp}] {category}: {body}\n" if body else f"[{stamp}] {category}\n"
        with self._lock:
            try:
                with self.path.open("a", encoding="utf-8", errors="replace", newline="\n") as f:
                    f.write(line)
            except OSError:
                # A missing/unwritable log must never break the program itself.
                pass

    def session_start(self, mode: str) -> None:
        self.write("=" * 28, f"СЕССИЯ {mode}")
        self.write(
            "SESSION",
            f"Mini1 Voice Kit {__version__}; mode={mode}; "
            f"python={sys.version.split()[0]}; platform={platform.platform()}; "
            f"log={self.path}",
        )

    def command(self, argv: list[str]) -> None:
        self.write("COMMAND", " ".join(argv))


class TeeStream:
    """Mirror CLI stdout/stderr into the activity log."""

    def __init__(self, stream, activity: ActivityLog, category: str):
        self.stream = stream
        self.activity = activity
        self.category = category

    def write(self, text: str) -> int:
        result = self.stream.write(text)
        if text and text.strip():
            self.activity.write(self.category, text)
        return result

    def flush(self) -> None:
        self.stream.flush()

    def __getattr__(self, name: str):
        return getattr(self.stream, name)

