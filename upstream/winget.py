"""winget as the 'official site' channel: its manifests point at each vendor's
own installer URLs and pin their SHA-256, so winget downloads from the vendor
and verifies the file. Its manifests also list the GitHub links the scanner scores to find an app's repo."""
from __future__ import annotations

import http.client
import logging
import os
import queue
import re
import shutil
import ssl
import subprocess
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from functools import lru_cache

from . import net
from .errors import Cancelled, StoppedWaiting
from .inventory import make_ident
from .versioning import compare

log = logging.getLogger("upstream.winget")

CREATE_NO_WINDOW = 0x08000000
META_VERSION = 3   # the shape of what show() returns; the scanner re-reads older cache entries
NOTES_LIMIT = 20_000
SIZE_TIMEOUT = 4.0       # seconds one size request may take
MIN_INSTALLER_BYTES = 8 * 1024   # a "download" smaller than this is an error page, not an installer
_URL = re.compile(r"https?://[^\s\"'<>]+")
_ARP_ID = re.compile(r"^ARP\\(Machine|User)\\(?:X64|X86|ARM64)\\(.+)$", re.I)
_ARCH_TAG = re.compile(r"(?<![a-z0-9])(x64|x86|arm64|amd64|64-bit|32-bit)(?![a-z0-9])", re.I)
_SIZE = re.compile(r"(\d+(?:\.\d+)?)\s*(KB|MB|GB)\s*/\s*(\d+(?:\.\d+)?)\s*(KB|MB|GB)", re.I)
_PERCENT = re.compile(r"(\d{1,3})\s*%")
# English lines winget prints once the download is over; other languages are caught by the output's shape (see update).
_INSTALL_STARTS = re.compile(r"starting package install|verified installer hash", re.I)
_UNITS = {"KB": 1, "MB": 1024, "GB": 1024 * 1024}
_HEX_HASH = re.compile(r"[0-9a-f]{32,}", re.I)
_VERSION_KEYS = {
    "version", "versión", "versão", "versione", "wersja", "версия", "版本", "バージョン", "버전", "verze", "sürüm",
}
_NOTES_KEYS = {
    "release notes", "releasenotes", "versionshinweise", "notes de publication", "notas de la versión",
    "notas de versão", "note sulla versione", "примечания к выпуску", "发行说明", "版本说明", "リリース ノート",
    "릴리스 정보",
}


def available() -> bool:
    return shutil.which("winget") is not None


def _lines(raw: bytes) -> list[str]:
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    # Progress spinners redraw with bare \r; keep what was left on screen.
    return [line.split("\r")[-1].rstrip() for line in text.split("\n")]


def _run(args: list[str], timeout: int = 300, *, check: bool = False) -> list[str]:
    r = subprocess.run(["winget", *args, "--accept-source-agreements", "--disable-interactivity"],
                       capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW)
    if check and r.returncode != 0:
        raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)
    return _lines(r.stdout)


def _width(ch: str) -> int:
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _starts(header: str) -> list[int]:
    """Where each header word begins, in screen cells. winget pads every column to its widest cell and puts
    at least one space between columns (CJK characters take two cells)."""
    starts, col, before = [], 0, " "
    for ch in header:
        if before == " " and ch != " ":
            starts.append(col)
        col += _width(ch)
        before = ch
    return starts


def _cut(row: str, starts: list[int]) -> list[str]:
    cells = [""] * len(starts)
    col, pos = 0, 0
    for ch in row:
        while col + 1 < len(starts) and pos >= starts[col + 1]:
            col += 1
        cells[col] += ch
        pos += _width(ch)
    return [c.strip() for c in cells]


def _parse_table(lines: list[str]) -> list[list[str]]:
    for i, line in enumerate(lines):
        if i > 0 and re.fullmatch(r"-{10,}", line.strip()):
            header, body = lines[i - 1], lines[i + 1:]
            break
    else:
        return []
    starts = _starts(header.rstrip())
    if len(starts) < 3:
        return []
    rows = []
    for line in body:
        if not line.strip():
            break
        cells = _cut(line, starts)
        if len(cells) >= 3 and cells[1]:
            rows.append(cells)
    return rows


@dataclass
class WingetRow:
    name: str
    id: str
    version: str
    available: str


def list_installed() -> list[WingetRow]:
    """Installed packages that winget matched to its community source.
    Column order is Name, Id, Version, Available whatever the UI language."""
    rows = []
    for cells in _parse_table(_run(["list", "--source", "winget"], timeout=240)):
        pkg_id = cells[1]
        if pkg_id.endswith("…") or pkg_id.startswith(("ARP\\", "MSIX\\")):
            continue
        rows.append(WingetRow(cells[0], pkg_id, cells[2] if len(cells) > 2 else "",
                              cells[3] if len(cells) > 3 else ""))
    return rows


