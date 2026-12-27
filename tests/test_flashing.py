from __future__ import annotations

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from mini1voice import flashing
from mini1voice.cli import build_parser


class FlashTests(unittest.TestCase):
    def test_asset_selection(self) -> None:
        assets = [
            {"name": "SHA256SUMS.txt"},
            {"name": "StationMiniRoot-linux-x86_64.tar.gz"},
            {"name": "StationMiniRoot-windows-x64.zip"},
        ]
        with mock.patch.object(flashing.sys, "platform", "win32"):
            self.assertEqual(
                flashing._asset_for_platform(assets)["name"],
                "StationMiniRoot-windows-x64.zip",
            )
        with mock.patch.object(flashing.sys, "platform", "darwin"):
            with self.assertRaises(flashing.FlashError):
                flashing._asset_for_platform(assets)

    def test_zip_slip_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            archive = Path(tmp) / "bad.zip"
            with zipfile.ZipFile(archive, "w") as zf:
                zf.writestr(zipfile.ZipInfo("../outside.txt"), "bad")
            with self.assertRaises(flashing.FlashError):
                flashing._safe_extract_zip(archive, Path(tmp) / "dest")
            self.assertFalse((Path(tmp) / "outside.txt").exists())

    def test_cli_parses(self) -> None:
        parser = build_parser()
        args = parser.parse_args(["discover", "--timeout", "2"])
        self.assertEqual(args.command, "discover")
        args = parser.parse_args(["flash", "--download-only"])
        self.assertTrue(args.download_only)
        args = parser.parse_args(["local", "--device-host", "192.168.1.50"])
        self.assertEqual(args.command, "local")
        self.assertEqual(args.device_host, "192.168.1.50")


if __name__ == "__main__":
    unittest.main()
