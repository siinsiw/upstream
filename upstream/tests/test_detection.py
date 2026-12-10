"""Detection accuracy: version order, repository discovery, release asset choice and winget row matching.
Everything is offline: GitHub and winget answers are canned."""
from __future__ import annotations

import copy
import email.message
import io
import os
import string
import subprocess
import tempfile
import time
import unicodedata
import unittest
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from upstream import inventory, scanner, site, winget
from upstream.github import (
    Asset, GitHub, RateLimited, _arch_of, _asset_kind, _shape, pick_asset, rank_repos, repo_from_urls,
)
from upstream.inventory import InstalledApp, make_ident, scope_ident
from upstream.scanner import AppStatus, Scanner, test_source
from upstream.translations import detection
from upstream.versioning import clean, compare, is_newer, is_prerelease, parse_version, same_version
from upstream.winget import WingetRow, match_rows


def make_app(name="Demo", version="1.0", publisher="Demo Inc", scope="machine", arch="x64", reg_key=None,
             install_kind="", is_msi=False, **extra):
    return InstalledApp(reg_key=reg_key or rf"HKLM64\{name}", name=name, version=version, publisher=publisher,
                        scope=scope, arch=arch, install_kind=install_kind, is_msi=is_msi, **extra)


TELEGRAM_FA = "".join(map(chr, (0x62A, 0x644, 0x6AF, 0x631, 0x627, 0x645)))   # Telegram in Persian: no Latin letters at all


def assets(*names):
    return [Asset(n, f"https://example.invalid/{n}", 1000, None) for n in names]


class FakeCache:
    def __init__(self):
        self.store = {}

    def entry(self, section, key):
        value = self.store.get((section, key))
        return copy.deepcopy(value) if value is not None else None

    def put(self, section, key, value, *, preserve_ts=False):
        old = self.store.get((section, key))
        ts = old["ts"] if preserve_ts and isinstance(old, dict) and "ts" in old else time.time()
        self.store[(section, key)] = dict(value, ts=ts)

    def save(self):
        pass


def api_release(tag, files=(), prerelease=False, title=None):
    return {"tag_name": tag, "name": title or tag, "html_url": f"https://github.com/o/r/releases/tag/{tag}",
            "prerelease": prerelease, "draft": False, "body": "",
            "assets": [{"name": f, "browser_download_url": f"https://github.com/o/r/releases/download/{tag}/{f}",
                        "size": 1000, "digest": None} for f in files]}


def github_with(releases_by_repo, **kwargs):
    """A GitHub client whose HTTP layer answers from releases_by_repo; .calls lists the repos asked for."""
    gh = GitHub(FakeCache(), None, **kwargs)
    gh.calls = []

    def request(path, etag):
        repo = path.split("/repos/", 1)[1].split("/releases", 1)[0]
        gh.calls.append(repo)
        return 200, releases_by_repo[repo], '"etag"'

    gh._request = request
    return gh


class VersionOrderTest(unittest.TestCase):
    ORDER = [
        # (a, b, compare(a, b))
        ("1.2.3-beta.1", "1.2.3", -1),
        ("1.2.3", "1.2.3-beta.1", 1),
        ("1.2.3.0", "1.2.3", 0),
        ("1.2.3.0", "1.2.3.1", -1),
        ("1.2.3-alpha", "1.2.3-beta", -1),
        ("1.2.3-beta", "1.2.3-beta.1", -1),
        ("1.2.3-beta.2", "1.2.3-beta.10", -1),
        ("1.2.3-beta.5", "1.2.3-rc.1", -1),
        ("1.2.3-rc.1", "1.2.3", -1),
        ("1.2.3", "1.2.4-alpha", -1),
        # prefixes and suffixes that are not part of the version
        ("v8.8.3", "8.8.3", 0),
        ("Notepad++ v8.8.3", "8.8.2", 1),
        ("release-1.4.0", "windows-v1.4.0", 0),
        ("spotube-v5.1.2", "5.1.1", 1),
        ("1.2.3-windows", "1.2.3", 0),
        ("1.2.3_x64", "1.2.3", 0),
        ("1.2.3-windows-x64", "1.2.4", -1),
        ("1.2.3 (Build 456)", "1.2.3", 0),
        # trailing letters: a and b are alpha and beta, any other letter after three numbers is OpenSSL's patch level
        ("1.2.3a", "1.2.3", -1),
        ("1.2.3b", "1.2.3", -1),
        ("1.2.3b", "1.2.3a", 1),
        ("1.2.4", "1.2.3b", 1),
        ("1.2.3-b", "1.2.3", -1),
        ("1.2.3_a", "1.2.3-b", -1),
        ("1.2.3-b2", "1.2.3-b10", -1),
        ("1.1.1k", "1.1.1", 1),
        ("1.1.1w", "1.1.1k", 1),
        ("1.1.2", "1.1.1w", 1),
        ("1.1.1-k", "1.1.1", 0),
        ("2.0k", "2.0", 0),
        # Windows resource files write file versions with commas
        ("5.1.2", "5, 1, 2, 0", 0),
        ("1.2.3", "1,2,3", 0),
        ("1.2.4", "1,2,3", 1),
        ("5.1.2.1", "5, 1, 2, 0", 1),
        ("5, 1, 2, 0", "5, 1, 3, 0", -1),
        ("2024, 3, 1", "2024.3.1", 0),
        ("3.13.0a1", "3.13.0b1", -1),
        ("3.13.0b2", "3.13.0rc1", -1),
        ("3.13.0rc1", "3.13.0", -1),
        ("3.12.4", "3.12.3", 1),
        # build metadata and a build part
        ("3.9.0+38", "3.9.0", 0),
        ("1.0.0+build.5", "1.0.0+build.9", 0),
        ("17.11-1", "17.11", 1),
        # Git for Windows: windows.1 is the plain release, windows.N installs as .N
        ("2.51.0.windows.1", "2.51.0", 0),
        ("2.51.0.windows.2", "2.51.0.2", 0),
        ("2.51.0.windows.2", "2.51.0.windows.1", 1),
        ("2.51.0.windows.1", "2.50.1.windows.2", 1),
        # numbers compare as numbers
        ("0.10.0", "0.9.1", 1),
        ("25.01", "24.09", 1),
        ("25.01", "25.1", 0),
        ("124.0.6367.119", "124.0.6367.60", 1),
        ("14.42.34433.0", "14.40.33810.0", 1),
        # date versions
        ("2024.03.1", "2024.3.1", 0),
        ("2024.04", "2024.03.1", 1),
        ("2024-03-14", "2024-04-02", -1),
        ("2024-03-14-12-55", "2024-03-14", 1),
        ("20240314", "2024-03-14", 0),
        ("autobuild-2024-04-02-12-55", "2024-03-14", 1),
        ("2024-03-14.1", "2024-03-14", 1),
        ("2024-03-14.2", "2024-03-14.1", 1),
        ("2024", "2024.1", -1),
        ("2024.1", "2024", 1),
    ]
    NO_ORDER = [
        ("2026.11.02", "8.0.1"),
        ("8.0.1", "2026.11.02"),
        ("2024-03-14", "7.1.1"),
        ("build-1234", "2.5.1"),
        ("latest", "1.0"),
        ("nightly", "1.0"),
        ("1.0", ""),
        ("", "1.0"),
        (None, "1.0"),
        ("1.0", None),
    ]

    def test_order_table(self):
        for a, b, expected in self.ORDER:
            with self.subTest(a=a, b=b):
                self.assertEqual(compare(a, b), expected)
                self.assertEqual(compare(b, a), -expected)

    def test_incomparable_pairs_have_no_order_and_never_offer_an_update(self):
        for a, b in self.NO_ORDER:
            with self.subTest(a=a, b=b):
                self.assertIsNone(compare(a, b))
                self.assertFalse(is_newer(a, b))
                self.assertFalse(same_version(a, b))

    def test_is_newer_and_same_version(self):
        self.assertTrue(is_newer("1.2.3", "1.2.3-beta.1"))
        self.assertFalse(is_newer("1.2.3-beta.1", "1.2.3"))
        self.assertFalse(is_newer("1.2.3.0", "1.2.3"))
        self.assertTrue(is_newer("v8.8.3", "8.8.2"))
        self.assertTrue(same_version("1.2.3.0", "1.2.3"))
        self.assertFalse(same_version("1.2.3-beta", "1.2.3"))

    def test_parse_version_keeps_the_numeric_core(self):
        for text, core in [("Git 2.51.0.windows.1", (2, 51)), ("3.9.0+38", (3, 9)), ("v1.2.3.0", (1, 2, 3)),
                           ("Notepad++ v8.8.3", (8, 8, 3)), ("2024-03-14", (2024, 3, 14)), ("7", (7,)),
                           ("17.11-1", (17, 11, 1)), ("5, 1, 2, 0", (5, 1, 2)), ("1,2,3", (1, 2, 3)),
                           ("1,5", (1,)), ("latest", None), ("", None), (None, None)]:
            with self.subTest(text=text):
                self.assertEqual(parse_version(text), core)

    def test_an_installed_version_with_commas_is_never_an_update_over_itself(self):
        for candidate, installed in [("5.1.2", "5, 1, 2, 0"), ("1.2.3", "1,2,3"), ("1.2.3.4", "1, 2, 3, 4")]:
            with self.subTest(installed=installed):
                self.assertFalse(is_newer(candidate, installed))
                self.assertTrue(same_version(candidate, installed))
        self.assertTrue(is_newer("5.1.3", "5, 1, 2, 0"))

    def test_a_lone_comma_is_left_alone_and_dots_win_over_commas(self):
        self.assertEqual(parse_version("1,5"), (1,))
        self.assertEqual(parse_version("1.5, 2"), (1, 5))
        self.assertEqual(clean("v5, 1, 2, 0"), "5.1.2.0")
        self.assertEqual(clean("1,5"), "1,5")

    def test_clean_cuts_the_prefix_only(self):
        for text, shown in [("v8.8.3", "8.8.3"), ("spotube-v5.1.2", "5.1.2"), ("release-2024-03-14", "2024-03-14"),
                            ("7zip-25.01", "25.01"), ("2.51.0.windows.1", "2.51.0.windows.1"), ("nightly", "nightly")]:
            with self.subTest(text=text):
                self.assertEqual(clean(text), shown)

    def test_prerelease_detection(self):
        for text in ("1.2.3-beta.1", "3.13.0rc1", "3.13.0a1", "2.0-preview", "1.0.0-dev", "1.2.3b", "v1.2.3a",
                     "1.2.3-b", "1.2.3b2"):
            self.assertTrue(is_prerelease(text), text)
        for text in ("1.2.3", "1.1.1k", "1.0.2u", "2.51.0.windows.1", "v8.8.3", "1.2.3-windows", "1.2.3-x64", "",
                     "v2.0.0 - Added image preview", "Release 1.2.3 - A security fix"):
            self.assertFalse(is_prerelease(text), text)


