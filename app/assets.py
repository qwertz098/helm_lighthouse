"""Static files and compression: small transfers, and no request at all for a
file the browser already has."""
from pathlib import Path

from starlette.middleware.gzip import GZipMiddleware
from starlette.staticfiles import StaticFiles

STATIC_DIR = Path("static")
_versions: dict[str, tuple[float, str]] = {}


def asset(path: str) -> str:
    """URL of a static file with its change time as version: the browser may keep
    the file for a year, and a changed file gets a new URL."""
    try:
        mtime = (STATIC_DIR / path).stat().st_mtime
    except OSError:
        return f"/static/{path}"
    hit = _versions.get(path)
    if not hit or hit[0] != mtime:
        hit = _versions[path] = (mtime, f"/static/{path}?v={int(mtime):x}")
    return hit[1]


class CachedStaticFiles(StaticFiles):
    """Versioned URLs (?v=…) never change their content: cache for a year.
    Everything else for an hour, then the browser asks again (304 if unchanged)."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            versioned = b"v=" in scope.get("query_string", b"")
            response.headers["Cache-Control"] = (
                "public, max-age=31536000, immutable" if versioned else "public, max-age=3600")
        return response


class CompressMiddleware:
    """gzip for pages, scripts and styles. Stored files (documents, attachments,
    pictures) are sent as they are: mostly compressed already, and they are served
    in ranges, which must refer to the file's own bytes."""

    _RAW = ("/files/raw", "/dashboard/tile-bg", "/dashboard/og-image", "/dashboard/favicon")

    def __init__(self, app):
        self.app = app
        self.gzip = GZipMiddleware(app, minimum_size=1024, compresslevel=6)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            path = scope.get("path", "")
            raw = (path.startswith(self._RAW) or "/attachments/" in path or "/images/" in path
                   or any(k == b"range" for k, _ in scope.get("headers", ())))
            if not raw:
                await self.gzip(scope, receive, send)
                return
        await self.app(scope, receive, send)
