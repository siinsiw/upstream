"""Download an installer, check it, and run it silently when its framework is known."""
from __future__ import annotations

import ctypes
import logging
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Callable

from .errors import Cancelled, InstallError, StoppedWaiting  # noqa: F401 - re-exported

log = logging.getLogger("upstream.installer")

USER_AGENT = "Upstream-Updater/1.0"
CREATE_NO_WINDOW = 0x08000000
DEFAULT_TIMEOUT_MIN = 30
_SLICE = 0.25          # seconds between looks at the cancel token while an installer runs
_WAIT_OBJECT_0, _WAIT_TIMEOUT = 0, 0x102
_SEE_MASK_NOCLOSEPROCESS = 0x00000040
_SEE_MASK_NOASYNC = 0x00000100
_SEE_MASK_FLAG_NO_UI = 0x00000400
_COINIT_APARTMENTTHREADED = 0x2
_OLE_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"
_settings = None

# Silent switches per installer framework. Unknown .exe files get none and run
# with their normal wizard, so nothing is guessed blindly.
SILENT_ARGS = {
    "inno": "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /SP- /CLOSEAPPLICATIONS",
    "nullsoft": "/S",
    "burn": "/quiet /norestart",
    "installshield": '/s /v"/qn /norestart"',
    "advancedinstaller": "/exenoui /qn /norestart",
    "squirrel": "--silent",
}
_SIGNATURES = [
    ("inno", (b"Inno Setup", b"JR.Inno.Setup")),
    ("nullsoft", (b"Nullsoft.NSIS", b"NullsoftInst")),
    ("burn", (b".wixburn",)),
    ("installshield", (b"InstallShield",)),
    ("advancedinstaller", (b"Advanced Installer",)),
    ("squirrel", (b"Squirrel",)),
]
_WINGET_TYPES = {"inno": "inno", "nullsoft": "nullsoft", "burn": "burn", "wix": "msi", "msi": "msi",
                 "msix": "msix", "appx": "msix"}
_SUCCESS = {0, 3010, 1641}  # 3010/1641: done, restart needed


def common_name(subject: str) -> str:
    """CN of an X.500 subject. A quoted CN may contain commas ("Dropbox, Inc.") and doubled quotes."""
    m = re.search(r'(?:^|,\s*)CN=(?:"((?:[^"]|"")*)"|([^,]+))', subject)
    if not m:
        return subject
    return m.group(1).replace('""', '"') if m.group(1) is not None else m.group(2).strip()


def _system_tool(name: str, *folders: str) -> str:
    """Full path of a tool in System32, so a lookalike in the current folder or on PATH can't stand in for it.
    The bare name is the fallback when the file isn't there."""
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    tool = Path(root, "System32", *folders, name)
    return str(tool) if tool.is_file() else name


def _powershell(script: str, path: Path) -> tuple[list[str], dict[str, str]]:
    """The command line and environment that run `script` with the file's path in $env:UPSTREAM_PATH.
    The path never appears in the script text: PowerShell treats the curly quotes U+2018 to U+201B like
    ', so a folder name could end the string early and run its own commands."""
    command = [_system_tool("powershell.exe", "WindowsPowerShell", "v1.0"), "-NoProfile", "-NonInteractive",
               "-Command", "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " + script]
    return command, {**os.environ, "UPSTREAM_PATH": str(path)}


# --- fast native Authenticode verification (WinVerifyTrust + CryptQueryObject) ---------------

class _GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class _WinTrustFileInfo(ctypes.Structure):
    _fields_ = [("cbStruct", wintypes.DWORD), ("pcwszFilePath", wintypes.LPCWSTR),
                ("hFile", wintypes.HANDLE), ("pgKnownSubject", ctypes.c_void_p)]


class _WinTrustData(ctypes.Structure):
    _fields_ = [
        ("cbStruct", wintypes.DWORD), ("pPolicyCallbackData", ctypes.c_void_p),
        ("pSIPClientData", ctypes.c_void_p), ("dwUIChoice", wintypes.DWORD),
        ("fdwRevocationChecks", wintypes.DWORD), ("dwUnionChoice", wintypes.DWORD),
        ("pFile", ctypes.POINTER(_WinTrustFileInfo)), ("dwStateAction", wintypes.DWORD),
        ("hWVTStateData", wintypes.HANDLE), ("pwszURLReference", wintypes.LPCWSTR),
        ("dwProvFlags", wintypes.DWORD), ("dwUIContext", wintypes.DWORD),
        ("pSignatureSettings", ctypes.c_void_p),
    ]


