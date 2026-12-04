"""Origin check (CSRF), upload limits and ZIP extraction. Run with:  python -m pytest tests"""
import io
import zipfile

import pytest
from fastapi import FastAPI, File, Form, Request, UploadFile
from starlette.testclient import TestClient

from app import config, security
from app.services import doc_store


@pytest.fixture
def client(monkeypatch):
    cfg = config.Config(max_upload_mb=1, trusted_origins=["https://portal.example.com/"])
    monkeypatch.setattr(config, "_config", cfg)
    app = FastAPI()
    app.add_middleware(security.RequestGuard)

    @app.post("/save")
    @app.post("/api/sync/issues")
    @app.get("/save")
    async def save():
        return {"ok": True}

    @app.post("/upload")
    async def upload(file: UploadFile = File(...)):
        return {"size": len(await security.read_upload(file, 1000))}

    @app.post("/raw")
    async def raw(request: Request):
        return {"size": len(await security.read_body(request, 1000))}

    @app.post("/form")
    async def form(text: str = Form("")):
        return {"size": len(text)}

    c = TestClient(app, base_url="http://helm.local:8081")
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
    app = FastAPI()
    app.add_middleware(assets.CompressMiddleware)
    app.mount("/static", assets.CachedStaticFiles(directory="static"))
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
