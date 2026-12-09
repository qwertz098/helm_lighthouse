"""Files: tree, ZIP download, copy / move between panes, delete to trash, and the
rule that the Lighthouse's left pane never reaches into Helms/."""
import asyncio
import io
import zipfile

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from app import config, db as dbmod, web
from app.routers import docs
from app.services import doc_store


@pytest.fixture
def base(tmp_path):
    d = tmp_path / "docs"
    (d / "manuals" / "pumps").mkdir(parents=True)
    (d / "manuals" / "pumps" / "p1.pdf").write_bytes(b"%PDF p1")
    (d / "manuals" / "readme.txt").write_text("hi", encoding="utf-8")
    (d / "manuals" / ".x.part").write_bytes(b"work file")
    (d / "Helms" / "TG150").mkdir(parents=True)
    (d / "Helms" / "TG150" / "from-helm.txt").write_text("h", encoding="utf-8")
    return d


def test_tree_opens_along_the_shown_folder(base):
    t = doc_store.tree(base, "", "manuals/pumps")
    names = [n["name"] for n in t]
    assert names == ["Helms", "manuals"]
    manuals = t[1]
    assert manuals["open"] and manuals["has_children"] and manuals["children"][0]["name"] == "pumps"
    assert not t[0]["open"] and t[0]["children"] == []
    assert [n["name"] for n in doc_store.tree(base, "", "", skip=("Helms",))] == ["manuals"]


def test_zip_holds_folders_with_their_names_and_no_work_files(base, tmp_path):
    out = tmp_path / "out.zip"
    doc_store.zip_paths(base, ["manuals", "Helms/TG150/from-helm.txt"], out)
    names = set(zipfile.ZipFile(out).namelist())
    assert {"manuals/", "manuals/pumps/", "manuals/pumps/p1.pdf", "manuals/readme.txt", "from-helm.txt"} <= names
    assert not any(".part" in n for n in names)
    with pytest.raises(ValueError):
        doc_store.zip_paths(base, ["../secret"], out)


def test_copy_and_move_never_overwrite(base):
    assert doc_store.transfer(base, ["manuals/readme.txt", "manuals/pumps"], "Helms/TG150") == 2
    assert (base / "Helms/TG150/pumps/p1.pdf").read_bytes() == b"%PDF p1"
    doc_store.transfer(base, ["manuals/readme.txt"], "Helms/TG150")
    assert (base / "Helms/TG150/readme (2).txt").exists()
    doc_store.transfer(base, ["Helms/TG150/from-helm.txt"], "manuals", move=True)
    assert (base / "manuals/from-helm.txt").exists() and not (base / "Helms/TG150/from-helm.txt").exists()
    with pytest.raises(ValueError, match="into itself"):
        doc_store.transfer(base, ["manuals"], "manuals/pumps")
    with pytest.raises(ValueError):
        doc_store.transfer(base, ["manuals/readme.txt"], "../elsewhere")


def test_delete_goes_to_trash(base, tmp_path):
    trash = tmp_path / "docs-deleted"
    doc_store.trash_paths(base, ["manuals/pumps", "manuals/readme.txt"], trash)
    assert not (base / "manuals/pumps").exists()
    moved = list(trash.rglob("p1.pdf"))
    assert len(moved) == 1 and moved[0].read_bytes() == b"%PDF p1"
    with pytest.raises(ValueError):
        doc_store.trash_paths(base, [""], trash)


@pytest.fixture
def lighthouse(base, tmp_path, monkeypatch):
    cfg = config.Config(mode="lighthouse", docs_dir=base, db_path=tmp_path / "app.db", issues_dir=tmp_path / "issues")
    monkeypatch.setattr(config, "_config", cfg)
    monkeypatch.setattr(dbmod, "_db", None)

    async def helms(cfg):
        return [{"name": "TG150", "folder": "Helms/TG150", "online": True, "seen": "just now", "release": ""}]
    monkeypatch.setattr(docs, "_helm_folders", helms)
    app = Starlette(routes=docs.router.routes, exception_handlers={web.HTTPException: web.error_response})
    yield TestClient(app)
    asyncio.run(dbmod.close_db())


