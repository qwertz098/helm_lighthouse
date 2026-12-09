"""Origin check (CSRF), upload limits and ZIP extraction. Run with:  python -m pytest tests"""
import io
import zipfile

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.routing import Mount
from starlette.testclient import TestClient

from app import config, security, web
from app.web import File, Form, Request, UploadFile
from app.services import doc_store


def _app(router, *middleware):
    return Starlette(routes=router.routes, exception_handlers={web.HTTPException: web.error_response},
                     middleware=[Middleware(m) for m in middleware])


@pytest.fixture
def client(monkeypatch):
    cfg = config.Config(max_upload_mb=1, trusted_origins=["https://portal.example.com/"])
    monkeypatch.setattr(config, "_config", cfg)
    router = web.Router()

    @router.post("/save")
    @router.post("/api/sync/issues")
    @router.get("/save")
    async def save():
        return {"ok": True}

    @router.post("/upload")
    async def upload(file: UploadFile = File(...)):
        return {"size": len(await security.read_upload(file, 1000))}

    @router.post("/raw")
    async def raw(request: Request):
        return {"size": len(await security.read_body(request, 1000))}

    @router.post("/form")
    async def form(text: str = Form("")):
        return {"size": len(text)}

    c = TestClient(_app(router, security.RequestGuard), base_url="http://helm.local:8081")
    c.cfg = cfg
    return c


@pytest.mark.parametrize("headers, status", [
    ({}, 200),                                                    # curl, scripts
    ({"Origin": "http://helm.local:8081"}, 200),                  # own page, plain http
    ({"Origin": "http://evil.example"}, 403),
    ({"Origin": "http://helm.local:9999"}, 403),                  # other service on the same machine
    ({"Origin": "null"}, 403),                                    # sandboxed frame
    ({"Sec-Fetch-Site": "same-origin", "Origin": "http://helm.local:8081"}, 200),
    ({"Sec-Fetch-Site": "none"}, 200),
    ({"Sec-Fetch-Site": "same-site", "Origin": "http://other.helm.local:8081"}, 403),   # neighbouring subdomain
    ({"Sec-Fetch-Site": "same-site", "Origin": "http://helm.local:8081"}, 200),
    ({"Sec-Fetch-Site": "cross-site", "Origin": "http://evil.example"}, 403),
    ({"Sec-Fetch-Site": "cross-site", "Origin": "https://portal.example.com"}, 200),   # trusted_origins
    ({"Origin": "https://helm.example.com", "X-Forwarded-Host": "helm.example.com"}, 200),  # behind a proxy
])
def test_origin_check_on_changing_requests(client, headers, status):
    assert client.post("/save", headers=headers).status_code == status


def test_origin_check_leaves_reads_and_the_sync_api_alone(client):
    evil = {"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"}
    assert client.get("/save", headers=evil).status_code == 200
    assert client.post("/api/sync/issues", headers=evil).status_code == 200


def test_origin_check_can_be_switched_off(client):
    client.cfg.csrf_check = False
    assert client.post("/save", headers={"Origin": "http://evil.example"}).status_code == 200


def test_oversized_request_is_refused_before_it_is_read(client):
    r = client.post("/save", content=b"x" * (2 * security.MB + 10))
    assert r.status_code == 413


def test_body_without_announced_size_is_cut_off_at_the_limit(client):
    def chunks():
        for _ in range(3 * 16):
            yield b"x" * 65536           # 3 MB, chunked: no Content-Length
    assert client.post("/raw", content=chunks()).status_code == 413
    assert client.post("/form", content=chunks(),
                       headers={"Content-Type": "application/x-www-form-urlencoded"}).status_code == 413
    assert client.post("/raw", content=iter([b"x" * 500, b"x" * 500])).json() == {"size": 1000}
    assert client.post("/raw", content=iter([b"x" * 500, b"x" * 501])).status_code == 413


def test_login_is_asked_before_anything_else(client):
    client.cfg.admin_user, client.cfg.admin_password = "admin", "secret"
    assert client.get("/save").status_code == 401
    assert client.post("/save", headers={"Origin": "http://evil.example"}).status_code == 401
    assert client.get("/save", auth=("admin", "secret")).status_code == 200
    assert client.get("/save", auth=("admin", "wrong")).status_code == 401
    assert client.post("/save", auth=("admin", "secret"), headers={"Origin": "http://evil.example"}).status_code == 403


def test_read_upload_stops_at_the_limit(client):
    assert client.post("/upload", files={"file": ("a.bin", b"x" * 1000)}).json() == {"size": 1000}
    assert client.post("/upload", files={"file": ("a.bin", b"x" * 1001)}).status_code == 413


def _zip(entries):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_extract_zip_stays_inside_the_target_folder(tmp_path):
    base = tmp_path / "docs"
    base.mkdir()
    doc_store.extract_zip(base, "sub", _zip({
        "ok/a.txt": b"A",
        "../escape.txt": b"X",
        "..\\escape2.txt": b"X",
        "/abs.txt": b"X",
        "C:/drive.txt": b"X",
    }))
    assert (base / "sub" / "ok" / "a.txt").read_bytes() == b"A"
    inside = {p.relative_to(base).as_posix() for p in base.rglob("*") if p.is_file()}
    assert all(name.startswith("sub/") for name in inside)
    assert [p.name for p in tmp_path.iterdir()] == ["docs"]


