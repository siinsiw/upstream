"""Installed desktop apps, read from the same Uninstall registry keys that
Settings > Apps uses (machine 64-bit, machine 32-bit, current user)."""
from __future__ import annotations

import ctypes
import os
import re
import winreg
from ctypes import wintypes
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

UNINSTALL = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"
INSTALLSTATE_UNKNOWN = -1  # msi.h: Windows Installer has no record of the product
INSTALLSTATE_LOCAL = 3     # msi.h: installed locally (SOURCE=4, DEFAULT=5 are also installed)

_VIEWS = [
    (winreg.HKEY_LOCAL_MACHINE, "HKLM64", winreg.KEY_WOW64_64KEY, "machine", "x64"),
    (winreg.HKEY_LOCAL_MACHINE, "HKLM32", winreg.KEY_WOW64_32KEY, "machine", "x86"),
    (winreg.HKEY_CURRENT_USER, "HKCU", 0, "user", ""),
]
_SKIP_RELEASE_TYPES = {"update", "hotfix", "security update", "service pack"}
_URL_VALUES = ("URLUpdateInfo", "URLInfoAbout", "HelpLink", "Contact", "Readme")
_IDENT_NOISE = re.compile(
    r"\bv?\d+(?:[.\-_+]\d+)+\b|\bversion\b|\((?:x64|x86|64-bit|32-bit)\)|\b(?:x64|x86|amd64|64-bit|32-bit)\b",
    re.I,
)
GUID = re.compile(r"\{[0-9A-F]{8}-(?:[0-9A-F]{4}-){3}[0-9A-F]{12}\}", re.I)
_HIVES = {label: (hive, view) for hive, label, view, _scope, _arch in _VIEWS}
_msi = None
# What each framework leaves in its Uninstall key (see _install_kind).
_BURN_VALUES = ("BundleProviderKey", "BundleCachePath", "BundleVersion", "BundleUpgradeCode")
_INNO_UNINSTALLER = re.compile(r"unins\d{3}\.exe", re.I)
_SQUIRREL_UNINSTALL = re.compile(r'update\.exe"?\s+--uninstall', re.I)


def make_ident(name: str) -> str:
    """Name without version numbers or arch tags, so settings survive updates
    (MSI product codes and display names often change between versions)."""
    s = _IDENT_NOISE.sub(" ", name.lower())
    s = re.sub(r"[^\w]+", " ", s)
    return " ".join(s.split())


def scope_ident(app: InstalledApp) -> str:
    """Disambiguated identifier for side-by-side installs across scope and architecture."""
    return ":".join(part for part in (app.ident, app.scope, app.arch) if part)


@dataclass
class InstalledApp:
    reg_key: str          # unique per entry, e.g. HKLM64\{GUID}
    name: str
    version: str
    publisher: str
    scope: str            # machine | user
    arch: str             # x64 | x86
    install_location: str = ""
    icon_path: str = ""
    urls: list[str] = field(default_factory=list)
    is_msi: bool = False
    uninstall_string: str = ""
    quiet_uninstall_string: str = ""
    no_remove: bool = False
    product_code: str | None = None   # the {GUID} subkey of a Windows Installer entry
    system_component: bool = False
    size_kb: int = 0              # EstimatedSize from the Uninstall key (0 = not reported)
    install_date: str = ""        # YYYYMMDD from the Uninstall key (or its last-write time)
    modify_path: str = ""         # ModifyPath, when the vendor offers a Modify/Change action
    no_modify: bool = False
    no_repair: bool = False
    install_kind: str = ""        # installer framework of this copy, as installer.detect() names it; '' when the
                                  # Uninstall key can't tell (inplace.installed_kind then reads the uninstaller file)
    orphan: bool = False          # True when all recorded paths on disk are gone (or MSI no longer knows the product)

    @property
    def ident(self) -> str:
        return make_ident(self.name)

    @property
    def scoped_ident(self) -> str:
        return scope_ident(self)


def _value(key, name: str):
    try:
        value, _ = winreg.QueryValueEx(key, name)
    except OSError:
        return None
    return value


def _text(key, name: str) -> str:
    value = _value(key, name)
    return str(value).strip() if value not in (None, "") else ""


def _flag(key, name: str) -> bool:
    return _value(key, name) in (1, "1")


def _size_kb(key) -> int:
    """EstimatedSize, in KB. Installers write it as a DWORD or as text; 0xFFFFFFFF is a "don't know".
    Like _install_date, it never raises: the size is a nicety and must not cost the app its row."""
    try:
        value = _value(key, "EstimatedSize")
        if isinstance(value, str):
            value = int(value) if value.strip().isdigit() else 0
        return value if isinstance(value, int) and 0 < value < 0xFFFFFFFF else 0
    except Exception:
        return 0


