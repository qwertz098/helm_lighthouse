"""Request guards: who may send a request, where it may come from, how large it may be.

One plain ASGI middleware (RequestGuard) does all three before the request reaches
a route, so nothing of the body is read or stored for a request that is refused.
"""
import base64
import hashlib
import ipaddress
import secrets
import time
from urllib.parse import parse_qsl, urlencode, urlsplit

from .web import HTTPException, Request, UploadFile
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse, RedirectResponse, Response

from .config import get_config

MB = 1024 * 1024
IMAGE_MAX_BYTES = 25 * MB        # a picture pasted into an issue
SIGNATURE_MAX_BYTES = 2 * MB
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
SYNC_PREFIX = "/api/sync"        # other instances: Bearer token per instance, no browser


BACKUP_PATHS = ("/api/sync/backup", "/settings/backup/upload")


def limit_for(path: str) -> int:
    """Backups may be larger than other uploads (max_backup_mb); they go to disk."""
    if path in BACKUP_PATHS:
        try:
            return max(1, get_config().max_backup_mb) * MB
        except Exception:
            return 10_000 * MB
    return upload_limit()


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


async def read_body(request: Request, limit: int) -> bytes:
    """The raw request body, but never more than `limit` bytes into memory (413 beyond)."""
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise HTTPException(413, f"Request is larger than {limit // MB} MB")
        chunks.append(chunk)
    return b"".join(chunks)


def _login_ok(cfg, headers: Headers) -> bool:
    auth = headers.get("authorization", "")
    if not auth.startswith("Basic "):
        return False
    try:
        user, _, password = base64.b64decode(auth[6:]).decode("utf-8", errors="replace").partition(":")
    except Exception:
        return False
    user_ok = secrets.compare_digest(user.encode(), cfg.admin_user.encode())
    return secrets.compare_digest(password.encode(), cfg.admin_password.encode()) and user_ok


# ── Failed logins ─────────────────────────────────────────────────────────────
# Per client address: FREE_TRIES wrong passwords cost nothing, each further one
# locks the address out for a time that doubles (30 s … 15 min). While locked out
# even the right password is refused, or guessing would simply go on.
FREE_TRIES = 5
LOCK_SECONDS, LOCK_MAX = 30, 900
FORGET_SECONDS = 3600
_failed: dict[str, list] = {}        # address -> [failures, locked until, last failure]


def client_address(scope, headers: Headers) -> str:
    """Whose request this is. Behind a reverse proxy (the peer is a private or
    loopback address) that is the last entry of X-Forwarded-For - the one the
    proxy itself wrote; a peer from the internet is taken as it is, whatever
    headers it sends."""
    peer = (scope.get("client") or ("", 0))[0] or ""
    forwarded = headers.get("x-forwarded-for", "").split(",")[-1].strip()
    if forwarded:
        try:
            ip = ipaddress.ip_address(peer)
            if ip.is_private or ip.is_loopback:
                return forwarded[:64]
        except ValueError:
            pass
    return peer


def locked_for(address: str, now: float | None = None) -> int:
    """Seconds this address still has to wait, 0 if it may try."""
    entry = _failed.get(address)
    now = time.monotonic() if now is None else now
    return max(0, int(entry[1] - now + 0.999)) if entry else 0


