"""
Load and save the dashboard YAML file.

File format is designed to be human- and LLM-editable.
The file contains inline comments explaining every field so an LLM
can modify it without additional context.
"""
import uuid
from pathlib import Path
from typing import Any

import copy
import re
import yaml

from .fsutil import atomic_write_text

_HEADER = """\
# Helm DASHBOARD — Device & Stream Links
# =========================================
# This file is managed by the Helm app but can be freely edited by hand
# or by an LLM. Copy the raw text, paste into your LLM, ask it to add or
# edit entries, then paste the result back and click "Apply".
#
# ENTRY FIELDS:
#   id        — Unique ID, do not change (auto-generated UUID)
#   type      — "link"   : web link / device UI  (opens in new tab)
#               "camera" : MJPEG or HTTP snapshot stream
#                          Use the direct stream URL, e.g.
#                          http://192.168.1.50/stream.mjpg
#                          RTSP streams are NOT supported directly in the
#                          browser — use an MJPEG proxy or snapshot URL.
#               "video"  : MP4 / HTTP video stream
#               "chart"  : Embedded iframe chart (e.g. OPC2Influx embed URL)
#               "vnc"    : noVNC web client URL — opens in fullscreen overlay
#               "rdp"    : Guacamole RDP web client URL — opens in fullscreen overlay
#   name      — Display name on the tile
#   url       — Full URL (http/https)
#   icon      — Optional: URL to a custom icon/image.
#               Leave empty to auto-fetch the site favicon.
#   bg_image  — Optional: URL of a background image for the tile preview.
#               The server fetches, resizes (max 800 px wide) and caches it.
#   username  — Optional credential hint (stored in plain text)
#   password  — Optional password (stored in plain text — trusted network only)
#   remarks     — Optional free-text notes shown in the expanded detail panel
#   group       — Optional group label for visual grouping of tiles
#   area        — Optional device area for the tile icon: network | services | controllers |
#                 clients | field | meters; empty = from the group name (Settings › Device areas)
#   chart_views — Optional named views for chart tiles, one per line: "Label|URL"
#                 Example:  "Last 1h|http://host/chart/embed/abc/?from=now-1h"
#   enabled     — true/false — disabled tiles are hidden
#
# ORDER: tiles are shown in the order of this list; groups in the order of their
# first tile. Drag & drop on the dashboard rewrites this order.

"""

_EXAMPLE = """\
entries:
  # Example web link — delete or replace:
  - id: 00000000-0000-0000-0000-000000000001
    type: link
    name: Router
    url: http://192.168.1.1
    icon: ""
    username: admin
    password: ""
    remarks: Main network router
    group: Network
    enabled: true

  # Example MJPEG camera — delete or replace:
  - id: 00000000-0000-0000-0000-000000000002
    type: camera
    name: Front Door
    url: https://mjpeg.sanford.io/count.mjpeg
    icon: ""
    username: ""
    password: ""
    remarks: MJPEG stream, 640x480
    group: Cameras
    enabled: true
"""


def _default_content() -> str:
    return _HEADER + _EXAMPLE


_TEXT_KEYS = ("name", "url", "icon", "bg_image", "username", "password", "remarks", "group", "area", "chart_views")


def _parse(raw: str) -> tuple[list[dict[str, Any]], bool]:
    """Entries of a dashboard YAML text, with defaults filled in, and whether any id
    had to be invented. Raises ValueError (or yaml.YAMLError) for text that is not a
    dashboard file."""
    data = yaml.safe_load(raw)
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ValueError("Top level must be a mapping with an 'entries' list")
    entries = data.get("entries") or []
    if not isinstance(entries, list):
        raise ValueError("'entries' must be a list")
    missing_ids = False
    for i, e in enumerate(entries, 1):
        if not isinstance(e, dict):
            raise ValueError(f"Entry {i} must be a mapping of fields (name, url, ...)")
        if not e.get("id"):
            e["id"] = str(uuid.uuid4())
            missing_ids = True
        e["id"] = str(e["id"])
        # "key:" without a value is None in YAML; the forms would show and save it as "None"
        for k in _TEXT_KEYS:
            if e.get(k) is None:
                e.pop(k, None)
            else:
                e[k] = str(e[k])   # "name: 42" or "password: 1234" are numbers in YAML
        e.setdefault("type", "link")
        e.setdefault("name", "Unnamed")
        for k in _TEXT_KEYS[1:]:
            e.setdefault(k, "")
        e.setdefault("enabled", True)
    return entries, missing_ids


