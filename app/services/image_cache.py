"""Download remote images, downscale, and cache them on disk.

Used for dashboard link-tile background images: the user supplies a URL,
we fetch it once, shrink it to a sane size, and serve the local copy.
Pictures uploaded for a tile are stored the same way (see save_upload).
"""
import hashlib
import io
import re
import ssl
import time
import urllib.request
import uuid
from pathlib import Path

from PIL import Image

MAX_WIDTH = 800          # downscale anything wider than this
MAX_BYTES = 8 * 1024 * 1024   # refuse to download more than 8 MB
JPEG_QUALITY = 80
PREVIEW_MIN = 96         # smaller images (favicons) make no preview; the tile shows its area icon
PREVIEW_CANVAS = (480, 270)   # same shape as the tile's preview area


def _cache_dir() -> Path:
    from ..config import get_config
    d = get_config().dashboard_file.parent / "tile_bg"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _key(url: str) -> str:
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


def cached_path_for(url: str) -> Path:
    return _cache_dir() / f"{_key(url)}.jpg"


def _preview_path(url: str) -> Path:
    # own key space: previews made by older versions (cropped logos) are not reused
    return _cache_dir() / f"{_key('preview2:' + url)}.png"


UPLOAD_PREFIX = "/dashboard/bg/"     # bg_image value of an uploaded picture
_UPLOAD_NAME = re.compile(r"^[0-9a-f]{32}\.jpg$")


def _uploads_dir() -> Path:
    from ..config import get_config
    d = get_config().dashboard_file.parent / "tile_uploads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _to_jpeg(img: Image.Image, background=(255, 255, 255)) -> Image.Image:
    """Flatten transparency / palette onto a solid colour."""
    if img.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", img.size, background)
        rgba = img.convert("RGBA")
        bg.paste(rgba, mask=rgba.split()[-1])
        return bg
    return img.convert("RGB")


def save_upload(data: bytes) -> str:
    """Store an uploaded tile background (downscaled JPEG); returns its bg_image value.

    Raises ValueError for files that are too big or not an image.
    """
    if len(data) > MAX_BYTES:
        raise ValueError("Bild ist größer als 8 MB")
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        raise ValueError("Datei ist kein Bild")
    img = _to_jpeg(img)
    if img.width > MAX_WIDTH:
        img = img.resize((MAX_WIDTH, round(img.height * MAX_WIDTH / img.width)), Image.LANCZOS)
    name = f"{uuid.uuid4().hex}.jpg"
    img.save(_uploads_dir() / name, "JPEG", quality=JPEG_QUALITY, optimize=True)
    return UPLOAD_PREFIX + name


def upload_path(name: str) -> Path | None:
    """Path of an uploaded picture, or None for anything that is not one of ours."""
    p = _uploads_dir() / name
    return p if _UPLOAD_NAME.match(name) and p.is_file() else None


def delete_upload(bg_image: str) -> None:
    """Remove the file behind an uploaded bg_image value; other values are ignored."""
    if (bg_image or "").startswith(UPLOAD_PREFIX):
        if p := upload_path(bg_image[len(UPLOAD_PREFIX):]):
            p.unlink(missing_ok=True)


def get_or_fetch(url: str) -> Path | None:
    """Return the local cached (resized) copy of a tile background image, downloading if needed."""
    # urllib would also open file:// and ftp:// URLs
    if not url or not url.lower().startswith(("http://", "https://")):
        return None
    dest = cached_path_for(url)
    if dest.exists():
        return dest
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Helm/1.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = resp.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            return None
        img = Image.open(io.BytesIO(data))
        img.load()
        img = _to_jpeg(img)
        if img.width > MAX_WIDTH:
            img = img.resize((MAX_WIDTH, round(img.height * MAX_WIDTH / img.width)), Image.LANCZOS)
        img.save(dest, "JPEG", quality=JPEG_QUALITY, optimize=True)
        return dest
    except Exception:
        return None


# ── Automatic link-tile pictures: preview and header icon ─────────────────────
# The dashboard router downloads a device's images; here they are checked, brought
# into shape and kept on disk per tile URL. A stored picture is served while it is
# fresh and also when the device cannot be reached later, so a tile does not lose
# its picture because a PLC answered too slowly once.

FRESH_SECONDS = 24 * 3600
ICON_SIZE = 64           # header icons are shown at 20 px; 64 is enough for any zoom


def preview_path(page_url: str) -> Path:
    # own key space: previews made by older versions (other layout) are not reused
    return _cache_dir() / f"{_key('page3:' + page_url)}.png"


