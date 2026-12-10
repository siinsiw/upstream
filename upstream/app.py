from __future__ import annotations

import ctypes
import json
import logging
import math
import os
import sys
import threading
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from . import __version__, cleanup, history, installer, net, stability
from .background import Background
from .config import Cache, Settings, migrate_legacy, setup_logging
from .i18n import LANGUAGES
from .ui.crash import CrashReportDialog
from .ui.locale import apply_language
from .ui.theme import THEMES, app_icon, apply_theme
from .ui.window import TABS, MainWindow

log = logging.getLogger("upstream.app")

CRASH_REPORT_DELAY_MS = 400
HOUSEKEEPING_DELAY_MS = 5000
BACKUP_PURGE_DELAY_MS = 8000


@dataclass(frozen=True)
class Launch:
    """The command-line arguments Upstream itself understands."""
    minimized: bool = False     # --minimized: no window at start (the Windows start-up entry)
    elevated: bool = False      # --elevated: relaunched with administrator rights (elevation.relaunch_elevated)
    wait_pid: int = 0           # --wait-pid <pid>: let that process exit before taking over
    check_json: bool = False    # --check-json: headless scan, print JSON summary to stdout and exit 0


def parse_launch(argv: list[str]) -> Launch:
    """Anything else (Qt's own options) is left to Qt. Never raises: a bad value is ignored."""
    minimized = elevated = check_json = False
    wait_pid = 0
    args = iter(argv)
    for arg in args:
        if arg == "--minimized":
            minimized = True
        elif arg == "--elevated":
            elevated = True
        elif arg == "--check-json":
            check_json = True
        elif arg == "--wait-pid" or arg.startswith("--wait-pid="):
            value = arg.partition("=")[2] if "=" in arg else next(args, "")
            wait_pid = int(value) if value.isascii() and value.isdigit() else 0
    return Launch(minimized, elevated, wait_pid, check_json)


def _clean_settings(settings: Settings):
    """A hand-edited or older settings file must not break startup or leave
    the settings dialog with nothing selected."""
    theme = settings.get("theme")
    if not (isinstance(theme, str) and (theme == "system" or theme in THEMES)):
        settings.set("theme", "system")
    language = settings.get("language")
    if not (isinstance(language, str) and language in LANGUAGES):
        settings.set("language", "en")
    for key, allowed in (("publisher_policy", ("ask", "block", "off")),
                         ("close_apps_policy", ("ask", "auto", "never")),
                         ("metered_policy", ("ask", "skip", "ignore")),
                         ("battery_policy", ("ask", "skip", "ignore"))):
        value = settings.get(key)
        if not (isinstance(value, str) and value in allowed):
            settings.set(key, "ask")
    proxy = settings.get("proxy")
    if not (isinstance(proxy, dict) and isinstance(proxy.get("mode"), str)
            and proxy.get("mode") in ("system", "none", "custom")
            and isinstance(proxy.get("url", ""), str)):
        settings.set("proxy", {"mode": "system", "url": ""})
    timeout = settings.get("install_timeout_min")
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout < 0:
        settings.set("install_timeout_min", 30)
    for key, default in (("cleanup_backup_days", 30), ("check_interval_hours", 0), ("hold_new_releases_hours", 0)):
        value = settings.get(key)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            settings.set(key, default)
    for key, kind in (("overrides", dict), ("ignored", list), ("skipped", dict),
                      ("signers", dict), ("signers_approved", dict), ("pins", dict), ("auto_update", list)):
        if not isinstance(settings.get(key), kind):
            settings.set(key, kind())
    last_tab = settings.get("last_tab")
    if not (isinstance(last_tab, str) and last_tab in TABS):
        settings.set("last_tab", "updates")


def _show_window(window: MainWindow, settings: Settings, launch: Launch) -> None:
    if not launch.minimized:
        window.show()
    else:
        bg = getattr(window, "background", None)
        has_tray = bool(bg.has_tray) if bg is not None else bool(settings.get("tray_enabled"))
        if not has_tray:
            window.showMinimized()      # with no tray icon nothing else would show that Upstream is running


def _show_crash_report(window: MainWindow) -> None:
    """The report of an earlier crash, once the window is up. A hidden or minimised window (a start-up launch that lives
    in the tray or taskbar) leaves it for when the user actually opens the window."""
    try:
        path = stability.pending_crash_report()
        if path is None or not window.isVisible() or window.isMinimized():
            return
        CrashReportDialog(path, window).exec()
        stability.mark_reported(path)
    except Exception:
        log.exception("Could not show the crash report")


