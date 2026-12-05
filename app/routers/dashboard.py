from ..templates import templates
import asyncio
import os
import re
import time
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from ..web import File, Form, HTTPException, Request, Router, UploadFile
from starlette.responses import FileResponse, HTMLResponse, Response

from ..config import get_config
from ..services.fsutil import spawn
from ..services.lighthouse_client import push_dashboard as _push_dashboard
from ..services.dashboard_store import (
    add_entry,
    delete_entry,
    link_url,
    load,
    reorder,
    save_raw,
    update_entry,
)

router = Router(prefix="/dashboard")

_FAIL_TTL = 300              # retry unreachable devices after 5 min
_PAGE_TTL = 60               # the icon and the preview of a tile share one fetch of its page
_PAGE_MAX_BYTES = 256 * 1024
_ICON_MAX_BYTES = 512 * 1024
_PREVIEW_MAX_BYTES = 8 * 1024 * 1024
_PER_HOST = 2                # parallel requests per device: PLC web servers accept very few

_failed: dict[str, float] = {}                 # "<kind>:<url>" -> not before (monotonic)
_refresh: set[str] = set()                     # tile URLs whose pictures are rebuilt on next use
_inflight: dict[str, asyncio.Task] = {}        # running builds / page fetches, shared by all requests
_pages: dict[str, tuple[float, tuple]] = {}    # tile URL -> (expiry, (base, parser))
_host_limits: dict[str, asyncio.Semaphore] = {}


def _valid_area(area: str) -> str:
    from ..services.areas import KEYS
    return area if area in KEYS else ""


def _path():
    return get_config().dashboard_file


def _tile_urls(field: str) -> dict[str, list[str]]:
    """URLs configured on a tile, as the page requests them, each with the addresses
    to try. Only these may be fetched server-side (no open SSRF proxy).

    A URL entered without a scheme is linked as https://; devices in a plant mostly
    speak plain HTTP only, so http:// is tried as well."""
    entries, _ = load(_path())
    urls: dict[str, list[str]] = {}
    for e in entries:
        raw = (e.get(field) or "").strip()
        u = link_url(raw)
        if not u.lower().startswith(("http://", "https://")):
            continue
        # scheme added by us: the device may only speak plain HTTP
        urls[u] = [u, "http://" + raw] if u != raw else [u]
    return urls


def _same_device(candidates: list[str], *pages: str) -> list[str]:
    """Only pictures on the device itself are fetched: what a tile's page refers to
    must not send Helm to other hosts of the plant network."""
    hosts = {urlsplit(p).hostname for p in pages if p}
    return [c for c in candidates if urlsplit(c).hostname in hosts]


class _PageImages(HTMLParser):
    """Collect image references from a page's <meta>/<link> tags."""

    def __init__(self):
        super().__init__()
        self.meta: list[str] = []
        self.touch: list[str] = []
        self.icons: list[tuple[int, str]] = []   # (declared size, href); SVG counts as large
        self.refresh = ""                        # target of <meta http-equiv="refresh">

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "meta" and (a.get("property") or a.get("name", "")).lower() in ("og:image", "twitter:image"):
            if a.get("content"):
                self.meta.append(a["content"])
        elif tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            m = re.search(r"url\s*=\s*['\"]?([^'\";]+)", a.get("content", ""), re.I)
            if m:
                self.refresh = m.group(1).strip()
        elif tag == "link" and a.get("href"):
            rel = a.get("rel", "").lower().split()
            if "apple-touch-icon" in rel or "apple-touch-icon-precomposed" in rel:
                self.touch.append(a["href"])
            elif "icon" in rel:
                svg = "svg" in a.get("type", "").lower() or a["href"].lower().split("?")[0].endswith(".svg")
                size = max((int(x) for x in a.get("sizes", "").lower().replace("x", " ").split() if x.isdigit()), default=0)
                self.icons.append((1024 if svg else size, a["href"]))

    @property
    def empty(self) -> bool:
        return not (self.meta or self.touch or self.icons)