class _CryptoBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p)]


class _CryptBitBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.c_void_p), ("cUnusedBits", wintypes.DWORD)]


class _CryptAlgId(ctypes.Structure):
    _fields_ = [("pszObjId", ctypes.c_char_p), ("Parameters", _CryptoBlob)]


class _CertPublicKeyInfo(ctypes.Structure):
    _fields_ = [("Algorithm", _CryptAlgId), ("PublicKey", _CryptBitBlob)]


class _CertInfo(ctypes.Structure):
    _fields_ = [
        ("dwVersion", wintypes.DWORD), ("SerialNumber", _CryptoBlob),
        ("SignatureAlgorithm", _CryptAlgId), ("Issuer", _CryptoBlob),
        ("NotBefore", wintypes.FILETIME), ("NotAfter", wintypes.FILETIME),
        ("Subject", _CryptoBlob), ("SubjectPublicKeyInfo", _CertPublicKeyInfo),
        ("IssuerUniqueId", _CryptBitBlob), ("SubjectUniqueId", _CryptBitBlob),
        ("cExtension", wintypes.DWORD), ("rgExtension", ctypes.c_void_p),
    ]


class _CmsgSignerInfoHeader(ctypes.Structure):
    _fields_ = [("dwVersion", wintypes.DWORD), ("Issuer", _CryptoBlob), ("SerialNumber", _CryptoBlob)]


_ACTION_GENERIC_VERIFY_V2 = _GUID(
    0x00AAC56B, 0xCD44, 0x11D0, (ctypes.c_ubyte * 8)(0x8C, 0xC2, 0x00, 0xC0, 0x4F, 0xC2, 0x95, 0xEE),
)
_WTD_UI_NONE = 2
_WTD_REVOKE_NONE = 0
_WTD_CHOICE_FILE = 1
_WTD_STATEACTION_VERIFY = 1
_WTD_STATEACTION_CLOSE = 2
_WTD_REVOCATION_CHECK_END_CERT = 0x00000020
_WTD_CACHE_ONLY_URL_RETRIEVAL = 0x00001000
_TRUST_E_NOSIGNATURE = 0x800B0100
_TRUST_E_BAD_DIGEST = 0x80096010
_NOT_TRUSTED_CODES = frozenset({
    0x800B0101,  # CERT_E_EXPIRED
    0x800B0109,  # CERT_E_UNTRUSTEDROOT
    0x800B010A,  # CERT_E_CHAINING
    0x800B010B,  # TRUST_E_SUBJECT_NOT_TRUSTED
    0x800B010C,  # CERT_E_REVOKED
    0x800B0111,  # TRUST_E_EXPLICIT_DISTRUST
    0x80092026,  # CRYPT_E_SECURITY_SETTINGS
})
_CERT_QUERY_OBJECT_FILE = 1
_CERT_QUERY_CONTENT_FLAG_PKCS7_SIGNED_EMBEDDED = 0x400
_CERT_QUERY_FORMAT_FLAG_BINARY = 2
_CMSG_SIGNER_INFO_PARAM = 6
_PKCS_7_ASN_ENCODING = 0x00010000
_X509_ASN_ENCODING = 0x00000001
_CERT_FIND_SUBJECT_CERT = 0x000B0000
_CERT_NAME_ATTR_TYPE = 3
_CERT_NAME_SIMPLE_DISPLAY_TYPE = 4
_GENERIC_READ = 0x80000000
_FILE_SHARE_READ = 0x00000001
_OPEN_EXISTING = 3
_INVALID_HANDLE = ctypes.c_void_p(-1).value

_wintrust = None
_crypt32 = None


