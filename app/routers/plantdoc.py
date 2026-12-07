"""PlanQ: the plant documentation exported by PlanQ, embedded in Helm.

The page is PlanQ's own app and runs its scripts. So it is served in a sandbox:
an origin of its own (no allow-same-origin), set by the file's own
Content-Security-Policy, which holds in the frame and when the file is opened
directly. Its scripts can then neither read Helm's pages nor send requests in
Helm's name (those carry Origin "null" and are refused by RequestGuard).
"""
import mimetypes

from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, HTMLResponse, RedirectResponse

from ..security import upload_limit
from ..services import plantdoc
from ..templates import templates
from ..web import File, HTTPException, Request, Router, UploadFile

router = Router(prefix="/plantdoc")

SANDBOX = ("allow-scripts allow-popups allow-popups-to-escape-sandbox "
           "allow-downloads allow-modals allow-forms")
_ACTIVE = (".html", ".htm", ".xhtml", ".svg", ".xml")   # can run script when opened


@router.get("")
async def page(request: Request):
    doc = plantdoc.current()
    if not doc:
        return RedirectResponse("/settings#plantdoc", status_code=303)
    return templates.TemplateResponse(request, "plantdoc/page.html", {"doc": doc})


@router.get("/files/{path:path}")
async def doc_file(request: Request, path: str):
    try:
        target = plantdoc.file(path)
    except (ValueError, FileNotFoundError):
        raise HTTPException(404)
    headers = {"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-cache",
               "Referrer-Policy": "no-referrer"}
    name = target.name.lower()
    if name.endswith(_ACTIVE):
        headers["Content-Security-Policy"] = "sandbox " + SANDBOX
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    # the start page was compressed on upload (it holds the whole project)
    gz = target.with_name(target.name + ".gz")
    if "gzip" in request.headers.get("accept-encoding", "") and gz.is_file() and "range" not in request.headers:
        headers["Content-Encoding"] = "gzip"
        headers["Vary"] = "Accept-Encoding"
        return FileResponse(gz, media_type=mime, headers=headers)
    return FileResponse(target, media_type=mime, headers=headers)


def _card(request: Request, error: str = "") -> HTMLResponse:
    return templates.TemplateResponse(request, "settings/_plantdoc.html",
                                      {"doc": plantdoc.current(), "error": error})


@router.post("/upload", response_class=HTMLResponse)
async def upload(request: Request, file: UploadFile = File(...)):
    # the upload is on disk already (spooled by the form parser): unpacked from there
    try:
        await run_in_threadpool(plantdoc.store, file.filename or "", file.file, 4 * upload_limit())
    except ValueError as e:
        return _card(request, str(e))
    response = _card(request)
    response.headers["HX-Refresh"] = "true"        # the menu item PlanQ appears
    return response


@router.delete("", response_class=HTMLResponse)
async def delete(request: Request):
    await run_in_threadpool(plantdoc.remove)
    response = _card(request)
    response.headers["HX-Refresh"] = "true"
    return response
