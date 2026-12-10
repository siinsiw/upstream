"""Import an exported app list, and back up or restore Upstream's user rules.

App-list import reads both Upstream's own JSON export (`format: "upstream-apps"`) and winget's package
import JSON (`Sources[*].Packages[*].PackageIdentifier`), deduplicates entries, and marks apps already
installed on this PC. Rules backup/restore covers `overrides`, `pins`, `ignored`, `skipped`, and
`auto_update` with validation and atomic writes."""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import export, pins
from .inventory import make_ident

APPS_FORMAT = "upstream-apps"
RULES_FORMAT = "upstream-rules"
RULES_KEYS = ("overrides", "pins", "ignored", "skipped", "auto_update")


@dataclass
class ImportItem:
    name: str
    winget_id: str
    version: str
    repo: str
    already_installed: bool


def _installed_sets(installed) -> tuple[set[str], set[str]]:
    """(lowercased winget IDs, normalised app idents) for a sequence of AppStatus or InstalledApp."""
    wids: set[str] = set()
    idents: set[str] = set()
    for item in installed or ():
        app = getattr(item, "app", item)
        wid = getattr(item, "winget_id", None)
        if isinstance(wid, str) and wid.strip():
            wids.add(wid.strip().casefold())
        ident = getattr(app, "ident", None)
        if isinstance(ident, str) and ident:
            idents.add(ident)
        else:
            name = getattr(app, "name", "")
            if isinstance(name, str) and name.strip():
                idents.add(make_ident(name))
    return wids, idents


def _raw_entries(doc: dict) -> list[tuple[str, str, str, str]]:
    """Extract (name, winget_id, version, repo) tuples from an upstream-apps or winget import JSON doc."""
    if doc.get("format") == APPS_FORMAT and isinstance(doc.get("apps"), list):
        out: list[tuple[str, str, str, str]] = []
        for row in doc["apps"]:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "").strip()
            wid = str(row.get("winget_id") or "").strip()
            version = str(row.get("version") or "").strip()
            repo = str(row.get("github_repo") or row.get("repo") or "").strip()
            if name or wid:
                out.append((name or wid, wid, version, repo))
        return out

    sources = doc.get("Sources")
    if isinstance(sources, list):
        out = []
        for source in sources:
            if not isinstance(source, dict) or not isinstance(source.get("Packages"), list):
                continue
            for pkg in source["Packages"]:
                if not isinstance(pkg, dict):
                    continue
                wid = str(pkg.get("PackageIdentifier") or "").strip()
                if not wid:
                    continue
                name = str(pkg.get("Name") or wid).strip()
                version = str(pkg.get("Version") or "").strip()
                out.append((name, wid, version, ""))
        return out

    raise ValueError("Unrecognised import file format")


def load_import_file(path: Path, installed: list) -> list[ImportItem]:
    """Parse an upstream-apps or winget import JSON file, deduplicate, and mark installed apps."""
    raw_text = Path(path).read_text(encoding="utf-8-sig")
    try:
        doc = json.loads(raw_text)
    except ValueError as e:
        raise ValueError(f"Invalid JSON: {e}") from e
    if not isinstance(doc, dict):
        raise ValueError("Import file must contain a JSON object")

    entries = _raw_entries(doc)
    installed_wids, installed_idents = _installed_sets(installed)

    items: list[ImportItem] = []
    seen: set[str] = set()
    for name, wid, version, repo in entries:
        dedup_key = f"w:{wid.casefold()}" if wid else f"n:{make_ident(name) or name.casefold()}"
        if dedup_key in seen:
            continue
        seen.add(dedup_key)
        ident = make_ident(name)
        already = (bool(wid) and wid.casefold() in installed_wids) or (bool(ident) and ident in installed_idents)
        items.append(ImportItem(
            name=name,
            winget_id=wid,
            version=version,
            repo=repo,
            already_installed=already,
        ))
    return items