_ident = lru_cache(maxsize=4096)(make_ident)


@lru_cache(maxsize=4096)
def _fold(text: str) -> str:
    return " ".join(text.casefold().split())


def _arch_tag(text: str) -> str | None:
    m = _ARCH_TAG.search(text)
    return {"amd64": "x64", "64-bit": "x64", "32-bit": "x86"}.get(m.group(1).lower(), m.group(1).lower()) if m else None


def _pair_score(app, row: WingetRow) -> int:
    """How surely this winget row is this installed entry; 0 when it cannot be."""
    arp = _ARP_ID.match(row.id)
    if arp:   # ARP\Machine\X64\{product code} names the registry entry itself
        same = arp.group(1).lower() == app.scope and arp.group(2).lower() == app.reg_key.rsplit("\\", 1)[-1].lower()
        return 1000 if same else 0
    name, target = _fold(row.name), _fold(app.name)
    if name.endswith("…"):   # winget cuts long display names to the column width
        prefix = name.rstrip("…").strip()
        if not prefix or not target.startswith(prefix):
            return 0
        score = 50
    elif name == target:
        score = 60
    elif _ident(name) and _ident(name) == _ident(target):
        score = 40
    else:
        return 0
    row_arch, app_arch = _arch_tag(row.name) or _arch_tag(row.id), _arch_tag(app.name)
    if row_arch and app_arch and row_arch != app_arch:
        return 0   # the x86 and x64 redistributables share a name prefix
    if row_arch and not app_arch:
        score += 10 if row_arch == app.arch else -30
    if row.version:
        if row.version == app.version:
            score += 30
        elif compare(row.version, app.version) == 0:
            score += 25
        elif row.version in app.name:   # Visual C++ redistributables carry their version in the name
            score += 15
        elif compare(row.version, app.version) is not None:
            score -= 5
    id_words = set(re.findall(r"[a-z0-9]{3,}", re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", row.id).lower()))
    shared = id_words & set(re.findall(r"[a-z0-9]{3,}", f"{app.name} {app.publisher}".lower()))
    return max(score + 3 * min(3, len(shared)), 0)


def match_rows(apps, rows: list[WingetRow]) -> dict[str, WingetRow]:
    """reg_key -> winget row. winget prints the Apps & Features display name, truncated with '…' when it
    is long, so a row is compared with every app by name, architecture, version and package id. The closest
    pairs are settled first and a row or an app is never used twice: two entries with the same name (.NET
    runtimes, a per-user and a per-machine copy) each get their own row, and the machine-wide copy wins
    a single row."""
    pairs = []
    for app in apps:
        for index, row in enumerate(rows):
            score = _pair_score(app, row)
            if score > 0:
                pairs.append((-score, app.scope != "machine", app.reg_key, index))
    by_key: dict[str, WingetRow] = {}
    used: set[int] = set()
    for _, _, reg_key, index in sorted(pairs):
        if reg_key not in by_key and index not in used:
            by_key[reg_key] = rows[index]
            used.add(index)
    return by_key


def show(pkg_id: str) -> dict | None:
    """Manifest facts for one package, or None on a non-zero exit (offline / transient error). Labels are localised,
    so URLs are classified by key text when it is English and by shape otherwise."""
    try:
        lines = _run(["show", "--id", pkg_id, "--exact", "--source", "winget"], timeout=120, check=True)
    except subprocess.CalledProcessError as e:
        log.warning("winget show %s failed with exit code %s", pkg_id, e.returncode)
        return None
    meta = {"v": META_VERSION, "urls": [], "installer_url": None, "installer_type": None,
            "homepage": None, "version": None, "release_notes": ""}
    notes_lines: list[str] = []
    notes_indent: int | None = None
    for line in lines:
        stripped = line.strip()
        indent = len(line) - len(line.lstrip(" \t"))
        if notes_indent is not None:
            if not stripped:
                notes_lines.append("")
                continue
            if indent > notes_indent:
                notes_lines.append(stripped)
                continue
            notes_indent = None
        key, sep, value = stripped.partition(":")
        if not sep:
            continue
        key, value = key.strip().lower(), value.strip()
        # Every GitHub link on the page, whatever its label says: the scanner scores them against the app.
        for found in _URL.findall(line):
            found = found.rstrip(".,;)")
            if "github.com/" in found.lower() and found not in meta["urls"] and len(meta["urls"]) < 12:
                meta["urls"].append(found)
        if key in _NOTES_KEYS:
            notes_indent = indent
            if value:
                notes_lines.append(value)
            continue
        if (meta["version"] is None and key in _VERSION_KEYS
                and re.fullmatch(r"\d[\w.\-+]*", value) and not _HEX_HASH.fullmatch(value)):
            meta["version"] = value
        url = _URL.search(value)
        if url:
            u = url.group(0).rstrip(".,;)")
            if "installer" in key or "/releases/download/" in u.lower():
                meta["installer_url"] = meta["installer_url"] or u
            elif key == "homepage":
                meta["homepage"] = u
        elif key == "installer type":
            meta["installer_type"] = value.lower()
    if notes_lines:
        meta["release_notes"] = "\n".join(notes_lines).strip()[:NOTES_LIMIT]
    return meta


def _announced_size(resp) -> int:
    """What a response says the whole file weighs: Content-Range for a 206 (the answer to a one-byte request),
    Content-Length otherwise. 0 when it says nothing usable, or the body is a web page rather than an installer."""
    if resp.headers.get("Content-Type", "").lower().startswith("text/"):
        return 0
    if resp.status == 206:
        m = re.fullmatch(r"\s*bytes\s+\d+-\d+/(\d+)\s*", resp.headers.get("Content-Range") or "")
        size = int(m.group(1)) if m else 0
    else:
        length = (resp.headers.get("Content-Length") or "").strip()
        size = int(length) if length.isdigit() else 0
    return size if size >= MIN_INSTALLER_BYTES else 0


def remote_size(url: str, timeout: float = SIZE_TIMEOUT) -> int:
    """How many bytes downloading `url` transfers, asked without downloading it: a HEAD request, then, for a server
    that refuses HEAD or leaves the length out, a GET for the first byte (its Content-Range holds the total).
    0 when the server doesn't say. A network failure (no connection, timeout) raises OSError so the caller can tell
    an unreachable network from a server that keeps its sizes to itself. A URL that is neither https nor loopback is
    not asked at all (0), the same rule net.download applies: a plain-http answer could be swapped on the way."""
    if not net.is_secure(url):
        return 0
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        try:
            req = urllib.request.Request(url, method=method, headers={
                "User-Agent": net.USER_AGENT, "Accept-Encoding": "identity", **extra})
            with net.urlopen(req, timeout=timeout) as resp:
                size = _announced_size(resp)
        except urllib.error.HTTPError:
            continue    # 403, 405, 501: the server won't answer this way; the next request may
        except urllib.error.URLError as e:
            if isinstance(e, net.RedirectRefused) or isinstance(e.reason, ssl.SSLError):
                return 0    # a server that answered badly is not a missing network
            raise
        except (ssl.SSLError, ValueError, http.client.HTTPException):
            return 0
        if size:
            return size
    return 0


def parse_versions(lines: list[str]) -> list[str]:
    """The one-column table `winget show --versions` prints: a header, a dashed line, then a version per line.
    The header is localised, the dashes are not. Anything else (package not found) gives an empty list."""
    for i, line in enumerate(lines):
        if i > 0 and re.fullmatch(r"-{3,}", line.strip()):
            body = lines[i + 1:]
            break
    else:
        return []
    found: list[str] = []
    for line in body:
        text = line.strip()
        if not text:
            break
        if text not in found:
            found.append(text)
    return found


def versions(pkg_id: str) -> list[str]:
    """Every version of a package the winget source has a manifest for, newest first. Slow: call from a thread."""
    return parse_versions(_run(["show", "--id", pkg_id, "--exact", "--source", "winget", "--versions"], timeout=120))


def _update_args(pkg_id: str, mode: str, version: str | None) -> list[str]:
    """The command line for an upgrade, a first install, or a rollback (`install --version V --force`).

    winget has no downgrade command: a rollback runs the older installer over the newer copy and --force lets it past
    winget's own "a newer version is already installed" refusal. Whether that works is up to the installer. It cannot
    work for Store/MSIX packages (Windows refuses to replace a package with an older one), MSI products that block
    downgrades (error 1638), Burn bundles that do the same (0x80070666), or an app that migrated its data on upgrade;
    it needs the old version's manifest and installer URL to still exist. Nothing is undone when it fails: the
    newer copy stays and the installer's exit code is reported."""
    flags = ["--silent", "--accept-package-agreements", "--accept-source-agreements", "--disable-interactivity"]
    if mode == "rollback":
        if not version:
            raise ValueError("A rollback needs the version to install")
        return ["winget", "install", "--id", pkg_id, "--version", version, "--exact", "--source", "winget",
                "--force", *flags]
    if mode not in ("upgrade", "install"):
        raise ValueError(f"Unknown winget mode: {mode!r}")
    ver = ["--version", version] if version else []
    return ["winget", mode, "--id", pkg_id, *ver, "--exact", "--source", "winget", *flags]


def _kill_tree(proc: subprocess.Popen) -> None:
    """End a winget that has not started installing, and whatever it started: taskkill /T on its pid only."""
    if proc.poll() is not None:
        return
    root = os.environ.get("SystemRoot") or os.environ.get("windir") or r"C:\Windows"
    try:
        subprocess.run([os.path.join(root, "System32", "taskkill.exe"), "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        log.warning("taskkill could not end winget (pid %s)", proc.pid, exc_info=True)
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        proc.kill()


def update(pkg_id: str, mode: str, on_progress, on_line, *, cancel=None, on_install=None,
           version: str | None = None, timeout_min: float | None = None) -> tuple[int, str]:
    """Run `winget upgrade` (or `install` for a package winget did not match to
    this machine, or `install --version` for mode 'rollback', which needs `version`; see _update_args)
    and stream its progress. Returns (exit code, last message).

    `cancel` (a context.CancelToken) ends the run. While winget only prepares and downloads it is terminated with
    everything it started and Cancelled("Cancelled.") is raised. Once the install has begun it is left running
    (stopping an installer half way can leave the app broken): Cancelled says that Upstream stopped waiting.
    `timeout_min` (install_timeout_min; None or 0 = no limit) ends the wait the same way, so an unattended run cannot
    hang the queue: StoppedWaiting while installing, a terminated winget before that. Its clock starts when winget
    does, and starts again whenever the download advances and when the install begins: it measures how long winget
    has been stuck, not how long a big download takes.
    `on_progress(percent)` reports the download only; the moment the install begins `on_install()` is called
    once and `on_progress` falls silent. The install is recognised by what winget prints, whatever the language:
    a completed download, a percentage bar (the installer's own), any text after the download started, or
    the English "Starting package install"."""
    if cancel is not None:
        cancel.check()
    limit = timeout_min * 60 if timeout_min and timeout_min > 0 else None
    deadline = time.monotonic() + limit if limit else None
    args = _update_args(pkg_id, mode, version)
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            creationflags=CREATE_NO_WINDOW)
    chunks: queue.Queue[bytes | None] = queue.Queue()
    abandoned = threading.Event()

    def pump():
        """Reads on its own thread so the loop below can notice a cancel. It keeps reading after the loop gave
        up, so a winget that is still installing never blocks on a full pipe."""
        try:
            while chunk := proc.stdout.read1(4096):
                if not abandoned.is_set():
                    chunks.put(chunk)
        finally:
            chunks.put(None)
            proc.stdout.close()

    threading.Thread(target=pump, daemon=True).start()
    last = ""
    buf = b""
    downloading = installing = False
    fetched = -1.0

    def renew():
        nonlocal deadline
        if limit:
            deadline = time.monotonic() + limit

    def begin_install():
        nonlocal installing
        if not installing:
            installing = True
            renew()
            if on_install:
                on_install()

    while True:
        stopped = cancel is not None and cancel.is_set
        if (stopped or (deadline is not None and time.monotonic() >= deadline)) and proc.poll() is None:
            if not installing:
                _kill_tree(proc)
                if stopped:
                    raise Cancelled("Cancelled.")
                raise Cancelled("winget was still preparing the download after {minutes} minutes, so Upstream "
                                "stopped it. Nothing was installed.", minutes=f"{timeout_min:g}")
            abandoned.set()
            if stopped:
                raise Cancelled("Stopped waiting for the installer. It may still be running.")
            raise StoppedWaiting("The installer was still running after {minutes} minutes, so Upstream stopped "
                                 "waiting for it. It may still be running.", minutes=f"{timeout_min:g}")
        try:
            chunk = chunks.get(timeout=0.1)
        except queue.Empty:
            continue
        if chunk is None:
            if not buf:
                break
            parts, buf, eof = [buf], b"", True
        else:
            buf += chunk
            parts = re.split(rb"[\r\n]", buf)
            buf = parts.pop()
            eof = False
        for part in parts:
            text = part.decode("utf-8", "replace").strip()
            if len(text) <= 2:
                continue
            size = _SIZE.search(text)
            pct = _PERCENT.search(text)
            if size:
                done = float(size.group(1)) * _UNITS[size.group(2).upper()]
                total = float(size.group(3)) * _UNITS[size.group(4).upper()]
                if not installing:
                    downloading = True
                    if done > fetched:
                        fetched = done
                        renew()
                    on_progress(int(done * 100 / total) if total else -1)
                    if total and done >= total:
                        begin_install()
            elif pct:
                if not any(ch.isalpha() for ch in text) or _INSTALL_STARTS.search(text):
                    begin_install()
            elif re.search(r"\w{3,}", text):
                last = text
                on_line(text)
                if downloading or _INSTALL_STARTS.search(text):
                    begin_install()
        if eof:
            break
    code = proc.wait()
    return code & 0xFFFFFFFF, last
