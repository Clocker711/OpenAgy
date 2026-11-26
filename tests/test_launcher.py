"""Automated tests for antigravity-launcher (isolated temp targets only)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import inspector
import launcher
import repairer


class LauncherTests(unittest.TestCase):
    def test_manager_and_agy_patch_roundtrip_on_temp_binaries(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            mgr = tmp / "language_server.exe"
            agy = tmp / "agy.exe"
            ide_main = tmp / "main.js"

            # Unpatched x64 gate bytes matching MANAGER_GATE_X64 & CLI_GATE_X64
            mgr_orig = b"\x90" * 32 + b"\x80\x78\x08\x00\x74\x10\x48\x8b\x44\x24\x18\x48\x89\x44\x60\x00" + b"\x90" * 32
            agy_orig = b"\xcc" * 32 + b"\x48\x85\xc0\x0f\x84\x11\x22\x33\x44\x80\x78\x08\x00\x0f\x85\x55\x66\x77\x88" + b"\xcc" * 32
            ide_orig = "function auth() { return resetIsTierGCPTos(),this.authService.isGoogleInternal; }"

            mgr.write_bytes(mgr_orig)
            agy.write_bytes(agy_orig)
            ide_main.write_text(ide_orig, encoding="utf-8")

            r1 = repairer.patch_manager_binary(str(mgr))
            self.assertTrue(r1.ok, r1.message)
            self.assertEqual(r1.action, "patched")
            self.assertTrue((tmp / "language_server.exe.agybak").is_file())
            self.assertEqual((tmp / "language_server.exe.agybak").read_bytes(), mgr_orig)

            r1_again = repairer.patch_manager_binary(str(mgr))
            self.assertTrue(r1_again.ok)
            self.assertEqual(r1_again.action, "skipped")

            r2 = repairer.patch_agy_binary(str(agy))
            self.assertTrue(r2.ok, r2.message)
            self.assertEqual(r2.action, "patched")
            self.assertTrue((tmp / "agy.exe.agybak").is_file())
            self.assertEqual((tmp / "agy.exe.agybak").read_bytes(), agy_orig)

            r2_again = repairer.patch_agy_binary(str(agy))
            self.assertTrue(r2_again.ok)
            self.assertEqual(r2_again.action, "skipped")

            r3 = repairer.patch_ide_main_js(str(ide_main))
            self.assertTrue(r3.ok, r3.message)
            self.assertEqual(r3.action, "patched")
            self.assertTrue((tmp / "main.js.bak").is_file())
            self.assertIn("resetIsTierGCPTos(),true", ide_main.read_text(encoding="utf-8"))

            r3_again = repairer.patch_ide_main_js(str(ide_main))
            self.assertTrue(r3_again.ok)
            self.assertEqual(r3_again.action, "skipped")

    def test_enable_chinese_config_only_in_isolated_state_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            res = repairer.enable_chinese_config_only(state_dir=tmpdir)
            self.assertTrue(res.ok, res.message)
            cfg_file = Path(tmpdir) / "modules.json"
            self.assertTrue(cfg_file.is_file())
            cfg = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertTrue(cfg["modules"]["chinese"]["enabled"])
            self.assertEqual(cfg["modules"]["chinese"]["language"], "zh-CN")

    def test_launch_bat_is_ascii_and_crlf(self) -> None:
        bat = ROOT / "launch.bat"
        raw = bat.read_bytes()
        self.assertIn(b"\r\n", raw)
        self.assertNotIn(b"\n", raw.replace(b"\r\n", b""))
        raw.decode("ascii")

    def test_rejects_unrelated_renderer_main_js(self) -> None:
        fake_renderer_js = ROOT / "antigravity-context-viewer" / "src" / "renderer" / "main.js"
        if fake_renderer_js.is_file():
            self.assertFalse(inspector._is_real_ide_main_js(str(fake_renderer_js)))

    def test_launcher_main_check_only_and_launch_mocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            exe = tmp / "Antigravity.exe"
            exe.write_bytes(b"MZ")
            mgr = tmp / "language_server.exe"
            mgr.write_bytes(b"\x90" * 16 + b"\x80\x78\x08\x00\x74\x10\x48\x8b\x44\x24\x18\x48\x89\x44\x60\x00")
            asar = tmp / "app.asar"
            asar.write_bytes(b"ASAR")

            fake_targets = inspector.DiscoveredTargets(
                manager_path=str(mgr),
                asar_path=str(asar),
                app_executable=str(exe),
                host_version="2.35.2",
            )
            fake_loc_missing = {
                "ok": True,
                "asarFound": True,
                "asarPath": str(asar),
                "hostVersion": "2.35.2",
                "meterReady": True,
                "chineseConfigEnabled": False,
                "chineseDiskReady": True,
                "needsRecovery": False,
                "chineseReady": False,
            }
            fake_loc_ready = {
                **fake_loc_missing,
                "chineseConfigEnabled": True,
                "chineseReady": True,
            }

            with mock.patch("launcher.discover_targets", return_value=fake_targets), \
                 mock.patch("inspector.inspect_context_viewer_and_i18n", return_value=fake_loc_missing):
                rc = launcher.main(["--check-only", "--json"])
                self.assertEqual(rc, 2)

            with mock.patch("launcher.discover_targets", return_value=fake_targets), \
                 mock.patch("inspector.inspect_context_viewer_and_i18n", side_effect=[fake_loc_missing, fake_loc_ready]), \
                 mock.patch("launcher.launch_antigravity", return_value=12345) as mock_launch:
                rc = launcher.main(["--auto-fix", "--state-dir", str(tmp), "--", "C:\\Work"])
                self.assertEqual(rc, 0)
                mock_launch.assert_called_once_with(str(exe), extra_args=["C:\\Work"], cdp_port=None)


if __name__ == "__main__":
    unittest.main(verbosity=2)