def login_failed(address: str, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    if len(_failed) > 10_000:                      # forget the quiet ones
        for k in [k for k, v in _failed.items() if now - v[2] > FORGET_SECONDS]:
            del _failed[k]
        if len(_failed) > 10_000:
            _failed.clear()
    entry = _failed.setdefault(address, [0, 0.0, now])
    if now - entry[2] > FORGET_SECONDS:
        entry[0] = 0
    entry[0] += 1
    entry[2] = now
    if entry[0] > FREE_TRIES:
        entry[1] = now + min(LOCK_MAX, LOCK_SECONDS * 2 ** (entry[0] - FREE_TRIES - 1))


def login_succeeded(address: str) -> None:
    _failed.pop(address, None)


# ── Access link ───────────────────────────────────────────────────────────────
# With `access_token` set the web UI answers 404 to everybody who does not carry
# the access cookie: not even the login prompt shows that something runs here.
# The cookie is handed out once, by opening any page with ?access=<token>.
ACCESS_PARAM, ACCESS_COOKIE = "access", "helm_access"
ACCESS_DAYS = 90


def _access_cookie_value(token: str) -> str:
    return hashlib.sha256(("helm-access:" + token).encode()).hexdigest()


def _cookie(headers: Headers, name: str) -> str:
    for part in headers.get("cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return ""


def _access(cfg, scope, path: str, headers: Headers) -> Response | None:
    """None: the visitor has the access cookie. Otherwise the answer: the cookie
    and a redirect to the same address without the token, or 404."""
    wanted = _access_cookie_value(cfg.access_token)
    if secrets.compare_digest(_cookie(headers, ACCESS_COOKIE).encode(), wanted.encode()):
        return None
    query = parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
    given = [v for k, v in query if k == ACCESS_PARAM]
    address = client_address(scope, headers)
    if given:
        if wait := locked_for(address):
            return PlainTextResponse("Not Found", status_code=404, headers={"Retry-After": str(wait)})
        if secrets.compare_digest(given[-1].encode(), cfg.access_token.encode()):
            login_succeeded(address)
            rest = urlencode([(k, v) for k, v in query if k != ACCESS_PARAM])
            secure = "https" in (headers.get("x-forwarded-proto", "").split(",")[0].strip().lower(),
                                 scope.get("scheme", ""))
            # one leading "/": "//host/..." would send the browser to another site
            local = "/" + path.lstrip("/\\")
            response = RedirectResponse(local + ("?" + rest if rest else ""), status_code=303)
            response.set_cookie(ACCESS_COOKIE, wanted, max_age=ACCESS_DAYS * 86400, path="/",
                                httponly=True, secure=secure, samesite="lax")
            response.headers["Cache-Control"] = "no-store"
            response.headers["Referrer-Policy"] = "no-referrer"
            return response
        login_failed(address)
    return PlainTextResponse("Not Found", status_code=404)


def _own_page(cfg, headers: Headers) -> bool:
    """Cross-site request forgery guard for changing requests.

    The web UI is protected by HTTP Basic Auth (or by nothing, in a trusted network);
    in both cases the browser would carry out a POST or DELETE that a foreign web
    page sends to Helm. So such requests are only accepted from Helm's own pages:

    - Sec-Fetch-Site, which browsers set themselves on https and localhost, says
      "same-origin" (or "none": typed address, bookmark);
    - otherwise the Origin header, if there is one, must name this host (as seen by
      the browser: Host or X-Forwarded-Host) or one of `trusted_origins`. That also
      decides "same-site": a neighbouring subdomain is not Helm.

    Requests without either header do not come from a web page (curl, scripts).
    """
    origin = headers.get("origin", "")
    if origin and origin.rstrip("/").lower() in {o.rstrip("/").lower() for o in cfg.trusted_origins}:
        return True
    site = headers.get("sec-fetch-site", "").lower()
    if site in ("same-origin", "none"):
        return True
    if site == "cross-site" or origin == "null":      # "null": sandboxed frame or file:// page
        return False
    if origin:
        hosts = {v.split(",")[0].strip().lower() for v in (headers.get("host", ""), headers.get("x-forwarded-host", "")) if v}
        return urlsplit(origin).netloc.lower() in hosts
    return site == ""


async def _refuse(cfg, method: str, path: str, headers: Headers, scope=None) -> Response | None:
    """The answer for a request that must not go on, or None."""
    limit = limit_for(path)
    length = headers.get("content-length", "")
    if length.isdigit() and int(length) > limit + MB:      # + form overhead
        return PlainTextResponse(f"Request is larger than {limit // MB} MB", status_code=413)

    scope = scope or {}
    if path == SYNC_PREFIX or path.startswith(SYNC_PREFIX + "/"):
        # the token is looked at before the body: without one, nothing is received
        if method not in _SAFE_METHODS and cfg.mode == "lighthouse":
            from .routers.sync import token_known
            if not await token_known(headers.get("authorization", "")):
                return PlainTextResponse("Unknown or missing token", status_code=401)
        return None

    if cfg.access_token and (answer := _access(cfg, scope, path, headers)) is not None:
        return answer

    if cfg.admin_user and cfg.admin_password:
        address = client_address(scope, headers)
        if wait := locked_for(address):
            return PlainTextResponse(f"Too many failed logins. Try again in {wait} s.",
                                     status_code=429, headers={"Retry-After": str(wait)})
        if not _login_ok(cfg, headers):
            if headers.get("authorization", ""):       # a wrong try, not the first visit
                login_failed(address)
            return Response("Unauthorized", status_code=401,
                            headers={"WWW-Authenticate": f'Basic realm="{cfg.site_name}"'})
        login_succeeded(address)

    if method not in _SAFE_METHODS and cfg.csrf_check and not _own_page(cfg, headers):
        return PlainTextResponse(
            "Request refused: it does not come from this application's own pages "
            "(cross-site request). If Helm is reached through a proxy under another "
            "address, add that address to trusted_origins in config.yaml.",
            status_code=403)
    return None


class RequestGuard:
    """Size, login and origin of every request (see the functions above).

    Bodies that do not announce their size (chunked) are counted while they are
    received and cut off at the limit; the request is then answered with 413.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        try:
            cfg = get_config()
        except Exception:          # not loaded yet (start-up)
            await self.app(scope, receive, send)
            return

        method = scope["method"]
        refusal = await _refuse(cfg, method, scope.get("path", ""), Headers(scope=scope), scope)
        if refusal is not None:
            await refusal(scope, receive, send)
            return
        if method in _SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        limit = limit_for(scope.get("path", "")) + MB
        seen = 0
        too_large = False

        async def counted_receive():
            nonlocal seen, too_large
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    too_large = True
                    return {"type": "http.disconnect"}
            return message

        started = False

        async def guarded_send(message):
            # whatever the app makes of the cut-off body, the client is told why
            nonlocal started
            if too_large:
                if not started:
                    started = True
                    await PlainTextResponse(f"Request is larger than {(limit - MB) // MB} MB",
                                            status_code=413)(scope, receive, send)
                return
            started = True
            await send(message)

        try:
            await self.app(scope, counted_receive, guarded_send)
        except Exception:
            if not too_large:
                raise
            await guarded_send({"type": "http.response.start"})
