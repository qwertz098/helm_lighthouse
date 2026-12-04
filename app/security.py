"""Request guards: where a request may come from, and how large it may be."""
import zipfile
from urllib.parse import urlsplit

from fastapi import HTTPException, UploadFile
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from .config import get_config

MB = 1024 * 1024
IMAGE_MAX_BYTES = 25 * MB        # a picture pasted into an issue
SIGNATURE_MAX_BYTES = 2 * MB
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def upload_limit() -> int:
    """Largest accepted upload (file, attachment, sync ZIP) in bytes."""
    try:
        return max(1, get_config().max_upload_mb) * MB
    except Exception:
        return 200 * MB


async def read_upload(file: UploadFile, limit: int | None = None) -> bytes:
    """Read an uploaded file, but never more than `limit` bytes into memory (413 beyond)."""
    limit = upload_limit() if limit is None else limit
    chunks, size = [], 0
    while chunk := await file.read(MB):
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, f"File is larger than {limit // MB} MB")
        chunks.append(chunk)
    return b"".join(chunks)


def check_zip_size(zf: zipfile.ZipFile, limit: int | None = None) -> None:
    """Refuse an archive that unpacks to far more than an upload may have (zip bomb)."""
    limit = 4 * upload_limit() if limit is None else limit
    if sum(i.file_size for i in zf.infolist()) > limit:
        raise HTTPException(413, f"Archive unpacks to more than {limit // MB} MB")


class BodyLimitMiddleware(BaseHTTPMiddleware):
    """Turn away requests that announce a body larger than any upload may be, before
    it is received. (Bodies without Content-Length are limited where they are read.)"""

    async def dispatch(self, request: Request, call_next):
        length = request.headers.get("content-length", "")
        if length.isdigit() and int(length) > upload_limit() + MB:   # + form overhead
            return PlainTextResponse(f"Request is larger than {upload_limit() // MB} MB", status_code=413)
        return await call_next(request)


class OriginCheckMiddleware(BaseHTTPMiddleware):
    """Cross-site request forgery guard.

    The web UI is protected by HTTP Basic Auth (or by nothing, in a trusted network);
    in both cases the browser would carry out a POST or DELETE that a foreign web
    page sends to Helm. So changing requests are only accepted from Helm's own pages:

    - Sec-Fetch-Site, which browsers set themselves on https and localhost, must not
      be "cross-site";
    - otherwise the Origin header, if there is one, must name this host (as seen by
      the browser: Host or X-Forwarded-Host) or one of `trusted_origins`.

    Requests without either header do not come from a web page (curl, scripts,
    other Helm instances) and pass. /api/sync is exempt: it has its own tokens.
    """

    async def dispatch(self, request: Request, call_next):
        if request.method in _SAFE_METHODS or request.url.path.startswith("/api/sync"):
            return await call_next(request)
        try:
            cfg = get_config()
        except Exception:
            return await call_next(request)
        if not cfg.csrf_check:
            return await call_next(request)

        h = request.headers
        origin = h.get("origin", "")
        trusted = {o.rstrip("/").lower() for o in cfg.trusted_origins}
        if origin and origin.lower() in trusted:
            return await call_next(request)

        site = h.get("sec-fetch-site", "").lower()
        if site:
            ok = site != "cross-site"
        elif origin and origin != "null":
            hosts = {v.split(",")[0].strip().lower() for v in (h.get("host", ""), h.get("x-forwarded-host", "")) if v}
            ok = urlsplit(origin).netloc.lower() in hosts
        else:
            ok = origin != "null"      # "null": sandboxed frame or file:// page
        if not ok:
            return PlainTextResponse(
                "Request refused: it does not come from this application's own pages "
                "(cross-site request). If Helm is reached through a proxy under another "
                "address, add that address to trusted_origins in config.yaml.",
                status_code=403)
        return await call_next(request)