def _load_crypto_libs():
    global _wintrust, _crypt32
    if _wintrust is None:
        wt = ctypes.WinDLL("wintrust", use_last_error=True)
        wt.WinVerifyTrust.argtypes = [wintypes.HWND, ctypes.POINTER(_GUID), ctypes.POINTER(_WinTrustData)]
        wt.WinVerifyTrust.restype = ctypes.c_long
        wt.CryptCATAdminAcquireContext2.argtypes = [
            ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD,
        ]
        wt.CryptCATAdminAcquireContext2.restype = wintypes.BOOL
        wt.CryptCATAdminReleaseContext.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        wt.CryptCATAdminReleaseContext.restype = wintypes.BOOL
        wt.CryptCATAdminCalcHashFromFileHandle2.argtypes = [
            wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p, wintypes.DWORD,
        ]
        wt.CryptCATAdminCalcHashFromFileHandle2.restype = wintypes.BOOL
        wt.CryptCATAdminEnumCatalogFromHash.argtypes = [
            wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
        ]
        wt.CryptCATAdminEnumCatalogFromHash.restype = wintypes.HANDLE
        wt.CryptCATAdminReleaseCatalogContext.argtypes = [wintypes.HANDLE, wintypes.HANDLE, wintypes.DWORD]
        wt.CryptCATAdminReleaseCatalogContext.restype = wintypes.BOOL
        _wintrust = wt
    if _crypt32 is None:
        c32 = ctypes.WinDLL("crypt32", use_last_error=True)
        c32.CryptQueryObject.argtypes = [
            wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD),
            ctypes.POINTER(wintypes.HANDLE), ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p,
        ]
        c32.CryptQueryObject.restype = wintypes.BOOL
        c32.CryptMsgGetParam.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, ctypes.POINTER(wintypes.DWORD),
        ]
        c32.CryptMsgGetParam.restype = wintypes.BOOL
        c32.CryptMsgClose.argtypes = [wintypes.HANDLE]
        c32.CryptMsgClose.restype = wintypes.BOOL
        c32.CertFindCertificateInStore.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, ctypes.c_void_p,
        ]
        c32.CertFindCertificateInStore.restype = ctypes.c_void_p
        c32.CertGetNameStringW.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.LPWSTR, wintypes.DWORD,
        ]
        c32.CertGetNameStringW.restype = wintypes.DWORD
        c32.CertFreeCertificateContext.argtypes = [ctypes.c_void_p]
        c32.CertFreeCertificateContext.restype = wintypes.BOOL
        c32.CertCloseStore.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        c32.CertCloseStore.restype = wintypes.BOOL
        _crypt32 = c32
    return _wintrust, _crypt32


def _has_catalog_signature(path: Path, wt) -> bool | None:
    """Fast check whether a file without an embedded signature is registered in a Windows catalog.
    Returns True if a catalog entry exists, False if none does, None if the check could not run."""
    hfile = _kernel32.CreateFileW(str(path), _GENERIC_READ, _FILE_SHARE_READ, None, _OPEN_EXISTING, 0, None)
    if not hfile or hfile == _INVALID_HANDLE:
        return None
    try:
        for algo in ("SHA256", "SHA1"):
            cat_admin = wintypes.HANDLE()
            if not wt.CryptCATAdminAcquireContext2(ctypes.byref(cat_admin), None, algo, None, 0):
                return None
            try:
                cb = wintypes.DWORD(0)
                wt.CryptCATAdminCalcHashFromFileHandle2(cat_admin, hfile, ctypes.byref(cb), None, 0)
                if cb.value == 0:
                    continue
                buf = (ctypes.c_ubyte * cb.value)()
                if not wt.CryptCATAdminCalcHashFromFileHandle2(cat_admin, hfile, ctypes.byref(cb), buf, 0):
                    continue
                cat_info = wt.CryptCATAdminEnumCatalogFromHash(cat_admin, buf, cb.value, 0, None)
                if cat_info:
                    wt.CryptCATAdminReleaseCatalogContext(cat_admin, cat_info, 0)
                    return True
            finally:
                wt.CryptCATAdminReleaseContext(cat_admin, 0)
        return False
    finally:
        _kernel32.CloseHandle(hfile)