def test_lighthouse_left_pane_cannot_reach_into_helms(lighthouse):
    page = lighthouse.get("/files").text
    assert 'id="pane-L"' in page and 'id="pane-R"' in page and 'data-root="Helms/TG150"' in page
    left = lighthouse.get("/files/pane", params={"side": "L", "path": "Helms/TG150"}).text
    assert 'data-path=""' in left                              # falls back to its root
    r = lighthouse.post("/files/delete", data={"side": "L", "root": "", "path": "", "item": "Helms/TG150/from-helm.txt"})
    assert r.status_code == 400
    r = lighthouse.post("/files/delete", data={"side": "R", "root": "Helms/TG150", "path": "Helms/TG150", "item": "Helms/TG150"})
    assert r.status_code == 400                                 # the Helm's folder itself stays


def test_copy_from_lighthouse_to_helm_and_back(lighthouse, base):
    r = lighthouse.post("/files/transfer", data={
        "src_side": "L", "src_root": "", "src_path": "manuals", "item": ["manuals/readme.txt", "manuals/pumps"],
        "dst_side": "R", "dst_root": "Helms/TG150", "dst_path": "Helms/TG150", "mode": "copy"})
    assert r.status_code == 204 and "filesChanged" in r.headers["hx-trigger"]
    assert (base / "Helms/TG150/readme.txt").exists() and (base / "manuals/readme.txt").exists()
    r = lighthouse.post("/files/transfer", data={
        "src_side": "R", "src_root": "Helms/TG150", "src_path": "Helms/TG150", "item": "Helms/TG150/from-helm.txt",
        "dst_side": "L", "dst_root": "", "dst_path": "", "mode": "move"})
    assert r.status_code == 204 and (base / "from-helm.txt").exists()


def test_zip_download_and_upload(lighthouse, base):
    r = lighthouse.get("/files/zip", params={"side": "L", "root": "", "item": ["manuals"]})
    assert r.status_code == 200 and "manuals.zip" in r.headers["content-disposition"]
    assert "manuals/pumps/p1.pdf" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert not list(base.parent.glob(".download-*"))           # the built ZIP is removed
    r = lighthouse.post("/files/upload", data={"side": "R", "root": "Helms/TG150", "path": "Helms/TG150"},
                        files=[("file", ("a.txt", b"a")), ("file", ("b.txt", b"b"))])
    assert r.status_code == 204 and (base / "Helms/TG150/b.txt").read_bytes() == b"b"
    r = lighthouse.post("/files/mkdir", data={"side": "L", "root": "", "path": "", "name": "../x"})
    assert r.status_code == 400


def test_helm_shows_its_own_files_in_both_panes(base, tmp_path, monkeypatch):
    cfg = config.Config(mode="helm", docs_dir=base, db_path=tmp_path / "app.db", issues_dir=tmp_path / "issues")
    monkeypatch.setattr(config, "_config", cfg)
    c = TestClient(Starlette(routes=docs.router.routes, exception_handlers={web.HTTPException: web.error_response}))
    page = c.get("/files", params={"l": "manuals", "r": "Helms/TG150"}).text
    assert page.count('data-root=""') == 2 and 'data-path="manuals"' in page and 'data-path="Helms/TG150"' in page
    r = c.post("/files/transfer", data={"src_side": "L", "src_root": "", "src_path": "manuals", "item": "manuals/readme.txt",
                                        "dst_side": "R", "dst_root": "", "dst_path": "Helms/TG150", "mode": "move"})
    assert r.status_code == 204 and (base / "Helms/TG150/readme.txt").exists()


def test_many_helms_get_a_search_field(lighthouse, monkeypatch):
    async def helms(cfg):
        return [{"name": f"Plant {i}", "folder": f"Helms/Plant {i}", "online": False, "seen": "never", "release": ""}
                for i in range(9)]
    monkeypatch.setattr(docs, "_helm_folders", helms)
    page = lighthouse.get("/files").text
    assert 'class="form-control fm-helm fm-helm-search"' in page and '<datalist id="fm-helm-list">' in page
    assert 'data-folder="Helms/Plant 8"' in page and "<select" not in page.split('id="pane-R"')[1]


def test_few_helms_get_a_list(lighthouse):
    page = lighthouse.get("/files").text
    assert 'select class="form-control fm-helm"' in page and "fm-helm-search" not in page
