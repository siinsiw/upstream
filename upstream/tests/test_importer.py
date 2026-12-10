"""Import app lists (upstream-apps and winget JSON), rules backup/restore, and Upstream self-update check."""
from __future__ import annotations

import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from upstream import importer, selfupdate
from upstream.inventory import InstalledApp
from upstream.scanner import AppStatus


class FakeSettings:
    def __init__(self, **initial):
        self.data = {
            "overrides": {},
            "pins": {},
            "ignored": [],
            "skipped": {},
            "auto_update": [],
        }
        self.data.update(initial)
        self.saves = 0

    def get(self, key, default=None):
        return copy.deepcopy(self.data.get(key, default))

    def set(self, key, value):
        self.data[key] = value

    def save(self):
        self.saves += 1


def make_status(name: str, *, winget_id: str | None = None, version: str = "1.0") -> AppStatus:
    app = InstalledApp(reg_key=f"HKCU\\{name}", name=name, version=version, publisher="Pub", scope="user", arch="x64")
    return AppStatus(app, winget_id=winget_id)


class ImportAppsTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def write_json(self, name: str, payload) -> Path:
        path = self.dir / name
        path.write_text(json.dumps(payload, indent=2), "utf-8")
        return path

    def test_loads_upstream_apps_format_deduplicates_and_marks_installed(self):
        path = self.write_json("apps.json", {
            "format": "upstream-apps",
            "version": 1,
            "apps": [
                {"name": "Visual Studio Code", "version": "1.95", "winget_id": "Microsoft.VisualStudioCode",
                 "github_repo": "microsoft/vscode"},
                {"name": "VS Code Duplicate", "version": "1.95", "winget_id": "microsoft.visualstudiocode"},
                {"name": "Notepad++ 8.7", "version": "8.7", "winget_id": None, "github_repo": "notepad-plus-plus/notepad-plus-plus"},
                {"name": "7-Zip", "version": "24.08", "winget_id": "7zip.7zip"},
                "not a dict",
                {"name": "", "winget_id": ""},
            ],
        })
        installed = [
            make_status("VSCode", winget_id="Microsoft.VisualStudioCode"),
            make_status("Notepad++ 8.6 (x64)"),   # matched by normalised ident
        ]
        items = importer.load_import_file(path, installed)
        self.assertEqual(len(items), 3)
        self.assertEqual(items[0], importer.ImportItem(
            name="Visual Studio Code", winget_id="Microsoft.VisualStudioCode", version="1.95",
            repo="microsoft/vscode", already_installed=True))
        self.assertEqual(items[1].name, "Notepad++ 8.7")
        self.assertTrue(items[1].already_installed)
        self.assertEqual(items[2].name, "7-Zip")
        self.assertFalse(items[2].already_installed)

    def test_loads_winget_import_format(self):
        path = self.write_json("winget.json", {
            "$schema": "https://aka.ms/winget-packages.schema.2.0.json",
            "Sources": [{
                "Packages": [
                    {"PackageIdentifier": "Git.Git", "Version": "2.47.0"},
                    {"PackageIdentifier": "git.git"},
                    {"PackageIdentifier": "Mozilla.Firefox"},
                    {"PackageIdentifier": "   "},
                ],
                "SourceDetails": {"Name": "winget"},
            }],
        })
        installed = [make_status("Git", winget_id="Git.Git")]
        items = importer.load_import_file(path, installed)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0], importer.ImportItem("Git.Git", "Git.Git", "2.47.0", "", True))
        self.assertEqual(items[1], importer.ImportItem("Mozilla.Firefox", "Mozilla.Firefox", "", "", False))

    def test_rejects_invalid_or_unknown_format(self):
        bad_json = self.dir / "bad.json"
        bad_json.write_text("{not json", "utf-8")
        with self.assertRaises(ValueError):
            importer.load_import_file(bad_json, [])

        wrong = self.write_json("wrong.json", {"hello": "world"})
        with self.assertRaises(ValueError):
            importer.load_import_file(wrong, [])

        arr = self.write_json("arr.json", [1, 2, 3])
        with self.assertRaises(ValueError):
            importer.load_import_file(arr, [])


class RulesBackupTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)

    def test_export_and_import_rules_round_trip(self):
        src = FakeSettings(
            overrides={
                "demo": {"github": "owner/demo", "winget": "Owner.Demo",
                         "site": {"url": "https://example.com", "version_regex": r"v(\d+\.\d+)",
                                  "download_url": "https://example.com/setup.exe"}},
                "broken": "not a dict",
            },
            pins={
                "demo": {"mode": "major", "version": "2.1"},
                "badpin": {"mode": "invalid", "version": "1.0"},
            },
            ignored=["oldtool", "oldtool", 123],
            skipped={"demo": "3.0.0", "bad": 99},
            auto_update=["alpha", "beta"],
        )
        backup = self.dir / "rules.json"
        written = importer.export_rules(src, backup)
        # 1 override + 1 pin + 1 ignored + 1 skipped + 2 auto_update = 6
        self.assertEqual(written, 6)

        dst = FakeSettings(ignored=["existing"], pins={"other": {"mode": "hold", "version": "1.0"}})
        imported = importer.import_rules(dst, backup)
        self.assertEqual(imported, 6)
        self.assertEqual(dst.saves, 1)
        self.assertEqual(dst.get("overrides"), {"demo": src.data["overrides"]["demo"]})
        self.assertEqual(dst.get("pins"), {
            "other": {"mode": "hold", "version": "1.0"},
            "demo": {"mode": "major", "version": "2.1"},
        })
        self.assertEqual(dst.get("ignored"), ["existing", "oldtool"])
        self.assertEqual(dst.get("skipped"), {"demo": "3.0.0"})
        self.assertEqual(dst.get("auto_update"), ["alpha", "beta"])

    def test_import_rules_rejects_wrong_format(self):
        path = self.dir / "not-rules.json"
        path.write_text(json.dumps({"format": "upstream-apps", "apps": []}), "utf-8")
        dst = FakeSettings()
        with self.assertRaises(ValueError):
            importer.import_rules(dst, path)
        self.assertEqual(dst.saves, 0)


class SelfUpdateTest(unittest.TestCase):
    @staticmethod
    def _fake_response(payload: dict):
        data = json.dumps(payload).encode("utf-8")

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return data if n < 0 else data[:n]

        return Resp()

    def test_returns_self_update_when_newer_stable_release_exists(self):
        body = {
            "tag_name": "v2.5.0",
            "html_url": "https://github.com/siinsiw/upstream/releases/tag/v2.5.0",
            "body": "Bug fixes and improvements.",
            "draft": False,
            "prerelease": False,
        }
        with mock.patch.object(selfupdate.net, "urlopen", return_value=self._fake_response(body)) as open_mock:
            result = selfupdate.check_latest("2.0.0")
        self.assertEqual(result, selfupdate.SelfUpdate(
            version="2.5.0",
            url="https://github.com/siinsiw/upstream/releases/tag/v2.5.0",
            notes="Bug fixes and improvements.",
        ))
        self.assertEqual(open_mock.call_args.kwargs["timeout"], selfupdate.TIMEOUT)

    def test_returns_none_for_same_older_draft_prerelease_or_errors(self):
        cases = [
            {"tag_name": "v2.0.0", "draft": False, "prerelease": False},
            {"tag_name": "v1.9.0", "draft": False, "prerelease": False},
            {"tag_name": "v3.0.0", "draft": True, "prerelease": False},
            {"tag_name": "v3.0.0-beta.1", "draft": False, "prerelease": True},
        ]
        for payload in cases:
            with self.subTest(payload=payload), \
                    mock.patch.object(selfupdate.net, "urlopen", return_value=self._fake_response(payload)):
                self.assertIsNone(selfupdate.check_latest("2.0.0"))

        with mock.patch.object(selfupdate.net, "urlopen", side_effect=OSError("offline")):
            self.assertIsNone(selfupdate.check_latest("2.0.0"))

    def test_non_https_release_url_falls_back_to_releases_page(self):
        body = {"tag_name": "v3.0.0", "html_url": "http://evil.invalid/x", "draft": False, "prerelease": False}
        with mock.patch.object(selfupdate.net, "urlopen", return_value=self._fake_response(body)):
            result = selfupdate.check_latest("2.0.0")
        self.assertIsNotNone(result)
        self.assertEqual(result.url, f"https://github.com/{selfupdate.REPO}/releases")


if __name__ == "__main__":
    unittest.main()
