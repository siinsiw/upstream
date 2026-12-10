"""Startup apps manager tests: listing Run keys + Startup folders, StartupApproved decoding,
app matching, and toggling via StartupApproved / .disabled rename. Only throwaway
UpstreamTest_<random> registry values and temp folders are ever written."""
from __future__ import annotations

import os
import tempfile
import unittest
import uuid
import winreg
from pathlib import Path
from unittest import mock

from upstream import i18n, startup
from upstream.inventory import InstalledApp


class StartupFolderTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.user_dir = self.root / "user_startup"
        self.common_dir = self.root / "common_startup"
        self.user_dir.mkdir()
        self.common_dir.mkdir()

    def _patch_sources(self):
        folders = [
            (self.user_dir, "user", winreg.HKEY_CURRENT_USER),
            (self.common_dir, "machine", winreg.HKEY_LOCAL_MACHINE),
        ]
        return mock.patch.multiple(
            startup,
            _RUN_SOURCES=(),
            _startup_folders=lambda: folders,
            _is_approved_disabled=lambda *a, **k: False,
            _clear_folder_approved=lambda *a, **k: None,
        )

    def test_lists_active_and_disabled_startup_folder_items(self):
        (self.user_dir / "Discord.lnk").write_bytes(b"lnk")
        (self.user_dir / "Helper.exe.disabled").write_bytes(b"exe")
        (self.user_dir / "desktop.ini").write_text("ignored", "utf-8")
        (self.common_dir / "Agent.bat").write_text("@echo off", "utf-8")

        app_dir = self.root / "Apps" / "Discord"
        app_dir.mkdir(parents=True)
        apps = [InstalledApp("HKCU\\Discord", "Discord", "1.0", "Discord Inc", "user", "x64",
                             install_location=str(app_dir))]

        with self._patch_sources():
            entries = startup.list_entries(apps)

        by_name = {e.name: e for e in entries}
        self.assertEqual(set(by_name), {"Discord", "Helper", "Agent"})
        self.assertTrue(by_name["Discord"].enabled)
        self.assertEqual(by_name["Discord"].scope, "user")
        self.assertEqual(by_name["Discord"].app_name, "Discord")
        self.assertFalse(by_name["Helper"].enabled)
        self.assertTrue(by_name["Agent"].enabled)
        self.assertEqual(by_name["Agent"].scope, "machine")

    def test_toggle_startup_folder_renames_and_reverses(self):
        lnk = self.user_dir / "Notes.lnk"
        lnk.write_bytes(b"shortcut")
        with self._patch_sources():
            (entry,) = startup.list_entries()
            self.assertTrue(entry.enabled)

            ok, tmpl, vals = startup.set_enabled(entry, False)
            self.assertTrue(ok)
            self.assertIn(tmpl, i18n.FA)
            self.assertEqual(vals, {"name": "Notes"})
            self.assertFalse(entry.enabled)
            self.assertFalse(lnk.exists())
            self.assertTrue((self.user_dir / "Notes.lnk.disabled").is_file())

            ok, tmpl, vals = startup.set_enabled(entry, True)
            self.assertTrue(ok)
            self.assertIn(tmpl, i18n.FA)
            self.assertTrue(entry.enabled)
            self.assertTrue(lnk.is_file())
            self.assertFalse((self.user_dir / "Notes.lnk.disabled").exists())

    def test_toggle_folder_permission_error_is_reported_cleanly(self):
        lnk = self.common_dir / "SystemTool.lnk"
        lnk.write_bytes(b"shortcut")
        entry = startup.StartupEntry(
            id="startup_folder:machine:systemtool.lnk",
            name="SystemTool",
            command=str(lnk),
            source="startup_folder",
            scope="machine",
            enabled=True,
            location=str(self.common_dir),
        )
        with mock.patch.object(Path, "rename", side_effect=PermissionError("access denied")):
            ok, tmpl, vals = startup.set_enabled(entry, False)
        self.assertFalse(ok)
        self.assertEqual(tmpl, "Administrator permission is required to change {name}.")
        self.assertIn(tmpl, i18n.FA)
        self.assertEqual(vals, {"name": "SystemTool"})
        self.assertTrue(entry.enabled)


