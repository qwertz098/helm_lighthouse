"""PlanQ plant documentation: upload, replacement, serving in a sandbox."""
import gzip
import io
import zipfile

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.testclient import TestClient

from app import config, security, web
from app.routers import plantdoc as plantdoc_router
from app.services import plantdoc

PAGE = b"<!doctype html><html><body><script>window.x = 1</script>PlanQ</body></html>"


def _zip(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


@pytest.fixture
def client(monkeypatch, tmp_path):
    cfg = config.Config(plantdoc_dir=tmp_path / "plantdoc", max_upload_mb=5)
    monkeypatch.setattr(config, "_config", cfg)
    monkeypatch.setattr(plantdoc, "_meta", plantdoc._UNREAD)
    app = Starlette(routes=plantdoc_router.router.routes,
                    exception_handlers={web.HTTPException: web.error_response},
                    middleware=[Middleware(security.RequestGuard)])
    return TestClient(app, base_url="http://helm.local:8081", headers={"Sec-Fetch-Site": "same-origin"})


def test_no_plantdoc_sends_to_settings(client):
    r = client.get("/plantdoc", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/settings")


def test_html_upload_is_served_in_a_sandbox(client):
    client.post("/plantdoc/upload", files={"file": ("Pumpstation.html", PAGE)})
    assert plantdoc.current()["start"] == "Pumpstation.html"
    r = client.get("/plantdoc/files/Pumpstation.html", headers={"Accept-Encoding": "identity"})
    assert r.content == PAGE
    csp = r.headers["content-security-policy"]
    assert csp.startswith("sandbox ") and "allow-scripts" in csp and "allow-same-origin" not in csp
    # the page carries the whole project: sent compressed when the browser can take it
    r = client.get("/plantdoc/files/Pumpstation.html", headers={"Accept-Encoding": "gzip"})
    assert r.headers.get("content-encoding") == "gzip" and r.content == PAGE   # client decodes


def test_zip_with_documents(client):
    data = _zip({"Pumpstation.html": PAGE, "docs/15K1/manual.pdf": b"%PDF-1.4",
                 "docs/15K1/readme.html": b"<p>x</p>"})
    client.post("/plantdoc/upload", files={"file": ("export.zip", data)})
    assert plantdoc.current()["start"] == "Pumpstation.html"
    pdf = client.get("/plantdoc/files/docs/15K1/manual.pdf")
    assert pdf.content == b"%PDF-1.4" and "content-security-policy" not in pdf.headers   # PDF viewer stays usable
    assert "sandbox" in client.get("/plantdoc/files/docs/15K1/readme.html").headers["content-security-policy"]
    assert client.get("/plantdoc", follow_redirects=False).status_code == 200


def test_replace_and_broken_upload_keeps_the_old_one(client):
    client.post("/plantdoc/upload", files={"file": ("a.html", PAGE)})
    client.post("/plantdoc/upload", files={"file": ("b.html", PAGE)})
    assert plantdoc.current()["name"] == "b.html"
    assert client.get("/plantdoc/files/a.html").status_code == 404
    r = client.post("/plantdoc/upload", files={"file": ("x.zip", b"no zip")})
    assert "Not a valid ZIP" in r.text and plantdoc.current()["name"] == "b.html"
    r = client.post("/plantdoc/upload", files={"file": ("x.zip", _zip({"a.txt": b"x"}))})
    assert "no HTML page" in r.text and client.get("/plantdoc/files/b.html").status_code == 200
    r = client.post("/plantdoc/upload", files={"file": ("x.exe", b"MZ")})
    assert ".html file or a .zip" in r.text


def test_no_way_out_of_the_folder(client, tmp_path):
    (tmp_path / "secret.txt").write_text("x")
    client.post("/plantdoc/upload", files={"file": ("a.html", PAGE)})
    for path in ("../secret.txt", "..%2Fsecret.txt", plantdoc.META):
        assert client.get(f"/plantdoc/files/{path}").status_code == 404


def test_remove(client):
    client.post("/plantdoc/upload", files={"file": ("a.html", PAGE)})
    client.delete("/plantdoc")
    assert plantdoc.current() is None and client.get("/plantdoc/files/a.html").status_code == 404


def test_start_page_is_the_top_level_page():
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        root = Path(d)
        (root / "docs").mkdir()
        (root / "docs" / "index.html").write_bytes(b"x" * 100)
        (root / "small.html").write_bytes(b"x")
        (root / "Anlage.html").write_bytes(b"x" * 50)
        assert plantdoc._start_page(root) == "Anlage.html"
        (root / "index.html").write_bytes(b"x")
        assert plantdoc._start_page(root) == "index.html"


def test_gzip_copy_is_valid(client):
    client.post("/plantdoc/upload", files={"file": ("a.html", PAGE)})
    assert gzip.decompress((plantdoc.folder() / "a.html.gz").read_bytes()) == PAGE