class RepoRankingTest(unittest.TestCase):
    def best(self, name, publisher, winget_id, urls):
        ranked = rank_repos(make_app(name, publisher=publisher), urls, winget_id)
        return [c.repo for c in ranked]

    def test_real_apps_find_their_own_repo(self):
        cases = [
            ("Git", "The Git Development Community", "Git.Git", [
                "https://gitforwindows.org", "https://github.com/git-for-windows/git/wiki/FAQ",
                "https://github.com/git-for-windows/git/releases/download/v2.51.0.windows.1/Git-2.51.0-64-bit.exe",
                "https://github.com/sponsors/git-for-windows"], "git-for-windows/git"),
            ("7-Zip 25.01 (x64)", "Igor Pavlov", "7zip.7zip", [
                "https://www.7-zip.org/", "https://github.com/ip7z/7zip/releases/download/25.01/7z2501-x64.msi"],
             "ip7z/7zip"),
            ("Notepad++ (64-bit x64)", "Notepad++ Team", "Notepad++.Notepad++", [
                "https://notepad-plus-plus.org/", "https://github.com/notepad-plus-plus/notepad-plus-plus/issues"],
             "notepad-plus-plus/notepad-plus-plus"),
            ("PowerToys (Preview) x64", "Microsoft Corporation", "Microsoft.PowerToys", [
                "https://github.com/microsoft/winget-pkgs", "https://github.com/microsoft/PowerToys/"],
             "microsoft/PowerToys"),
            ("Windows Terminal", "Microsoft Corporation", "Microsoft.WindowsTerminal", [
                "https://github.com/microsoft/terminal"], "microsoft/terminal"),
            ("Telegram Desktop", "Telegram FZ-LLC", "Telegram.TelegramDesktop", [
                "https://github.com/telegramdesktop/tdesktop/releases/download/v5.5.5/tsetup-x64.5.5.5.exe"],
             "telegramdesktop/tdesktop"),
            ("GitHub Desktop", "GitHub, Inc.", "GitHub.GitHubDesktop", ["https://github.com/desktop/desktop/issues"],
             "desktop/desktop"),
            ("Brave", "Brave Software Inc", "Brave.Brave", ["https://github.com/brave/brave-browser/issues"],
             "brave/brave-browser"),
        ]
        for name, publisher, winget_id, urls, repo in cases:
            with self.subTest(app=name):
                self.assertEqual(self.best(name, publisher, winget_id, urls)[:1], [repo])

    def test_a_build_number_in_the_name_and_no_publisher_do_not_hide_the_repo(self):
        app = make_app("Hiddify version 4.1.1+40101", publisher="")
        self.assertEqual([c.repo for c in rank_repos(app, ["https://github.com/hiddify/hiddify-app"])],
                         ["hiddify/hiddify-app"])
        app = make_app("Spotube version 3.9.0+38", publisher="")
        self.assertEqual([c.repo for c in rank_repos(app, ["https://github.com/KRTirtho/spotube/releases"])],
                         ["KRTirtho/spotube"])

    def test_docs_sponsor_and_other_project_links_are_not_the_app(self):
        urls = ["https://github.com/sponsors/audacity", "https://github.com/orgs/audacity/people",
                "https://github.com/audacity/audacity.github.io", "https://github.com/audacity/audacity-docs",
                "https://github.com/other/unrelated/issues", "https://gist.github.com/a/b",
                "https://api.github.com/repos/audacity/audacity/releases"]
        self.assertEqual(self.best("Audacity", "Audacity Team", "Audacity.Audacity", urls), [])
        self.assertEqual(self.best("Audacity", "Audacity Team", "Audacity.Audacity",
                                   [*urls, "https://github.com/audacity/audacity/releases/latest"]), ["audacity/audacity"])

    def test_same_publisher_different_project_is_rejected(self):
        for urls in (["https://github.com/microsoft/vscode-docs", "https://github.com/microsoft/vscode/issues"],
                     ["https://github.com/mozilla/gecko-dev"]):
            self.assertEqual(self.best("Mozilla Firefox", "Mozilla", "Mozilla.Firefox", urls), [])
        self.assertEqual(self.best("Visual Studio Code", "Microsoft Corporation", "Microsoft.VisualStudioCode",
                                   ["https://github.com/microsoft/vscode/issues"]), [])

    def test_a_sibling_platform_repo_loses_to_the_desktop_one(self):
        urls = ["https://github.com/videolan/vlc-android/issues", "https://github.com/videolan/vlc"]
        self.assertEqual(self.best("VLC media player", "VideoLAN", "VideoLAN.VLC", urls), ["videolan/vlc"])

    def test_release_download_repo_ranks_first_and_both_stay_candidates(self):
        urls = ["https://github.com/git/git/blob/master/COPYING",
                "https://github.com/git-for-windows/git/releases/download/v2.51.0.windows.1/Git-2.51.0-64-bit.exe"]
        self.assertEqual(self.best("Git", "The Git Development Community", "Git.Git", urls),
                         ["git-for-windows/git", "git/git"])

    def test_an_app_without_latin_letters_is_matched_by_publisher_download_or_the_only_repo(self):
        telegram = "https://github.com/telegramdesktop/tdesktop"
        cases = [
            ("the only repo the links name", TELEGRAM_FA, "Telegram FZ-LLC", [f"{telegram}/releases"],
             ["telegramdesktop/tdesktop"]),
            ("the same repo linked twice is still one", TELEGRAM_FA, "Telegram FZ-LLC",
             [f"{telegram}/releases", f"{telegram}/issues"], ["telegramdesktop/tdesktop"]),
            ("a download from the publisher's owner wins", "テレグラム", "Acme Inc",
             ["https://github.com/other/thing", "https://github.com/acme/desk/releases/download/v1/setup.exe"],
             ["acme/desk"]),
            ("two repos and no evidence", TELEGRAM_FA, "Telegram FZ-LLC", [telegram, "https://github.com/foo/bar"], []),
            ("a download from an unrelated owner is not enough", TELEGRAM_FA, "Telegram FZ-LLC",
             [telegram, "https://github.com/foo/bar/releases/download/v1/x.exe"], []),
            ("docs are not the app even when alone", TELEGRAM_FA, "Acme", ["https://github.com/acme/docs"], []),
            ("another platform's repo is not the app", TELEGRAM_FA, "Acme", ["https://github.com/acme/acme-android"], []),
            ("only the usable repo counts as alone", TELEGRAM_FA, "Acme",
             ["https://github.com/acme/acme-docs", "https://github.com/acme/desk"], ["acme/desk"]),
        ]
        for label, name, publisher, urls, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.best(name, publisher, None, urls), expected)

    def test_a_winget_id_gives_a_non_latin_app_its_name_back(self):
        urls = ["https://github.com/telegramdesktop/tdesktop/releases", "https://github.com/foo/bar"]
        self.assertEqual(self.best(TELEGRAM_FA, "Telegram FZ-LLC", "Telegram.TelegramDesktop", urls),
                         ["telegramdesktop/tdesktop"])

    def test_app_installer_is_built_in_winget_cli(self):
        download = ("https://github.com/microsoft/winget-cli/releases/download/v1.7.10861/"
                    "Microsoft.DesktopAppInstaller_8wekyb3d8bbwe.msixbundle")
        name, publisher, winget_id = "App Installer", "Microsoft Corporation", "Microsoft.AppInstaller"
        self.assertEqual(self.best(name, publisher, winget_id, [download]), ["microsoft/winget-cli"])
        self.assertEqual(self.best(name, publisher, winget_id, ["https://github.com/microsoft/winget-cli"]), [],
                         "a homepage link alone is not proof")
        self.assertEqual(self.best("Foo", "Foo Inc", "Foo.Foo", ["https://github.com/foo/winget-helper/issues"]), [])
        self.assertEqual(self.best("Foo", "Foo Inc", "Foo.Foo",
                                   ["https://github.com/other/winget-foo/releases/download/v1/x.exe"]), [],
                         "the penalty is lifted, but the repo still has to look like the app")
        self.assertEqual(self.best("Winget Helper", "Foo Inc", "Foo.winget-helper",
                                   ["https://github.com/foo/winget-helper"]), ["foo/winget-helper"],
                         "the app's own id says winget")

    def test_no_github_link_no_repo(self):
        self.assertEqual(self.best("Python 3.12.4 (64-bit)", "Python Software Foundation", "Python.Python.3.12",
                                   ["https://www.python.org/"]), [])

    def test_repo_from_urls_for_a_typed_link(self):
        for text, repo in [("owner/repo", None), ("github.com/owner/repo", "owner/repo"),
                           ("https://github.com/owner/repo.git", "owner/repo"),
                           ("https://www.github.com/Owner/Repo/releases", "Owner/Repo"),
                           ("https://github.com/sponsors/owner", None), ("https://gist.github.com/o/abc", None),
                           ("https://github.com/microsoft/winget-pkgs/pull/1", None)]:
            with self.subTest(text=text):
                self.assertEqual(repo_from_urls([text]), repo)
        self.assertEqual(repo_from_urls(["https://github.com/a/home", "https://github.com/b/c/releases/download/v1/x.exe"]),
                         "b/c")