def _install_date(key) -> str:
    """YYYYMMDD: InstallDate when it holds a real date, else when the key was last written (the closest
    thing Windows keeps for an installer that doesn't record the date). Never raises."""
    try:
        raw = _text(key, "InstallDate")
        found = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", raw) or re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})", raw)
        if found:
            try:
                day = date(*map(int, found.groups()))
            except ValueError:
                day = None
            if day and date(1995, 1, 1) <= day <= date.today() + timedelta(days=1):
                return day.strftime("%Y%m%d")
        seconds = winreg.QueryInfoKey(key)[2] / 1e7 - 11644473600   # 100 ns steps since 1601 -> Unix time
        return datetime.fromtimestamp(seconds).strftime("%Y%m%d")
    except Exception:
        return ""


_ABS_PATH = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\)")
_UNQUOTED_EXE = re.compile(r"^((?:[A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+).*?\.(?:exe|com|bat|cmd|msi))(?=\s|$)", re.I)


def _parse_icon_path(raw: str) -> str:
    if not raw:
        return ""
    s = os.path.expandvars(raw.strip())
    if s.startswith('"'):
        s = s[1:].split('"', 1)[0]
    return re.sub(r",\s*-?\d+\s*$", "", s).strip()


def _icon_path(raw: str) -> str:
    s = _parse_icon_path(raw)
    return s if s and os.path.isfile(s) else ""


def _extract_exe_path(cmd: str) -> str:
    """Absolute executable path parsed from an UninstallString command line, or '' when none is specified."""
    if not cmd:
        return ""
    s = os.path.expandvars(cmd.strip())
    if s.startswith('"'):
        exe = s[1:].split('"', 1)[0].strip()
    else:
        m = _UNQUOTED_EXE.match(s)
        exe = m.group(1) if m else s.split(None, 1)[0]
    return exe if _ABS_PATH.match(exe) else ""


def _is_orphan(is_msi: bool, product_code: str | None, location: str,
               uninstall: str, quiet: str, raw_icon: str) -> bool:
    """True when an entry looks broken/orphaned: MSI has no record of it, or every recorded disk path is missing."""
    if is_msi and product_code:
        return _msi_state(product_code) == INSTALLSTATE_UNKNOWN
    candidates: list[str] = []
    if location:
        candidates.append(location)
    for cmd in (uninstall, quiet):
        exe = _extract_exe_path(cmd)
        if exe:
            candidates.append(exe)
    icon_file = _parse_icon_path(raw_icon)
    if icon_file and _ABS_PATH.match(icon_file):
        candidates.append(icon_file)
    if not candidates:
        return False
    return not any(os.path.exists(p) for p in candidates)


def folder_path(raw: str) -> str:
    """A folder written in the registry as a full path: quotes removed, %VARS% expanded.
    '' when it is not an absolute path, since a relative one would mean the current directory."""
    text = os.path.expandvars((raw or "").strip().strip('"').strip())
    return text if re.match(r"^(?:[A-Za-z]:[\\/]|\\\\)", text) else ""


def _guess_arch(location: str, icon: str) -> str:
    probe = f"{location} {icon}".lower()
    return "x86" if "program files (x86)" in probe else "x64"


def _install_kind(key, subkey: str, is_msi: bool, commands: str) -> str:
    """Installer framework of this copy from what its Uninstall key says, in the names installer.detect()
    returns. NSIS leaves nothing here; only its uninstaller file gives it away (inplace.installed_kind)."""
    name, low = subkey.lower(), commands.lower()
    if any(_value(key, v) is not None for v in _BURN_VALUES):
        return "burn"
    if is_msi:
        return "msi"
    if name.endswith("_is1") or _value(key, "Inno Setup: Setup Version") is not None or _INNO_UNINSTALLER.search(low):
        return "inno"
    if name.startswith("installshield_") or "installshield installation information" in low:
        return "installshield"
    if _SQUIRREL_UNINSTALL.search(low):
        return "squirrel"
    if GUID.fullmatch(subkey) and "msiexec" in low:
        return "msi"
    return ""


