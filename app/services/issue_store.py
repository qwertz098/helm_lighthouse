"""Read and write issue ZIP files (YAML front-matter + Markdown body + assets)."""
import io
import re
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .fsutil import atomic_write_bytes

ISSUE_MD = "issue.md"
IMAGES_DIR = "images/"
ATTACHMENTS_DIR = "attachments/"
SIGNATURE_PATH = "signature/signature.png"

SEPARATOR = "---"

_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def is_safe_id(value: str) -> bool:
    """True if value can be used verbatim in a file name (no traversal)."""
    return bool(value) and _SAFE_ID.fullmatch(value) is not None


def _read_files(zip_path: Path) -> dict[str, bytes]:
    """All members of the ZIP, in order."""
    if not zip_path.exists():
        return {}
    with zipfile.ZipFile(zip_path, "r") as zf:
        return {name: zf.read(name) for name in zf.namelist() if not name.endswith("/")}


def _write_files(zip_path: Path, files: dict[str, bytes]) -> None:
    """Replace the ZIP with `files`. Built in memory and swapped in atomically, so an
    interrupted write cannot leave a truncated issue behind."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        # issue.md first: readers only need the start of the archive for the metadata
        if ISSUE_MD in files:
            zf.writestr(ISSUE_MD, files[ISSUE_MD])
        for name, data in files.items():
            if name != ISSUE_MD:
                zf.writestr(name, data)
    atomic_write_bytes(zip_path, buf.getvalue())


def _update(zip_path: Path, *, put: dict[str, bytes] | None = None, remove: tuple[str, ...] = (),
            meta: dict[str, Any] | None = None, body: str | None = None, touch: bool = True) -> dict[str, Any]:
    """One rewrite of the ZIP for any combination of changes; returns the new metadata.

    `touch` sets `modified`, which is what makes the change visible to the sync.
    """
    files = _read_files(zip_path)
    cur_meta, cur_body = _parse_issue_md(files[ISSUE_MD].decode("utf-8")) if ISSUE_MD in files else ({}, "")
    meta = cur_meta if meta is None else meta
    body = cur_body if body is None else body
    if touch:
        meta["modified"] = _now_iso()
    for name in remove:
        files.pop(name, None)
    files.update(put or {})
    files[ISSUE_MD] = (_build_frontmatter(meta) + body).encode("utf-8")
    _write_files(zip_path, files)
    return meta


def rewrite_issue_meta(zip_path: Path, updates: dict[str, Any], remove: tuple[str, ...] = ()) -> dict[str, Any]:
    """Patch front-matter keys in place without touching `modified`."""
    meta, _ = read_issue(zip_path)
    meta.update(updates)
    for k in remove:
        meta.pop(k, None)
    return _update(zip_path, meta=meta, touch=False)


def import_issue_zip(zip_path: Path, data: bytes, updates: dict[str, Any], remove: tuple[str, ...] = ()) -> dict[str, Any]:
    """Store an issue ZIP received from another instance at `zip_path`, with patched
    front-matter keys (`modified` stays). Raises if `data` is not an issue ZIP; the
    existing file is only replaced once the new one is complete."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        files = {name: zf.read(name) for name in zf.namelist() if not name.endswith("/")}
    meta, body = _parse_issue_md(files[ISSUE_MD].decode("utf-8"))
    if not isinstance(meta, dict):
        raise ValueError("issue.md has no front matter")
    meta.update(updates)
    for k in remove:
        meta.pop(k, None)
    files[ISSUE_MD] = (_build_frontmatter(meta) + body).encode("utf-8")
    _write_files(zip_path, files)
    return meta


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _build_frontmatter(meta: dict[str, Any]) -> str:
    return "---\n" + yaml.dump(meta, allow_unicode=True, sort_keys=False) + "---\n\n"


def _parse_issue_md(content: str) -> tuple[dict[str, Any], str]:
    """Split YAML front-matter and body from issue.md content."""
    if not content.startswith("---"):
        return {}, content
    parts = content.split("---", 2)
    if len(parts) < 3:
        return {}, content
    meta = yaml.safe_load(parts[1]) or {}
    body = parts[2].lstrip("\n")
    return meta, body


def new_issue_meta(title: str = "New Issue", issue_type: str = "standard") -> dict[str, Any]:
    now = _now_iso()
    return {
        "id": str(uuid.uuid4()),
        "title": title,
        "type": issue_type,
        "status": "open",
        "priority": "medium",
        "tags": [],
        "due": None,
        "signed_at": None,
        "created": now,
        "modified": now,
    }


def create_issue_zip(issues_dir: Path, meta: dict[str, Any], body: str = "") -> Path:
    zip_path = issues_dir / f"issue-{meta['id']}.zip"
    _write_files(zip_path, {ISSUE_MD: (_build_frontmatter(meta) + body).encode("utf-8")})
    return zip_path


def read_issue(zip_path: Path) -> tuple[dict[str, Any], str]:
    with zipfile.ZipFile(zip_path, "r") as zf:
        raw = zf.read(ISSUE_MD).decode("utf-8")
    return _parse_issue_md(raw)


def write_issue(zip_path: Path, meta: dict[str, Any], body: str):
    """Update issue.md inside the ZIP, preserving all other files."""
    _update(zip_path, meta=meta, body=body)


def attachment_name(filename: str) -> str:
    """The name an uploaded file is stored under (no folders, no quotes)."""
    return Path((filename or "").replace("\\", "/")).name.replace('"', "_") or "file"


def add_image(zip_path: Path, filename: str, data: bytes) -> dict[str, Any]:
    """Add an image to the ZIP; returns the updated metadata."""
    return _update(zip_path, put={IMAGES_DIR + filename: data})


def add_attachment(zip_path: Path, filename: str, data: bytes) -> dict[str, Any]:
    return _update(zip_path, put={ATTACHMENTS_DIR + attachment_name(filename): data})


def remove_attachment(zip_path: Path, filename: str) -> dict[str, Any]:
    return _update(zip_path, remove=(ATTACHMENTS_DIR + filename,))


def sign(zip_path: Path, meta: dict[str, Any], png_bytes: bytes, pdf_bytes: bytes | None) -> dict[str, Any]:
    """Store the signature, the signed metadata and the report PDF in one rewrite."""
    put = {SIGNATURE_PATH: png_bytes}
    if pdf_bytes:
        # overwrites an earlier report.pdf; user-attached PDFs stay
        put[ATTACHMENTS_DIR + "report.pdf"] = pdf_bytes
    return _update(zip_path, put=put, meta=meta)


def list_attachments(zip_path: Path) -> list[str]:
    if not zip_path.exists():
        return []
    with zipfile.ZipFile(zip_path, "r") as zf:
        return [
            Path(n).name
            for n in zf.namelist()
            if n.startswith(ATTACHMENTS_DIR) and not n.endswith("/")
        ]


def get_signature(zip_path: Path) -> bytes | None:
    try:
        return get_file_from_zip(zip_path, SIGNATURE_PATH)
    except Exception:
        return None


def get_file_from_zip(zip_path: Path, in_zip_path: str) -> bytes:
    with zipfile.ZipFile(zip_path, "r") as zf:
        return zf.read(in_zip_path)