class DiscoverTest(unittest.TestCase):
    URLS = ["https://github.com/foo-org/foo", "https://github.com/foo-win/foo"]

    def releases(self):
        return {"foo-org/foo": [api_release("v1.0", ["foo-1.0.tar.gz", "foo-1.0-linux-x64.zip"])],
                "foo-win/foo": [api_release("v1.0", ["Foo-Setup-1.0-x64.exe"])]}

    def test_the_repo_with_a_windows_installer_wins_a_tie(self):
        gh = github_with(self.releases())
        self.assertEqual(gh.discover(make_app("Foo", publisher="Foo"), self.URLS, None, "x64"), "foo-win/foo")
        self.assertEqual(sorted(gh.calls), ["foo-org/foo", "foo-win/foo"])
        gh.discover(make_app("Foo", publisher="Foo"), self.URLS, None, "x64")
        self.assertEqual(len(gh.calls), 2, "the second look is served from the cache")

    def test_one_candidate_costs_no_api_call(self):
        gh = github_with({})
        self.assertEqual(gh.discover(make_app("Foo", publisher="Foo"), self.URLS[:1], None, "x64"), "foo-org/foo")
        self.assertEqual(gh.calls, [])

    def test_no_candidate_is_none(self):
        self.assertIsNone(github_with({}).discover(make_app("Foo"), ["https://example.com/foo"], None, "x64"))

    def test_rate_limit_falls_back_to_the_text_ranking(self):
        gh = GitHub(FakeCache(), None)

        def limited(path, etag):
            raise RateLimited(None)

        gh._request = limited
        self.assertEqual(gh.discover(make_app("Foo", publisher="Foo"), self.URLS, None, "x64"), "foo-org/foo")


class CheckTest(unittest.TestCase):
    def check(self, releases, app, **kwargs):
        gh = github_with({"o/r": releases}, **kwargs.pop("client", {}))
        return gh.check("o/r", app, "x64", **kwargs)

    def test_git_for_windows(self):
        files = ["Git-2.51.0-64-bit.exe", "Git-2.51.0-arm64.exe", "Git-2.51.0-32-bit.exe",
                 "PortableGit-2.51.0-64-bit.7z.exe", "MinGit-2.51.0-64-bit.zip", "Git-2.51.0-64-bit.tar.bz2"]
        releases = [api_release("v2.51.0.windows.1", files), api_release("v2.50.1.windows.1", [])]
        res = self.check(releases, make_app("Git", "2.50.1", "The Git Development Community"))
        self.assertEqual((res.release.version, res.asset.name), ("2.51.0.windows.1", "Git-2.51.0-64-bit.exe"))
        self.assertIsNone(self.check(releases, make_app("Git", "2.51.0")).asset, "installed 2.51.0 is windows.1")
        newer = [api_release("v2.51.0.windows.2", files)] + releases
        self.assertEqual(self.check(newer, make_app("Git", "2.51.0")).asset.name, "Git-2.51.0-64-bit.exe")

    def test_notepad_plus_plus(self):
        files = ["npp.8.8.3.Installer.x64.exe", "npp.8.8.3.Installer.exe", "npp.8.8.3.Installer.arm64.exe",
                 "npp.8.8.3.portable.x64.zip", "npp.8.8.3.Installer.x64.exe.sig"]
        res = self.check([api_release("v8.8.3", files)], make_app("Notepad++ (64-bit x64)", "8.8.2"))
        self.assertEqual(res.asset.name, "npp.8.8.3.Installer.x64.exe")

    def test_seven_zip_follows_the_installed_family(self):
        files = ["7z2501-x64.exe", "7z2501.exe", "7z2501-arm64.exe", "7z2501-x64.msi", "7z2501-extra.7z", "7zr.exe",
                 "7z2501-linux-x64.tar.xz", "7z2501-src.7z"]
        releases = [api_release("25.01", files)]
        self.assertEqual(self.check(releases, make_app("7-Zip", "24.09", install_kind="nullsoft")).asset.name,
                         "7z2501-x64.exe")
        self.assertEqual(self.check(releases, make_app("7-Zip", "24.09", install_kind="msi", is_msi=True)).asset.name,
                         "7z2501-x64.msi")
        self.assertIsNone(self.check(releases, make_app("7-Zip", "25.1")).asset, "25.01 == 25.1")

    def test_prerelease_tags_are_skipped_unless_asked_for(self):
        releases = [api_release("v2.0.0-beta.1", ["demo-setup.exe"]), api_release("v1.9.0rc1", ["demo-setup.exe"]),
                    api_release("v1.5.0", ["demo-setup.exe"]), api_release("v3.0.0", ["demo-setup.exe"], prerelease=True)]
        self.assertEqual(self.check(releases, make_app(version="1.4.0")).release.version, "1.5.0")
        res = self.check(releases, make_app(version="1.4.0"), client={"include_prereleases": True})
        self.assertEqual(res.release.version, "3.0.0")

    def test_a_beta_installed_is_offered_its_release(self):
        res = self.check([api_release("v1.2.3", ["demo-setup.exe"])], make_app(version="1.2.3-beta.1"))
        self.assertEqual(res.release.version, "1.2.3")

    def test_a_beta_tag_without_the_prerelease_flag_is_not_an_update(self):
        releases = [api_release("v1.2.3b", ["demo-setup.exe"]), api_release("v1.2.3", ["demo-setup.exe"])]
        self.assertIsNone(self.check(releases[:1], make_app(version="1.2.3")).release)
        self.assertEqual(self.check(releases, make_app(version="1.2.3b")).release.version, "1.2.3")
        self.assertIsNone(self.check(releases[:1], make_app(version="1.2.2")).release,
                          "a beta is not offered unless pre-releases are asked for")
        res = self.check(releases[:1], make_app(version="1.2.2"), client={"include_prereleases": True})
        self.assertEqual(res.release.version, "1.2.3b")

    def test_an_openssl_style_patch_letter_is_an_update(self):
        release = [api_release("1.1.1k", ["demo-setup.exe"])]
        self.assertEqual(self.check(release, make_app(version="1.1.1")).release.version, "1.1.1k")
        self.assertIsNone(self.check(release, make_app(version="1.1.1k")).asset)

    def test_other_numbering_scheme_is_not_compared(self):
        releases = [api_release("2026.11.02", ["demo-setup.exe"]), api_release("v8.0.2", ["demo-setup.exe"])]
        res = self.check(releases, make_app(version="8.0.1"))
        self.assertEqual(res.release.version, "8.0.2")
        only_dates = self.check([api_release("2026.11.02", ["demo-setup.exe"])], make_app(version="8.0.1"))
        self.assertIsNone(only_dates.release)
        self.assertEqual(only_dates.incomparable, "2026.11.02")

    def test_newer_without_installer_reports_the_version(self):
        res = self.check([api_release("v2.0", ["demo.tar.gz"])], make_app(version="1.0"))
        self.assertEqual((res.latest, res.asset), ("2.0", None))

    def test_the_hint_from_winget_picks_the_same_kind_of_file(self):
        files = ["Demo-2.0-x64.msi", "Demo-2.0-x64-setup.exe"]
        res = self.check([api_release("v2.0", files)], make_app("Demo", "1.0"),
                         hint_url="https://github.com/o/r/releases/download/v1.0/Demo-1.0-x64.msi", hint_type="wix")
        self.assertEqual((res.asset.name, res.installer_type), ("Demo-2.0-x64.msi", "wix"))


