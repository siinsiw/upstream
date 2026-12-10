"""Settings and caches, stored as JSON under %APPDATA% and %LOCALAPPDATA%."""
from __future__ import annotations

import copy
import json
import logging
import logging.handlers
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

APP_NAME = "Upstream"


def _portable_root() -> Path | None:
    """When portable.flag sits next to Upstream.exe (or main.py), store config and data beside it."""
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    return base if (base / "portable.flag").is_file() else None


_PORTABLE = _portable_root()
_ROAMING = Path(os.environ.get("APPDATA") or Path.home())
_LOCAL = Path(os.environ.get("LOCALAPPDATA") or Path.home())
CONFIG_DIR = (_PORTABLE / "config") if _PORTABLE else (_ROAMING / APP_NAME)
DATA_DIR = (_PORTABLE / "data") if _PORTABLE else (_LOCAL / APP_NAME)
DOWNLOAD_DIR = DATA_DIR / "downloads"
LOG_FILE = DATA_DIR / "upstream.log"
LOG_MAX_BYTES = 1_000_000
LOG_BACKUPS = 2     # upstream.log plus .1 and .2: three files of about 1 MB
PORTABLE = _PORTABLE is not None


def migrate_legacy():
    """The app was called Tazeh before; carry its settings and cache over once.
    A failure is logged and skipped: losing old settings must not block startup."""
    log = logging.getLogger("upstream.config")
    for old_dir, new_dir, name in ((_ROAMING / "Tazeh", CONFIG_DIR, "settings.json"),
                                   (_LOCAL / "Tazeh", DATA_DIR, "cache.json")):
        old, new = old_dir / name, new_dir / name
        try:
            if old.is_file() and not new.exists():
                new_dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(old, new)  # not copy2: a read-only attribute would break later saves
                log.info("Copied %s from the Tazeh folder", name)
        except OSError as e:
            log.warning("Could not copy %s from the Tazeh folder: %s", name, e)


class JsonStore:
    """A dict persisted to one JSON file. Every access goes through the lock
    because scans and installs run on worker threads."""

    def __init__(self, path: Path, defaults: dict):
        self.path = path
        self.lock = threading.RLock()
        self.data = copy.deepcopy(defaults)
        try:
            loaded = json.loads(path.read_text("utf-8"))
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except (OSError, ValueError):
            pass

    def get(self, key, default=None):
        with self.lock:
            return copy.deepcopy(self.data.get(key, default))

    def set(self, key, value):
        with self.lock:
            self.data[key] = value

    def save(self):
        # One lock across serialise + write + replace, with a unique temp file + fsync + short retry so two
        # concurrent Upstream instances (e.g. elevated + standard) never clobber a shared .tmp file.
        with self.lock:
            payload = json.dumps(self.data, ensure_ascii=False, indent=2).encode("utf-8")
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(self.path.parent), prefix=f".{self.path.stem}.", suffix=".tmp")
            tmp = Path(tmp_name)
            try:
                try:
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(payload)
                        fh.flush()
                        os.fsync(fh.fileno())
                except Exception:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    raise
                for attempt in range(4):
                    try:
                        os.replace(tmp, self.path)
                        break
                    except PermissionError:
                        if attempt == 3:
                            raise
                        time.sleep(0.05 * (attempt + 1))
            except Exception:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise


class Settings(JsonStore):
    def __init__(self):
        super().__init__(CONFIG_DIR / "settings.json", {
            # ident -> {"github": "owner/repo", "winget": "Pkg.Id",
            #           "site": {"url", "version_regex", "download_url"}}
            "overrides": {},
            "ignored": [],
            # ident -> version the user chose to skip
            "skipped": {},
            "use_gh_cli_token": True,
            "include_prereleases": False,
            "language": "en",
            "theme": "system",
            # --- install safety ---
            "publisher_policy": "ask",        # ask | block | off: an update signed by a different publisher
            "signers": {},                    # ident -> certificate CN last seen on a verified install
            "signers_approved": {},           # ident -> [CN]: signers the user accepted after a warning
            "close_apps_policy": "ask",       # ask | auto | never: running app that an update would replace
            "proxy": {"mode": "system", "url": ""},   # system | none | custom
            "metered_policy": "ask",          # ask | skip | ignore: downloading on a metered connection
            "battery_policy": "ask",          # ask | skip | ignore: updating while on battery
            "install_timeout_min": 30,        # stop waiting for one installer after this many minutes
            # --- features: history, background, pins, cleanup, badges ---
            "history_enabled": True,          # record installs, updates and uninstalls (history.py)
            "tray_enabled": False,            # tray icon next to the clock (background.py)
            "close_to_tray": False,           # closing the window keeps Upstream running in the tray
            "start_with_windows": False,      # HKCU Run entry; starts minimised to the tray
            "check_interval_hours": 0,        # scheduled background check; 0 = off
            "notify_updates": True,           # tray message when a background check finds updates
            "auto_update": [],                # idents whose updates install by themselves after a background check
            "pins": {},                       # ident -> {"mode": "hold"|"major", "version": "1.2.3"} (pins.py)
            "cleanup_backup_days": 30,        # keep leftover-cleanup backups this long (cleanup.py)
            "cleanup_restore_point": True,    # try to create a Windows restore point before a cleanup
            "security_badges": True,          # security / end-of-life badges on rows (badges.py)
            "hold_new_releases_hours": 0,     # hold brand-new non-security releases out of Update all / auto (0 = off)
            "check_self_update": True,        # check GitHub for newer Upstream releases
            "export_dir": "",                 # last folder used by Export
            "last_tab": "updates",            # tab shown at start
        })

    def override(self, ident: str) -> dict:
        with self.lock:
            overrides = self.data.get("overrides")
            if not isinstance(overrides, dict):
                return {}
            val = overrides.get(ident, {})
            return copy.deepcopy(val) if isinstance(val, dict) else {}

    def set_override(self, ident: str, value: dict | None):
        with self.lock:
            if not isinstance(self.data.get("overrides"), dict):
                self.data["overrides"] = {}
            if value:
                self.data["overrides"][ident] = value
            else:
                self.data["overrides"].pop(ident, None)
        self.save()

    def is_ignored(self, ident: str) -> bool:
        with self.lock:
            items = self.data.get("ignored")
            return isinstance(items, list) and ident in items

    def set_ignored(self, ident: str, ignored: bool):
        with self.lock:
            if not isinstance(self.data.get("ignored"), list):
                self.data["ignored"] = []
            items = self.data["ignored"]
            if ignored and ident not in items:
                items.append(ident)
            elif not ignored and ident in items:
                items.remove(ident)
        self.save()

    def skipped_version(self, ident: str) -> str | None:
        with self.lock:
            skipped = self.data.get("skipped")
            if not isinstance(skipped, dict):
                return None
            val = skipped.get(ident)
            return val if isinstance(val, str) else None

    def skip_version(self, ident: str, version: str | None):
        with self.lock:
            if not isinstance(self.data.get("skipped"), dict):
                self.data["skipped"] = {}
            if version:
                self.data["skipped"][ident] = version
            else:
                self.data["skipped"].pop(ident, None)
        self.save()


class Cache(JsonStore):
    def __init__(self):
        super().__init__(DATA_DIR / "cache.json", {
            "winget_meta": {},   # winget id -> {repo, installer_url, installer_type, homepage, version, ts}
            "github": {},        # owner/repo -> {etag, releases, ts}
            "eol": {},           # endoflife.date product -> {cycles, ts} (badges.py)
        })
        with self.lock:
            for section in ("winget_meta", "github", "eol"):
                if not isinstance(self.data.get(section), dict):
                    self.data[section] = {}

    def entry(self, section: str, key: str) -> dict | None:
        with self.lock:
            bucket = self.data.get(section)
            if not isinstance(bucket, dict):
                return None
            value = bucket.get(key)
            return copy.deepcopy(value) if isinstance(value, dict) else None

    def put(self, section: str, key: str, value: dict, *, preserve_ts: bool = False):
        with self.lock:
            bucket = self.data.get(section)
            if not isinstance(bucket, dict):
                bucket = self.data[section] = {}
            if preserve_ts and isinstance(bucket.get(key), dict) and "ts" in bucket[key]:
                ts = bucket[key]["ts"]
            else:
                ts = time.time()
            bucket[key] = dict(value, ts=ts)


class RotatingLogHandler(logging.handlers.RotatingFileHandler):
    """Another Upstream process (a hand-over, an elevated relaunch) can have the log open while it is rotated;
    Windows then refuses the rename. Keep writing to the current file and rotate on a later record."""

    def doRollover(self):
        try:
            super().doRollover()
        except OSError:
            if self.stream is None:
                self.stream = self._open()


def log_handler(path: Path | None = None) -> logging.Handler:
    handler = RotatingLogHandler(path or LOG_FILE, maxBytes=LOG_MAX_BYTES, backupCount=LOG_BACKUPS, encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    return handler


def setup_logging() -> logging.Logger:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("upstream")
    root.setLevel(logging.INFO)
    if not root.handlers:
        root.addHandler(log_handler())
    return root