class StartupRegistryTest(unittest.TestCase):
    def setUp(self):
        self.name = f"UpstreamTest_{uuid.uuid4().hex[:12]}"
        self.addCleanup(self._cleanup_reg)

    def _cleanup_reg(self):
        assert self.name.startswith("UpstreamTest_")
        for subkey in (startup.RUN_KEY, startup.APPROVED_RUN_KEY):
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as key:
                    winreg.DeleteValue(key, self.name)
            except OSError:
                pass

    def test_hkcu_run_round_trip_uses_startup_approved_and_keeps_run_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            app_dir = Path(tmp) / "AcmeApp"
            app_dir.mkdir()
            exe = app_dir / "acme.exe"
            exe.write_bytes(b"MZ")
            cmd = f'"{exe}" --minimized'
            installed = [InstalledApp("HKCU\\Acme", "Acme Tool", "1.0", "Acme", "user", "x64",
                                      install_location=str(app_dir))]

            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, startup.RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, self.name, 0, winreg.REG_SZ, cmd)

            entries = startup.list_entries(installed)
            mine = [e for e in entries if e.name == self.name and e.source == "hkcu_run"]
            self.assertEqual(len(mine), 1)
            entry = mine[0]
            self.assertTrue(entry.enabled)
            self.assertEqual(entry.scope, "user")
            self.assertEqual(entry.app_name, "Acme Tool")

            # Disable -> writes 12-byte disabled flag (0x03 ...), leaves Run value intact.
            ok, tmpl, _ = startup.set_enabled(entry, False)
            self.assertTrue(ok)
            self.assertIn(tmpl, i18n.FA)
            self.assertFalse(entry.enabled)

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.RUN_KEY, 0, winreg.KEY_READ) as key:
                val, _ = winreg.QueryValueEx(key, self.name)
                self.assertEqual(val, cmd)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.APPROVED_RUN_KEY, 0, winreg.KEY_READ) as key:
                raw, kind = winreg.QueryValueEx(key, self.name)
                self.assertEqual(kind, winreg.REG_BINARY)
                self.assertEqual(len(raw), 12)
                self.assertEqual(raw[0] & 1, 1)

            # Re-reading reflects disabled state.
            reloaded = [e for e in startup.list_entries(installed) if e.name == self.name and e.source == "hkcu_run"][0]
            self.assertFalse(reloaded.enabled)

            # Re-enable -> writes 12-byte enabled flag (0x02 ...).
            ok, tmpl, _ = startup.set_enabled(reloaded, True)
            self.assertTrue(ok)
            self.assertIn(tmpl, i18n.FA)
            self.assertTrue(reloaded.enabled)
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, startup.APPROVED_RUN_KEY, 0, winreg.KEY_READ) as key:
                raw, _ = winreg.QueryValueEx(key, self.name)
                self.assertEqual(raw[0] & 1, 0)

    def test_hklm_permission_error_is_handled_gracefully(self):
        entry = startup.StartupEntry(
            id="hklm_run:HKLM64:VendorUpdater",
            name="VendorUpdater",
            command=r'"C:\Program Files\Vendor\updater.exe"',
            source="hklm_run",
            scope="machine",
            enabled=True,
            location=f"HKLM64\\{startup.RUN_KEY}",
        )
        with mock.patch.object(startup.winreg, "CreateKeyEx", side_effect=PermissionError("denied")):
            ok, tmpl, vals = startup.set_enabled(entry, False)
        self.assertFalse(ok)
        self.assertEqual(tmpl, "Administrator permission is required to change {name}.")
        self.assertEqual(vals, {"name": "VendorUpdater"})
        self.assertTrue(entry.enabled)

    def test_hklm32_targets_run32_approved_key(self):
        entry = startup.StartupEntry(
            id="hklm_run:HKLM32:Old32App",
            name="Old32App",
            command=r'"C:\Program Files (x86)\Old\app.exe"',
            source="hklm_run",
            scope="machine",
            enabled=True,
            location=f"HKLM32\\{startup.RUN_KEY}",
        )
        hive, key_path, view = startup._approved_target(entry)
        self.assertEqual(hive, winreg.HKEY_LOCAL_MACHINE)
        self.assertEqual(key_path, startup.APPROVED_RUN32_KEY)
        self.assertEqual(view, winreg.KEY_WOW64_64KEY)

    def test_match_app_by_exe_name_when_no_install_location(self):
        apps = [InstalledApp("HKCU\\Slack", "Slack", "4.0", "Slack", "user", "x64",
                             icon_path=r"C:\Apps\Slack\slack.exe")]
        self.assertEqual(startup._match_app(r'"D:\Other\slack.exe" --startup', "com.squirrel.slack", apps), "Slack")
        self.assertEqual(startup._match_app(r'"C:\Unknown\foo.exe"', "Unrelated", apps), "")


if __name__ == "__main__":
    unittest.main()
