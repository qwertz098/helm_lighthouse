"""Hash of a signed report: shows whether it is still as it was signed.

Taken at signing over what was signed — title, report fields, text, time of
signing and every file in the ZIP (images, attachments, signature) — plus the
report.pdf made then. The sync and the Lighthouse only change id and origin,
which are not part of it, so every copy can be checked against the same value.
"""
import hashlib
import json

from . import issue_store as store

PDF = store.ATTACHMENTS_DIR + "report.pdf"
SIGNED_KEYS = ("title", "type", "created", "signed_at", "report")


def _sha(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def content_hash(meta: dict, body: str, files: dict[str, bytes]) -> str:
    content = {"meta": {k: meta.get(k) for k in SIGNED_KEYS}, "body": body,
               "files": {name: _sha(data) for name, data in sorted(files.items())
                         if name not in (store.ISSUE_MD, PDF)}}
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return _sha(raw.encode("utf-8"))


def make(meta: dict, body: str, files: dict[str, bytes], pdf: bytes | None) -> dict:
    """The "seal" entry of a report being signed (files incl. the signature)."""
    return {"hash": content_hash(meta, body, files), "pdf": _sha(pdf) if pdf else ""}


def check(zip_path) -> dict:
    """{"state": "ok" | "changed" | "none", "pdf": True | False | None, "hash": str}"""
    files = store._read_files(zip_path)
    meta, body = store._parse_issue_md(files[store.ISSUE_MD].decode("utf-8"))
    seal = meta.get("seal") or {}
    if not meta.get("signed_at") or not seal.get("hash"):
        return {"state": "none", "pdf": None, "hash": ""}
    ok = content_hash(meta, body, files) == seal["hash"]
    pdf = None
    if seal.get("pdf"):
        pdf = PDF in files and _sha(files[PDF]) == seal["pdf"]
    return {"state": "ok" if ok else "changed", "pdf": pdf, "hash": seal["hash"]}
