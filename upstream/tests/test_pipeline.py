"""The update pipeline with every external step replaced by a fake: order of steps, cancel, ask, what is compared
with what, and what becomes of the downloaded installer."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

from upstream import i18n, installer, updater
from upstream.context import CancelToken, UpdateContext
from upstream.errors import Cancelled, InstallError, StoppedWaiting
from upstream.exitcodes import Outcome
from upstream.inventory import InstalledApp
from upstream.scanner import AppStatus, Update

DECLINED = "Not installed: you declined a file that wasn't signed by the app's usual publisher."
INSTALLED = types.SimpleNamespace(kind="installed", ok=True, template="Installed {version}",
                                  values={"version": "2.0"}, version="2.0")


def make_status(source="github", sha256=None):
    app = InstalledApp(reg_key=r"HKLM64\X", name="Demo", version="1.0", publisher="Demo Inc", scope="machine", arch="x64")
    upd = Update(source, "2.0", "o/r", download_url="https://example.invalid/demo.exe", file_name="demo.exe",
                 sha256=sha256)
    return AppStatus(app, update=upd)


def asking(action="ask"):
    return mock.Mock(action=action, template="{name} was signed by someone else", values={"name": "Demo"}, detail="Be careful")


def run_direct(test: unittest.TestCase, steps=(0,), signature=("Valid", "Demo Inc"), decision=None, answer=None,
               detect="msi", refuse=None, close=None, ctx=None, verdict=INSTALLED, delete_fails=False, sha256=None,
               evaluate=None):
    """Run one direct update on a real file in a temp folder. `steps` are what installer.install does on each run
    (an exit code, or an exception to raise). Returns what happened: result, calls, path, remember, checks, questions."""
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    path = Path(tmp.name) / "demo.exe"
    path.write_bytes(b"MZ")
    run = types.SimpleNamespace(path=path, calls=[], checks=[], questions=[], snapshots=[], remember=mock.Mock())
    queue = list(steps)

    def install(*a, **k):
        run.calls.append("install")
        step = queue.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step

    def snapshot(app):
        run.calls.append("snapshot")
        run.snapshots.append(object())
        return run.snapshots[-1]

    def check(app, before, outcome, expected, cancel=None):
        run.checks.append((before, outcome, cancel))
        return verdict

    def detect_kind(p, hint=None):
        run.calls.append("detect")
        if isinstance(detect, BaseException):
            raise detect
        return detect

    def close_apps(ctx_, app, progress):
        run.calls.append("close")
        if close is not None:
            raise close

    def ask_fn(question):
        run.questions.append(question)
        return answer

    ctx = ctx or UpdateContext(ask_fn=ask_fn)
    plan = mock.Mock(warnings=[], refuse=refuse, extra_args="")
    patches = [
        mock.patch.object(updater.net, "preflight", lambda c: run.calls.append("preflight")),
        mock.patch.object(updater.net, "download", lambda *a, **k: (run.calls.append("download"), path)[1]),
        mock.patch.object(updater.installer, "signature", lambda p: signature),
        mock.patch.object(updater.installer, "detect", detect_kind),
        mock.patch.object(updater.installer, "install", install),
        mock.patch.object(updater.trust, "evaluate",
                          evaluate or (lambda *a, **k: decision or mock.Mock(action="allow"))),
        mock.patch.object(updater.trust, "remember", run.remember),
        mock.patch.object(updater.inplace, "plan", lambda *a: plan),
        mock.patch.object(updater.running, "close_for_update", close_apps),
        mock.patch.object(updater.verify, "snapshot", snapshot),
        mock.patch.object(updater.verify, "check", check),
        mock.patch.object(updater, "BUSY_WAIT_SECONDS", 0),
    ]
    if delete_fails:
        patches.append(mock.patch.object(Path, "unlink", side_effect=PermissionError("held by the antivirus")))
    with ExitStack() as stack:
        for p in patches:
            stack.enter_context(p)
        if delete_fails:
            stack.enter_context(test.assertLogs("upstream.update", "WARNING"))
        run.result = updater.Updater().run(make_status(sha256=sha256), lambda *a, **k: None, ctx)
    run.ctx = ctx
    return run


class PipelineTest(unittest.TestCase):
    def test_steps_run_in_order(self):
        run = run_direct(self)
        ok, template, values, version = run.result
        self.assertTrue(ok)
        self.assertEqual(run.calls, ["preflight", "download", "detect", "close", "snapshot", "install"])
        self.assertEqual(version, "2.0")

    def test_failed_exit_code_is_reported(self):
        run = run_direct(self, steps=[1603])
        ok, template, values, version = run.result
        self.assertFalse(ok)
        self.assertEqual(values, {"code": 1603})
        self.assertEqual(version, "1.0")

    def test_cancelled_outcome_stops_without_trying_next_source(self):
        status = make_status()
        status.fallbacks = [Update("winget", "2.0", "Demo.Demo")]
        tried = []
        with mock.patch.object(updater.net, "preflight"), \
             mock.patch.object(updater.Updater, "_direct", lambda self, *a: updater.Attempt(Outcome("cancelled", "Cancelled."))), \
             mock.patch.object(updater.Updater, "_winget", lambda self, *a: tried.append("winget")):
            ok, template, values, _ = updater.Updater().run(status, lambda *a, **k: None, UpdateContext())
        self.assertFalse(ok)
        self.assertEqual(tried, [])

    def test_security_and_inplace_refusals_never_fall_back_to_winget(self):
        cases = {
            "trust block": dict(
                signature=("Valid", "Mallory Ltd"),
                decision=mock.Mock(action="block", template="Blocked: {name}", values={"name": "Demo"}),
            ),
            "authenticode hash mismatch": dict(signature=("HashMismatch", "Demo Inc")),
            "inplace refusal": dict(refuse=("Would install a second copy of {name}", {"name": "Demo"})),
        }
        for label, extra in cases.items():
            with self.subTest(label), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "demo.exe"
                path.write_bytes(b"MZ")
                status = make_status()
                status.fallbacks = [Update("winget", "2.0", "Demo.Demo")]
                winget_called = []
                plan = mock.Mock(warnings=[], refuse=extra.get("refuse"), extra_args="")
                decision = extra.get("decision") or mock.Mock(action="allow")
                sig = extra.get("signature", ("Valid", "Demo Inc"))
                with mock.patch.object(updater.net, "preflight"), \
                     mock.patch.object(updater.net, "download", lambda *a, **k: path), \
                     mock.patch.object(updater.installer, "signature", lambda p: sig), \
                     mock.patch.object(updater.installer, "detect", lambda p, h=None: "msi"), \
                     mock.patch.object(updater.trust, "evaluate", lambda *a, **k: decision), \
                     mock.patch.object(updater.inplace, "plan", lambda *a: plan), \
                     mock.patch.object(updater.Updater, "_winget", lambda *a: winget_called.append("winget")):
                    ok, _, _, _ = updater.Updater().run(status, lambda *a, **k: None, UpdateContext())
                self.assertFalse(ok)
                self.assertEqual(winget_called, [], label)

    def test_download_hash_mismatch_and_disk_full_never_fall_back_to_winget(self):
        for err in (
            updater.net.HashMismatchError("The download's SHA-256 doesn't match the hash GitHub published; nothing was installed."),
            updater.net.DiskFullError("Not enough free disk space to download this update."),
        ):
            with self.subTest(type(err).__name__):
                status = make_status()
                status.fallbacks = [Update("winget", "2.0", "Demo.Demo")]
                winget_called = []
                with mock.patch.object(updater.net, "preflight"), \
                     mock.patch.object(updater.net, "download", side_effect=err), \
                     mock.patch.object(updater.Updater, "_winget", lambda *a: winget_called.append("winget")):
                    ok, template, _, _ = updater.Updater().run(status, lambda *a, **k: None, UpdateContext())
                self.assertFalse(ok)
                self.assertEqual(template, err.template)
                self.assertEqual(winget_called, [])

    def test_toctou_file_swap_before_install_is_caught_and_never_falls_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.exe"
            path.write_bytes(b"MZ-original")
            status = make_status()
            status.fallbacks = [Update("winget", "2.0", "Demo.Demo")]
            installed, winget_called = [], []

            def tamper_during_close(ctx, app, progress):
                path.write_bytes(b"MZ-swapped-payload")

            plan = mock.Mock(warnings=[], refuse=None, extra_args="")
            with mock.patch.object(updater.net, "preflight"), \
                 mock.patch.object(updater.net, "download", lambda *a, **k: path), \
                 mock.patch.object(updater.installer, "signature", lambda p: ("Valid", "Demo Inc")), \
                 mock.patch.object(updater.installer, "detect", lambda p, h=None: "msi"), \
                 mock.patch.object(updater.trust, "evaluate", lambda *a, **k: mock.Mock(action="allow")), \
                 mock.patch.object(updater.inplace, "plan", lambda *a: plan), \
                 mock.patch.object(updater.running, "close_for_update", tamper_during_close), \
                 mock.patch.object(updater.installer, "install", lambda *a, **k: installed.append(1) or 0), \
                 mock.patch.object(updater.Updater, "_winget", lambda *a: winget_called.append("winget")):
                ok, template, _, _ = updater.Updater().run(status, lambda *a, **k: None, UpdateContext())
            self.assertFalse(ok)
            self.assertEqual(template, "The installer file changed after verification; nothing was installed.")
            self.assertEqual(installed, [])
            self.assertEqual(winget_called, [])

    def test_direct_install_passes_timeout_from_ctx_settings(self):
        seen = []

        def fake_install(*a, **k):
            seen.append(k.get("timeout_min"))
            return 0

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "demo.exe"
            path.write_bytes(b"MZ")
            plan = mock.Mock(warnings=[], refuse=None, extra_args="")
            with mock.patch.object(updater.net, "preflight"), \
                 mock.patch.object(updater.net, "download", lambda *a, **k: path), \
                 mock.patch.object(updater.installer, "signature", lambda p: ("Valid", "Demo Inc")), \
                 mock.patch.object(updater.installer, "detect", lambda p, h=None: "msi"), \
                 mock.patch.object(updater.trust, "evaluate", lambda *a, **k: mock.Mock(action="allow")), \
                 mock.patch.object(updater.inplace, "plan", lambda *a: plan), \
                 mock.patch.object(updater.running, "close_for_update"), \
                 mock.patch.object(updater.verify, "snapshot", lambda app: object()), \
                 mock.patch.object(updater.verify, "check", lambda *a, **k: INSTALLED), \
                 mock.patch.object(updater.trust, "remember"), \
                 mock.patch.object(updater.installer, "install", fake_install):
                updater.Updater().run(make_status(), lambda *a, **k: None, UpdateContext({"install_timeout_min": 17}))
        self.assertEqual(seen, [17])

    def test_direct_download_reports_bytes_and_speed_progress(self):
        events = []

        def fake_download(url, name, on_progress, sha, cancel=None, expected_size=0):
            on_progress(512 * 1024, 1024 * 1024, speed_bps=2 * 1024 * 1024)
            raise Cancelled("Cancelled.")

        with mock.patch.object(updater.net, "preflight"), \
             mock.patch.object(updater.net, "download", fake_download):
            updater.Updater().run(make_status(), lambda tmpl, pct, **v: events.append((tmpl, pct, v)), UpdateContext())
        self.assertEqual(events[-1][0], "Downloading · {done} / {total} · {speed}")
        self.assertEqual(events[-1][1], 50)
        self.assertEqual(events[-1][2]["done_bytes"], 512 * 1024)
        self.assertEqual(events[-1][2]["total_bytes"], 1024 * 1024)
        self.assertEqual(events[-1][2]["speed_bps"], 2 * 1024 * 1024)


class UnattendedTest(unittest.TestCase):
    """UpdateContext(auto=True): an update nobody is watching must never open a window or wait for an answer."""

    def test_an_installer_with_no_silent_mode_is_not_run(self):
        run = run_direct(self, detect="exe", ctx=UpdateContext(auto=True))
        ok, template, values, version = run.result
        self.assertFalse(ok)
        self.assertEqual(version, "1.0")
        self.assertEqual(template, "{name} has an installer with no silent mode, so it can't be updated unattended. "
                                   "Update it yourself from the list.")
        self.assertEqual(values, {"name": "Demo"})
        self.assertEqual(run.calls, ["preflight", "download", "detect"])    # nothing closed, snapshotted or run
        self.assertFalse(run.path.exists(), "the downloaded installer is deleted")

    def test_the_same_installer_runs_for_a_manual_update(self):
        run = run_direct(self, detect="exe", ctx=UpdateContext())
        self.assertTrue(run.result[0])
        self.assertEqual(run.calls[-1], "install")

    def test_every_installer_with_a_silent_mode_runs_unattended(self):
        for kind in ("msi", "msix", "inno", "nullsoft", "burn", "installshield", "advancedinstaller", "squirrel"):
            with self.subTest(kind):
                run = run_direct(self, detect=kind, ctx=UpdateContext(auto=True))
                self.assertTrue(run.result[0])
                self.assertEqual(run.calls[-1], "install")

    def test_the_next_source_is_tried_when_the_installer_has_no_silent_mode(self):
        status = make_status()
        status.fallbacks = [Update("winget", "2.0", "Demo.Demo")]
        tried = []

        def direct(self, app, upd, progress, ctx):
            tried.append("direct")
            raise InstallError("{name} has an installer with no silent mode, so it can't be updated unattended. "
                               "Update it yourself from the list.", name=app.name)

        def winget_run(self, app, upd, progress, ctx):
            tried.append("winget")
            return updater.Attempt(Outcome("ok"))

        with mock.patch.object(updater.net, "preflight"), \
                mock.patch.object(updater.Updater, "_direct", direct), \
                mock.patch.object(updater.Updater, "_winget", winget_run), \
                mock.patch.object(updater.verify, "check", lambda *a, **k: INSTALLED):
            ok, _, _, _ = updater.Updater().run(status, lambda *a, **k: None, UpdateContext(auto=True))
        self.assertEqual((ok, tried), (True, ["direct", "winget"]))

    def test_trust_is_told_when_nothing_vouches_for_an_unattended_file(self):
        cases = [("unattended, no checksum", UpdateContext(auto=True), None, True),
                 ("unattended, with a checksum", UpdateContext(auto=True), "ab" * 32, False),
                 ("manual, no checksum", UpdateContext(), None, False),
                 ("manual, with a checksum", UpdateContext(), "ab" * 32, False)]
        for label, ctx, sha, expected in cases:
            with self.subTest(label):
                seen = []

                def evaluate(*a, **k):
                    seen.append(k)
                    return mock.Mock(action="allow")

                run_direct(self, ctx=ctx, sha256=sha, evaluate=evaluate)
                self.assertEqual(seen, [{"require_baseline": expected}])

    def test_a_blocked_unattended_file_is_not_installed(self):
        block = mock.Mock(action="block", template="Not updated automatically: {name}", values={"name": "Demo"})
        run = run_direct(self, ctx=UpdateContext(auto=True), decision=block)
        self.assertEqual((run.result[0], run.result[1]), (False, "Not updated automatically: {name}"))
        self.assertNotIn("install", run.calls)


class WingetTimeoutTest(unittest.TestCase):
    """winget gets the same install_timeout_min as an installer run (0 = no limit)."""

    def run_winget(self, settings, mode="upgrade", version="2.0"):
        status = AppStatus(make_status().app, update=Update("winget", version, "Demo.Demo", winget_mode=mode))
        seen = []

        def fake_winget(origin, mode, on_progress, on_line, **kwargs):
            seen.append(kwargs)
            return 0, ""

        with mock.patch.object(updater.net, "preflight"), \
                mock.patch.object(updater.running, "close_for_update", lambda *a: None), \
                mock.patch.object(updater.verify, "snapshot", lambda app: object()), \
                mock.patch.object(updater.winget, "update", fake_winget), \
                mock.patch.object(updater.verify, "check", lambda *a, **k: INSTALLED):
            updater.Updater().run(status, lambda *a, **k: None, UpdateContext(settings))
        (kwargs,) = seen
        return kwargs["timeout_min"]

    def test_the_setting_is_passed_on(self):
        self.assertEqual(self.run_winget({"install_timeout_min": 45}), 45)
        self.assertEqual(self.run_winget({"install_timeout_min": "12"}), 12)

    def test_zero_means_no_limit(self):
        self.assertEqual(self.run_winget({"install_timeout_min": 0}), 0)
        self.assertEqual(self.run_winget({"install_timeout_min": -5}), 0)

    def test_a_missing_or_broken_setting_means_the_default(self):
        self.assertEqual(self.run_winget(None), installer.DEFAULT_TIMEOUT_MIN)
        self.assertEqual(self.run_winget({}), installer.DEFAULT_TIMEOUT_MIN)
        self.assertEqual(self.run_winget({"install_timeout_min": "soon"}), installer.DEFAULT_TIMEOUT_MIN)

    def test_a_rollback_and_a_first_install_get_it_too(self):
        self.assertEqual(self.run_winget({"install_timeout_min": 7}, mode="rollback", version="1.5"), 7)
        self.assertEqual(self.run_winget({"install_timeout_min": 7}, mode="install"), 7)

    def test_a_timeout_ends_the_run_like_a_cancelled_wait(self):
        status = AppStatus(make_status().app, update=Update("winget", "2.0", "Demo.Demo"))
        error = StoppedWaiting("The installer was still running after {minutes} minutes, so Upstream stopped waiting "
                               "for it. It may still be running.", minutes="30")
        with mock.patch.object(updater.net, "preflight"), \
                mock.patch.object(updater.running, "close_for_update", lambda *a: None), \
                mock.patch.object(updater.verify, "snapshot", lambda app: object()), \
                mock.patch.object(updater.winget, "update", side_effect=error):
            ok, template, values, version = updater.Updater().run(status, lambda *a, **k: None, UpdateContext())
        self.assertEqual((ok, template, values, version), (False, error.template, {"minutes": "30"}, "1.0"))


class SnapshotTest(unittest.TestCase):
    """verify.snapshot is the baseline verify.check compares with, so it must be taken as late as possible."""

    def test_taken_right_before_the_installer_not_before_the_download_and_the_questions(self):
        run = run_direct(self, decision=asking(), answer=True)
        self.assertEqual(run.calls[-2:], ["snapshot", "install"])
        self.assertEqual(run.calls.count("snapshot"), 1)
        before, outcome, cancel = run.checks[0]
        self.assertIs(before, run.snapshots[0])
        self.assertIs(cancel, run.ctx.cancel)

    def test_taken_again_for_every_run_after_a_busy_wait(self):
        run = run_direct(self, steps=[1618, 1618, 0])
        self.assertEqual(run.calls[-6:], ["snapshot", "install"] * 3)
        self.assertEqual(len(run.snapshots), 3)
        self.assertIs(run.checks[0][0], run.snapshots[-1])

    def test_winget_takes_it_right_before_winget_runs(self):
        status = AppStatus(make_status().app, update=Update("winget", "2.0", "Demo.Demo"))
        calls = []
        snapshot = object()
        checked = []

        def fake_winget(origin, mode, on_progress, on_line, **kwargs):
            calls.append("winget")
            return 0, ""

        with mock.patch.object(updater.net, "preflight"), \
             mock.patch.object(updater.running, "close_for_update", lambda *a: calls.append("close")), \
             mock.patch.object(updater.verify, "snapshot", lambda app: (calls.append("snapshot"), snapshot)[1]), \
             mock.patch.object(updater.winget, "update", fake_winget), \
             mock.patch.object(updater.verify, "check",
                               lambda app, before, outcome, expected, cancel=None: (checked.append(before), INSTALLED)[1]):
            ok, _, _, _ = updater.Updater().run(status, lambda *a, **k: None, UpdateContext())
        self.assertTrue(ok)
        self.assertEqual(calls, ["close", "snapshot", "winget"])
        self.assertEqual(checked, [snapshot])


class RollbackTest(unittest.TestCase):
    def test_winget_is_told_the_version_and_verify_that_it_is_a_rollback(self):
        status = AppStatus(make_status().app, update=Update("winget", "1.5", "Demo.Demo", winget_mode="rollback"))
        seen = {}

        def fake_winget(origin, mode, on_progress, on_line, **kwargs):
            seen["winget"] = (mode, kwargs.get("version"))
            return 0, ""

        def fake_check(app, before, outcome, expected, cancel=None, **extra):
            seen["check"] = extra
            return INSTALLED

        with mock.patch.object(updater.net, "preflight"),              mock.patch.object(updater.running, "close_for_update", lambda *a: None),              mock.patch.object(updater.verify, "snapshot", lambda app: object()),              mock.patch.object(updater.winget, "update", fake_winget),              mock.patch.object(updater.verify, "check", fake_check):
            ok, _, _, _ = updater.Updater().run(status, lambda *a, **k: None, UpdateContext())
        self.assertTrue(ok)
        self.assertEqual(seen["winget"], ("rollback", "1.5"))
        self.assertEqual(seen["check"], {"downgrade_to": "1.5"})

    def test_an_ordinary_upgrade_sends_neither(self):
        status = AppStatus(make_status().app, update=Update("winget", "2.0", "Demo.Demo"))
        seen = {}

        def fake_winget(origin, mode, on_progress, on_line, **kwargs):
            seen["version"] = kwargs.get("version", "absent")
            return 0, ""

        with mock.patch.object(updater.net, "preflight"),              mock.patch.object(updater.running, "close_for_update", lambda *a: None),              mock.patch.object(updater.verify, "snapshot", lambda app: object()),              mock.patch.object(updater.winget, "update", fake_winget),              mock.patch.object(updater.verify, "check", lambda app, before, outcome, expected, cancel=None: INSTALLED):
            updater.Updater().run(status, lambda *a, **k: None, UpdateContext())
        self.assertIsNone(seen["version"])


class DownloadedFileTest(unittest.TestCase):
    """The installer is deleted once its source is finished, whatever happened, unless it may still be running."""

    def assertDeleted(self, run, message=""):
        self.assertFalse(run.path.exists(), message or "the downloaded installer was left behind")

    def test_deleted_after_success(self):
        self.assertDeleted(run_direct(self))

    def test_deleted_after_every_outcome_that_is_not_a_success(self):
        cases = {
            "failed": [1603], "needs_admin": [740], "disk_full": [112], "already_installed": [1638],
            "cancelled": [1602], "busy for good": [1618] * (updater.BUSY_RETRIES + 1),
        }
        for name, steps in cases.items():
            with self.subTest(name):
                run = run_direct(self, steps=steps, verdict=types.SimpleNamespace(
                    kind="unchanged", ok=False, template="Still {version}", values={"version": "1.0"}, version="1.0"))
                self.assertFalse(run.result[0])
                self.assertDeleted(run)

    def test_deleted_when_uac_was_declined(self):
        run = run_direct(self, steps=[Cancelled("Administrator permission (UAC) was declined.")])
        self.assertEqual((run.result[0], run.result[1]), (False, "Administrator permission (UAC) was declined."))
        self.assertDeleted(run)

    def test_deleted_when_the_file_is_not_an_installer(self):
        run = run_direct(self, detect=InstallError("The downloaded file is not a Windows installer."))
        self.assertEqual(run.result[1], "The downloaded file is not a Windows installer.")
        self.assertNotIn("install", run.calls)
        self.assertDeleted(run)

    def test_deleted_when_the_signature_is_broken_blocked_declined_or_the_plan_refuses(self):
        cases = {
            "tampered": dict(signature=("HashMismatch", "Demo Inc")),
            "blocked": dict(decision=mock.Mock(action="block", template="Blocked: {name}", values={"name": "Demo"})),
            "declined": dict(decision=asking(), answer=False),
            "refused": dict(refuse=("Would install a second copy of {name}", {"name": "Demo"})),
            "app still open": dict(close=Cancelled("Update cancelled: {name} is still running.", name="Demo")),
        }
        for name, extra in cases.items():
            with self.subTest(name):
                run = run_direct(self, **extra)
                self.assertFalse(run.result[0])
                self.assertNotIn("install", run.calls)
                self.assertDeleted(run)

    def test_kept_when_upstream_stopped_waiting_for_an_installer_that_may_still_be_running(self):
        for error in (StoppedWaiting("Stopped waiting for the installer. It may still be running."),
                      StoppedWaiting("The installer was still running after {minutes} minutes, so Upstream stopped "
                                     "waiting for it. It may still be running.", minutes="30")):
            with self.subTest(error.template):
                run = run_direct(self, steps=[error])
                self.assertEqual((run.result[0], run.result[1]), (False, error.template))
                self.assertTrue(run.path.exists())

    def test_stopping_the_wait_is_a_cancellation_from_the_installer_module_too(self):
        self.assertTrue(issubclass(StoppedWaiting, Cancelled))
        self.assertIs(installer.StoppedWaiting, StoppedWaiting)

    def test_a_file_that_cannot_be_deleted_does_not_turn_success_into_failure(self):
        run = run_direct(self, delete_fails=True)
        self.assertEqual((run.result[0], run.result[3]), (True, "2.0"))

    def test_a_file_that_cannot_be_deleted_does_not_hide_a_declined_question(self):
        run = run_direct(self, decision=asking(), answer=False, delete_fails=True)
        self.assertEqual((run.result[0], run.result[1]), (False, DECLINED))

    def test_discard_swallows_and_logs_os_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "a.exe"
            updater._discard(path)                       # nothing there
            path.write_bytes(b"MZ")
            updater._discard(path)
            self.assertFalse(path.exists())
            with mock.patch.object(Path, "unlink", side_effect=PermissionError("in use")), \
                 self.assertLogs("upstream.update", "WARNING"):
                updater._discard(path)


class PublisherTest(unittest.TestCase):
    def test_the_declined_question_says_which_files_it_is_about(self):
        run = run_direct(self, decision=asking(), answer=False)
        self.assertEqual((run.result[0], run.result[1]), (False, DECLINED))
        self.assertIn(DECLINED, i18n.FA)
        self.assertEqual(len(run.questions), 1)
        run.remember.assert_not_called()

    def test_remember_is_told_what_the_user_approved(self):
        for name, extra, approved in (("asked and said yes", dict(decision=asking(), answer=True), True),
                                      ("not asked", {}, False)):
            with self.subTest(name):
                run = run_direct(self, **extra)
                self.assertTrue(run.result[0])
                run.remember.assert_called_once()
                self.assertEqual(run.remember.call_args.args[1:], (make_status().app, "Demo Inc", "Valid"))
                self.assertEqual(run.remember.call_args.kwargs, {"approved": approved})

    def test_a_signature_that_is_not_valid_is_still_passed_on_for_trust_to_judge(self):
        run = run_direct(self, signature=("NotTrusted", "Demo Inc"), decision=asking(), answer=True)
        self.assertEqual(run.remember.call_args.args[3], "NotTrusted")
        self.assertEqual(run.remember.call_args.kwargs, {"approved": True})

    def test_an_unsigned_file_has_no_publisher_to_remember(self):
        run = run_direct(self, signature=("NotSigned", ""))
        self.assertTrue(run.result[0])
        run.remember.assert_not_called()

    def test_nothing_is_remembered_when_the_install_did_not_happen(self):
        run = run_direct(self, steps=[1638])           # "another version is already installed", registry shows 2.0
        self.assertTrue(run.result[0])
        run.remember.assert_not_called()


class StoppingTheWaitTest(unittest.TestCase):
    def test_cancelling_and_the_time_limit_raise_stopped_waiting(self):
        token = CancelToken()
        token.cancel()
        with self.assertRaises(StoppedWaiting) as raised:
            installer._wait_for(lambda seconds: False, token)
        self.assertEqual(raised.exception.template, "Stopped waiting for the installer. It may still be running.")
        with self.assertRaises(StoppedWaiting) as raised:
            installer._wait_for(lambda seconds: time.sleep(seconds) or False, None, 0.0001)
        self.assertIn("{minutes}", raised.exception.template)

    def test_a_declined_uac_prompt_is_a_plain_cancellation_so_its_file_is_deleted(self):
        shell32 = mock.Mock(ShellExecuteExW=mock.Mock(return_value=False))
        with mock.patch.object(installer, "_shell32", shell32), \
             mock.patch.object(installer.ctypes, "get_last_error", return_value=1223):
            with self.assertRaises(Cancelled) as raised:
                installer._shell_run("setup.exe", "/S")
        self.assertNotIsInstance(raised.exception, StoppedWaiting)


class SystemToolTest(unittest.TestCase):
    def test_powershell_and_msiexec_are_started_by_full_path(self):
        system32 = Path(os.environ["SystemRoot"], "System32")
        self.assertEqual(Path(installer._system_tool("msiexec.exe")), system32 / "msiexec.exe")
        self.assertEqual(Path(installer._system_tool("powershell.exe", "WindowsPowerShell", "v1.0")),
                         system32 / "WindowsPowerShell" / "v1.0" / "powershell.exe")
        with mock.patch.object(installer, "_shell_run", return_value=0) as run:
            installer.install(Path("setup.msi"), "msi", "machine")
        self.assertEqual(Path(run.call_args.args[0]), system32 / "msiexec.exe")
        self.assertTrue(run.call_args.args[1].startswith('/i "setup.msi"'))

    def test_the_bare_name_is_the_fallback_when_the_file_is_missing(self):
        with tempfile.TemporaryDirectory() as empty, mock.patch.dict(os.environ, {"SystemRoot": empty}):
            self.assertEqual(installer._system_tool("msiexec.exe"), "msiexec.exe")
            self.assertEqual(installer._system_tool("powershell.exe", "WindowsPowerShell", "v1.0"), "powershell.exe")

    def test_other_installers_run_by_their_own_path_and_the_uninstaller_call_keeps_its_shape(self):
        with mock.patch.object(installer, "_shell_run", return_value=0) as run:
            installer.install(Path(r"C:\temp\setup.exe"), "nullsoft", "machine")
        self.assertEqual(run.call_args.args, (r"C:\temp\setup.exe", "/S"))


class PathHandlingTest(unittest.TestCase):
    """The file's path travels in an environment variable, never in the PowerShell text."""

    @classmethod
    def setUpClass(cls):
        system32 = Path(os.environ["SystemRoot"], "System32")
        cls.signed = next((c for c in (system32 / "notepad.exe", system32 / "cmd.exe", Path(sys.executable))
                           if c.is_file() and installer.signature(c)[0] == "Valid"), None)

    def copy_into(self, folder_name: str) -> Path:
        if self.signed is None:
            self.skipTest("no signed executable to copy")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        folder = Path(tmp.name) / folder_name
        folder.mkdir()
        return Path(shutil.copy2(self.signed, folder / "setup.exe"))

    def test_folders_with_quote_characters_are_read_properly(self):
        for name in ("O\u2019Neil", "O'Neil", "a [1] & b $x %1"):
            with self.subTest(name):
                self.assertEqual(installer.signature(self.copy_into(name))[0], "Valid")

    def test_a_crafted_folder_name_cannot_run_a_command(self):
        marker = "injected.txt"
        crafted = f"\u2019; Set-Content {marker} x; \u2018"
        path = self.copy_into(crafted)
        here = Path.cwd()
        with tempfile.TemporaryDirectory() as cwd:
            os.chdir(cwd)                                   # the injected command would write its file here
            try:
                installer.signature(path)
                self.assertFalse(Path(cwd, marker).exists())
            finally:
                os.chdir(here)

    def test_signature_keeps_the_path_out_of_the_command_text(self):
        path = Path("C:/temp/O\u2019Neil/setup.exe")
        done = subprocess.CompletedProcess([], 0, stdout="Valid|CN=Demo Inc, O=Demo\n", stderr="")
        with mock.patch.object(installer.subprocess, "run", return_value=done) as run:
            self.assertEqual(installer.signature(path), ("Valid", "Demo Inc"))
        command = run.call_args.args[0]
        self.assertNotIn(str(path), " ".join(command))
        self.assertIn("$env:UPSTREAM_PATH", command[-1])
        self.assertEqual(run.call_args.kwargs["env"]["UPSTREAM_PATH"], str(path))
        self.assertEqual(Path(command[0]).name.lower(), "powershell.exe")
        self.assertTrue(Path(command[0]).is_absolute())

    def test_add_appx_reads_utf8_and_keeps_the_path_out_of_the_command_text(self):
        path = Path("C:/temp/O\u2019Neil/app.msix")
        proc = mock.Mock(returncode=1)
        proc.stderr.read.return_value = "Deployment failed with HRESULT: 0x80073CF0\nNOTE: more\n"
        with mock.patch.object(installer.subprocess, "Popen", return_value=proc) as popen:
            with self.assertRaises(InstallError) as raised:
                installer._add_appx(path, None, None)
        command, kwargs = popen.call_args.args[0], popen.call_args.kwargs
        self.assertNotIn(str(path), " ".join(command))
        self.assertIn("[Console]::OutputEncoding = [Text.Encoding]::UTF8", command[-1])
        self.assertIn("$env:UPSTREAM_PATH", command[-1])
        self.assertEqual(kwargs["env"]["UPSTREAM_PATH"], str(path))
        self.assertEqual((kwargs["encoding"], kwargs["errors"]), ("utf-8", "replace"))
        self.assertEqual(raised.exception.values, {"error": "Deployment failed with HRESULT: 0x80073CF0"})

    def test_add_appx_without_error_text_still_reports_the_failure(self):
        proc = mock.Mock(returncode=1)
        proc.stderr.read.return_value = None
        with mock.patch.object(installer.subprocess, "Popen", return_value=proc):
            with self.assertRaises(InstallError) as raised:
                installer._add_appx(Path("app.msix"), None, None)
        self.assertEqual(raised.exception.template, "Couldn't install the MSIX package.")

    def test_add_appx_drains_large_stderr_without_deadlocking(self):
        code = "import sys; sys.stderr.write('E' * 65536 + '\\n'); sys.exit(1)"
        real_popen = subprocess.Popen

        def fake_popen(cmd, **kwargs):
            return real_popen([sys.executable, "-c", code], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8", errors="replace")

        with mock.patch.object(installer.subprocess, "Popen", fake_popen):
            with self.assertRaises(InstallError) as raised:
                installer._add_appx(Path("app.msix"), None, 10)
        self.assertEqual(len(raised.exception.values["error"]), 65536)


class InstallerHardeningTest(unittest.TestCase):
    def test_common_name_anchors_cn_attribute(self):
        self.assertEqual(installer.common_name("OU=FakeCN=Evil, CN=Real Corp, O=Real"), "Real Corp")
        self.assertEqual(installer.common_name('CN="Dropbox, Inc.", O=Dropbox'), "Dropbox, Inc.")
        self.assertEqual(installer.common_name("C=US,CN=Compact"), "Compact")

    def test_detect_validates_magic_bytes_and_blocks_exe_to_msi_msix_coercion(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fake_msi = root / "bad.msi"
            fake_msi.write_bytes(b"<html>not an msi</html>")
            with self.assertRaises(InstallError):
                installer.detect(fake_msi)

            good_msi = root / "good.msi"
            good_msi.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 32)
            self.assertEqual(installer.detect(good_msi), "msi")

            fake_msix = root / "bad.msix"
            fake_msix.write_bytes(b"<html>not a zip</html>")
            with self.assertRaises(InstallError):
                installer.detect(fake_msix)

            good_msix = root / "good.msix"
            good_msix.write_bytes(b"PK\x03\x04" + b"\0" * 32)
            self.assertEqual(installer.detect(good_msix), "msix")

            plain_exe = root / "setup.exe"
            plain_exe.write_bytes(b"MZ" + b"\0" * 64)
            for bad_hint in ("msi", "wix", "msix", "appx"):
                self.assertEqual(installer.detect(plain_exe, bad_hint), "exe", bad_hint)
            self.assertEqual(installer.detect(plain_exe, "inno"), "inno")

    def test_shell_run_sets_flag_no_ui_and_initializes_com(self):
        seen_mask = []

        def fake_exec(ptr):
            seen_mask.append(ptr._obj.fMask)
            return False

        shell32 = mock.Mock(ShellExecuteExW=fake_exec)
        ole32 = mock.Mock(CoInitializeEx=mock.Mock(return_value=0), CoUninitialize=mock.Mock())
        with mock.patch.object(installer, "_shell32", shell32), \
             mock.patch.object(installer, "_ole32", ole32), \
             mock.patch.object(installer.ctypes, "get_last_error", return_value=1223):
            with self.assertRaises(Cancelled):
                installer._shell_run("setup.exe", "/S")
        self.assertTrue(seen_mask[0] & installer._SEE_MASK_FLAG_NO_UI)
        ole32.CoInitializeEx.assert_called_once_with(None, 2)
        ole32.CoUninitialize.assert_called_once()

    def test_native_signature_verifies_valid_and_tampered_pe(self):
        py_exe = Path(sys.executable)
        status, signer = installer._native_signature(py_exe) or ("", "")
        if status != "Valid":
            self.skipTest("python.exe does not have a valid embedded Authenticode signature")
        self.assertTrue(signer)
        with tempfile.TemporaryDirectory() as tmp:
            tampered = Path(tmp) / "tampered.exe"
            data = bytearray(py_exe.read_bytes())
            data[len(data) // 2] ^= 0xFF
            tampered.write_bytes(data)
            self.assertEqual(installer._native_signature(tampered)[0], "HashMismatch")


if __name__ == "__main__":
    unittest.main()