def test_extract_zip_refuses_an_archive_that_unpacks_too_large(tmp_path):
    with pytest.raises(ValueError):
        doc_store.extract_zip(tmp_path, "", _zip({"big.bin": b"\0" * 5000, "b.bin": b"\0" * 5000}), max_bytes=8000)
    assert not any(tmp_path.iterdir())


def test_extract_zip_is_all_or_nothing_and_merges_into_existing_folders(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "old.txt").write_bytes(b"old")
    doc_store.extract_zip(tmp_path, "", _zip({"a/new.txt": b"new", "a/old.txt": b"replaced", "b/c/d.txt": b"d"}))
    assert (tmp_path / "a" / "old.txt").read_bytes() == b"replaced"
    assert (tmp_path / "a" / "new.txt").read_bytes() == b"new"
    assert (tmp_path / "b" / "c" / "d.txt").read_bytes() == b"d"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["a", "b"]      # no temp folder left


# ── static files and compression ──────────────────────────────────────────────

def test_static_files_are_versioned_cached_and_compressed():
    from app import assets
    app = Starlette(routes=[Mount("/static", assets.CachedStaticFiles(directory="static"))],
                    middleware=[Middleware(assets.CompressMiddleware)])
    c = TestClient(app)

    url = assets.asset("style.css")
    assert url.startswith("/static/style.css?v=")
    r = c.get(url, headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200 and r.headers["content-encoding"] == "gzip"
    assert "immutable" in r.headers["cache-control"]
    assert c.get("/static/style.css").headers["cache-control"] == "public, max-age=3600"
    # a range refers to the file's own bytes: never compressed
    r = c.get("/static/style.css", headers={"Accept-Encoding": "gzip", "Range": "bytes=0-9"})
    assert r.status_code == 206 and "content-encoding" not in r.headers and len(r.content) == 10


# ── app.web: parameters of route functions ────────────────────────────────────

def test_route_parameters_are_filled_from_path_query_form_and_files():
    router = web.Router(prefix="/things")

    @router.post("/{thing_id}/save")
    async def save(request: Request, thing_id: str, page: int = 1, flag: bool = False,
                   title: str = Form("untitled"), port: int = Form(587), names: list[str] = Form(default=[]),
                   file: UploadFile | None = File(None)):
        return {"id": thing_id, "page": page, "flag": flag, "title": title, "port": port, "names": names,
                "file": file.filename if file else None, "method": request.method}

    @router.post("/need")
    async def need(name: str = Form(...)):
        return {"name": name}

    @router.delete("/{thing_id}", status_code=204)
    async def remove(thing_id: str):
        if thing_id == "missing":
            raise web.HTTPException(404, "No such thing")

    c = TestClient(_app(router))
    assert c.post("/things/a1/save").json() == {
        "id": "a1", "page": 1, "flag": False, "title": "untitled", "port": 587, "names": [], "file": None, "method": "POST"}
    r = c.post("/things/a1/save?page=3&flag=true", data={"title": "T", "port": "25", "names": ["x", "y"]},
               files={"file": ("f.txt", b"data")})
    assert r.json() == {"id": "a1", "page": 3, "flag": True, "title": "T", "port": 25, "names": ["x", "y"],
                        "file": "f.txt", "method": "POST"}
    # a field left empty in the form takes the default; a wrong number is refused
    assert c.post("/things/a1/save", data={"title": "", "port": ""}).json()["port"] == 587
    assert c.post("/things/a1/save", data={"port": "abc"}).status_code == 422
    assert c.post("/things/a1/save?page=x").status_code == 422
    assert c.post("/things/need").status_code == 422
    assert c.post("/things/need", data={"name": ""}).status_code == 422
    assert c.post("/things/need", data={"name": "n"}).json() == {"name": "n"}
    assert c.delete("/things/a1").status_code == 204
    r = c.delete("/things/missing")
    assert r.status_code == 404 and r.json() == {"detail": "No such thing"}


def test_config_from_yaml_values():
    cfg = config._from_dict(config.Config, {
        "port": "8081", "sync_interval_minutes": 2, "disable_notifications": "true", "issues_dir": "x/issues",
        "smtp": {"port": "25", "to_addresses": ["a@b"], "tls": False}, "site_id": None, "unknown": 1,
        "lighthouses": [{"name": "LH", "url": "http://lh", "token": "t"}], "tile_areas": {"meters": ["m1"]},
    })
    assert (cfg.port, cfg.sync_interval_minutes, cfg.disable_notifications) == (8081, 2.0, True)
    assert cfg.issues_dir.name == "issues" and cfg.site_id == ""
    assert (cfg.smtp.port, cfg.smtp.to_addresses, cfg.smtp.tls, cfg.smtp.host) == (25, ["a@b"], False, "mail.gmx.net")
    assert cfg.lighthouses[0].url == "http://lh" and cfg.tile_areas == {"meters": ["m1"]}
    assert config.Config().lighthouses is not config.Config().lighthouses
    with pytest.raises(ValueError):
        config._from_dict(config.Config, {"port": "eighty"})


# ── failed logins, access link ───────────────────────────────────────────────

@pytest.fixture
def quiet(monkeypatch):
    monkeypatch.setattr(security, "_failed", {})


def test_wrong_passwords_lock_the_address_out_for_a_growing_time(client, quiet):
    client.cfg.admin_user, client.cfg.admin_password = "admin", "secret"
    assert client.get("/save").status_code == 401                  # first visit: no try
    for _ in range(security.FREE_TRIES):
        assert client.get("/save", auth=("admin", "wrong")).status_code == 401
    assert client.get("/save", auth=("admin", "secret")).status_code == 200    # free tries: no lock, and forgotten
    for _ in range(security.FREE_TRIES + 1):
        client.get("/save", auth=("admin", "wrong"))
    r = client.get("/save", auth=("admin", "secret"))              # locked: the right one is refused too
    assert r.status_code == 429 and 0 < int(r.headers["retry-after"]) <= security.LOCK_SECONDS
    assert client.post("/api/sync/issues").status_code == 200     # the Helms are not affected


def test_lock_time_doubles_and_ends(quiet):
    for i in range(security.FREE_TRIES):
        security.login_failed("a", now=100.0)
    assert security.locked_for("a", now=100.0) == 0
    security.login_failed("a", now=100.0)
    assert security.locked_for("a", now=100.0) == 30 and security.locked_for("a", now=131.0) == 0
    security.login_failed("a", now=131.0)
    assert security.locked_for("a", now=131.0) == 60
    for _ in range(20):
        security.login_failed("a", now=200.0)
    assert security.locked_for("a", now=200.0) == security.LOCK_MAX
    assert security.locked_for("b", now=200.0) == 0               # per address


@pytest.mark.parametrize("peer, forwarded, expected", [
    ("172.18.0.3", "198.51.100.7", "198.51.100.7"),               # behind the proxy in the Docker network
    ("172.18.0.3", "1.2.3.4, 198.51.100.7", "198.51.100.7"),      # what the visitor sent is ignored
    ("93.184.216.34", "10.0.0.1", "93.184.216.34"),               # directly from the internet: headers do not count
    ("192.168.1.5", "", "192.168.1.5"),
])
def test_client_address(peer, forwarded, expected):
    from starlette.datastructures import Headers
    headers = Headers({"x-forwarded-for": forwarded} if forwarded else {})
    assert security.client_address({"client": (peer, 1234)}, headers) == expected


def test_access_link(client, quiet):
    client.cfg.access_token = "tok-123"
    assert client.get("/save").status_code == 404                  # nothing to see
    assert client.get("/save?access=nope").status_code == 404
    assert client.post("/api/sync/issues").status_code == 200     # the Helms need no link
    r = client.get("/save?x=1&access=tok-123", follow_redirects=False,
                   headers={"X-Forwarded-Proto": "https"})
    assert r.status_code == 303 and r.headers["location"] == "/save?x=1"
    cookie = r.headers["set-cookie"]
    assert "tok-123" not in cookie and "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie
    value = cookie.split(";")[0].split("=", 1)[1]
    assert client.get("/save", headers={"Cookie": f"helm_access={value}"}).status_code == 200
    assert client.get("/save", headers={"Cookie": "helm_access=wrong"}).status_code == 404


def test_access_link_comes_before_the_login_and_is_not_guessable(client, quiet):
    client.cfg.access_token = "tok-123"
    client.cfg.admin_user, client.cfg.admin_password = "admin", "secret"
    r = client.get("/save", auth=("admin", "secret"))
    assert r.status_code == 404 and "www-authenticate" not in r.headers
    value = security._access_cookie_value("tok-123")
    assert client.get("/save", headers={"Cookie": f"helm_access={value}"}).status_code == 401
    assert client.get("/save", auth=("admin", "secret"), headers={"Cookie": f"helm_access={value}"}).status_code == 200
    for _ in range(security.FREE_TRIES + 1):
        client.get("/save?access=guess")
    assert client.get("/save?access=tok-123", follow_redirects=False).status_code == 404   # locked out


def test_backup_manifest_is_never_unpacked_when_huge(tmp_path):
    from app.services import backup
    path = tmp_path / "b.zip"
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", b" " * (2 * 1024 * 1024))
    with pytest.raises(ValueError, match="too large"):
        backup.manifest(path)


@pytest.mark.parametrize("path", ["//evil.example/x", "///evil.example/x", "/\\evil.example/x"])
def test_access_link_redirect_stays_on_this_site(path, quiet, monkeypatch):
    from starlette.datastructures import Headers
    monkeypatch.setattr(config, "_config", config.Config(access_token="tok"))
    scope = {"query_string": b"access=tok", "client": ("127.0.0.1", 1), "scheme": "http"}
    r = security._access(config._config, scope, path, Headers({}))
    assert r.status_code == 303 and r.headers["location"] == "/evil.example/x"
