from ..templates import templates
import html
from pathlib import Path
from ..web import File, Form, HTTPException, Request, Router, UploadFile
from starlette.responses import FileResponse, HTMLResponse, Response

from ..config import get_config
from ..security import read_upload, upload_limit
from ..services import doc_store
from ..services.doc_store import create_folder, extract_zip, file_info, save_file
from ..services.markdown_render import render_markdown

router = Router(prefix="/files")

def _decode_text(data: bytes, cut: bool = False) -> str:
    """Text files are not always UTF-8: files written by Windows tools are usually
    Windows-1252, which is tried next and cannot fail outright."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        if cut and e.start >= len(data) - 3:      # only the character at the cut is incomplete
            return data[:e.start].decode("utf-8-sig")
        return data.decode("cp1252", errors="replace")


PREVIEW_TEXT_BYTES = 1024 * 1024
PREVIEW_EXTENSIONS ={".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".md", ".txt"}


HELMS = "Helms"          # docs_sync.HELMS_FOLDER: on the Lighthouse one folder per Helm


async def _helm_folders(cfg) -> list[dict]:
    """On the Lighthouse every connected Helm has its folder Helms/<name>/, also
    before it sent anything: files put there reach the Helm (if it takes them).
    Returns the Helms with folder, last contact and release."""
    from datetime import datetime, timezone
    from ..db import get_db
    from ..services import docs_sync
    from .overview import _ago
    db = await get_db()
    async with db.execute("SELECT site_name, site_id, last_seen, release FROM sync_instances "
                          "WHERE NOT revoked AND site_id IS NOT NULL AND site_id != ''") as cur:
        rows = await cur.fetchall()
    now, out = datetime.now(timezone.utc), []
    for r in rows:
        name = docs_sync.helm_folder_name(r["site_name"], r["site_id"])
        try:
            (cfg.docs_dir / HELMS / name).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        online, seen = _ago(r["last_seen"], now)
        out.append({"name": r["site_name"], "folder": f"{HELMS}/{name}", "online": online,
                    "seen": seen, "release": r["release"]})
    known = {h["folder"] for h in out}
    helms_dir = cfg.docs_dir / HELMS
    for d in sorted(helms_dir.iterdir()) if helms_dir.is_dir() else []:   # of revoked Helms
        if d.is_dir() and not d.name.startswith(".") and f"{HELMS}/{d.name}" not in known:
            out.append({"name": d.name, "folder": f"{HELMS}/{d.name}", "former": True})
    return sorted(out, key=lambda h: h["name"].lower())


# ── Panes ─────────────────────────────────────────────────────────────────────
# Two panes side by side. On the Lighthouse the left one shows its own files (all
# but Helms/), the right one the folder of one Helm. On a Helm both show its files.

def _lighthouse(cfg) -> bool:
    return cfg.mode == "lighthouse"


def _skip(cfg, side: str) -> tuple[str, ...]:
    return (HELMS,) if _lighthouse(cfg) and side == "L" else ()


def _under(rel: str, root: str) -> bool:
    return rel == root or not root or rel.startswith(root + "/")


async def _pane(cfg, side: str, root: str, path: str, helms: list | None = None) -> dict:
    side = "R" if side == "R" else "L"
    root, path = (root or "").strip("/"), (path or "").strip("/")
    helm = None
    if _lighthouse(cfg) and side == "R":
        helms = helms if helms is not None else await _helm_folders(cfg)
        by_folder = {h["folder"]: h for h in helms}
        if root not in by_folder:
            root = helms[0]["folder"] if helms else ""
        helm = by_folder.get(root)
    else:
        root = ""
    try:
        target = doc_store._safe_path(cfg.docs_dir, path)
        ok = target.is_dir() and _under(path, root) and not (
            _skip(cfg, side) and _under(path, HELMS) and path)
    except ValueError:
        ok = False
    if not ok:
        path = root
    return {"side": side, "root": root, "path": path, "helm": helm, "helms": helms or [],
            "no_helm": _lighthouse(cfg) and side == "R" and not root}


def _check_items(cfg, pane: dict, rels: list[str]) -> list[str]:
    """Paths the pane may act on: inside its root, never the root itself."""
    out = []
    for rel in rels:
        rel = (rel or "").strip("/")
        if not rel or rel == pane["root"] or not _under(rel, pane["root"]) or (
                _skip(cfg, pane["side"]) and _under(rel, HELMS)):
            raise HTTPException(400, f"Not allowed here: {rel!r}")
        out.append(rel)
    if not out:
        raise HTTPException(400, "Nothing selected")
    return out


def _listing(cfg, pane: dict) -> dict:
    base = cfg.docs_dir
    target = doc_store._safe_path(base, pane["path"])
    dirs, files = [], []
    skip = _skip(cfg, pane["side"])
    for item in sorted(target.iterdir(), key=lambda p: (p.name.lower())) if target.is_dir() else []:
        rel = doc_store.rel_of(base, item)
        if item.name.startswith(".") or item.is_symlink() or rel in skip:
            continue
        if item.is_dir():
            dirs.append({"name": item.name, "path": rel})
        else:
            st = item.stat()
            files.append({"name": item.name, "path": rel, "size": st.st_size, "mtime": st.st_mtime})
    root, crumbs = pane["root"], []
    title = (pane["helm"] or {}).get("name") or ("Lighthouse" if _lighthouse(cfg) else "Files")
    crumbs.append({"name": title, "path": root})
    rest = pane["path"][len(root):].strip("/") if root else pane["path"]
    acc = root
    for part in rest.split("/") if rest else []:
        acc = f"{acc}/{part}" if acc else part
        crumbs.append({"name": part, "path": acc})
    return {"dirs": dirs, "files": files, "crumbs": crumbs, "title": title,
            "tree": doc_store.tree(base, root, pane["path"], skip)}


async def _render_pane(request: Request, cfg, side: str, root: str, path: str, helms=None):
    pane = await _pane(cfg, side, root, path, helms)
    ctx = {"pane": pane, "preview_extensions": PREVIEW_EXTENSIONS, "lighthouse": _lighthouse(cfg),
           **({} if pane["no_helm"] else _listing(cfg, pane))}
    return templates.TemplateResponse(request, "docs/_pane.html", ctx)


def _changed() -> Response:
    """Done: the page reloads both panes (both may show what changed)."""
    return Response(status_code=204, headers={"HX-Trigger": "filesChanged"})


@router.get("", response_class=HTMLResponse)
async def browse(request: Request, l: str = "", r: str = "", rr: str = "", path: str = ""):
    cfg = get_config()
    helms = await _helm_folders(cfg) if _lighthouse(cfg) else None
    if path:                                    # old links: /files?path=…
        if _lighthouse(cfg) and _under(path, HELMS) and path != HELMS:
            rr, r = "/".join(path.split("/")[:2]), path
        else:
            l = path
    left = await _pane(cfg, "L", "", l, helms)
    right = await _pane(cfg, "R", rr, r or rr, helms)
    panes = []
    for pane in (left, right):
        panes.append({"pane": pane, **({} if pane["no_helm"] else _listing(cfg, pane))})
    return templates.TemplateResponse(request, "docs/browser.html", {
        "panes": panes, "preview_extensions": PREVIEW_EXTENSIONS, "lighthouse": _lighthouse(cfg)})


@router.get("/pane", response_class=HTMLResponse)
async def pane_view(request: Request, side: str = "L", root: str = "", path: str = ""):
    return await _render_pane(request, get_config(), side, root, path)


@router.get("/tree", response_class=HTMLResponse)
async def tree_children(request: Request, side: str = "L", root: str = "", path: str = ""):
    """The folders in one tree node, when it is opened."""
    cfg = get_config()
    pane = await _pane(cfg, side, root, path)
    if pane["path"] != (path or "").strip("/"):
        raise HTTPException(404)
    nodes = doc_store.subdirs(cfg.docs_dir, pane["path"], _skip(cfg, pane["side"]))
    for n in nodes:
        n["open"], n["children"] = False, []
    return templates.TemplateResponse(request, "docs/_tree.html", {"nodes": nodes, "pane": pane})


@router.get("/raw")
async def raw_file(path: str = ""):
    cfg = get_config()
    try:
        target, mime = file_info(cfg.docs_dir, path)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404)
    # Sent from disk in pieces, not loaded into memory; the browser can ask for a
    # part (PDF viewer, resumed download) or learn that its copy is still current.
    # sandbox: an uploaded SVG/HTML opened directly cannot run script on our origin
    return FileResponse(target, media_type=mime, headers={
        "Content-Security-Policy": "sandbox",
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-cache",
    })


@router.get("/preview", response_class=HTMLResponse)
async def preview(request: Request, path: str = ""):
    cfg = get_config()
    try:
        target, mime = file_info(cfg.docs_dir, path)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404)

    filename = path.split("/")[-1]
    suffix = ("." + filename.rsplit(".", 1)[-1]).lower() if "." in filename else ""

    # Only text is read here, and only its beginning; PDFs and pictures are
    # fetched by the page itself from /files/raw.
    rendered_md = None
    if suffix in (".md", ".txt"):
        with open(target, "rb") as f:
            data = f.read(PREVIEW_TEXT_BYTES + 1)
        cut = len(data) > PREVIEW_TEXT_BYTES
        text = _decode_text(data[:PREVIEW_TEXT_BYTES], cut)
        if cut:
            text += "\n\n[… preview ends here, download the file to see all of it]"
        rendered_md = render_markdown(text) if suffix == ".md" else html.escape(text)

    return templates.TemplateResponse(
        request,
        "docs/preview.html",
        {
            "path": path,
            "filename": filename,
            "mime": mime,
            "suffix": suffix,
            "rendered_md": rendered_md,
        },
    )


async def _pane_from_form(request: Request, cfg, prefix: str = ""):
    form = await request.form()
    pane = await _pane(cfg, str(form.get(prefix + "side", "L")), str(form.get(prefix + "root", "")),
                       str(form.get(prefix + "path", "")))
    if pane["no_helm"]:
        raise HTTPException(400, "No Helm folder")
    return form, pane


@router.post("/upload")
async def upload_file(request: Request):
    """One or more files into the folder a pane shows."""
    cfg = get_config()
    form, pane = await _pane_from_form(request, cfg)
    files = [f for f in form.getlist("file") if isinstance(f, UploadFile) and f.filename]
    if not files:
        raise HTTPException(400, "No file")
    for f in files:
        data = await read_upload(f)
        name = f.filename.replace("\\", "/").rsplit("/", 1)[-1]
        try:
            save_file(cfg.docs_dir, pane["path"], name, data)
        except ValueError as e:
            raise HTTPException(400, str(e))
    return _changed()


@router.post("/upload-zip")
async def upload_zip(request: Request):
    cfg = get_config()
    form, pane = await _pane_from_form(request, cfg)
    f = form.get("file")
    if not isinstance(f, UploadFile):
        raise HTTPException(400, "No file")
    data = await read_upload(f)
    try:
        extract_zip(cfg.docs_dir, pane["path"], data, max_bytes=4 * upload_limit())
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(e) or "Invalid ZIP file")
    return _changed()


@router.post("/mkdir")
async def mkdir(request: Request):
    cfg = get_config()
    form, pane = await _pane_from_form(request, cfg)
    name = str(form.get("name", "")).strip()
    if not name or "/" in name or "\\" in name or name.startswith(".") or name in ("..",):
        raise HTTPException(400, "Invalid folder name")
    try:
        create_folder(cfg.docs_dir, pane["path"], name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _changed()


@router.post("/delete")
async def delete(request: Request):
    """Selected files and folders go to docs-deleted/<date>/ next to the data."""
    from ..services import docs_sync
    cfg = get_config()
    form, pane = await _pane_from_form(request, cfg)
    rels = _check_items(cfg, pane, [str(v) for v in form.getlist("item")])
    try:
        doc_store.trash_paths(cfg.docs_dir, rels, docs_sync.trash_root(cfg))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _changed()


@router.post("/transfer")
async def transfer(request: Request):
    """Copy or move the selection of one pane into the folder the other shows."""
    cfg = get_config()
    form, src = await _pane_from_form(request, cfg, "src_")
    _, dst = await _pane_from_form(request, cfg, "dst_")
    rels = _check_items(cfg, src, [str(v) for v in form.getlist("item")])
    move = form.get("mode") == "move"
    try:
        n = doc_store.transfer(cfg.docs_dir, rels, dst["path"], move=move)
    except ValueError as e:
        raise HTTPException(400, str(e))
    response = _changed()
    response.headers["HX-Trigger"] = '{"filesChanged": {"done": %d, "mode": "%s"}}' % (n, "move" if move else "copy")
    return response


@router.get("/zip")
async def download_zip(request: Request, side: str = "L", root: str = "", item: list[str] = None):
    """Files and folders as one ZIP, built on disk and removed after sending."""
    import asyncio
    import os
    import tempfile
    from starlette.background import BackgroundTask
    from ..services.fsutil import content_disposition
    cfg = get_config()
    pane = await _pane(cfg, side, root, root)
    rels = _check_items(cfg, pane, item or [])
    work = Path(cfg.db_path).parent
    fd, tmp = tempfile.mkstemp(prefix=".download-", suffix=".zip", dir=work)
    os.close(fd)
    try:
        await asyncio.to_thread(doc_store.zip_paths, cfg.docs_dir, rels, Path(tmp))
    except Exception as e:
        os.unlink(tmp)
        raise HTTPException(400, str(e) or "Cannot build ZIP")
    first = rels[0].rsplit("/", 1)[-1]
    name = (first if len(rels) == 1 else (first + f" and {len(rels) - 1} more")) + ".zip"
    return FileResponse(tmp, media_type="application/zip", background=BackgroundTask(os.unlink, tmp),
                        headers={"Content-Disposition": content_disposition("attachment", name)})