def _client():
    import httpx   # loaded on first use: not needed by installations without link tiles
    # verify=False: device web UIs usually have self-signed certificates.
    # Generous read timeout: small controllers take seconds for a TLS handshake.
    # Redirects are followed by _get itself, so it can check where they lead.
    return httpx.AsyncClient(timeout=httpx.Timeout(10, connect=4), follow_redirects=False, verify=False,
                             headers={"User-Agent": "Helm/1.0"})


_MAX_REDIRECTS = 5


def _redirects_to_other_hosts() -> bool:
    """HELM_TILE_REDIRECTS_ANY_HOST=1: tile pictures may follow a redirect to another
    host. Off by default: a device (or a picture URL) could otherwise send Helm to
    any address of the plant network. Redirects on the same host always work."""
    return os.environ.get("HELM_TILE_REDIRECTS_ANY_HOST", "").strip().lower() in ("1", "true", "yes", "on")


async def _get(client, url: str, max_bytes: int, truncate: bool = False) -> tuple[bytes, str] | None:
    """Body and final URL of a GET, or None. Redirects are followed only on the
    requested host (see _redirects_to_other_hosts)."""
    host = urlsplit(url).hostname
    for _ in range(_MAX_REDIRECTS + 1):
        got = await _get_once(client, url, max_bytes, truncate)
        if not isinstance(got, str):
            return got
        target = urljoin(url, got)
        if not target.lower().startswith(("http://", "https://")):
            return None
        if urlsplit(target).hostname != host and not _redirects_to_other_hosts():
            return None
        url = target
    return None


async def _get_once(client, url: str, max_bytes: int, truncate: bool) -> tuple[bytes, str] | str | None:
    """One GET: (body, URL), the Location of a redirect, or None. At most _PER_HOST
    requests run against one device at a time, and a connection error is retried
    once: both are what makes pictures of slow embedded web servers arrive reliably."""
    import httpx
    if len(_host_limits) > 256:
        _host_limits.clear()       # requests under way keep their own semaphore
    limit = _host_limits.setdefault(urlsplit(url).netloc.lower(), asyncio.Semaphore(_PER_HOST))
    async with limit:
        for attempt in (1, 2):
            try:
                async with client.stream("GET", url) as resp:
                    if resp.is_redirect:
                        return resp.headers.get("location") or None
                    if resp.status_code != 200:
                        return None
                    chunks, size = [], 0
                    async for chunk in resp.aiter_bytes():
                        chunks.append(chunk)
                        size += len(chunk)
                        if size > max_bytes:
                            if not truncate:
                                return None
                            break
                    return b"".join(chunks)[:max_bytes] if truncate else b"".join(chunks), str(resp.url)
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt == 1:
                    await asyncio.sleep(0.5)
            except Exception:
                return None
    return None


async def _shared(key: str, make) -> object:
    """Run `make()` once for all requests that ask for `key` at the same time. The
    work goes on if the asking browser disconnects (the next request needs it too)."""
    task = _inflight.get(key)
    if task is None:
        task = _inflight[key] = asyncio.create_task(make())
        task.add_done_callback(lambda _t: _inflight.pop(key, None))
    return await asyncio.shield(task)


async def _fetch_page(urls: list[str]) -> tuple[str, _PageImages]:
    """Fetch the start of a tile's page; returns its final URL and the image references in it."""
    async with _client() as client:
        for url in urls:
            got = await _get(client, url, _PAGE_MAX_BYTES, truncate=True)
            if not got:
                continue
            data, base = got
            parser = _PageImages()
            try:
                parser.feed(data.decode("utf-8", errors="ignore"))
            except Exception:
                pass
            # start pages of devices are often only a forward to the real UI
            if parser.empty and parser.refresh:
                target = urljoin(base, parser.refresh)
                if _same_device([target], base, url) and (nxt := await _get(client, target, _PAGE_MAX_BYTES, truncate=True)):
                    try:
                        follow = _PageImages()
                        follow.feed(nxt[0].decode("utf-8", errors="ignore"))
                        return nxt[1], follow
                    except Exception:
                        pass
            return base, parser
    return "", _PageImages()