class PickAssetTest(unittest.TestCase):
    def name(self, files, app, arch="x64", hint=None):
        picked = pick_asset(assets(*files), app, arch, hint)
        return picked.name if picked else None

    def test_installer_family_of_the_installed_copy(self):
        both = ["Foo-1.2-x64.msi", "Foo-Setup-1.2-x64.exe"]
        self.assertEqual(self.name(both, make_app("Foo", install_kind="inno")), "Foo-Setup-1.2-x64.exe")
        self.assertEqual(self.name(both, make_app("Foo", install_kind="burn")), "Foo-Setup-1.2-x64.exe")
        self.assertEqual(self.name(both, make_app("Foo", install_kind="msi", is_msi=True)), "Foo-1.2-x64.msi")
        self.assertEqual(self.name(["Foo-1.2.msix", "Foo-Setup-1.2.exe"], make_app("Foo", install_kind="msix")), "Foo-1.2.msix")

    def test_unknown_family_keeps_the_old_preference(self):
        both = ["Foo-1.2-x64.msi", "Foo-Setup-1.2-x64.exe"]
        self.assertEqual(self.name(both, make_app("Foo")), "Foo-Setup-1.2-x64.exe")
        self.assertEqual(self.name(both, make_app("Foo", is_msi=True)), "Foo-1.2-x64.msi")

    def test_what_the_release_says_about_its_exe(self):
        squirrel = assets("FooSetup.exe", "RELEASES", "Foo-1.2.0-full.nupkg", "Foo-1.2.0-delta.nupkg")
        electron_nsis = assets("Foo Setup 1.2.0.exe", "Foo Setup 1.2.0.exe.blockmap", "latest.yml")
        self.assertEqual(_asset_kind(squirrel[0], squirrel), "squirrel")
        self.assertEqual(_asset_kind(electron_nsis[0], electron_nsis), "nullsoft")
        self.assertEqual(_asset_kind(Asset("Foo.msi", "", 1, None), []), "msi")
        self.assertEqual(_asset_kind(Asset("Foo.msixbundle", "", 1, None), []), "msix")
        self.assertEqual(_asset_kind(Asset("Foo.exe", "", 1, None), []), "")

    def test_same_exe_framework_beats_an_unknown_one(self):
        release = assets("Foo-Installer-1.2.exe", "Foo Setup 1.2.exe", "Foo Setup 1.2.exe.blockmap")
        picked = pick_asset(release, make_app("Foo", install_kind="nullsoft"), "x64")
        self.assertEqual(picked.name, "Foo Setup 1.2.exe")
        picked = pick_asset(assets("FooSetup.exe", "RELEASES", "Foo-1.0-full.nupkg"), make_app("Foo", install_kind="squirrel"), "x64")
        self.assertEqual(picked.name, "FooSetup.exe")

    def test_architecture(self):
        files = ["Foo-1.2-x86.exe", "Foo-1.2-x64.exe", "Foo-1.2-arm64.exe"]
        self.assertEqual(self.name(files, make_app("Foo", arch="x64")), "Foo-1.2-x64.exe")
        self.assertEqual(self.name(files, make_app("Foo", arch="x86")), "Foo-1.2-x86.exe")
        self.assertEqual(self.name(files, make_app("Foo", arch="x64"), arch="arm64"), "Foo-1.2-arm64.exe")
        self.assertEqual(self.name(["Foo-1.2-arm64.exe"], make_app("Foo")), None, "an ARM-only build is never offered to x64")

    def test_per_user_or_per_machine(self):
        power = ["PowerToysSetup-0.95.1-x64.exe", "PowerToysUserSetup-0.95.1-x64.exe"]
        self.assertEqual(self.name(power, make_app("PowerToys", scope="machine")), "PowerToysSetup-0.95.1-x64.exe")
        self.assertEqual(self.name(power, make_app("PowerToys", scope="user")), "PowerToysUserSetup-0.95.1-x64.exe")
        wide = ["Foo-1.2-user-x64.exe", "Foo-1.2-all-users-x64.exe"]
        self.assertEqual(self.name(wide, make_app("Foo", scope="machine")), "Foo-1.2-all-users-x64.exe")
        self.assertEqual(self.name(wide, make_app("Foo", scope="user")), "Foo-1.2-user-x64.exe")

    def test_admin_and_system_in_a_name_say_nothing_about_the_scope(self):
        admin = ["pgadmin4-8.0-admin-x64.exe", "pgadmin4-8.0-x64.exe"]
        self.assertEqual(self.name(admin[::-1], make_app("pgAdmin 4", scope="machine")), "pgadmin4-8.0-x64.exe")
        for scope in ("machine", "user"):
            with self.subTest(scope=scope):
                self.assertEqual(self.name(admin, make_app("pgAdmin 4", scope=scope)), admin[0],
                                 "the scope is not what decides between them")
        self.assertEqual(self.name(["Foo-x64.exe", "Foo-system-x64.exe"], make_app("Foo", scope="machine")), "Foo-x64.exe")

    def test_machine_wide_words_still_count(self):
        for word in ("allusers", "all-users", "perMachine", "per_machine", "machine", "system-wide", "SystemWide"):
            wide = [f"Foo-1.2-{word}-x64.exe", "Foo-1.2-user-x64.exe"]
            with self.subTest(word=word):
                self.assertEqual(self.name(wide, make_app("Foo", scope="machine")), wide[0])
                self.assertEqual(self.name(wide, make_app("Foo", scope="user")), wide[1])

    def test_portable_symbols_and_archives_are_never_picked(self):
        junk = ["Foo-portable.exe", "Foo-symbols.zip", "Foo.zip", "Foo-debug.exe", "Foo-1.2.7z", "Foo-pdb.exe",
                "Foo-src.exe", "Foo-linux.exe", "Foo-macos.exe", "Foo-uninstall.exe", "Foo-1.2.exe.blockmap"]
        self.assertIsNone(self.name(junk, make_app("Foo")))
        self.assertEqual(self.name([*junk, "Foo-Setup.exe"], make_app("Foo")), "Foo-Setup.exe")

    def test_runtimes_shipped_beside_the_setup_lose(self):
        self.assertEqual(self.name(["vc_redist.x64.exe", "Foo-Setup-x64.exe"], make_app("Foo")), "Foo-Setup-x64.exe")
        self.assertEqual(self.name(["windowsdesktop-runtime-8.0.5-win-x64.exe", "app-x64.exe"], make_app("Foo")), "app-x64.exe")

    def test_the_winget_hint_still_decides(self):
        files = ["Foo-2.0-x64.msi", "Foo-2.0-x64-setup.exe"]
        self.assertEqual(self.name(files, make_app("Foo"), hint="Foo-1.0-x64.msi"), "Foo-2.0-x64.msi")