def icon_paths(page_url: str) -> tuple[Path, Path]:
    """(PNG, SVG) — an icon is stored as one of the two."""
    stem = _key("icon1:" + page_url)
    return _cache_dir() / f"{stem}.icon.png", _cache_dir() / f"{stem}.icon.svg"


def is_fresh(path: Path) -> bool:
    try:
        return time.time() - path.stat().st_mtime < FRESH_SECONDS
    except OSError:
        return False


def _open(data: bytes) -> Image.Image | None:
    """Decode image bytes (for an .ico: its largest picture); None if it is no image."""
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
        return img.convert("RGBA")
    except Exception:
        return None


def _is_blank(img: Image.Image) -> bool:
    """Fully transparent or one single colour: nothing to see."""
    lo, hi = img.getchannel("A").getextrema()
    if hi == 0:
        return True
    return lo == hi and all(a == b for a, b in img.convert("RGB").getextrema())


def _trim(img: Image.Image) -> tuple[Image.Image, tuple[int, int, int] | None]:
    """Cut away an empty border, so a logo with uneven margins ends up centred.

    Returns the trimmed image and the border colour (None for a transparent border
    or an image without a plain border, i.e. a photo)."""
    from PIL import ImageChops
    alpha = img.getchannel("A")
    if alpha.getextrema()[0] < 255:
        box = alpha.getbbox()
        return (img.crop(box) if box else img), None
    rgb = img.convert("RGB")
    w, h = rgb.size
    corners = [rgb.getpixel(p) for p in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1))]
    if any(max(c[i] for c in corners) - min(c[i] for c in corners) > 12 for i in range(3)):
        return img, None
    bg = corners[0]
    diff = ImageChops.difference(rgb, Image.new("RGB", rgb.size, bg)).convert("L")
    box = diff.point(lambda v: 255 if v > 16 else 0).getbbox()
    if box and box[2] - box[0] >= 8 and box[3] - box[1] >= 8:
        img = img.crop(box)
    return img, bg


def make_preview(data: bytes) -> bytes | None:
    """Tile preview (PNG, always PREVIEW_CANVAS) from a page's preview image or large
    icon; None if `data` is no usable image.

    A screenshot-like picture (opaque, landscape, at least 400 px wide) fills the
    canvas. Anything else is a logo or icon: its empty border is cut off and it is
    fitted whole into the middle of the canvas, on its own background colour or on
    transparency, so nothing is cropped and nothing sits in a corner."""
    from PIL import ImageOps
    img = _open(data)
    if img is None or img.width < PREVIEW_MIN or img.height < PREVIEW_MIN // 2 or _is_blank(img):
        return None
    cw, ch = PREVIEW_CANVAS
    opaque = img.getchannel("A").getextrema()[0] == 255
    if opaque and img.width >= 400 and 1.5 <= img.width / img.height <= 2.2:
        out = ImageOps.fit(img, PREVIEW_CANVAS, Image.LANCZOS, centering=(0.5, 0.5))
    else:
        logo, bg = _trim(img)
        # fit inside the canvas with a margin, never enlarge more than 2x
        scale = min((cw - 80) / logo.width, (ch - 70) / logo.height, 2.0)
        logo = logo.resize((max(1, round(logo.width * scale)), max(1, round(logo.height * scale))), Image.LANCZOS)
        out = Image.new("RGBA", PREVIEW_CANVAS, (*bg, 255) if bg else (0, 0, 0, 0))
        out.paste(logo, ((cw - logo.width) // 2, (ch - logo.height) // 2), logo)
    buf = io.BytesIO()
    out.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def make_icon(data: bytes) -> tuple[bytes, str] | None:
    """Header icon from whatever a device delivers as its favicon: (bytes, "png" | "svg"),
    or None if it is no usable image.

    The content decides, not the Content-Type header: embedded web servers often
    send .ico files as application/octet-stream, or an HTML error page as an icon."""
    head = data[:4096].lstrip().lower()
    if head.startswith((b"<?xml", b"<svg", b"<!doctype svg")) and b"<svg" in head:
        return data, "svg"
    img = _open(data)
    if img is None or min(img.size) < 8 or _is_blank(img):
        return None
    if max(img.size) > ICON_SIZE:
        img.thumbnail((ICON_SIZE, ICON_SIZE), Image.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue(), "png"


def invalidate(url: str) -> None:
    try:
        p = cached_path_for(url)
        if p.exists():
            p.unlink()
    except Exception:
        pass