async def _page(url: str, urls: list[str]) -> tuple[str, _PageImages]:
    hit = _pages.get(url)
    if hit and time.monotonic() < hit[0]:
        return hit[1]
    result = await _shared("page:" + url, lambda: _fetch_page(urls))
    if len(_pages) >= 256:
        _pages.clear()
    _pages[url] = (time.monotonic() + _PAGE_TTL, result)
    return result


def _absolute(base: str, refs: list[str]) -> list[str]:
    urls = (urljoin(base, r) for r in refs)
    return [u for u in dict.fromkeys(urls) if u.lower().startswith(("http://", "https://"))]


def _origins(*urls: str) -> list[str]:
    parts = (urlsplit(u) for u in urls if u)
    return list(dict.fromkeys(f"{p.scheme}://{p.netloc}" for p in parts if p.netloc))


async def _build_preview(url: str, urls: list[str]):
    """Only a page's preview image or a large icon makes a preview; for anything
    else the tile shows the icon of its area instead of a blown-up favicon."""
    from ..services.fsutil import atomic_write_bytes
    from ..services.image_cache import make_preview, preview_path
    base, page = await _page(url, urls)
    if not base:
        return None
    large_icons = [h for size, h in sorted(page.icons, reverse=True) if size >= 120]
    loop = asyncio.get_running_loop()
    async with _client() as client:
        for candidate in _same_device(_absolute(base, page.meta + page.touch + large_icons), base, *urls):
            got = await _get(client, candidate, _PREVIEW_MAX_BYTES)
            if got and (png := await loop.run_in_executor(None, make_preview, got[0])):
                dest = preview_path(url)
                atomic_write_bytes(dest, png)
                return dest
    return None


async def _build_icon(url: str, urls: list[str]):
    """The icon the page announces (SVG or the largest), else /favicon.ico."""
    from ..services.fsutil import atomic_write_bytes
    from ..services.image_cache import icon_paths, make_icon
    base, page = await _page(url, urls)
    refs = [h for _, h in sorted(page.icons, reverse=True)] + page.touch
    candidates = _same_device(_absolute(base, refs), base, *urls) if base else []
    # without a (readable) page the usual place is still worth a try, on every address
    candidates += [o + "/favicon.ico" for o in _origins(base, *urls)]
    loop = asyncio.get_running_loop()
    async with _client() as client:
        for candidate in dict.fromkeys(candidates):
            got = await _get(client, candidate, _ICON_MAX_BYTES)
            if got and (made := await loop.run_in_executor(None, make_icon, got[0])):
                data, ext = made
                png, svg = icon_paths(url)
                dest, other = (svg, png) if ext == "svg" else (png, svg)
                atomic_write_bytes(dest, data)
                other.unlink(missing_ok=True)
                return dest
    return None


async def _build_background(url: str):
    from ..services.fsutil import atomic_write_bytes
    from ..services.image_cache import MAX_BYTES, cached_path_for, make_background
    async with _client() as client:
        got = await _get(client, url, MAX_BYTES)
    if got and (jpeg := await asyncio.get_running_loop().run_in_executor(None, make_background, got[0])):
        dest = cached_path_for(url)
        atomic_write_bytes(dest, jpeg)
        return dest
    return None


async def _picture(kind: str, url: str, stored: list, build):
    """The stored picture of a tile, built or renewed if needed.

    Fresh file: served as is. Otherwise it is rebuilt; if that fails (device off,
    too slow) the old file is served for as long as there is one and the device is
    left alone for _FAIL_TTL. Returns None only if there has never been a picture."""
    have = max((p for p in stored if p.is_file()), key=lambda p: p.stat().st_mtime, default=None)
    from ..services.image_cache import is_fresh
    key = f"{kind}:{url}"
    if have and is_fresh(have) and key not in _refresh:
        return have
    now = time.monotonic()
    if _failed.get(key, 0) > now:
        return have
    try:
        built = await _shared(key, build)
    except Exception:
        built = None
    _refresh.discard(key)
    if built:
        _failed.pop(key, None)
        return built
    if len(_failed) >= 512:
        _failed.clear()
    _failed[key] = now + _FAIL_TTL
    return have