class WingetMatchTest(unittest.TestCase):
    def vc_apps(self):
        return [
            make_app("Microsoft Visual C++ 2015-2022 Redistributable (x64) - 14.40.33810", "14.40.33810.0",
                     "Microsoft Corporation", reg_key=r"HKLM64\{A1}"),
            make_app("Microsoft Visual C++ 2015-2022 Redistributable (x86) - 14.40.33810", "14.40.33810.0",
                     "Microsoft Corporation", arch="x86", reg_key=r"HKLM32\{A2}"),
            make_app("Microsoft Visual C++ 2013 Redistributable (x64) - 12.0.40664", "12.0.40664.0",
                     "Microsoft Corporation", reg_key=r"HKLM64\{A3}"),
        ]

    def test_visual_cpp_redistributables_with_truncated_names(self):
        rows = [WingetRow("Microsoft Visual C++ 2015-2022 Redistrib…", "Microsoft.VCRedist.2015+.x86", "14.40.33810.0", ""),
                WingetRow("Microsoft Visual C++ 2015-2022 Redistrib…", "Microsoft.VCRedist.2015+.x64", "14.40.33810.0", "14.42.34433.0"),
                WingetRow("Microsoft Visual C++ 2013 Redistributable (x64) - 12.0.40664", "Microsoft.VCRedist.2013.x64", "12.0.40664.0", "")]
        matched = match_rows(self.vc_apps(), rows)
        self.assertEqual({k: r.id for k, r in matched.items()},
                         {r"HKLM64\{A1}": "Microsoft.VCRedist.2015+.x64", r"HKLM32\{A2}": "Microsoft.VCRedist.2015+.x86",
                          r"HKLM64\{A3}": "Microsoft.VCRedist.2013.x64"})

    def test_dotnet_runtimes_with_the_same_truncated_prefix_are_told_apart_by_version(self):
        apps = [make_app("Microsoft .NET Runtime - 8.0.5 (x64)", "8.0.5.33521", reg_key=r"HKLM64\{N8}"),
                make_app("Microsoft .NET Runtime - 6.0.29 (x64)", "6.0.29.33316", reg_key=r"HKLM64\{N6}")]
        rows = [WingetRow("Microsoft .NET Runtime - 6.0.29…", "Microsoft.DotNet.Runtime.6", "6.0.29.33316", ""),
                WingetRow("Microsoft .NET Runtime - 8.0.5…", "Microsoft.DotNet.Runtime.8", "8.0.5.33521", "8.0.8")]
        matched = match_rows(apps, rows)
        self.assertEqual(matched[r"HKLM64\{N8}"].id, "Microsoft.DotNet.Runtime.8")
        self.assertEqual(matched[r"HKLM64\{N6}"].id, "Microsoft.DotNet.Runtime.6")

    def test_equal_truncated_names_use_the_version_to_pick(self):
        apps = [make_app("Microsoft .NET Host FX Resolver - 8.0.5 (x64) long name", "8.0.5.1", reg_key=r"HKLM64\{H8}"),
                make_app("Microsoft .NET Host FX Resolver - 6.0.29 (x64) long name", "6.0.29.1", reg_key=r"HKLM64\{H6}")]
        rows = [WingetRow("Microsoft .NET Host FX Resolver - …", "Microsoft.DotNet.HostingBundle.8", "8.0.5.1", ""),
                WingetRow("Microsoft .NET Host FX Resolver - …", "Microsoft.DotNet.HostingBundle.6", "6.0.29.1", "")]
        matched = match_rows(apps, rows)
        self.assertEqual(matched[r"HKLM64\{H8}"].id, "Microsoft.DotNet.HostingBundle.8")
        self.assertEqual(matched[r"HKLM64\{H6}"].id, "Microsoft.DotNet.HostingBundle.6")

    def test_per_user_and_per_machine_copies_of_one_app(self):
        machine = make_app("Foo", "1.0", scope="machine", reg_key=r"HKLM64\Foo")
        user = make_app("Foo", "2.0", scope="user", reg_key=r"HKCU\Foo")
        one = match_rows([user, machine], [WingetRow("Foo", "Foo.Foo", "2.0", "")])
        self.assertEqual(list(one), [r"HKCU\Foo"], "the version says which copy winget listed")
        two = match_rows([machine, user], [WingetRow("Foo", "Foo.Foo", "1.0", ""), WingetRow("Foo", "Foo.Foo", "2.0", "")])
        self.assertEqual({k: r.version for k, r in two.items()}, {r"HKLM64\Foo": "1.0", r"HKCU\Foo": "2.0"})

    def test_one_row_is_never_given_to_two_apps(self):
        a = make_app("Foo", "1.0", scope="machine", reg_key=r"HKLM64\Foo")
        b = make_app("Foo", "1.0", scope="user", reg_key=r"HKCU\Foo")
        row = WingetRow("Foo", "Foo.Foo", "1.0", "1.1")
        for apps in ([a, b], [b, a]):
            matched = match_rows(apps, [row])
            self.assertEqual(list(matched), [r"HKLM64\Foo"], "the machine-wide copy takes the single row")
        rows = [WingetRow("Foo", "Foo.Foo", "1.0", ""), WingetRow("Foo", "Foo.Foo", "1.0", "")]
        matched = match_rows([a, b], rows)
        self.assertEqual(len(matched), 2)
        self.assertEqual(len({id(r) for r in matched.values()}), 2)

    def test_name_and_version_noise_falls_back_to_the_normalised_name(self):
        apps = [make_app("Foo 3.2.1 (64-bit)", "3.2.1", reg_key=r"HKLM64\Foo"), make_app("Foo Pro", "1.0", reg_key=r"HKLM64\FooPro")]
        matched = match_rows(apps, [WingetRow("Foo", "Foo.Foo", "3.2.1", "")])
        self.assertEqual(list(matched), [r"HKLM64\Foo"])

    def test_different_apps_with_a_shared_word_do_not_match(self):
        apps = [make_app("Docker Desktop", "4.0"), make_app("Desktop Docker Helper", "1.0", reg_key=r"HKLM64\Helper")]
        matched = match_rows(apps, [WingetRow("Docker", "Docker.Docker", "4.0", "")])
        self.assertEqual(matched, {})

    def test_an_arp_product_code_id_names_the_registry_entry(self):
        a = make_app("Same Name", "1.0", scope="machine", reg_key=r"HKLM64\{11111111-1111-1111-1111-111111111111}")
        b = make_app("Same Name", "1.0", scope="user", reg_key=r"HKCU\{22222222-2222-2222-2222-222222222222}")
        rows = [WingetRow("Whatever", r"ARP\User\X64\{22222222-2222-2222-2222-222222222222}", "9", ""),
                WingetRow("Whatever", r"ARP\Machine\X86\{33333333-3333-3333-3333-333333333333}", "9", "")]
        matched = match_rows([a, b], rows)
        self.assertEqual(list(matched), [b.reg_key])


WINGET_SHOW = """\
Found Git [Git.Git]
Version: 2.51.0
Publisher: The Git Development Community
Publisher Url: https://gitforwindows.org/
Homepage: https://gitforwindows.org/
License: GNU General Public License version 2
License Url: https://github.com/git-for-windows/git/blob/main/COPYING
Release Notes Url: https://github.com/git-for-windows/git/releases/tag/v2.51.0.windows.1
Documentation:
  Wiki: https://github.com/git-for-windows/git/wiki
Installer:
  Installer Type: inno
  Installer Url: https://github.com/git-for-windows/git/releases/download/v2.51.0.windows.1/Git-2.51.0-64-bit.exe
  Installer SHA256: abc
"""


class WingetShowTest(unittest.TestCase):
    def show(self, text):
        with mock.patch.object(winget, "_run", return_value=text.splitlines()):
            return winget.show("Git.Git")

    def test_collects_every_github_link_and_the_installer(self):
        meta = self.show(WINGET_SHOW)
        self.assertEqual(meta["v"], winget.META_VERSION)
        self.assertEqual(meta["urls"], [
            "https://github.com/git-for-windows/git/blob/main/COPYING",
            "https://github.com/git-for-windows/git/releases/tag/v2.51.0.windows.1",
            "https://github.com/git-for-windows/git/wiki",
            "https://github.com/git-for-windows/git/releases/download/v2.51.0.windows.1/Git-2.51.0-64-bit.exe"])
        self.assertEqual((meta["installer_type"], meta["homepage"], meta["version"]), ("inno", "https://gitforwindows.org/", "2.51.0"))
        self.assertTrue(meta["installer_url"].endswith("Git-2.51.0-64-bit.exe"))

    def test_localised_labels_still_yield_the_links(self):
        text = WINGET_SHOW.replace("Homepage", "Startseite").replace("License Url", "Lizenz-URL").replace("Installer Url", "Installationsprogramm-URL")
        meta = self.show(text)
        self.assertEqual(len(meta["urls"]), 4)
        self.assertTrue(meta["installer_url"].endswith("Git-2.51.0-64-bit.exe"))

    def test_links_to_other_hosts_and_duplicates_are_not_kept(self):
        meta = self.show("Homepage: https://example.com/a\nLicense Url: https://github.com/o/r/blob/main/LICENSE\n"
                         "Wiki: https://github.com/o/r/blob/main/LICENSE.\nTools: https://raw.githubusercontent.com/o/r/main/x")
        self.assertEqual(meta["urls"], ["https://github.com/o/r/blob/main/LICENSE"])


class FakeSettings:
    def __init__(self, overrides=None, values=None):
        self.overrides = overrides or {}
        self.values = values or {}

    def get(self, key, default=None):
        return copy.deepcopy(self.values.get(key, default))

    def override(self, ident):
        return copy.deepcopy(self.overrides.get(ident, {}))

    def is_ignored(self, ident):
        return False


