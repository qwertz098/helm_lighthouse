"""This version, and which versions of the other side of the sync it works with.

MIN_*: from this version on the sync works; newer things may not run yet.
RECOMMENDED_*: from this version on everything this one offers works.
Raise a number when a change needs the other side updated, and note it in
CHANGELOG.md under "Achtung beim Update". Shown on the settings page; a
Lighthouse also shows it for every Helm (overview).
"""
import os
import re
import subprocess
from pathlib import Path

# Helms a Lighthouse of this version works with.
MIN_HELM = "0.1.0"
RECOMMENDED_HELM = "0.1.1"          # sends its whole history (archive too) when it connects
RELEASE_SENT_SINCE = "0.1.1"        # a Helm that sends no release is older than this

# Lighthouses a Helm of this version works with.
MIN_LIGHTHOUSE = "0.1.0"
RECOMMENDED_LIGHTHOUSE = "0.1.1"    # takes the archived history (older ones are not sent it)

# Things the other side asks for before using them (GET /api/sync/version).
FEATURES = ["archived-history", "backup", "docs-sync"]


def _release() -> str:
    """APP_RELEASE (set at image build time), else `git describe` for a source
    checkout, else "dev"."""
    release = os.environ.get("APP_RELEASE", "").strip()
    if release:
        return release
    try:
        out = subprocess.run(
            ["git", "describe", "--tags", "--always", "--dirty"],
            cwd=Path(__file__).resolve().parent.parent,
            capture_output=True, text=True, timeout=2,
        )
        return out.stdout.strip() or "dev"
    except Exception:
        return "dev"


RELEASE = _release()


def parse(release: str | None) -> tuple[int, int, int] | None:
    """(0, 1, 0) for "v0.1.0", "0.1.0" or "v0.1.0-3-gabc1234"; None for "dev" and
    the like."""
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", (release or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def older_than(release: str | None, version: str) -> bool:
    """Is `release` known and older than `version`? Unknown releases are not."""
    have = parse(release)
    return have is not None and have < parse(version)