class _CrashReportWatcher(QObject):
    """Shows a pending crash report once a tray/minimized start is later revealed to the user."""

    def __init__(self, window):
        super().__init__(window if isinstance(window, QObject) else None)
        self.window = window
        self._scheduled = False
        if isinstance(window, QObject):
            window.installEventFilter(self)

    def eventFilter(self, watched, event):
        if watched is self.window and event.type() in (QEvent.Type.Show, QEvent.Type.WindowStateChange):
            if self.window.isVisible() and not self.window.isMinimized() and not self._scheduled:
                if stability.pending_crash_report() is None:
                    self.window.removeEventFilter(self)
                else:
                    self._scheduled = True
                    QTimer.singleShot(CRASH_REPORT_DELAY_MS, self._trigger)
        return False

    def _trigger(self):
        self._scheduled = False
        if not self.window.isVisible() or self.window.isMinimized():
            return
        _show_crash_report(self.window)
        if stability.pending_crash_report() is None:
            self.window.removeEventFilter(self)


def _run_check_json(out=None) -> int:
    """Headless update scan: print JSON summary to stdout and exit 0 (no Qt window needed)."""
    from .scanner import Scanner
    migrate_legacy()
    settings = Settings()
    _clean_settings(settings)
    net.configure(settings)
    statuses = Scanner(settings, Cache()).scan()
    updates = [
        {
            "name": s.app.name,
            "installed": s.app.version,
            "latest": s.update.version,
            "source": s.update.source,
            "origin": s.update.origin,
            "winget_id": s.winget_id,
            "repo": s.repo,
            "size": s.update.size,
            "page_url": s.update.page_url,
        }
        for s in statuses if s.update
    ]
    payload = {
        "upstream_version": __version__,
        "checked": len(statuses),
        "updates_count": len(updates),
        "updates": updates,
    }
    stream = sys.stdout if out is None else out
    stream.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    stream.flush()
    return 0


def _start_housekeeping() -> None:
    threading.Thread(target=stability.housekeeping, name="housekeeping", daemon=True).start()


def _purge_old_backups(settings: Settings) -> None:
    """Delete leftover-cleanup backups past `cleanup_backup_days`, off the UI thread; never raises."""
    def work():
        days = settings.get("cleanup_backup_days", 30)
        try:
            if isinstance(days, int) and not isinstance(days, bool):
                removed = cleanup.purge_old(days)
                if removed:
                    log.info("Deleted %d cleanup backup(s) older than %d days", removed, days)
        except Exception:
            log.exception("Could not delete old cleanup backups")

    threading.Thread(target=work, name="backup-purge", daemon=True).start()


def main() -> int:
    launch = parse_launch(sys.argv[1:])
    setup_logging()
    if launch.check_json:
        log.info("Upstream %s running headless --check-json (pid %d)", __version__, os.getpid())
        return _run_check_json()
    log.info("Upstream %s starting (pid %d%s%s)", __version__, os.getpid(),
             ", minimized" if launch.minimized else "", ", elevated" if launch.elevated else "")

    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    try:
        # Own taskbar group and icon instead of python.exe's.
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Upstream.Updater")
    except (AttributeError, OSError):
        pass

    app = QApplication(sys.argv)
    window: MainWindow | None = None

    def activate():
        if window is not None:
            window.show_and_raise()

    # An elevated relaunch waits for the instance that started it instead of handing over to it.
    if launch.wait_pid and not stability.wait_for_exit(launch.wait_pid):
        log.warning("Process %d is still running; starting without the single-instance lock", launch.wait_pid)
    elif not stability.acquire_single_instance(activate, activate=not launch.minimized):
        return 0
    app.aboutToQuit.connect(stability.release_single_instance)

    migrate_legacy()
    settings = Settings()
    _clean_settings(settings)
    net.configure(settings)
    installer.configure(settings)
    history.configure(settings)
    cleanup.configure(settings)

    app.setApplicationName("Upstream")
    app.setApplicationDisplayName("Upstream")
    app.setStyle("Fusion")
    app.setWindowIcon(app_icon())
    apply_language(app, settings.get("language"))
    apply_theme(app, settings.get("theme"))
    try:
        app.styleHints().colorSchemeChanged.connect(
            lambda *_: settings.get("theme") == "system" and apply_theme(app, "system"))
    except AttributeError:
        pass

    window = MainWindow(settings, Cache(), persist=True)
    try:
        window.show_last_scan()     # the last result at once; the check below brings it up to date
    except Exception:
        log.exception("Could not show the last check")      # a damaged file must never keep the window from opening
    # Tray, schedule and automatic updates. With no tray icon a --minimized start opens the window minimized.
    window.background = background = Background(window, settings)
    background.start(minimized=launch.minimized)
    app.aboutToQuit.connect(background.stop)
    app.aboutToQuit.connect(window.shutdown)
    _CrashReportWatcher(window)
    _show_window(window, settings, launch)
    QTimer.singleShot(150, window.start_scan)
    QTimer.singleShot(CRASH_REPORT_DELAY_MS, lambda: _show_crash_report(window))
    QTimer.singleShot(HOUSEKEEPING_DELAY_MS, _start_housekeeping)
    QTimer.singleShot(BACKUP_PURGE_DELAY_MS, lambda: _purge_old_backups(settings))
    return app.exec()
