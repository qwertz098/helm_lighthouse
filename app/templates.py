import os
import subprocess
from pathlib import Path

from starlette.templating import Jinja2Templates

from .assets import FROZEN, asset as _asset
from .config import get_config
from .services import plantdoc as _plantdoc

templates = Jinja2Templates(directory="templates")
# in the image the templates cannot change: do not look at their files for every page
templates.env.auto_reload = not FROZEN

def _site_name() -> str:
    try:
        return get_config().site_name
    except Exception:
        return "Helm"

def _app_mode() -> str:
    try:
        return get_config().mode
    except Exception:
        return "helm"

from .services.dashboard_store import link_url as _safe_url

templates.env.filters["safe_url"] = _safe_url



def _release_version() -> str:
    """Release shown in the UI: APP_RELEASE (set at image build time), else
    `git describe` for a source checkout, else "dev"."""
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


templates.env.globals["app_release"] = _release_version()
templates.env.globals["asset"] = _asset
templates.env.globals["plantdoc"] = lambda: _plantdoc.current()   # menu item PlanQ, when there is one
templates.env.globals["site_name"] = _site_name
templates.env.globals["app_mode"] = _app_mode


def _tile_area(tile: dict) -> str:
    from .services.areas import area_of
    return area_of(tile, get_config().tile_areas)

templates.env.globals["tile_area"] = _tile_area

from .services.areas import LABELS as _AREA_LABELS
templates.env.globals["area_labels"] = _AREA_LABELS
