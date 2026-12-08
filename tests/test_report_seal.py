"""Signed reports carry a hash over what was signed; every copy can be checked."""
from app.services import issue_store as store
from app.services import report_seal


def _signed_report(tmp_path):
    meta = store.new_issue_meta("Service visit", "report")
    meta["report"] = {"date": "2026-12-08", "positions": [{"description": "Check", "hours": 2}]}
    p = store.create_issue_zip(tmp_path, meta, "Work done")
    store.add_attachment(p, "photo.jpg", b"jpeg")
    meta, body = store.read_issue(p)
    meta["signed_at"] = store.now_iso()
    files = {**store._read_files(p), store.SIGNATURE_PATH: b"png"}
    meta["seal"] = report_seal.make(meta, body, files, b"%PDF-1")
    store.sign(p, meta, b"png", b"%PDF-1")
    return p


def test_unchanged_report_checks_ok(tmp_path):
    p = _signed_report(tmp_path)
    assert report_seal.check(p)["state"] == "ok" and report_seal.check(p)["pdf"] is True


def test_sync_fields_do_not_matter(tmp_path):
    p = _signed_report(tmp_path)
    store.rewrite_issue_meta(p, {"id": "other", "origin_site": "s", "origin_id": "o", "status": "closed"})
    assert report_seal.check(p)["state"] == "ok"


def test_changes_after_signing_are_seen(tmp_path):
    p = _signed_report(tmp_path)
    store._update(p, put={"attachments/photo.jpg": b"other"}, touch=False)
    assert report_seal.check(p)["state"] == "changed"
    p = _signed_report(tmp_path / "b") if (tmp_path / "b").mkdir() is None else None
    meta, body = store.read_issue(p)
    meta["report"]["positions"][0]["hours"] = 20
    store._update(p, meta=meta, touch=False)
    assert report_seal.check(p)["state"] == "changed"
    store._update(p, put={report_seal.PDF: b"%PDF-forged"}, touch=False)
    assert report_seal.check(p)["pdf"] is False


def test_reports_signed_before_have_no_hash(tmp_path):
    meta = store.new_issue_meta("old", "report")
    meta["signed_at"] = "2026-01-01T00:00:00+00:00"
    p = store.create_issue_zip(tmp_path, meta, "")
    assert report_seal.check(p)["state"] == "none"
