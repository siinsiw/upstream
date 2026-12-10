"""User-defined rule for an app's own website: a page, a regex that finds the
latest version on it, and optionally a download URL template."""
from __future__ import annotations

import re
import urllib.parse
import urllib.request

from . import net
from .i18n import N_

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Upstream-Updater/1.0"
MAX_HTML_BYTES = 1024 * 1024   # 1 MB cap so regex scanning stays bounded
_ALLOWED_SCHEMES = {"http", "https"}
_SAFE_VERSION = re.compile(r"^[0-9A-Za-z.+_-]{1,64}$")


def _require_http(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in _ALLOWED_SCHEMES or not parsed.netloc:
        raise ValueError(N_("URL must use http:// or https://"))
    return url


def check(rule: dict) -> tuple[str, str | None]:
    """(latest version, download URL or None)."""
    page = _require_http((rule["url"] or "").strip())
    req = urllib.request.Request(page, headers={"User-Agent": USER_AGENT})
    with net.urlopen(req, timeout=20) as resp:
        final_url = (resp.geturl() if hasattr(resp, "geturl") else None) or page
        html = resp.read(MAX_HTML_BYTES).decode(resp.headers.get_content_charset() or "utf-8", "replace")
    m = re.search(rule["version_regex"], html, re.I)
    if not m:
        # English on purpose: the scan note translates it when it is displayed.
        raise ValueError("Version pattern not found on the page")
    raw_version = next((g for g in m.groups() if g is not None), m.group(0))
    version = raw_version.strip()
    template = (rule.get("download_url") or "").strip()
    if not template:
        return version, None
    if not _SAFE_VERSION.fullmatch(version) or ".." in version:
        raise ValueError(N_("Matched version is not valid for a download URL"))
    parts = re.findall(r"\d+", version)
    url = template.format(version=version, version_nodots="".join(parts),
                          major=parts[0] if parts else version)
    resolved = urllib.parse.urljoin(final_url, url)
    _require_http(resolved)
    return version, resolved
