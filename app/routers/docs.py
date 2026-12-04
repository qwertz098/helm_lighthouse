from ..templates import templates
import html
from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, Response

from ..config import get_config
from ..security import read_upload, upload_limit
from ..services.doc_store import (
    create_folder,
    delete_path,
    extract_zip,
    get_file,
    list_dir,
    save_file,
)
from ..services.markdown_render import render_markdown

router = APIRouter(prefix="/files")

def _decode_text(data: bytes) -> str:
    """Text files are not always UTF-8: files written by Windows tools are usually
    Windows-1252, which is tried next and cannot fail outright."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


PREVIEW_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".md", ".txt"}


@router.get("", response_class=HTMLResponse)
async def browse(request: Request, path: str = ""):
    cfg = get_config()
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
        data, mime = get_file(cfg.docs_dir, path)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404)
    # sandbox: an uploaded SVG/HTML opened directly cannot run script on our origin
    return Response(content=data, media_type=mime, headers={
        "Content-Security-Policy": "sandbox",
        "X-Content-Type-Options": "nosniff",
    })


@router.get("/preview", response_class=HTMLResponse)
async def preview(request: Request, path: str = ""):
    cfg = get_config()
    try:
        data, mime = get_file(cfg.docs_dir, path)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404)

    filename = path.split("/")[-1]
    suffix = ("." + filename.rsplit(".", 1)[-1]).lower() if "." in filename else ""

    rendered_md = None
    if suffix == ".md":
        rendered_md = render_markdown(_decode_text(data))
    elif suffix == ".txt":
        rendered_md = html.escape(_decode_text(data))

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