def _embedded_signer_cn(path: Path, c32) -> str:
    """Extract the signer's Common Name from an embedded Authenticode PKCS#7 signature."""
    hstore = wintypes.HANDLE()
    hmsg = wintypes.HANDLE()
    if not c32.CryptQueryObject(
        _CERT_QUERY_OBJECT_FILE, ctypes.c_wchar_p(str(path)),
        _CERT_QUERY_CONTENT_FLAG_PKCS7_SIGNED_EMBEDDED, _CERT_QUERY_FORMAT_FLAG_BINARY,
        0, None, None, None, ctypes.byref(hstore), ctypes.byref(hmsg), None,
    ):
        return ""
    try:
        cb = wintypes.DWORD(0)
        if not c32.CryptMsgGetParam(hmsg, _CMSG_SIGNER_INFO_PARAM, 0, None, ctypes.byref(cb)) or cb.value == 0:
            return ""
        raw = ctypes.create_string_buffer(cb.value)
        if not c32.CryptMsgGetParam(hmsg, _CMSG_SIGNER_INFO_PARAM, 0, raw, ctypes.byref(cb)):
            return ""
        hdr = _CmsgSignerInfoHeader.from_buffer(raw)
        cert_info = _CertInfo()
        cert_info.Issuer = hdr.Issuer
        cert_info.SerialNumber = hdr.SerialNumber
        cert_ctx = c32.CertFindCertificateInStore(
            hstore, _X509_ASN_ENCODING | _PKCS_7_ASN_ENCODING, 0,
            _CERT_FIND_SUBJECT_CERT, ctypes.byref(cert_info), None,
        )
        if not cert_ctx:
            return ""
        try:
            oid_cn = ctypes.c_char_p(b"2.5.4.3")
            size = c32.CertGetNameStringW(cert_ctx, _CERT_NAME_ATTR_TYPE, 0, oid_cn, None, 0)
            if size > 1:
                buf = ctypes.create_unicode_buffer(size)
                if c32.CertGetNameStringW(cert_ctx, _CERT_NAME_ATTR_TYPE, 0, oid_cn, buf, size) > 1:
                    return buf.value.strip()
            size = c32.CertGetNameStringW(cert_ctx, _CERT_NAME_SIMPLE_DISPLAY_TYPE, 0, None, None, 0)
            if size > 1:
                buf = ctypes.create_unicode_buffer(size)
                if c32.CertGetNameStringW(cert_ctx, _CERT_NAME_SIMPLE_DISPLAY_TYPE, 0, None, buf, size) > 1:
                    return buf.value.strip()
            return ""
        finally:
            c32.CertFreeCertificateContext(cert_ctx)
    finally:
        if hstore.value:
            c32.CertCloseStore(hstore, 0)
        if hmsg.value:
            c32.CryptMsgClose(hmsg)


def _native_signature(path: Path) -> tuple[str, str] | None:
    """Fast native WinVerifyTrust + CryptQueryObject Authenticode check.
    Returns (status, signer) on a decisive result, or None to fall back to PowerShell (e.g. catalog-signed
    OS files, non-PE packages, or when the file does not exist)."""
    if os.name != "nt" or not path.is_file():
        return None
    try:
        wt, c32 = _load_crypto_libs()
    except OSError:
        return None
    file_info = _WinTrustFileInfo()
    file_info.cbStruct = ctypes.sizeof(file_info)
    file_info.pcwszFilePath = str(path)
    wtd = _WinTrustData()
    wtd.cbStruct = ctypes.sizeof(wtd)
    wtd.dwUIChoice = _WTD_UI_NONE
    wtd.fdwRevocationChecks = _WTD_REVOKE_NONE
    wtd.dwUnionChoice = _WTD_CHOICE_FILE
    wtd.pFile = ctypes.pointer(file_info)
    wtd.dwStateAction = _WTD_STATEACTION_VERIFY
    wtd.dwProvFlags = _WTD_REVOCATION_CHECK_END_CERT | _WTD_CACHE_ONLY_URL_RETRIEVAL
    action = _ACTION_GENERIC_VERIFY_V2
    try:
        hr = wt.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(wtd)) & 0xFFFFFFFF
    finally:
        wtd.dwStateAction = _WTD_STATEACTION_CLOSE
        try:
            wt.WinVerifyTrust(None, ctypes.byref(action), ctypes.byref(wtd))
        except Exception:
            pass
    if hr == 0:
        signer = _embedded_signer_cn(path, c32)
        return ("Valid", signer) if signer else None
    if hr == _TRUST_E_BAD_DIGEST:
        return "HashMismatch", _embedded_signer_cn(path, c32)
    if hr == _TRUST_E_NOSIGNATURE:
        in_catalog = _has_catalog_signature(path, wt)
        if in_catalog is False:
            return "NotSigned", ""
        return None     # catalog-signed OS binary or unreadable: let PowerShell verify the catalog
    if hr in _NOT_TRUSTED_CODES:
        return "NotTrusted", _embedded_signer_cn(path, c32)
    return None


