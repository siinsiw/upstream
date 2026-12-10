"""Startup apps manager: list and toggle programs that launch when Windows starts.

Reads HKCU\\...\\Run, HKLM\\...\\Run (64-bit and 32-bit views), and the user and common Startup folders.
Toggling a registry Run entry writes the standard 12-byte binary flag under Explorer\\StartupApproved\\Run
(the same mechanism Task Manager uses): completely reversible, never deletes the Run value itself.
Toggling a Startup folder item renames it between `<file>` and `<file>.disabled`."""
from __future__ import annotations

import logging
import os
import re
import winreg
from dataclasses import dataclass
from pathlib import Path

from .i18n import N_
from .inventory import folder_path, make_ident
from .uninstaller import _split_command, _under, _usable_root

log = logging.getLogger("upstream.startup")

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"
APPROVED_RUN32_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run32"
APPROVED_FOLDER_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder"

_ENABLED_BYTES = b"\x02" + bytes(11)
_DISABLED_BYTES = b"\x03" + bytes(11)
_FOLDER_EXTS = (".lnk", ".exe", ".bat", ".cmd")
_DISABLED_SUFFIX = ".disabled"

# (hive, label, run_key, approved_key, run_view, approved_view, source, scope)
_RUN_SOURCES = (
    (winreg.HKEY_CURRENT_USER, "HKCU", RUN_KEY, APPROVED_RUN_KEY, 0, 0, "hkcu_run", "user"),
    (winreg.HKEY_LOCAL_MACHINE, "HKLM64", RUN_KEY, APPROVED_RUN_KEY,
     winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_64KEY, "hklm_run", "machine"),
    (winreg.HKEY_LOCAL_MACHINE, "HKLM32", RUN_KEY, APPROVED_RUN32_KEY,
     winreg.KEY_WOW64_32KEY, winreg.KEY_WOW64_64KEY, "hklm_run", "machine"),
)


@dataclass
class StartupEntry:
    id: str
    name: str
    command: str
    source: str             # hkcu_run | hklm_run | startup_folder
    scope: str              # user | machine
    enabled: bool
    location: str
    app_name: str = ""
    can_toggle: bool = True


