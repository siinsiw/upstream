"""Check GitHub for a newer release of Upstream itself.

Uses net.urlopen with a short timeout, ignores drafts and pre-releases, and never raises:
a network or API failure simply returns None."""
from __future__ import annotations

import json
import logging
import urllib.request
from dataclasses import dataclass

from . import __version__, net, versioning

log = logging.getLogger("upstream.selfupdate")

REPO = "siinsiw/upstream"
TIMEOUT = 6.0
MAX_RESPONSE_BYTES = 512 * 1024
_API_URL = f"https://api.github.com/repos/{REPO}/releases/latest"
_RELEASES_URL = f"https://github.com/{REPO}/releases"


@dataclass(frozen=True)
class SelfUpdate:
    version: str
    url: str
    notes: str


def check_latest(current_version: str | None = None) -> SelfUpdate | None:
    """Return a SelfUpdate when a newer stable Upstream release exists on GitHub, else None. Never raises."""
    current = (current_version if current_version is not None else __version__) or ""
    req = urllib.request.Request(
        f"https://api.github.com/repos/{REPO}/releases/latest",
        headers={"Accept": "application/vnd.github+json", "User-Agent": net.USER_AGENT},
    )
    try:
        with net.urlopen(req, timeout=TIMEOUT) as resp:
            raw = resp.read(MAX_RESPONSE_BYTES)
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except Exception as e:
        log.debug("Self-update check failed: %s", e)
        return None

    if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
        return None

    tag = str(data.get("tag_name") or data.get("name") or "").strip()
    if not tag:
        return None
    latest = versioning.clean(tag)
    if not versioning.is_newer(latest, current):
        return None

    html_url = str(data.get("html_url") or "").strip()
    url = html_url if html_url.startswith("https://") else f"https://github.com/{REPO}/releases"
    notes = str(data.get("body") or "").strip()
    return SelfUpdate(version=latest, url=url, notes=notes)