def _read_entry(key, reg_key: str, scope: str, arch: str) -> InstalledApp | None:
    name = _text(key, "DisplayName")
    if not name:
        return None
    if _flag(key, "SystemComponent"):
        return None
    if _text(key, "ParentKeyName") or _text(key, "ParentDisplayName"):
        return None
    if _text(key, "ReleaseType").lower() in _SKIP_RELEASE_TYPES:
        return None
    if re.match(r"KB\d{6,}", reg_key.rsplit("\\", 1)[-1]):
        return None
    # Website shortcuts installed by Chrome/Edge/Brave ("Install as app") update with the site.
    if "--uninstall-app-id" in _text(key, "UninstallString"):
        return None

    location = folder_path(_text(key, "InstallLocation"))
    raw_icon = _text(key, "DisplayIcon")
    icon = _icon_path(raw_icon)
    urls = [u for u in (_text(key, v) for v in _URL_VALUES) if u]
    is_msi = _flag(key, "WindowsInstaller")
    subkey = reg_key.rsplit("\\", 1)[-1]
    product_code = subkey if is_msi and GUID.fullmatch(subkey) else None
    uninstall, quiet = _text(key, "UninstallString"), _text(key, "QuietUninstallString")
    return InstalledApp(
        reg_key=reg_key,
        name=name,
        version=_text(key, "DisplayVersion"),
        publisher=_text(key, "Publisher"),
        scope=scope,
        arch=arch or _guess_arch(location, icon),
        install_location=location,
        icon_path=icon,
        urls=urls,
        is_msi=is_msi,
        uninstall_string=uninstall,
        quiet_uninstall_string=quiet,
        no_remove=_flag(key, "NoRemove"),
        product_code=product_code,
        system_component=_flag(key, "SystemComponent"),
        size_kb=_size_kb(key),
        install_date=_install_date(key),
        modify_path=_text(key, "ModifyPath"),
        no_modify=_flag(key, "NoModify"),
        no_repair=_flag(key, "NoRepair"),
        install_kind=_install_kind(key, subkey, is_msi, f"{uninstall} {quiet}"),
        orphan=_is_orphan(is_msi, product_code, location, uninstall, quiet, raw_icon),
    )


def read_installed_apps(skipped_names: set[str] | None = None) -> list[InstalledApp]:
    """Visible apps. Names of entries filtered out (system parts, patches, web
    shortcuts) go into skipped_names so winget rows for them are not re-added."""
    apps: list[InstalledApp] = []
    seen: set[tuple[str, str, str, str]] = set()
    for hive, label, view, scope, arch in _VIEWS:
        try:
            root = winreg.OpenKey(hive, UNINSTALL, 0, winreg.KEY_READ | view)
        except OSError:
            continue
        with root:
            index = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(root, sub) as key:
                        app = _read_entry(key, f"{label}\\{sub}", scope, arch)
                        if not app and skipped_names is not None and _text(key, "DisplayName"):
                            skipped_names.add(_text(key, "DisplayName").lower())
                except OSError:
                    continue
                if not app:
                    continue
                dedupe = (app.name.lower(), app.version, app.scope, app.arch)
                if dedupe in seen:
                    continue
                seen.add(dedupe)
                apps.append(app)
    apps.sort(key=lambda a: a.name.lower())
    return apps


def find_current(app: InstalledApp) -> InstalledApp | None:
    """The same app after an install: same registry key if it survived,
    otherwise the entry with the same ident (MSI upgrades change the key)."""
    current = read_installed_apps()
    for other in current:
        if other.reg_key == app.reg_key:
            return other
    matches = [o for o in current if o.ident == app.ident and o.scope == app.scope]
    return matches[0] if len(matches) == 1 else None


def _msi_state(product_code: str) -> int | None:
    """MsiQueryProductStateW, or None when msi.dll can't be used."""
    global _msi
    try:
        if _msi is None:
            _msi = ctypes.WinDLL("msi")
            _msi.MsiQueryProductStateW.argtypes = [wintypes.LPCWSTR]
            _msi.MsiQueryProductStateW.restype = ctypes.c_int
        return _msi.MsiQueryProductStateW(product_code)
    except (OSError, AttributeError):
        return None


def _key_exists(reg_key: str) -> bool:
    label, _, sub = reg_key.partition("\\")
    if label not in _HIVES or not sub:
        return False
    hive, view = _HIVES[label]
    try:
        winreg.CloseKey(winreg.OpenKey(hive, f"{UNINSTALL}\\{sub}", 0, winreg.KEY_READ | view))
    except FileNotFoundError:
        return False
    except OSError:
        return True  # present but unreadable
    return True


def still_listed(app: InstalledApp) -> bool:
    """Whether Windows still lists the app: its Uninstall key exists in the same
    hive and registry view. A Windows Installer product also counts as gone once
    Installer itself no longer knows it, even if a stale key was left behind.
    Store/MSIX rows have no key; winget answers for those (see uninstaller.is_gone)."""
    if app.reg_key.startswith("WINGET\\"):
        return False
    listed = _key_exists(app.reg_key)
    if app.product_code:
        state = _msi_state(app.product_code)
        if state == INSTALLSTATE_UNKNOWN or state in (1, 2):
            return False
        if state is not None and state >= INSTALLSTATE_LOCAL:
            return True  # Installer still has it installed, even while its key is mid-removal
    return listed
