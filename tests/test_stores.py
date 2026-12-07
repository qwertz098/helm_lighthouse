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


# ── found by the review of the fixes ──────────────────────────────────────────

def test_unreadable_dashboard_file_is_not_written_over(tmp_path):
    path = tmp_path / "dashboard.yaml"
    path.write_text("entries:\n  - name: A\n    url: [broken\n", encoding="utf-8")
    assert dashboard_store.load(path)[0] == []                 # the page still opens
    for change in (lambda: dashboard_store.add_entry(path, {"name": "B", "url": "x"}),
                   lambda: dashboard_store.delete_entry(path, "x"),
                   lambda: dashboard_store.update_entry(path, "x", {}),
                   lambda: dashboard_store.reorder(path, [])):
        with pytest.raises(dashboard_store.DashboardBroken):
            change()
    assert "broken" in path.read_text(encoding="utf-8")


def test_dashboard_cache_follows_the_file(tmp_path):
    path = tmp_path / "dashboard.yaml"
    dashboard_store.save_raw(path, "entries:\n  - {id: a, name: A, url: x}\n")
    first = dashboard_store.load(path)[0]
    first[0]["name"] = "changed by the caller"                 # must not leak into the cache
    assert dashboard_store.load(path)[0][0]["name"] == "A"
    dashboard_store.update_entry(path, "a", {"name": "B"})
    assert dashboard_store.load(path)[0][0]["name"] == "B"


@pytest.mark.parametrize("typed, link", [
    ("https://plc.local/x", "https://plc.local/x"), ("/stream", "/stream"), ("plc.local", "https://plc.local"),
    ("plc.local:8080/ui", "https://plc.local:8080/ui"), ("host/p?next=http://x", "https://host/p?next=http://x"),
    ("javascript:alert(1)", "about:blank"), ("data:text/html,x", "about:blank"), ("", "about:blank"),
])
def test_one_rule_for_tile_addresses(typed, link):
    assert dashboard_store.link_url(typed) == link


def _zip_of(meta, body="b", **files):
    import io
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("issue.md", issue_store.build_issue_md(meta, body))
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_incoming_copy_does_not_replace_a_newer_or_signed_one(tmp_path):
    meta, zp = _new_issue(tmp_path)
    older = dict(meta, modified="2000-01-01T00:00:00+00:00", title="old")
    with pytest.raises(issue_store.IssueConflict):
        issue_store.import_issue_zip(zp, _zip_of(older), {})
    assert issue_store.read_issue(zp)[0]["title"] == "T"

    newer = dict(meta, modified="2999-01-01T00:00:00+00:00", title="new")
    issue_store.import_issue_zip(zp, _zip_of(newer), {})
    assert issue_store.read_issue(zp)[0]["title"] == "new"

    signed, _ = issue_store.read_issue(zp)
    signed["signed_at"] = "2999-01-02T00:00:00+00:00"
    issue_store.sign(zp, signed, b"PNG", None)
    unsigned = dict(newer, modified="3000-01-01T00:00:00+00:00", title="unsigned edit")
    with pytest.raises(issue_store.IssueConflict):
        issue_store.import_issue_zip(zp, _zip_of(unsigned), {})
    assert issue_store.get_signature(zp) == b"PNG"


@pytest.mark.parametrize("data", [b"not a zip", None, "list", "bomb"])
def test_incoming_zip_is_checked(tmp_path, data):
    import io
    if data is None:                                   # no issue.md
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("x.txt", "x")
        data = buf.getvalue()
    elif data == "list":                               # front matter is not a mapping
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("issue.md", "---\n- a\n- b\n---\n\nbody")
        data = buf.getvalue()
    elif data == "bomb":
        data = _zip_of({"id": "x", "modified": "1"}, big=b"\0" * 100_000)
    with pytest.raises(ValueError):
        issue_store.parse_issue_zip(data, max_bytes=50_000)


def test_atomic_write_keeps_the_file_readable_for_others(tmp_path):
    import os
    import stat
    p = tmp_path / "f.txt"
    fsutil.atomic_write_text(p, "a")
    if os.name != "nt":
        assert stat.S_IMODE(p.stat().st_mode) & 0o044 == 0o044 & ~fsutil._UMASK
        os.chmod(p, 0o640)
        fsutil.atomic_write_text(p, "b")
        assert stat.S_IMODE(p.stat().st_mode) == 0o640
    assert p.read_text() == "a" if os.name == "nt" else "b"


def test_push_answers_decide_about_the_queue():
    from app.services.lighthouse_client import _outcome
    assert [_outcome(s) for s in (200, 201, 409)] == ["ok"] * 3          # 409: the Lighthouse keeps its copy
    assert [_outcome(s) for s in (401, 403, 404, 429, 500, 503)] == ["retry"] * 6
    assert [_outcome(s) for s in (400, 413, 422)] == ["drop"] * 3        # must not block the issues behind it


def test_every_change_moves_modified_forward(tmp_path):
    meta, zp = _new_issue(tmp_path)
    stamps = [meta["modified"]]
    for i in range(3):                       # all within the same second
        stamps.append(issue_store.add_attachment(zp, f"{i}.txt", b"x")["modified"])
    assert stamps == sorted(set(stamps))
