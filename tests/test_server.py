from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from mini1voice.server import (
    COMPOSE_YAML,
    Settings,
    init_server,
    load_settings,
    normalize_bluetooth_pin,
    render_env,
    server_dir,
)


class ServerTests(unittest.TestCase):
    def test_init_roundtrip_and_paths(self) -> None:
        with tempfile.TemporaryDirectory(prefix="mini1voice-test-") as tmp:
            root = Path(tmp)
            home = root / "home"
            music = root / "music files"
            music.mkdir()
            (music / "track.mp3").write_bytes(b"not-a-real-mp3")
            settings, srv = init_server(home, music, device_host="192.168.1.50")
            self.assertEqual(srv, server_dir(home))
            self.assertEqual(load_settings(home), settings)
            self.assertEqual(json.loads((home / "config.json").read_text(encoding="utf-8"))["device_host"], "192.168.1.50")
            env = (srv / ".env").read_text(encoding="utf-8")
            self.assertIn('MUSIC_DIR="', env)
            self.assertIn("music files", env)
            self.assertIn('HA_PORT="8123"', env)
            self.assertIn('MA_PORT="8095"', env)
            rendered = render_env(settings)
            self.assertIn("music files", rendered)
            self.assertIn("WHISPER_MODEL", rendered)
            for name in ("ha-config", "ma-data", "whisper-data", "piper-data"):
                self.assertTrue((srv / name).is_dir())
            self.assertIn("source: ${MUSIC_DIR}", COMPOSE_YAML)
            self.assertIn("target: /media", COMPOSE_YAML)
            self.assertIn("read_only: true", COMPOSE_YAML)
            self.assertIn("wyoming-whisper", COMPOSE_YAML)
            self.assertIn("wyoming-piper", COMPOSE_YAML)
            self.assertIn("HF_HUB_DISABLE_XET", COMPOSE_YAML)

    def test_validate_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                init_server(Path(tmp) / "home", Path(tmp) / "missing")
            with self.assertRaises(ValueError):
                init_server(Path(tmp) / "home", Path(tmp), ha_port=8095, ma_port=8095)
            with self.assertRaises(ValueError):
                init_server(Path(tmp) / "home", Path(tmp), bluetooth_pin="123")
            with self.assertRaises(ValueError):
                init_server(Path(tmp) / "home", Path(tmp), bluetooth_pin="12ab")

    def test_bluetooth_pin_roundtrip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            settings, _srv = init_server(
                home,
                Path(tmp),
                bluetooth_pin="2468",
                bluetooth_require_pin=True,
            )
            self.assertEqual(normalize_bluetooth_pin("2468"), "2468")
            self.assertEqual(settings.bluetooth_pin, "2468")
            self.assertTrue(settings.bluetooth_require_pin)
            loaded = load_settings(home)
            self.assertEqual(loaded.bluetooth_pin, "2468")
            self.assertTrue(loaded.bluetooth_require_pin)

    def test_generated_compose_is_valid_if_docker_cli_present(self) -> None:
        docker = shutil.which("docker")
        if not docker:
            self.skipTest("docker CLI not installed")
        with tempfile.TemporaryDirectory(prefix="mini1voice-compose-") as tmp:
            home = Path(tmp) / "home"
            music = Path(tmp) / "music"
            music.mkdir()
            _settings, srv = init_server(home, music)
            check = subprocess.run(
                [docker, "compose", "config", "--quiet"],
                cwd=str(srv), capture_output=True, text=True, timeout=20,
            )
            self.assertEqual(check.returncode, 0, msg=check.stderr[:1000])


if __name__ == "__main__":
    unittest.main()
