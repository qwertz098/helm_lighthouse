"""Static files and compression: small transfers, no request at all for a file the
browser already has, and as little work per request as possible."""
import mimetypes
import os
from pathlib import Path

from starlette.datastructures import Headers
from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles

STATIC_DIR = Path("static")

# Set in the Docker image: the files of the app cannot change while it runs. Then
# nothing is looked up on disk per request (versions of static files, changed
# templates), and static files are served from their precompressed .gz copies.
# In a source checkout every change is picked up at once, as before.
FROZEN = os.environ.get("HELM_FROZEN", "") == "1"

_versions: dict[str, tuple[float, str]] = {}


def asset(path: str) -> str:
    """URL of a static file with its change time as version: the browser may keep
    the file for a year, and a changed file gets a new URL."""
    hit = _versions.get(path)
    if hit and FROZEN:
        return hit[1]
    try:
        mtime = (STATIC_DIR / path).stat().st_mtime
    except OSError:
        return f"/static/{path}"
    if not hit or hit[0] != mtime:
        hit = _versions[path] = (mtime, f"/static/{path}?v={int(mtime):x}")
    return hit[1]


class CachedStaticFiles(StaticFiles):
    """Versioned URLs (?v=…) never change their content: cache for a year.
    Everything else for an hour, then the browser asks again (304 if unchanged).

    A file with a .gz copy next to it (made when the image is built) is sent as that
    copy to browsers that accept gzip, instead of being compressed for each request."""

    def __init__(self, *, directory: str, **kwargs):
        super().__init__(directory=directory, **kwargs)
        root = Path(directory)
        self._gz = {p.relative_to(root).as_posix()[:-3] for p in root.rglob("*.gz")}

    async def get_response(self, path, scope):
        headers = Headers(scope=scope)
        name = path.replace("\\", "/")
        packed = name in self._gz and "gzip" in headers.get("accept-encoding", "") and "range" not in headers
        response = await super().get_response(path + ".gz" if packed else path, scope)
        if response.status_code in (200, 304):
            versioned = b"v=" in scope.get("query_string", b"")
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable" if versioned else "public, max-age=3600")
            if packed:
                response.headers["Content-Type"] = mimetypes.guess_type(name)[0] or "application/octet-stream"
                response.headers["Content-Encoding"] = "gzip"
            if name in self._gz:
                response.headers["Vary"] = "Accept-Encoding"
        return response


class CompressMiddleware:
    """gzip for pages, scripts and styles. Stored files (documents, attachments,
    pictures) are sent as they are: mostly compressed already, and they are served
    in ranges, which must refer to the file's own bytes."""

    _RAW = ("/files/raw", "/files/zip", "/plantdoc/files/", "/dashboard/tile-bg", "/dashboard/og-image", "/dashboard/favicon")

    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024, compresslevel=5)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path", "")
            raw = (path.startswith(self._RAW) or "/attachments/" in path or "/images/" in path
                   or any(k == b"range" for k, _ in scope.get("headers", ())))
            if not raw:
                await self.gzip(scope, receive, send)
                return
        await self.app(scope, receive, send)
