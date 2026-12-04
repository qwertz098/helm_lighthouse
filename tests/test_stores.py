"""Regression tests for the file stores. Run with:  python -m pytest tests"""
import asyncio
import zipfile

import aiosqlite
import pytest

from app.services import dashboard_store, fsutil, issue_store
from app.services.issue_index import query_issues, sync_index, upsert_issue


def _new_issue(tmp_path, **meta):
    m = issue_store.new_issue_meta(title=meta.pop("title", "T"))
    m.update(meta)
    return m, issue_store.create_issue_zip(tmp_path, m, "body")


# ── issue ZIPs ────────────────────────────────────────────────────────────────

def test_write_keeps_other_files_and_leaves_no_temp_files(tmp_path):
    meta, zp = _new_issue(tmp_path)
    issue_store.add_attachment(zp, "a.txt", b"A")
    issue_store.add_image(zp, "img-1.png", b"P")
    meta, _ = issue_store.read_issue(zp)
    issue_store.write_issue(zp, meta, "new body")

    assert issue_store.read_issue(zp)[1] == "new body"
    assert issue_store.list_attachments(zp) == ["a.txt"]
    assert issue_store.get_file_from_zip(zp, "images/img-1.png") == b"P"
    assert [p.name for p in tmp_path.iterdir()] == [zp.name]


def test_failed_write_leaves_the_old_issue_intact(tmp_path, monkeypatch):
    meta, zp = _new_issue(tmp_path)
    issue_store.add_attachment(zp, "a.txt", b"A")
    before = zp.read_bytes()

    def boom(src, dst):
        raise OSError("power loss")
    monkeypatch.setattr(fsutil.os, "replace", boom)
    with pytest.raises(OSError):
        issue_store.write_issue(zp, meta, "never stored")

    assert zp.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [zp.name]


def test_attachment_changes_move_modified(tmp_path):
    meta, zp = _new_issue(tmp_path, modified="2000-01-01T00:00:00+00:00")
    assert issue_store.add_attachment(zp, "a.txt", b"A")["modified"] > "2000-01-01"
    issue_store.rewrite_issue_meta(zp, {"modified": "2000-01-01T00:00:00+00:00"})
    assert issue_store.remove_attachment(zp, "a.txt")["modified"] > "2000-01-01"
    assert issue_store.list_attachments(zp) == []


def test_sign_stores_signature_pdf_and_date_together(tmp_path):
    meta, zp = _new_issue(tmp_path, type="report")
    meta["signed_at"] = "2024-05-01T10:00:00+00:00"
    issue_store.sign(zp, meta, b"PNG", b"%PDF")
    assert issue_store.get_signature(zp) == b"PNG"
    assert issue_store.list_attachments(zp) == ["report.pdf"]
    assert issue_store.read_issue(zp)[0]["signed_at"] == "2024-05-01T10:00:00+00:00"


def test_import_rejects_garbage_and_keeps_the_local_file(tmp_path):
    meta, zp = _new_issue(tmp_path)
    before = zp.read_bytes()
    with pytest.raises(Exception):
        issue_store.import_issue_zip(zp, b"not a zip", {"id": meta["id"]})
    assert zp.read_bytes() == before


# ── index ─────────────────────────────────────────────────────────────────────

def _db(tmp_path):
    async def make():
        from app import db as app_db
        conn = await aiosqlite.connect(str(tmp_path / "t.db"))
        conn.row_factory = aiosqlite.Row
        await app_db._init_schema(conn)
        return conn
    return make


def test_sync_index_skips_a_broken_zip(tmp_path):
    issues = tmp_path / "issues"
    issues.mkdir()
    meta, _ = _new_issue(issues, title="good")
    (issues / "issue-broken.zip").write_bytes(b"PK\x03\x04 truncated")

    async def run():
        conn = await _db(tmp_path)()
        try:
            added, _ = await sync_index(conn, issues)
            return added, [i["title"] for i in await query_issues(conn)]
        finally:
            await conn.close()
    assert asyncio.run(run()) == (1, ["good"])


def test_priority_sorts_by_urgency(tmp_path):
    async def run():
        conn = await _db(tmp_path)()
        try:
            for prio in ("low", "critical", "medium", "high"):
                m = issue_store.new_issue_meta(title=prio)
                m["priority"] = prio
                await upsert_issue(conn, m, "x.zip")
            return [i["priority"] for i in await query_issues(conn, sort="priority", order="desc")]
        finally:
            await conn.close()
    assert asyncio.run(run()) == ["critical", "high", "medium", "low"]


# ── dashboard ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw", ["entries: foo\n", "- a\n- b\n", "entries:\n  - just text\n", "entries: [\n"])
def test_invalid_dashboard_text_is_rejected_without_touching_the_file(tmp_path, raw):
    path = tmp_path / "dashboard.yaml"
    dashboard_store.load(path)
    before = path.read_text(encoding="utf-8")
    with pytest.raises(Exception):
        dashboard_store.save_raw(path, raw)
    assert path.read_text(encoding="utf-8") == before
    assert len(dashboard_store.load(path)[0]) == 2


def test_broken_dashboard_file_on_disk_still_loads(tmp_path):
    path = tmp_path / "dashboard.yaml"
    path.write_text("entries: foo\n", encoding="utf-8")
    assert dashboard_store.load(path) == ([], "entries: foo\n")


def test_dashboard_numbers_become_text(tmp_path):
    path = tmp_path / "dashboard.yaml"
    entries = dashboard_store.save_raw(path, "entries:\n  - name: 42\n    url: http://x\n    password: 1234\n")
    assert (entries[0]["name"], entries[0]["password"]) == ("42", "1234")


# ── helpers ───────────────────────────────────────────────────────────────────

def test_content_disposition_is_latin1_safe():
    value = fsutil.content_disposition("attachment", 'Pumpe – Übersicht "neu" 泵.pdf')
    value.encode("latin-1")
    assert "filename*=UTF-8''Pumpe%20%E2%80%93%20%C3%9Cbersicht" in value
    assert '"' not in value.split('filename="')[1].split('";')[0]
