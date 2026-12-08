"""Read and write issue ZIP files (YAML front-matter + Markdown body + assets)."""
import io
import re
import uuid
import zipfile
from datetime import datetime, timedelta, timezone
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
        # strictly later than before, also for two changes within one second: the
        # sync tells the newer copy from the older one by this value
        meta["modified"] = max(now_iso(), _a_second_after(cur_meta.get("modified")))
    for name in remove:
        files.pop(name, None)
    files.update(put or {})
    files[ISSUE_MD] = build_issue_md(meta, body)
    _write_files(zip_path, files)
    return meta


def rewrite_issue_meta(zip_path: Path, updates: dict[str, Any], remove: tuple[str, ...] = ()) -> dict[str, Any]:
    """Patch front-matter keys in place without touching `modified`."""
    meta, _ = read_issue(zip_path)
    meta.update(updates)
    for k in remove:
        meta.pop(k, None)
    return _update(zip_path, meta=meta, touch=False)


class IssueConflict(Exception):
    """The copy here must not be replaced by an incoming one: it is signed, or newer."""


def parse_issue_zip(data: bytes, max_bytes: int | None = None) -> tuple[dict[str, Any], str, dict[str, bytes]]:
    """Check an issue ZIP that came from another instance and return (meta, body,
    files). ValueError if it is not one, or unpacks to more than `max_bytes`."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if max_bytes is not None and sum(i.file_size for i in zf.infolist()) > max_bytes:
                raise ValueError("issue ZIP unpacks to more than the upload limit")
            files = {name: zf.read(name) for name in zf.namelist() if not name.endswith("/")}
        meta, body = _parse_issue_md(files[ISSUE_MD].decode("utf-8"))
    except (zipfile.BadZipFile, KeyError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise ValueError(f"not an issue ZIP: {e}") from None
    if not isinstance(meta, dict) or not meta:
        raise ValueError("issue.md has no front matter")
    return meta, body, files


def store_incoming(zip_path: Path, meta: dict[str, Any], body: str, files: dict[str, bytes]) -> None:
    """Write an issue received from another instance (see parse_issue_zip) to
    `zip_path`; `modified` stays as it came. The same rule on both sides of the sync:
    a signed report here is locked, and a copy that is newer here is kept —
    IssueConflict in both cases. The existing file is only replaced once the new
    one is complete."""
    if zip_path.exists():
        try:
            here, _ = read_issue(zip_path)
        except Exception:
            here = {}       # unreadable: the incoming copy repairs it
        if here.get("signed_at") and here.get("signed_at") != meta.get("signed_at"):
            raise IssueConflict("signed here")
        if here.get("signed_at") and here.get("type") == "contract":
            # only the countersignature may be added: same content, same operator seal
            mine, theirs = here.get("contract") or {}, meta.get("contract") or {}
            if (mine.get("hash"), mine.get("seal")) != (theirs.get("hash"), theirs.get("seal"))                     or mine.get("countersigned_at") or not theirs.get("countersigned_at"):
                raise IssueConflict("signed here")
            from .contracts import content_hash
            if content_hash(theirs) != mine.get("hash"):
                raise IssueConflict("signed here")
        if str(here.get("modified") or "") > str(meta.get("modified") or ""):
            raise IssueConflict("newer here")
    _write_files(zip_path, {**files, ISSUE_MD: build_issue_md(meta, body)})


def import_issue_zip(zip_path: Path, data: bytes, updates: dict[str, Any], remove: tuple[str, ...] = (),
                     max_bytes: int | None = None) -> dict[str, Any]:
    """parse_issue_zip + store_incoming, with patched front-matter keys."""
    meta, body, files = parse_issue_zip(data, max_bytes)
    meta.update(updates)
    for k in remove:
        meta.pop(k, None)
    store_incoming(zip_path, meta, body, files)
    return meta


def is_signed(zip_path: Path) -> bool:
    """A signed report is locked: neither its text nor its files may change."""
    return bool(read_issue(zip_path)[0].get("signed_at"))


def archive_dir(issues_dir: Path) -> Path:
    return Path(issues_dir) / "archive"


def archive_issue(zip_path: Path) -> None:
    """Deleting an issue moves its ZIP to the archive folder (Settings › Archive)."""
    if zip_path.exists():
        target = archive_dir(zip_path.parent)
        target.mkdir(exist_ok=True)
        zip_path.replace(target / zip_path.name)


def _a_second_after(stamp) -> str:
    try:
        return (datetime.fromisoformat(str(stamp)) + timedelta(seconds=1)).isoformat(timespec="seconds")
    except ValueError:
        return ""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_issue_md(meta: dict[str, Any], body: str) -> bytes:
    return (_build_frontmatter(meta) + body).encode("utf-8")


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
    now = now_iso()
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
    _write_files(zip_path, {ISSUE_MD: build_issue_md(meta, body)})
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
