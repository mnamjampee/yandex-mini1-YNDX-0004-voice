"""Download and launch the official Station Mini Root tool.

The root exploit is maintained by a different project.  This module does not
redistribute it; it downloads the release asset from GitHub on demand and
verifies the sha256 digest published by GitHub's release API.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path


ROOT_REPO = "hertebeznat-cell/alice-station-1-mini-root"
API_URL = f"https://api.github.com/repos/{ROOT_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{ROOT_REPO}/releases/latest"


class FlashError(RuntimeError):
    pass


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _download(url: str, dest: Path, timeout: float = 60.0) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "mini1-voice-kit"})
    with _opener().open(request, timeout=timeout) as response, dest.open("wb") as fh:
        shutil.copyfileobj(response, fh, length=1024 * 1024)


def _asset_for_platform(assets: list[dict]) -> dict:
    names = [a.get("name", "") for a in assets]
    if sys.platform == "win32":
        matches = ["windows-x64.zip"]
    elif sys.platform.startswith("linux"):
        matches = ["linux-x86_64.tar.gz"]
    else:
        matches = []
    for a in assets:
        if any(m in a.get("name", "").lower() for m in matches):
            return a
    raise FlashError(
        "В последнем релизе Station Mini Root нет сборки для этой ОС: "
        f"{', '.join(names)}. Скачайте инструмент вручную: {RELEASES_PAGE}"
    )


def _safe_extract_zip(archive: Path, destination: Path) -> None:
    root = destination.resolve()
    with zipfile.ZipFile(archive) as zf:
        for member in zf.infolist():
            target = (destination / member.filename).resolve()
            if root != target and root not in target.parents:
                raise FlashError(f"небезопасный путь в архиве: {member.filename}")
        zf.extractall(destination)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def locate_existing_tool(home: Path) -> Path | None:
    tools = home / "tools"
    if not tools.is_dir():
        return None
    for candidate in sorted(tools.rglob("StationMiniRoot.exe")):
        if candidate.is_file():
            return candidate
    return None


def download_root_tool(home: Path, *, timeout: float = 120.0) -> Path:
    """Download and unpack the latest Station Mini Root release."""
    cache = home / "tools" / "station-mini-root"
    cache.mkdir(parents=True, exist_ok=True)
    request = urllib.request.Request(API_URL, headers={"User-Agent": "mini1-voice-kit"})
    try:
        with _opener().open(request, timeout=timeout) as response:
            release = json.load(response)
    except Exception as exc:
        raise FlashError(f"не удалось получить сведения о релизе: {exc}") from exc
    asset = _asset_for_platform(release.get("assets", []))
    tag = release.get("tag_name", "latest")
    folder = cache / tag
    if sys.platform == "win32":
        existing = next(iter(folder.rglob("StationMiniRoot.exe")), None)
        if existing and existing.is_file():
            return existing
        archive = cache / f"StationMiniRoot-{tag}.zip"
        if not archive.is_file():
            print(f"Скачиваю Station Mini Root {tag}…")
            _download(asset["browser_download_url"], archive, timeout=timeout)
        digest = str(asset.get("digest", ""))
        if digest.startswith("sha256:"):
            got = _sha256(archive)
            if got != digest.split(":", 1)[1].lower():
                raise FlashError("SHA-256 скачанного архива не совпал с данными GitHub")
        folder.mkdir(parents=True, exist_ok=True)
        _safe_extract_zip(archive, folder)
        existing = next(iter(folder.rglob("StationMiniRoot.exe")), None)
        if not existing:
            raise FlashError("в архиве не найден StationMiniRoot.exe")
        return existing
    raise FlashError(f"Автозапуск подготовлен для Windows x64. Скачайте релиз: {RELEASES_PAGE}")


def launch_root_tool(home: Path, *, tool: str | Path | None = None, download_only: bool = False) -> Path | None:
    if tool:
        exe = Path(tool).expanduser().resolve()
        if not exe.is_file():
            raise FlashError(f"инструмент не найден: {exe}")
    else:
        exe = locate_existing_tool(home) or download_root_tool(home)
    print(f"Station Mini Root: {exe}")
    print("Подключите Мини 1 USB-кабелем с передачей данных напрямую в задний USB-порт ПК")
    print("(не через хаб). В окне инструмента нажмите «Установить зависимости», затем «Установить root».")
    print("После завершения нажмите «Установить Homebrew». Бэкап сохранится в рабочей папке инструмента.")
    if download_only:
        return exe
    if sys.platform != "win32":
        print(f"Автозапуск только для Windows. Откройте инструмент вручную: {exe}")
        return exe
    subprocess.Popen([str(exe)], cwd=str(exe.parent))
    return exe