class RecordingGitHub:
    def __init__(self, found="auto/detected"):
        self.found, self.discovered, self.checked = found, [], []

    def discover(self, app, urls, winget_id=None, arch=None):
        self.discovered.append((list(urls), winget_id, arch))
        return self.found

    def check(self, repo, app, arch, hint_url=None, hint_type=None, force=False):
        self.checked.append(repo)
        from upstream.github import CheckResult
        return CheckResult(None, None, None, None)


class ScannerTest(unittest.TestCase):
    def scanner(self, overrides=None, github=None):
        sc = Scanner(FakeSettings(overrides), FakeCache())
        sc._gh = github or RecordingGitHub()
        return sc

    def test_a_typed_repo_always_wins(self):
        app = make_app("Foo", urls=["https://github.com/foo/foo"])
        sc = self.scanner({app.ident: {"github": "me/mine"}})
        status = AppStatus(app)
        sc.resolve(status, False)
        self.assertEqual(status.repo, "me/mine")
        self.assertEqual(sc._gh.discovered, [])
        self.assertEqual(sc._gh.checked, ["me/mine"])

    def test_discovery_gets_the_registry_links_and_the_winget_manifest_links(self):
        app = make_app("Foo", urls=["https://foo.example/", "https://github.com/foo/foo/issues"])
        sc = self.scanner()
        sc.cache.put("winget_meta", "Foo.Foo", {"v": winget.META_VERSION, "urls": ["https://github.com/foo/foo/releases"]})
        status = AppStatus(app, winget_id="Foo.Foo")
        sc.resolve(status, False)
        urls, winget_id, arch = sc._gh.discovered[0]
        self.assertEqual(urls, ["https://foo.example/", "https://github.com/foo/foo/issues", "https://github.com/foo/foo/releases"])
        self.assertEqual((winget_id, status.repo), ("Foo.Foo", "auto/detected"))

    def test_the_winget_installer_url_joins_the_links_given_to_discovery(self):
        installer = "https://github.com/foo/foo/releases/download/v2/Foo-2-x64.exe"
        for label, meta_installer, expected_tail in [
            ("a GitHub download is appended", installer, [installer]),
            ("a link already among the links is not repeated", "https://github.com/foo/foo/wiki", []),
            ("another host is left out", "https://cdn.example.com/Foo-2-x64.exe", []),
            ("no installer URL", None, []),
        ]:
            with self.subTest(label):
                app = make_app("Foo", urls=["https://foo.example/"])
                sc = self.scanner()
                sc.cache.put("winget_meta", "Foo.Foo", {"v": winget.META_VERSION, "installer_url": meta_installer,
                                                        "urls": ["https://github.com/foo/foo/wiki"]})
                sc.resolve(AppStatus(app, winget_id="Foo.Foo"), False)
                self.assertEqual(sc._gh.discovered[0][0],
                                 ["https://foo.example/", "https://github.com/foo/foo/wiki", *expected_tail])

    def test_app_installer_finds_winget_cli_through_the_installer_url_alone(self):
        installer = ("https://github.com/microsoft/winget-cli/releases/download/v1.7.10861/"
                     "Microsoft.DesktopAppInstaller_8wekyb3d8bbwe.msixbundle")
        sc = self.scanner(github=github_with({"microsoft/winget-cli": []}))
        sc.cache.put("winget_meta", "Microsoft.AppInstaller",
                     {"v": winget.META_VERSION, "urls": [], "installer_url": installer})
        app = make_app("App Installer", "1.22", "Microsoft Corporation", reg_key=r"WINGET\Microsoft.AppInstaller")
        status = AppStatus(app, winget_id="Microsoft.AppInstaller")
        sc.resolve(status, False)
        self.assertEqual(status.repo, "microsoft/winget-cli")
        self.assertEqual(sc._gh.calls, ["microsoft/winget-cli"], "one release listing, none to choose a repo")

    def test_no_repo_means_no_github_check(self):
        sc = self.scanner(github=RecordingGitHub(found=None))
        status = AppStatus(make_app("Foo"))
        sc.resolve(status, False)
        self.assertIsNone(status.repo)
        self.assertEqual(sc._gh.checked, [])

    def test_an_uncomparable_latest_is_explained(self):
        from upstream.github import CheckResult
        gh = RecordingGitHub()
        gh.check = lambda *a, **k: CheckResult(None, None, None, None, "2026.11.02")
        sc = self.scanner(github=gh)
        status = AppStatus(make_app("Foo", "8.0.1"))
        sc.resolve(status, False)
        self.assertEqual(status.note, "GitHub's version {version} can't be compared with the installed one")
        self.assertEqual(status.note_args, {"version": "2026.11.02"})

    def test_cached_winget_manifests_in_the_old_shape_are_read_again(self):
        sc = self.scanner()
        sc.cache.put("winget_meta", "Old.Entry", {"repo": "x/y", "installer_url": None})
        sc.cache.put("winget_meta", "New.Entry", {"v": winget.META_VERSION, "urls": []})
        statuses = [AppStatus(make_app("Old"), winget_id="Old.Entry"), AppStatus(make_app("New"), winget_id="New.Entry")]
        with mock.patch.object(scanner.winget, "show", return_value={"v": winget.META_VERSION, "urls": []}) as show:
            sc._refresh_meta(statuses, lambda *a: None)
        self.assertEqual([c.args[0] for c in show.call_args_list], ["Old.Entry"])

    def test_failed_winget_show_does_not_poison_cache(self):
        sc = self.scanner()
        status = AppStatus(make_app("Offline"), winget_id="Offline.App")
        with mock.patch.object(scanner.winget, "show", return_value=None):
            sc._refresh_meta([status], lambda *a: None)
        self.assertIsNone(sc.cache.entry("winget_meta", "Offline.App"))

    def test_clearing_winget_override_clears_forced_id(self):
        sc = self.scanner({"demo": {"winget": "Forced.Id"}})
        status = AppStatus(make_app("Demo"))
        sc._apply_override(status)
        self.assertEqual((status.winget_id, status.winget_forced), ("Forced.Id", True))
        sc.settings.overrides.clear()
        sc._apply_override(status)
        self.assertEqual((status.winget_id, status.winget_forced), (None, False))

    def test_stale_or_older_winget_available_is_not_offered(self):
        sc = self.scanner(github=RecordingGitHub(found=None))
        for avail in ("1.0", "0.9"):
            with self.subTest(avail=avail):
                status = AppStatus(make_app("Demo", "1.0"), winget_id="Demo.App", winget_available=avail)
                sc.resolve(status, False)
                self.assertIsNone(status.update)

    def test_truncated_winget_name_matches_hidden_registry_entry(self):
        hidden = {"microsoft visual c++ 2015-2022 redistributable (x64)"}
        self.assertTrue(scanner._is_hidden("Microsoft Visual C++ 2015-2022 Redistrib…", hidden))
        self.assertFalse(scanner._is_hidden("Windows Terminal", hidden))

    def test_recheck_does_not_mutate_shared_size_budget(self):
        sc = self.scanner(github=RecordingGitHub(found=None))
        original = sc._sizes
        status = AppStatus(make_app("Demo", "1.0"))
        sc.recheck(status)
        self.assertIs(sc._sizes, original)

    def test_winget_release_notes_populate_update_and_security_badge(self):
        sc = self.scanner(github=RecordingGitHub(found=None))
        sc.cache.put("winget_meta", "Demo.App", {
            "v": winget.META_VERSION, "version": "2.0", "urls": [],
            "release_notes": "Security update fixing CVE-2026-4242.",
        })
        status = AppStatus(make_app("Demo", "1.0"), winget_id="Demo.App", winget_available="2.0")
        sc.resolve(status, False)
        self.assertEqual(status.update.notes, "Security update fixing CVE-2026-4242.")
        self.assertEqual([b.kind for b in status.badges], ["security"])

    def test_release_cooldown_holds_recent_non_security_releases_only(self):
        now = time.time()
        recent_iso = datetime.fromtimestamp(now - 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        old_iso = datetime.fromtimestamp(now - 48 * 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z")
        rel_recent = {**api_release("v2.0.0", ["Demo-Setup-x64.exe"]), "published_at": recent_iso, "body": "Minor tweaks"}
        rel_sec = {**api_release("v2.0.0", ["Demo-Setup-x64.exe"]), "published_at": recent_iso,
                   "body": "Fixes CVE-2026-1111"}
        rel_old = {**api_release("v2.0.0", ["Demo-Setup-x64.exe"]), "published_at": old_iso, "body": "Minor tweaks"}

        def run(rel, hours):
            sc = Scanner(FakeSettings({"demo": {"github": "o/r"}}, {"hold_new_releases_hours": hours}), FakeCache())
            sc._gh = github_with({"o/r": [rel]})
            st = AppStatus(make_app("Demo", "1.0"))
            sc.resolve(st, False)
            return st

        held = run(rel_recent, 24)
        self.assertGreater(held.update.held_until, now)
        self.assertAlmostEqual(held.update.held_until, held.update.published_at + 24 * 3600, delta=2.0)
        self.assertEqual(run(rel_sec, 24).update.held_until, 0.0, "security fixes bypass cooldown")
        self.assertEqual(run(rel_old, 24).update.held_until, 0.0, "releases past cooldown are not held")
        self.assertEqual(run(rel_recent, 0).update.held_until, 0.0, "cooldown off by default")


class WingetTableAndShowRegressionTest(unittest.TestCase):
    def test_parse_table_cjk_widths_and_single_space_available(self):
        def cells(text: str) -> int:
            return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)

        def fmt(cols, widths):
            return " ".join(c + " " * (w - cells(c)) for c, w in zip(cols, widths)).rstrip()

        # Single space between Version and Available when Version values fit header width.
        header = "Name             Id               Version Available"
        lines = [
            header,
            "-" * len(header),
            "Demo App         Demo.App         1.0.0   2.0.0",
            "Other App        Other.App        3.1.0",
        ]
        parsed = winget._parse_table(lines)
        self.assertEqual(parsed[0][:4], ["Demo App", "Demo.App", "1.0.0", "2.0.0"])
        self.assertEqual(parsed[1][:4], ["Other App", "Other.App", "3.1.0", ""])

        # CJK header with double-width characters.
        widths = [14, 16, 8, 8]
        cjk = [
            fmt(["名称", "ID", "版本", "可用"], widths),
            "-" * (sum(widths) + 3),
            fmt(["微信", "Tencent.WeChat", "3.9.0", "4.0.1"], widths),
        ]
        self.assertEqual(winget._parse_table(cjk), [["微信", "Tencent.WeChat", "3.9.0", "4.0.1"]])

    def test_winget_run_passes_accept_source_agreements_and_checks_returncode(self):
        ok = mock.Mock(returncode=0, stdout=b"Found Demo [Demo.App]\r\nVersion: 2.0\r\n", stderr=b"")
        with mock.patch.object(winget.subprocess, "run", return_value=ok) as run:
            meta = winget.show("Demo.App")
        self.assertEqual(meta["version"], "2.0")
        cmd = run.call_args.args[0]
        self.assertIn("--accept-source-agreements", cmd)
        self.assertIn("--disable-interactivity", cmd)

        fail = mock.Mock(returncode=1, stdout=b"Failed when searching source", stderr=b"")
        with mock.patch.object(winget.subprocess, "run", return_value=fail), \
                self.assertLogs("upstream.winget", "WARNING"):
            self.assertIsNone(winget.show("Demo.App"))

    def test_show_ignores_copyright_and_sha256_strips_url_punct_and_reads_release_notes(self):
        text = "\n".join([
            "Found Demo [Demo.App]",
            "Copyright: 2024",
            "Release Notes:",
            "  - Fixed crash on startup",
            "  - Fixed CVE-2024-9999: buffer overflow",
            "Release Notes Url: https://github.com/o/demo/releases/tag/v2.0.",
            "Homepage: https://demo.example/home).",
            "Installer:",
            "  Installer Type: inno",
            "  Installer Url: https://demo.example/dl/Demo-2.0.exe,",
            "  Installer SHA256: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
        ])
        with mock.patch.object(winget, "_run", return_value=text.splitlines()):
            meta = winget.show("Demo.App")
        self.assertIsNone(meta["version"])
        self.assertEqual(meta["installer_url"], "https://demo.example/dl/Demo-2.0.exe")
        self.assertEqual(meta["homepage"], "https://demo.example/home")
        self.assertIn("Fixed CVE-2024-9999: buffer overflow", meta["release_notes"])
        self.assertNotIn("Release Notes Url", meta["release_notes"])


class GitHubRegressionTest(unittest.TestCase):
    def test_shape_preserves_architecture_tokens(self):
        self.assertNotEqual(_shape("App-1.0-x64.exe"), _shape("App-2.0-x86.exe"))
        self.assertEqual(_shape("App-1.0-x64.exe"), _shape("App-2.0-x64.exe"))
        self.assertNotEqual(_shape("Git-2.50.0-64-bit.exe"), _shape("Git-2.51.0-32-bit.exe"))
        self.assertNotEqual(_shape("App-1.0-win64.exe"), _shape("App-1.0-win32.exe"))
        self.assertNotEqual(_shape("App-1.0-arm64.exe"), _shape("App-1.0-x64.exe"))
        # Hint for x64 must not boost x86 asset.
        picked = pick_asset(assets("App-2.0-x86.exe", "App-2.0-x64.exe"), make_app("App", arch="x64"),
                            "x64", hint_name="App-1.0-x64.exe")
        self.assertEqual(picked.name, "App-2.0-x64.exe")

    def test_arch_of_recognizes_win32_as_x86(self):
        self.assertEqual(_arch_of("app-1.0-win32.exe"), "x86")
        self.assertEqual(_arch_of("app-1.0-win32-x64.exe"), "x64")

    def test_github_url_requires_real_host_boundary_and_strips_trailing_dot(self):
        self.assertIsNone(repo_from_urls(["https://evil.com/github.com/owner/repo"]))
        self.assertEqual(repo_from_urls(["https://github.com/owner/repo."]), "owner/repo")
        self.assertEqual(repo_from_urls(["See github.com/owner/repo."]), "owner/repo")

    def test_releases_digest_filter_cache_case_notes_limit_and_published_at(self):
        cache = FakeCache()
        gh = GitHub(cache, None)
        long_body = "A" * 18_000 + " CVE-2026-7777"
        payload = [{
            "tag_name": "v2.0.0", "name": "v2.0.0", "html_url": "https://github.com/Owner/Repo/releases/tag/v2.0.0",
            "prerelease": False, "draft": False, "body": long_body, "published_at": "2026-11-20T10:00:00Z",
            "assets": [
                {"name": "a.exe", "browser_download_url": "https://example.invalid/a.exe", "size": 10,
                 "digest": "sha256:deadbeef"},
                {"name": "b.exe", "browser_download_url": "https://example.invalid/b.exe", "size": 10,
                 "digest": "sha512:cafebabe"},
            ],
        }]
        calls = []

        def fake_req(path, etag):
            calls.append(path)
            return 200, payload, '"e1"'

        gh._request = fake_req
        rels = gh.releases("Owner/Repo")
        self.assertEqual(len(calls), 1)
        self.assertEqual(rels[0].assets[0].sha256, "deadbeef")
        self.assertIsNone(rels[0].assets[1].sha256)
        self.assertIn("CVE-2026-7777", rels[0].notes)
        self.assertGreater(rels[0].published_at, 1_700_000_000)
        # Different case hits the same normalized cache entry.
        gh.releases("owner/repo")
        self.assertEqual(len(calls), 1)

    def test_request_handles_secondary_rate_limit_and_always_closes_http_error(self):
        gh = GitHub(FakeCache(), None)
        for code, hdrs, raises in [
            (403, {"Retry-After": "120"}, RateLimited),
            (304, {}, None),
            (404, {}, None),
            (500, {}, urllib.error.HTTPError),
        ]:
            with self.subTest(code=code):
                gh.limited_until = None
                msg = email.message.Message()
                for k, v in hdrs.items():
                    msg[k] = v
                err = urllib.error.HTTPError("https://api.github.com/x", code, "err", msg, io.BytesIO(b""))
                err.close = mock.Mock(wraps=err.close)
                with mock.patch.object(scanner.winget.net, "urlopen", side_effect=err):
                    if raises:
                        with self.assertRaises(raises):
                            gh._request("/repos/o/r/releases", '"etag"')
                    else:
                        gh._request("/repos/o/r/releases", '"etag"')
                err.close.assert_called()


class SiteRuleRegressionTest(unittest.TestCase):
    class _Resp:
        def __init__(self, body: bytes, final_url: str):
            self._body, self._url = body, final_url
            self.headers = email.message.Message()

        def read(self, n=-1):
            return self._body[:n] if n >= 0 else self._body

        def geturl(self):
            return self._url

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def test_rejects_non_http_schemes(self):
        for bad in ("file:///C:/Windows/win.ini", "ftp://example.com/page", "javascript:alert(1)"):
            with self.subTest(url=bad), self.assertRaises(ValueError):
                site.check({"url": bad, "version_regex": r"(\d+\.\d+)"})
        resp = self._Resp(b"version 2.0", "https://example.com/dl/")
        with mock.patch.object(site.net, "urlopen", return_value=resp):
            with self.assertRaises(ValueError):
                site.check({"url": "https://example.com/dl/", "version_regex": r"(\d+\.\d+)",
                            "download_url": "file:///C:/evil-{version}.exe"})

    def test_alternation_regex_redirect_base_and_version_validation(self):
        resp = self._Resp(b"Latest: ver-3.4.5", "https://cdn.example.com/releases/index.html")
        with mock.patch.object(site.net, "urlopen", return_value=resp):
            ver, dl = site.check({
                "url": "https://example.com/start",
                "version_regex": r"(?:release-(\d+\.\d+\.\d+)|ver-(\d+\.\d+\.\d+))",
                "download_url": "files/app-{version}.exe",
            })
        self.assertEqual((ver, dl), ("3.4.5", "https://cdn.example.com/releases/files/app-3.4.5.exe"))

        bad_resp = self._Resp(b"Latest: ../../evil", "https://example.com/")
        with mock.patch.object(site.net, "urlopen", return_value=bad_resp):
            with self.assertRaises(ValueError):
                site.check({"url": "https://example.com/", "version_regex": r"Latest:\s*(\S+)",
                            "download_url": "https://example.com/{version}.exe"})


class InventoryRegressionTest(unittest.TestCase):
    def test_still_listed_requires_installed_msi_state(self):
        msi_app = make_app("MsiApp", is_msi=True, product_code="{11111111-1111-1111-1111-111111111111}")
        with mock.patch.object(inventory, "_key_exists", return_value=True):
            for state, expected in ((-1, False), (1, False), (2, False), (3, True), (4, True), (5, True)):
                with self.subTest(state=state), mock.patch.object(inventory, "_msi_state", return_value=state):
                    self.assertEqual(inventory.still_listed(msi_app), expected)

    def test_icon_path_strips_index_inside_quotes(self):
        with tempfile.TemporaryDirectory() as td:
            exe = Path(td) / "app.exe"
            exe.write_bytes(b"MZ")
            self.assertEqual(inventory._icon_path(f'"{exe},0"'), str(exe))
            self.assertEqual(inventory._icon_path(f'"{exe},-101"'), str(exe))
            self.assertEqual(inventory._icon_path(f'"{exe}",0'), str(exe))

    def test_system_component_reg_sz_one_is_filtered(self):
        class FakeKey:
            def __init__(self, values):
                self.values = values

        def fake_query(key, name):
            if name not in key.values:
                raise OSError("missing")
            return key.values[name], 1

        with mock.patch.object(inventory.winreg, "QueryValueEx", side_effect=fake_query):
            self.assertIsNone(inventory._read_entry(FakeKey({"DisplayName": "SysPart", "SystemComponent": "1"}),
                                                    r"HKLM64\SysPart", "machine", "x64"))

    def test_read_installed_apps_keeps_dual_scope_and_dual_arch(self):
        views = [
            (1, "HKLM64", 0, "machine", "x64"),
            (1, "HKLM32", 0, "machine", "x86"),
            (2, "HKCU", 0, "user", ""),
        ]
        entries = {
            (1, 0): [("AppKey", make_app("DualApp", "1.0", scope="machine", arch="x64", reg_key=r"HKLM64\AppKey"))],
            (1, 1): [("AppKey", make_app("DualApp", "1.0", scope="machine", arch="x86", reg_key=r"HKLM32\AppKey"))],
            (2, 0): [("AppKey", make_app("DualApp", "1.0", scope="user", arch="x64", reg_key=r"HKCU\AppKey"))],
        }
        view_map = {1: (1, 0), 2: (1, 1), 3: (2, 0)}

        class FakeRoot:
            def __init__(self, idx):
                self.idx = idx

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        opened = iter([1, 2, 3])

        def open_key(hive, sub, *a):
            if isinstance(hive, FakeRoot):
                return FakeRoot((hive.idx, sub))
            return FakeRoot(next(opened))

        def enum_key(root, i):
            items = entries[view_map[root.idx]]
            if i >= len(items):
                raise OSError("done")
            return items[i][0]

        def read_entry(key, reg_key, scope, arch):
            root_idx, _ = key.idx
            return entries[view_map[root_idx]][0][1]

        with mock.patch.object(inventory, "_VIEWS", views), \
                mock.patch.object(inventory.winreg, "OpenKey", side_effect=open_key), \
                mock.patch.object(inventory.winreg, "EnumKey", side_effect=enum_key), \
                mock.patch.object(inventory, "_read_entry", side_effect=read_entry):
            found = inventory.read_installed_apps()
        self.assertEqual(len(found), 3)
        self.assertEqual({(a.scope, a.arch) for a in found}, {("machine", "x64"), ("machine", "x86"), ("user", "x64")})

    def test_orphan_detection_and_scope_ident(self):
        with tempfile.TemporaryDirectory() as td:
            present = Path(td) / "real.exe"
            present.write_bytes(b"MZ")
            missing_dir = str(Path(td) / "gone_dir")
            missing_exe = str(Path(td) / "gone_unins.exe")
            missing_ico = str(Path(td) / "gone.ico")
            self.assertTrue(inventory._is_orphan(False, None, missing_dir, f'"{missing_exe}" /S', "", f'"{missing_ico},0"'))
            self.assertFalse(inventory._is_orphan(False, None, missing_dir, f'"{present}" /S', "", missing_ico))
            self.assertFalse(inventory._is_orphan(False, None, "", "", "", ""))
        with mock.patch.object(inventory, "_msi_state", return_value=inventory.INSTALLSTATE_UNKNOWN):
            self.assertTrue(inventory._is_orphan(True, "{11111111-1111-1111-1111-111111111111}", "", "", "", ""))
        with mock.patch.object(inventory, "_msi_state", return_value=5):
            self.assertFalse(inventory._is_orphan(True, "{11111111-1111-1111-1111-111111111111}", "", "", "", ""))
        a = make_app("Python 3.12 (64-bit)", scope="machine", arch="x64")
        b = make_app("Python 3.12 (32-bit)", scope="machine", arch="x86")
        c = make_app("Python 3.12 (64-bit)", scope="user", arch="x64")
        self.assertEqual(make_ident(a.name), "python")
        self.assertEqual(len({scope_ident(a), scope_ident(b), scope_ident(c)}), 3)


class TestSourceHelperTest(unittest.TestCase):
    def test_github_site_winget_and_empty_overrides_without_mutating_settings(self):
        settings = FakeSettings(overrides={"existing": {"github": "a/b"}})
        snapshot = copy.deepcopy(settings.overrides)
        app = make_app("Demo", "1.0")

        ok, tmpl, vals = test_source(app, {}, settings, FakeCache())
        self.assertFalse(ok)
        self.assertEqual(tmpl, "No source to test.")

        rel = api_release("v2.0.0", ["Demo-Setup-x64.exe"])
        with mock.patch.object(scanner.GitHub, "_request", return_value=(200, [rel], '"e"')):
            ok, tmpl, vals = test_source(app, {"github": "https://github.com/o/demo"}, settings, FakeCache())
        self.assertTrue(ok)
        self.assertEqual((tmpl, vals["version"], vals["source"], vals["detail"]),
                         ("Found {version} via {source} ({detail})", "2.0.0", "GitHub", "Demo-Setup-x64.exe"))

        with mock.patch.object(site, "check", return_value=("3.0", "https://demo.example/3.0.exe")):
            ok, tmpl, vals = test_source(app, {"site": {"url": "https://demo.example", "version_regex": r"(\d+)"}},
                                         settings, FakeCache())
        self.assertTrue(ok)
        self.assertEqual((vals["version"], vals["source"]), ("3.0", "Official site"))

        with mock.patch.object(winget, "available", return_value=True), \
                mock.patch.object(winget, "show", return_value={"version": "4.0", "installer_type": "inno"}):
            ok, tmpl, vals = test_source(app, {"winget": "Demo.App"}, settings, FakeCache())
        self.assertTrue(ok)
        self.assertEqual((vals["version"], vals["detail"]), ("4.0", "inno"))

        with mock.patch.object(winget, "available", return_value=True), \
                mock.patch.object(winget, "show", return_value=None):
            ok, tmpl, vals = test_source(app, {"winget": "Missing.App"}, settings, FakeCache())
        self.assertFalse(ok)
        self.assertEqual(tmpl, "Package {id} was not found in winget.")

        self.assertEqual(settings.overrides, snapshot, "test_source must never mutate settings")


class TranslationTest(unittest.TestCase):
    def test_the_new_note_has_a_persian_entry_with_the_same_placeholders(self):
        fields = lambda t: {name for _, name, _, _ in string.Formatter().parse(t) if name}
        self.assertTrue(detection.FA)
        for english, persian in detection.FA.items():
            self.assertEqual(fields(english), fields(persian), english)


if __name__ == "__main__":
    unittest.main()