def _ps_signature(path: Path) -> tuple[str, str]:
    command, env = _powershell("$s = Get-AuthenticodeSignature -LiteralPath $env:UPSTREAM_PATH; "
                               "\"$($s.Status)|$($s.SignerCertificate.Subject)\"", path)
    try:
        r = subprocess.run(command, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=60, creationflags=CREATE_NO_WINDOW)
        status, _, signer = (r.stdout or "").strip().partition("|")
        return status or "Unknown", common_name(signer) if signer else ""
    except (OSError, subprocess.SubprocessError):
        return "Unknown", ""


def signature(path: Path) -> tuple[str, str]:
    """(status, signer) from Authenticode. Status is Valid, NotSigned, HashMismatch, ..."""
    try:
        native = _native_signature(path)
        if native is not None:
            return native
    except Exception:
        log.debug("Native signature check failed for %s; falling back to PowerShell", path, exc_info=True)
    return _ps_signature(path)


def detect(path: Path, hint: str | None = None) -> str:
    name = path.name.lower()
    with open(path, "rb") as fh:
        head = fh.read(4 * 1024 * 1024)
    if head[:8] == _OLE_MAGIC:
        return "msi"
    if name.endswith(".msi"):
        raise InstallError("The downloaded file is not a Windows installer.")
    if name.endswith((".msix", ".msixbundle", ".appx", ".appxbundle")):
        if head[:4] == _ZIP_MAGIC:
            return "msix"
        raise InstallError("The downloaded file is not a Windows installer.")
    if not head.startswith(b"MZ"):
        raise InstallError("The downloaded file is not a Windows installer.")
    for kind, markers in _SIGNATURES:
        if any(m in head for m in markers):
            return kind
    mapped = _WINGET_TYPES.get((hint or "").lower(), "exe")
    return "exe" if mapped in ("msi", "msix") else mapped


class _ShellExecuteInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD), ("hIconOrMonitor", wintypes.HANDLE), ("hProcess", wintypes.HANDLE),
    ]


_shell32 = ctypes.WinDLL("shell32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_ole32 = ctypes.WinDLL("ole32")
_shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_ShellExecuteInfo)]
_shell32.ShellExecuteExW.restype = wintypes.BOOL
_kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel32.WaitForSingleObject.restype = wintypes.DWORD
_kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
    wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_ole32.CoInitializeEx.restype = ctypes.c_long
_ole32.CoUninitialize.restype = None


def configure(settings) -> None:
    """Keep the settings object: install_timeout_min is read on every install, so a change made in the
    settings dialog applies to the next one without a restart."""
    global _settings
    _settings = settings


def timeout_minutes() -> int:
    """How long to wait for one installer before moving on; 0 means as long as it takes."""
    value = _settings.get("install_timeout_min", DEFAULT_TIMEOUT_MIN) if _settings is not None else DEFAULT_TIMEOUT_MIN
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_MIN


def _wait_for(finished: Callable[[float], bool], cancel=None, timeout_min: float | None = None) -> None:
    """Call finished(seconds) until it reports the installer is done. Raises Cancelled when the user stops
    waiting or the time limit passes. The installer is never killed: it may be in the middle of writing files."""
    deadline = time.monotonic() + timeout_min * 60 if timeout_min else None
    while not finished(_SLICE):
        if cancel is not None and cancel.is_set:
            raise StoppedWaiting("Stopped waiting for the installer. It may still be running.")
        if deadline is not None and time.monotonic() >= deadline:
            raise StoppedWaiting("The installer was still running after {minutes} minutes, so Upstream stopped "
                                 "waiting for it. It may still be running.", minutes=f"{timeout_min:g}")