def _refresh_tile(url: str, bg_image: str = "") -> None:
    """After a tile was edited: fetch its pictures again instead of trusting the
    cache - icon and preview from the device, the background from its URL."""
    url = link_url(url)
    keys = [f"preview:{url}", f"icon:{url}"]
    if bg_image and not bg_image.startswith("/"):       # an uploaded picture has no source to ask
        keys.append("bg:" + link_url(bg_image))
    for key in keys:
        _refresh.add(key)
        _failed.pop(key, None)
    _pages.pop(url, None)


# the browser may keep a picture for an hour; an edited tile asks with a new URL (&t=)
_IMG_HEADERS = {"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}


@router.get("/og-image")
async def og_image(url: str):
    """Preview for a link tile, fetched and cached by Helm (the browser may not reach the device)."""
    from ..services.image_cache import preview_path
    urls = _tile_urls("url").get(url)
    if not urls or not url.lower().startswith(("http://", "https://")):
        raise HTTPException(404)
    path = await _picture("preview", url, [preview_path(url)], lambda: _build_preview(url, urls))
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png", headers=_IMG_HEADERS)


@router.get("/favicon")
async def tile_favicon(url: str):
    """Icon for a link tile's header. Fetched by Helm, so self-signed certificates and
    devices the browser cannot reach directly work too."""
    from ..services.image_cache import icon_paths
    urls = _tile_urls("url").get(url)
    if not urls or not url.lower().startswith(("http://", "https://")):
        raise HTTPException(404)
    path = await _picture("icon", url, list(icon_paths(url)), lambda: _build_icon(url, urls))
    if not path:
        raise HTTPException(404)
    if path.suffix == ".svg":
        # served from Helm's origin: keep a device's SVG from running script if opened directly
        return FileResponse(path, media_type="image/svg+xml",
                            headers={**_IMG_HEADERS, "Content-Security-Policy": "sandbox"})
    return FileResponse(path, media_type="image/png", headers=_IMG_HEADERS)


@router.get("/tile-bg")
async def tile_bg(url: str):
    """Serve a locally cached + downscaled copy of a tile background image."""
    from ..services.image_cache import cached_path_for
    if not url or url not in _tile_urls("bg_image"):
        raise HTTPException(404)
    # Kept like the icon and the preview: renewed once a day and when the tile is
    # saved; if the picture cannot be fetched then, the copy we have is shown on.
    path = await _picture("bg", url, [cached_path_for(url)], lambda: _build_background(url))
    if not path:
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg", headers=_IMG_HEADERS)


def _schedule_push():
    cfg = get_config()
    if cfg.lighthouses:
        spawn(_push_dashboard(cfg))


def _group(entries: list[dict]) -> dict[str, list]:
    groups: dict[str, list] = {}
    for e in entries:
        if e.get("enabled", True):
            groups.setdefault(e.get("group") or "General", []).append(e)
    return groups


def _tiles(request: Request, entries: list[dict]) -> HTMLResponse:
    return templates.TemplateResponse(request, "dashboard/_tiles.html", {"groups": _group(entries)})


@router.get("", response_class=HTMLResponse)
async def dashboard(request: Request):
    entries, raw = load(_path())
    return templates.TemplateResponse(
        request, "dashboard/dashboard.html",
        {"groups": _group(entries), "raw": raw, "entry_count": len(entries)},
    )


@router.get("/raw", response_class=HTMLResponse)
async def get_raw(request: Request):
    _, raw = load(_path())
    return templates.TemplateResponse(request, "dashboard/_raw.html", {"raw": raw})


@router.post("/raw", response_class=HTMLResponse)
async def post_raw(request: Request, raw: str = Form(...)):
    try:
        entries = save_raw(_path(), raw)
    except Exception as e:
        raise HTTPException(400, f"Invalid YAML: {e}")
    _schedule_push()
    return _tiles(request, entries)


@router.post("/entries", response_class=HTMLResponse)
async def create_entry(
    request: Request,
    name: str = Form(...),
    url: str = Form(...),
    type: str = Form("link"),
    icon: str = Form(""),
    bg_image: str = Form(""),
    username: str = Form(""),
    password: str = Form(""),
    remarks: str = Form(""),
    group: str = Form(""),
    area: str = Form(""),
    chart_views: str = Form(""),
):
    entry = dict(name=name, url=url, type=type, icon=icon, bg_image=bg_image,
                 username=username, password=password,
                 remarks=remarks, group=group, area=_valid_area(area), chart_views=chart_views, enabled=True)
    entries = add_entry(_path(), entry)
    _schedule_push()
    return _tiles(request, entries)


def _entry(entry_id: str) -> dict | None:
    return next((e for e in load(_path())[0] if e["id"] == entry_id), None)


@router.get("/bg/{name}")
async def uploaded_bg(name: str):
    """A tile background picture uploaded through the UI."""
    from ..services.image_cache import upload_path
    if not (path := upload_path(name)):
        raise HTTPException(404)
    return FileResponse(path, media_type="image/jpeg")


@router.post("/entries/{entry_id}/bg", response_class=HTMLResponse)
async def upload_bg(request: Request, entry_id: str, file: UploadFile = File(...)):
    from ..services.image_cache import MAX_BYTES, delete_upload, save_upload
    if not (e := _entry(entry_id)):
        raise HTTPException(404)
    data = await file.read(MAX_BYTES + 1)
    try:
        bg = await asyncio.get_running_loop().run_in_executor(None, save_upload, data)
    except ValueError as err:
        raise HTTPException(400, str(err))
    delete_upload(e.get("bg_image", ""))
    entries = update_entry(_path(), entry_id, {"bg_image": bg})
    _schedule_push()
    return _tiles(request, entries)


@router.delete("/entries/{entry_id}", response_class=HTMLResponse)
async def remove_entry(request: Request, entry_id: str):
    from ..services.image_cache import delete_upload
    if e := _entry(entry_id):
        delete_upload(e.get("bg_image", ""))
    entries = delete_entry(_path(), entry_id)
    _schedule_push()
    return _tiles(request, entries)


@router.put("/entries/{entry_id}", response_class=HTMLResponse)
async def edit_entry(
    request: Request,
    entry_id: str,
    name: str = Form(...),
    url: str = Form(...),
    type: str = Form("link"),
    icon: str = Form(""),
    bg_image: str = Form(""),
    username: str = Form(""),
    password: str = Form(""),
    remarks: str = Form(""),
    group: str = Form(""),
    area: str = Form(""),
    enabled: str = Form("true"),
    chart_views: str = Form(""),
):
    from ..services.image_cache import delete_upload, invalidate
    if (e := _entry(entry_id)) and e.get("bg_image") and e["bg_image"] != bg_image:
        invalidate(e["bg_image"])
        delete_upload(e["bg_image"])
    updates = dict(name=name, url=url, type=type, icon=icon, bg_image=bg_image,
                   username=username, password=password,
                   remarks=remarks, group=group, area=_valid_area(area), chart_views=chart_views,
                   enabled=(enabled.lower() == "true"))
    entries = update_entry(_path(), entry_id, updates)
    # saving a tile is also the way to say "look at the device again"
    _refresh_tile(url, bg_image)
    _schedule_push()
    return _tiles(request, entries)


@router.post("/order", status_code=204)
async def save_order(request: Request):
    """Persist drag & drop order; the page already shows it, so nothing is re-rendered.
    Body: [{"id": …, "group": …}, …] in display order."""
    try:
        order = [(str(i["id"]), str(i["group"])) for i in await request.json()]
    except Exception:
        raise HTTPException(422, "Expected a list of {id, group}")
    reorder(_path(), order)
    _schedule_push()
    return Response(status_code=204)
