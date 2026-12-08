from ..templates import templates
import html
from ..web import File, Form, HTTPException, Request, Router, UploadFile
from starlette.responses import FileResponse, HTMLResponse, Response

from ..config import get_config
from ..security import read_upload, upload_limit
from ..services.doc_store import (
    create_folder,
    delete_path,
    extract_zip,
    file_info,
    list_dir,
    save_file,
)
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


async def _helm_folders(cfg) -> None:
    """On the Lighthouse every connected Helm has its folder Helms/<name>/, also
    before it sent anything: files put there reach the Helm (if it takes them)."""
    from ..db import get_db
    from ..services import docs_sync
    db = await get_db()
    async with db.execute("SELECT site_name, site_id FROM sync_instances "
                          "WHERE NOT revoked AND site_id IS NOT NULL AND site_id != ''") as cur:
        rows = await cur.fetchall()
    for r in rows:
        folder = cfg.docs_dir / docs_sync.HELMS_FOLDER / docs_sync.helm_folder_name(r["site_name"], r["site_id"])
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


@router.get("", response_class=HTMLResponse)
async def browse(request: Request, path: str = ""):
    cfg = get_config()
    if cfg.mode == "lighthouse" and path.strip("/") in ("", "Helms"):
        await _helm_folders(cfg)
    try:
        info = list_dir(cfg.docs_dir, path)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))
    ctx = {"info": info, "preview_extensions": PREVIEW_EXTENSIONS}
    if request.headers.get("HX-Request"):
        return templates.TemplateResponse(request, "docs/_file_list.html", ctx)
    return templates.TemplateResponse(request, "docs/browser.html", ctx)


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


@router.post("/upload", response_class=HTMLResponse)
async def upload_file(request: Request, path: str = Form(""), file: UploadFile = File(...)):
    cfg = get_config()
    data = await read_upload(file)
    try:
        save_file(cfg.docs_dir, path, file.filename, data)
    except ValueError as e:
        raise HTTPException(400, str(e))
    info = list_dir(cfg.docs_dir, path)
    return templates.TemplateResponse(request, "docs/_file_list.html", {"info": info, "preview_extensions": PREVIEW_EXTENSIONS})


@router.post("/upload-zip", response_class=HTMLResponse)
async def upload_zip(request: Request, path: str = Form(""), file: UploadFile = File(...)):
    cfg = get_config()
    data = await read_upload(file)
    try:
        extract_zip(cfg.docs_dir, path, data, max_bytes=4 * upload_limit())
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(400, str(e) or "Invalid ZIP file")
    info = list_dir(cfg.docs_dir, path)
    return templates.TemplateResponse(request, "docs/_file_list.html", {"info": info, "preview_extensions": PREVIEW_EXTENSIONS})


@router.post("/mkdir", response_class=HTMLResponse)
async def mkdir(request: Request, path: str = Form(""), name: str = Form(...)):
    cfg = get_config()
    try:
        create_folder(cfg.docs_dir, path, name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    info = list_dir(cfg.docs_dir, path)
    return templates.TemplateResponse(request, "docs/_file_list.html", {"info": info, "preview_extensions": PREVIEW_EXTENSIONS})


@router.delete("/delete", response_class=HTMLResponse)
async def delete(request: Request, path: str = "", current_dir: str = ""):
    cfg = get_config()
    try:
        delete_path(cfg.docs_dir, path)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(400, str(e))
    info = list_dir(cfg.docs_dir, current_dir)
    return templates.TemplateResponse(request, "docs/_file_list.html", {"info": info, "preview_extensions": PREVIEW_EXTENSIONS})

