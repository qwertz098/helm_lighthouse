"""Filesystem operations for the document store."""
import shutil
import zipfile
from pathlib import Path


def _safe_path(base: Path, rel: str) -> Path:
    """Resolve rel relative to base, raise ValueError on traversal."""
    target = (base / rel).resolve()
    if not target.is_relative_to(base.resolve()):
        raise ValueError("Path traversal detected")
    return target


def list_dir(base: Path, rel: str = "") -> dict:
    target = _safe_path(base, rel)
    if not target.exists() or not target.is_dir():
        raise FileNotFoundError(f"Not a directory: {rel!r}")

    dirs = []
    files = []
    for item in sorted(target.iterdir()):
        if item.is_dir():
            dirs.append(item.name)
        else:
            files.append({"name": item.name, "size": item.stat().st_size})

    rel_path = str(target.relative_to(base.resolve())).replace("\\", "/")
    if rel_path == ".":
        rel_path = ""

    # Build breadcrumbs
    crumbs = [{"name": "Files", "path": ""}]
    parts = rel_path.split("/") if rel_path else []
    for i, part in enumerate(parts):
        crumbs.append({"name": part, "path": "/".join(parts[: i + 1])})

    return {
        "path": rel_path,
        "dirs": dirs,
        "files": files,
        "breadcrumbs": crumbs,
    }


def save_file(base: Path, rel_dir: str, filename: str, data: bytes):
    target_dir = _safe_path(base, rel_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = _safe_path(base, f"{rel_dir}/{filename}" if rel_dir else filename)
    dest.write_bytes(data)


def unpack_zip(source, dest: Path, max_bytes: int | None = None) -> None:
    """Unpack a ZIP (bytes or a file object) into the folder `dest`, which must
    exist. Entries leading out of it are skipped; ValueError when the archive is
    broken or unpacks to more than `max_bytes`."""
    import io
    too_large = ValueError(f"Archive unpacks to more than {(max_bytes or 0) // (1024 * 1024)} MB")
    dest = Path(dest).resolve()
    try:
        zf = zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source, "r")
    except zipfile.BadZipFile:
        raise ValueError("Not a valid ZIP file") from None
    with zf:
        members = zf.infolist()
        # the sizes in the directory are checked first, the bytes actually written
        # below: a crafted archive can announce less than it unpacks to
        if max_bytes is not None and sum(m.file_size for m in members) > max_bytes:
            raise too_large
        left = max_bytes
        for member in members:
            # every entry must land inside the folder (no "..", absolute paths,
            # drive letters or Windows separators leading out of it)
            name = member.filename.replace("\\", "/")
            if not name.strip("/") or name.startswith("/") or ".." in name.split("/"):
                continue
            try:
                target = _safe_path(dest, name)
            except ValueError:
                continue
            if member.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(member) as src, open(target, "wb") as out:
                while chunk := src.read(1024 * 1024):
                    if left is not None:
                        left -= len(chunk)
                        if left < 0:
                            raise too_large
                    out.write(chunk)


def extract_zip(base: Path, rel_dir: str, zip_data: bytes, max_bytes: int | None = None):
    """Unpack an uploaded ZIP into a folder of the documents. All or nothing: it is
    unpacked into a temporary folder first and only moved into place when every
    entry was fine and the whole stays below `max_bytes`."""
    import tempfile
    target_dir = _safe_path(base, rel_dir)
    Path(base).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=base, prefix=".unzip-") as tmp:
        tmp = Path(tmp).resolve()
        unpack_zip(zip_data, tmp, max_bytes)
        # move into place, file by file: folders that exist already are merged
        for src in sorted(tmp.rglob("*")):
            dest = target_dir / src.relative_to(tmp)
            if src.is_dir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                src.replace(dest)


def file_info(base: Path, rel: str) -> tuple[Path, str]:
    """Where a document is and what it is, without reading it."""
    target = _safe_path(base, rel)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(rel)
    suffix = target.suffix.lower()
    mime_map = {
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".svg": "image/svg+xml",
        ".md": "text/markdown; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
    }
    mime = mime_map.get(suffix, "application/octet-stream")
    return target, mime


def delete_path(base: Path, rel: str):
    target = _safe_path(base, rel)
    if target == base.resolve():
        raise ValueError("Refusing to delete the document root")
    if not target.exists():
        raise FileNotFoundError(rel)
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()


def create_folder(base: Path, rel_dir: str, name: str):
    new_dir = _safe_path(base, f"{rel_dir}/{name}" if rel_dir else name)
    new_dir.mkdir(parents=True, exist_ok=True)