def link_url(url: str) -> str:
    """The address a URL typed into a tile stands for - the one rule for the link in
    the page and for what Helm fetches: http(s) and paths on this host as they are,
    a bare "host[:port]/path" gets https://, any other scheme (javascript:, data:,
    file:) is not a link: about:blank."""
    url = (url or "").strip()
    if url.lower().startswith(("http://", "https://", "/")):
        return url
    # "host:8080" is a port, not a scheme
    if not url or re.match(r"[a-z][a-z0-9+.-]*:(?!\d)", url, re.I):
        return "about:blank"
    return "https://" + url


_cache: list = []   # [(path, mtime, size), entries, raw text] of the last file read


class DashboardBroken(ValueError):
    """dashboard.yaml cannot be read; it has to be repaired in the raw editor first."""


def load(path: Path, for_change: bool = False) -> tuple[list[dict[str, Any]], str]:
    """Return (entries, raw_yaml_text). Creates file with examples if missing.

    A file that cannot be parsed (edited by hand on disk) yields no entries instead
    of an error, so the dashboard and its raw editor stay reachable to repair it.
    With `for_change` it raises DashboardBroken instead: whoever is about to write
    the entries back would otherwise replace the broken file by an empty list.
    """
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, _default_content())

    # Parsing YAML is slow and the file is read for every tile picture: the parsed
    # result is kept until the file changes (also when it is edited on disk).
    st = path.stat()
    stamp = (str(path), st.st_mtime_ns, st.st_size)
    if _cache and _cache[0] == stamp:
        return copy.deepcopy(_cache[1]), _cache[2]

    raw = path.read_text(encoding="utf-8")
    try:
        entries, missing_ids = _parse(raw)
    except (ValueError, yaml.YAMLError) as e:
        if for_change:
            raise DashboardBroken(
                f"dashboard.yaml cannot be read ({e}). Nothing was changed: "
                "repair the file under Edit YAML first.") from None
        return [], raw
    if missing_ids:
        # Persist now, otherwise every load invents new ids and edit/delete never match
        _write_entries(path, entries)
        return load(path, for_change)
    _cache[:] = [stamp, copy.deepcopy(entries), raw]
    return entries, raw


def save_raw(path: Path, raw: str) -> list[dict[str, Any]]:
    """Validate and save raw YAML text. Returns parsed entries.

    Nothing is written unless the whole text is a valid dashboard file."""
    _parse(raw)  # raises on invalid YAML or a wrong structure
    atomic_write_text(path, raw)
    return load(path)[0]


def add_entry(path: Path, entry: dict[str, Any]) -> list[dict[str, Any]]:
    entries, _ = load(path, for_change=True)
    entry["id"] = str(uuid.uuid4())
    entries.append(entry)
    _write_entries(path, entries)
    return entries


def update_entry(path: Path, entry_id: str, updates: dict[str, Any]) -> list[dict[str, Any]]:
    entries, _ = load(path, for_change=True)
    for e in entries:
        if e["id"] == entry_id:
            e.update(updates)
    _write_entries(path, entries)
    return entries


def delete_entry(path: Path, entry_id: str) -> list[dict[str, Any]]:
    entries, _ = load(path, for_change=True)
    entries = [e for e in entries if e["id"] != entry_id]
    _write_entries(path, entries)
    return entries


def reorder(path: Path, order: list[tuple[str, str]]) -> list[dict[str, Any]]:
    """Apply a manual order from the UI: (id, group) pairs in display order.

    The YAML list order is the display order (groups appear in order of their first
    tile). Entries not in `order` (e.g. disabled ones) keep their place at the end.
    """
    entries, _ = load(path, for_change=True)
    by_id = {e["id"]: e for e in entries}
    ordered = []
    for entry_id, group in order:
        e = by_id.pop(entry_id, None)
        if e is not None:
            e["group"] = "" if group == "General" and not e.get("group") else group
            ordered.append(e)
    entries = ordered + [e for e in entries if e["id"] in by_id]
    _write_entries(path, entries)
    return entries


def _write_entries(path: Path, entries: list[dict]) -> None:
    body = yaml.dump({"entries": entries}, allow_unicode=True, sort_keys=False, default_flow_style=False)
    atomic_write_text(path, _HEADER + "\n" + body)