def _startup_folders() -> list[tuple[Path, str, int]]:
    """(folder, scope, approved_hive) for the user and all-users Startup folders."""
    out: list[tuple[Path, str, int]] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        out.append((Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup",
                    "user", winreg.HKEY_CURRENT_USER))
    progdata = os.environ.get("ProgramData")
    if progdata:
        out.append((Path(progdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup",
                    "machine", winreg.HKEY_LOCAL_MACHINE))
    return out


def _is_approved_disabled(hive: int, approved_key: str, name: str, view: int = 0) -> bool:
    """True when Windows StartupApproved marks `name` disabled (first byte is odd)."""
    try:
        with winreg.OpenKey(hive, approved_key, 0, winreg.KEY_READ | view) as key:
            data, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return False
    return isinstance(data, bytes) and bool(data) and bool(data[0] & 1)


def _command_program(command: str) -> str:
    """Executable path extracted from a Run command line, or '' when none is obvious."""
    raw = (command or "").strip()
    if not raw:
        return ""
    program, _ = _split_command(raw)
    if program:
        return os.path.expandvars(program)
    return ""


def _norm_token(text: str) -> str:
    return re.sub(r"[\W_]+", "", (text or "").casefold())


def _match_app(command: str, entry_name: str, apps: list | None) -> str:
    """Best-effort match from a startup entry to its owning InstalledApp's display name."""
    if not apps:
        return ""
    program = _command_program(command)
    prog_abs = os.path.abspath(program) if program and os.path.isabs(program) else ""
    prog_stem = _norm_token(Path(program).stem) if program else ""
    entry_ident = make_ident(entry_name)
    entry_tok = _norm_token(entry_name)

    # 1. Exact folder containment (strongest signal: the binary lives inside the app's install folder).
    if prog_abs:
        for raw_item in apps:
            app = getattr(raw_item, "app", raw_item)
            for candidate_dir in (app.install_location, os.path.dirname(app.icon_path) if app.icon_path else ""):
                root = folder_path(candidate_dir)
                if root and _usable_root(root) and _under(prog_abs, root):
                    return app.name

    # 2. Exact executable filename match against the app's icon executable.
    if prog_abs:
        prog_base = os.path.basename(prog_abs).casefold()
        for raw_item in apps:
            app = getattr(raw_item, "app", raw_item)
            if app.icon_path and os.path.basename(app.icon_path).casefold() == prog_base:
                return app.name

    # 3. Executable stem or entry name matches the app's normalised ident/name.
    for raw_item in apps:
        app = getattr(raw_item, "app", raw_item)
        app_tok = _norm_token(app.name)
        app_ident = getattr(app, "ident", "") or make_ident(app.name)
        if entry_ident and app_ident and entry_ident == app_ident:
            return app.name
        if len(prog_stem) >= 3 and prog_stem == app_tok:
            return app.name
        if len(entry_tok) >= 3 and entry_tok == app_tok:
            return app.name
    return ""


def _read_run_entries(apps: list | None) -> list[StartupEntry]:
    entries: list[StartupEntry] = []
    for hive, label, run_key, approved_key, run_view, approved_view, source, scope in _RUN_SOURCES:
        try:
            with winreg.OpenKey(hive, run_key, 0, winreg.KEY_READ | run_view) as key:
                index = 0
                while True:
                    try:
                        name, value, _kind = winreg.EnumValue(key, index)
                    except OSError:
                        break
                    index += 1
                    if not isinstance(name, str) or not name.strip() or not isinstance(value, str) or not value.strip():
                        continue
                    disabled = _is_approved_disabled(hive, approved_key, name, approved_view)
                    entries.append(StartupEntry(
                        id=f"{source}:{label}:{name}",
                        name=name,
                        command=value.strip(),
                        source=source,
                        scope=scope,
                        enabled=not disabled,
                        location=f"{label}\\{run_key}",
                        app_name=_match_app(value, name, apps),
                        can_toggle=True,
                    ))
        except OSError:
            continue
    return entries


def _folder_item_info(file_name: str) -> tuple[str, str, bool] | None:
    """(display_name, active_file_name, file_enabled) or None when the file is not a startup item."""
    lower = file_name.lower()
    if lower.endswith(_DISABLED_SUFFIX):
        base = file_name[:-len(_DISABLED_SUFFIX)]
        if any(base.lower().endswith(ext) for ext in _FOLDER_EXTS):
            return Path(base).stem, base, False
        return None
    if any(lower.endswith(ext) for ext in _FOLDER_EXTS):
        return Path(file_name).stem, file_name, True
    return None


def _read_folder_entries(apps: list | None) -> list[StartupEntry]:
    entries: list[StartupEntry] = []
    for folder, scope, hive in _startup_folders():
        try:
            with os.scandir(folder) as it:
                items = [e for e in it if e.is_file()]
        except OSError:
            continue
        for item in items:
            parsed = _folder_item_info(item.name)
            if parsed is None:
                continue
            display_name, active_name, file_enabled = parsed
            approved_disabled = _is_approved_disabled(hive, APPROVED_FOLDER_KEY, active_name) if file_enabled else False
            entries.append(StartupEntry(
                id=f"startup_folder:{scope}:{active_name.casefold()}",
                name=display_name,
                command=item.path,
                source="startup_folder",
                scope=scope,
                enabled=file_enabled and not approved_disabled,
                location=str(folder),
                app_name=_match_app(item.path, display_name, apps),
                can_toggle=True,
            ))
    return entries


def list_entries(apps: list | None = None) -> list[StartupEntry]:
    """All Windows startup entries (HKCU Run, HKLM Run 64/32, and Startup folders), sorted by name."""
    entries = _read_run_entries(apps) + _read_folder_entries(apps)
    entries.sort(key=lambda e: (e.name.casefold(), e.scope, e.source, e.id))
    return entries


def _approved_target(entry: StartupEntry) -> tuple[int, str, int]:
    if entry.source == "hkcu_run":
        return winreg.HKEY_CURRENT_USER, APPROVED_RUN_KEY, 0
    if entry.location.upper().startswith("HKLM32\\"):
        return winreg.HKEY_LOCAL_MACHINE, APPROVED_RUN32_KEY, winreg.KEY_WOW64_64KEY
    return winreg.HKEY_LOCAL_MACHINE, APPROVED_RUN_KEY, winreg.KEY_WOW64_64KEY


def _clear_folder_approved(scope: str, active_name: str) -> None:
    hive = winreg.HKEY_CURRENT_USER if scope == "user" else winreg.HKEY_LOCAL_MACHINE
    try:
        with winreg.OpenKey(hive, APPROVED_FOLDER_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, active_name)
    except OSError:
        pass


def set_enabled(entry: StartupEntry, enabled: bool) -> tuple[bool, str, dict]:
    """Enable or disable a startup entry without deleting its definition.
    Returns (ok, English template, values)."""
    values = {"name": entry.name}
    if not entry.can_toggle:
        return False, N_("Upstream can't change the startup setting for {name}."), values

    if entry.source in ("hkcu_run", "hklm_run"):
        hive, approved_key, view = _approved_target(entry)
        payload = _ENABLED_BYTES if enabled else _DISABLED_BYTES
        try:
            with winreg.CreateKeyEx(hive, approved_key, 0, winreg.KEY_SET_VALUE | view) as key:
                winreg.SetValueEx(key, entry.name, 0, winreg.REG_BINARY, payload)
        except PermissionError:
            log.info("Startup toggle for %s denied (needs admin)", entry.name)
            return False, N_("Administrator permission is required to change {name}."), values
        except OSError as e:
            log.warning("Could not change startup entry %s: %s", entry.name, e)
            return False, N_("Couldn't change the startup setting for {name}: {error}"), {**values, "error": str(e)}
        entry.enabled = bool(enabled)
        template = N_("{name} will start with Windows.") if enabled else N_("{name} won't start with Windows.")
        return True, template, values

    if entry.source == "startup_folder":
        path = Path(entry.command)
        is_disabled_file = path.name.lower().endswith(_DISABLED_SUFFIX)
        try:
            if enabled:
                if is_disabled_file:
                    target = path.with_name(path.name[:-len(_DISABLED_SUFFIX)])
                    path.rename(target)
                    entry.command = str(target)
                    _clear_folder_approved(entry.scope, target.name)
                else:
                    if not path.exists():
                        raise FileNotFoundError(str(path))
                    _clear_folder_approved(entry.scope, path.name)
            else:
                if not is_disabled_file:
                    target = path.with_name(path.name + _DISABLED_SUFFIX)
                    path.rename(target)
                    entry.command = str(target)
                elif not path.exists():
                    raise FileNotFoundError(str(path))
        except PermissionError:
            log.info("Startup folder toggle for %s denied (needs admin)", entry.name)
            return False, N_("Administrator permission is required to change {name}."), values
        except FileNotFoundError:
            return False, N_("The startup file for {name} could not be found."), values
        except OSError as e:
            log.warning("Could not toggle startup folder item %s: %s", entry.name, e)
            return False, N_("Couldn't change the startup setting for {name}: {error}"), {**values, "error": str(e)}
        entry.enabled = bool(enabled)
        template = N_("{name} will start with Windows.") if enabled else N_("{name} won't start with Windows.")
        return True, template, values

    return False, N_("Upstream can't change the startup setting for {name}."), values