def _clean_override(raw) -> dict | None:
    if not isinstance(raw, dict):
        return None
    cleaned: dict = {}
    if isinstance(raw.get("github"), str) and raw["github"].strip():
        cleaned["github"] = raw["github"].strip()
    if isinstance(raw.get("winget"), str) and raw["winget"].strip():
        cleaned["winget"] = raw["winget"].strip()
    site_rule = raw.get("site")
    if isinstance(site_rule, dict):
        url = site_rule.get("url")
        regex = site_rule.get("version_regex")
        if isinstance(url, str) and url.strip() and isinstance(regex, str) and regex.strip():
            entry: dict[str, str] = {"url": url.strip(), "version_regex": regex.strip()}
            if isinstance(site_rule.get("download_url"), str) and site_rule["download_url"].strip():
                entry["download_url"] = site_rule["download_url"].strip()
            cleaned["site"] = entry
    return cleaned or None


def _clean_rules(raw: dict) -> dict:
    overrides: dict[str, dict] = {}
    raw_overrides = raw.get("overrides")
    if isinstance(raw_overrides, dict):
        for ident, value in raw_overrides.items():
            if isinstance(ident, str) and ident.strip():
                cleaned = _clean_override(value)
                if cleaned is not None:
                    overrides[ident.strip()] = cleaned

    cleaned_pins: dict[str, dict] = {}
    raw_pins = raw.get("pins")
    if isinstance(raw_pins, dict):
        for ident, value in raw_pins.items():
            if isinstance(ident, str) and ident.strip():
                pin = pins.clean_pin(value)
                if pin is not None:
                    cleaned_pins[ident.strip()] = pin

    ignored: list[str] = []
    raw_ignored = raw.get("ignored")
    if isinstance(raw_ignored, list):
        for ident in raw_ignored:
            if isinstance(ident, str) and ident.strip() and ident.strip() not in ignored:
                ignored.append(ident.strip())

    skipped: dict[str, str] = {}
    raw_skipped = raw.get("skipped")
    if isinstance(raw_skipped, dict):
        for ident, ver in raw_skipped.items():
            if isinstance(ident, str) and ident.strip() and isinstance(ver, str) and ver.strip():
                skipped[ident.strip()] = ver.strip()

    auto_update: list[str] = []
    raw_auto = raw.get("auto_update")
    if isinstance(raw_auto, list):
        for ident in raw_auto:
            if isinstance(ident, str) and ident.strip() and ident.strip() not in auto_update:
                auto_update.append(ident.strip())

    return {
        "overrides": overrides,
        "pins": cleaned_pins,
        "ignored": ignored,
        "skipped": skipped,
        "auto_update": auto_update,
    }


def _count_rules(rules: dict) -> int:
    return sum(len(rules[k]) for k in RULES_KEYS)


def export_rules(settings, path: Path) -> int:
    """Export Upstream's user rules (`overrides`, `pins`, `ignored`, `skipped`, `auto_update`) atomically.
    Returns the total number of rule entries exported."""
    snapshot = {key: settings.get(key) for key in RULES_KEYS}
    rules = _clean_rules(snapshot)
    doc = {
        "format": RULES_FORMAT,
        "version": 1,
        "exported": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "rules": rules,
    }
    data = (json.dumps(doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8", errors="replace")
    export._write_atomic(Path(path), data)
    return _count_rules(rules)


def import_rules(settings, path: Path) -> int:
    """Validate and merge a rules backup into `settings`, saving once. Returns how many rules were imported."""
    raw_text = Path(path).read_text(encoding="utf-8-sig")
    try:
        doc = json.loads(raw_text)
    except ValueError as e:
        raise ValueError(f"Invalid JSON: {e}") from e
    if not isinstance(doc, dict) or doc.get("format") != RULES_FORMAT or not isinstance(doc.get("rules"), dict):
        raise ValueError("Not a valid Upstream rules backup file")

    incoming = _clean_rules(doc["rules"])

    for key in ("overrides", "pins", "skipped"):
        current = settings.get(key)
        merged = dict(current) if isinstance(current, dict) else {}
        merged.update(incoming[key])
        settings.set(key, merged)

    for key in ("ignored", "auto_update"):
        current = settings.get(key)
        merged_list = [x for x in current if isinstance(x, str)] if isinstance(current, list) else []
        for ident in incoming[key]:
            if ident not in merged_list:
                merged_list.append(ident)
        settings.set(key, merged_list)

    settings.save()
    return _count_rules(incoming)