def _shell_run(file: str, params: str, show: int = 1, cancel=None, timeout_min: float | None = None) -> int:
    """ShellExecuteEx + wait. Unlike CreateProcess it shows the UAC prompt for
    installers whose manifest asks for admin rights. With `cancel` or `timeout_min` the wait can end
    early (Cancelled) while the process carries on."""
    if cancel is not None:
        cancel.check()
    info = _ShellExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = _SEE_MASK_NOCLOSEPROCESS | _SEE_MASK_NOASYNC | _SEE_MASK_FLAG_NO_UI
    info.lpVerb = "open"
    info.lpFile = file
    info.lpParameters = params
    info.nShow = show
    com_hr = _ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
    try:
        started = _shell32.ShellExecuteExW(ctypes.byref(info))
        err = ctypes.get_last_error() if not started else 0
    finally:
        if com_hr in (0, 1):
            _ole32.CoUninitialize()
    if not started:
        if err == 1223:
            raise Cancelled("Administrator permission (UAC) was declined.")
        raise InstallError("Couldn't start the installer (Windows error {code}).", code=err)
    if not info.hProcess:
        return 0

    def finished(seconds: float) -> bool:
        state = _kernel32.WaitForSingleObject(info.hProcess, int(seconds * 1000))
        if state not in (_WAIT_OBJECT_0, _WAIT_TIMEOUT):
            raise InstallError("Lost track of the installer (Windows error {code}).", code=ctypes.get_last_error())
        return state == _WAIT_OBJECT_0

    try:
        _wait_for(finished, cancel, timeout_min)
        code = wintypes.DWORD()
        _kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code))
        return code.value
    finally:
        _kernel32.CloseHandle(info.hProcess)


def _exited(proc: subprocess.Popen, seconds: float) -> bool:
    try:
        proc.wait(seconds)
    except subprocess.TimeoutExpired:
        return False
    return True


def _add_appx(path: Path, cancel, timeout_min: float | None) -> int:
    if cancel is not None:
        cancel.check()
    # Add-AppxPackage has no -LiteralPath and reads [ ] * ? in -Path as wildcards (a folder named "a[1]" would
    # match nothing and "succeed"), so the path is escaped.
    command, env = _powershell("Add-AppxPackage -Path ([WildcardPattern]::Escape($env:UPSTREAM_PATH)) "
                               "-ForceApplicationShutdown", path)
    proc = subprocess.Popen(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace", creationflags=CREATE_NO_WINDOW)
    stderr_chunks: list[str] = []

    def _drain(stream) -> None:
        try:
            text = stream.read()
            if isinstance(text, str):
                stderr_chunks.append(text)
        except Exception:
            pass
        finally:
            try:
                stream.close()
            except Exception:
                pass

    reader = None
    if proc.stderr is not None:
        reader = threading.Thread(target=_drain, args=(proc.stderr,), daemon=True)
        reader.start()
    try:
        _wait_for(lambda seconds: _exited(proc, seconds), cancel, timeout_min)
    finally:
        if reader is not None:
            reader.join(0.5 if cancel and cancel.is_set else 2.0)
        if proc.stderr is not None:
            try:
                proc.stderr.close()
            except Exception:
                pass
    if proc.returncode:
        detail = ("".join(stderr_chunks) or "").strip().splitlines()[:1]
        if detail:
            raise InstallError("Couldn't install the MSIX package: {error}", error=detail[0])
        raise InstallError("Couldn't install the MSIX package.")
    return 0


def install(path: Path, kind: str, scope: str, plan=None, cancel=None, timeout_min: int | None = None) -> int:
    """Run the installer and return its exit code. `plan` (inplace.InstallPlan) adds switches that
    keep the update in the app's existing folder; `cancel` (context.CancelToken) lets the user stop
    waiting, and install_timeout_min does the same after a while: either way StoppedWaiting is raised and the
    installer is left running."""
    extra = f" {plan.extra_args}" if plan is not None and plan.extra_args else ""
    limit = timeout_minutes() if timeout_min is None else max(0, int(timeout_min))
    if kind == "msi":
        # /passive: progress bar only, and unlike /qn it can raise UAC itself.
        return _shell_run(_system_tool("msiexec.exe"), f'/i "{path}" /passive /norestart{extra}',
                          cancel=cancel, timeout_min=limit)
    if kind == "msix":
        return _add_appx(path, cancel, limit)
    params = SILENT_ARGS.get(kind, "")
    if kind == "inno" and scope == "user":
        params += " /CURRENTUSER"
    return _shell_run(str(path), (params + extra).strip(), cancel=cancel, timeout_min=limit)


def succeeded(code: int) -> bool:
    return code in _SUCCESS
