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

# ── Two-pane file manager: tree, ZIP download, copy / move, delete to trash ───

def _hidden(name: str) -> bool:
    """Work files of the app (".part", ".unzip-…") are never shown or copied."""
    return name.startswith(".")


def rel_of(base: Path, target: Path) -> str:
    rel = target.relative_to(Path(base).resolve()).as_posix()
    return "" if rel == "." else rel


def subdirs(base: Path, rel: str, skip: tuple[str, ...] = ()) -> list[dict]:
    """The folders directly in `rel`: name, path from the document root, and whether
    there are more below (for the tree's arrow)."""
    target = _safe_path(base, rel)
    if not target.is_dir():
        return []
    out = []
    for item in sorted(target.iterdir(), key=lambda p: p.name.lower()):
        if not item.is_dir() or item.is_symlink() or _hidden(item.name) or rel_of(base, item) in skip:
            continue
        try:
            more = any(c.is_dir() and not _hidden(c.name) for c in item.iterdir())
        except OSError:
            more = False
        out.append({"name": item.name, "path": rel_of(base, item), "has_children": more})
    return out


def tree(base: Path, root: str, open_path: str, skip: tuple[str, ...] = ()) -> list[dict]:
    """The folders below `root`, opened along `open_path` (the folder shown)."""
    def level(rel: str) -> list[dict]:
        nodes = subdirs(base, rel, skip)
        for n in nodes:
            n["open"] = open_path == n["path"] or open_path.startswith(n["path"] + "/")
            n["children"] = level(n["path"]) if n["open"] else []
        return nodes
    return level(root)


def zip_paths(base: Path, rels: list[str], out: Path) -> None:
    """Write files and folders (with everything in them) into the ZIP `out`. Each
    goes in under its own name; links and the app's hidden work files are left out."""
    import os
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        for rel in rels:
            src = _safe_path(base, rel)
            if src == Path(base).resolve() or not src.exists():
                raise ValueError(f"Cannot download {rel!r}")
            if src.is_file():
                zf.write(src, src.name)
                continue
            zf.write(src, src.name + "/")
            for dirpath, dirnames, filenames in os.walk(src):
                dirnames[:] = sorted(d for d in dirnames if not _hidden(d)
                                     and not (Path(dirpath) / d).is_symlink())
                here = Path(dirpath)
                for d in dirnames:
                    zf.write(here / d, (here / d).relative_to(src.parent).as_posix() + "/")
                for name in sorted(filenames):
                    p = here / name
                    if _hidden(name) or p.is_symlink():
                        continue
                    zf.write(p, p.relative_to(src.parent).as_posix())


def free_name(folder: Path, name: str) -> str:
    """`name`, or "name (2).ext", "name (3).ext" … if that is taken in `folder`."""
    if not (folder / name).exists():
        return name
    stem, dot, ext = name.rpartition(".") if "." in name.strip(".") else (name, "", "")
    n = 2
    while (folder / f"{stem} ({n}){dot}{ext}").exists():
        n += 1
    return f"{stem} ({n}){dot}{ext}"


def transfer(base: Path, rels: list[str], target_rel: str, move: bool = False) -> int:
    """Copy (or move) files and folders into the folder `target_rel`. A name that is
    taken there gets " (2)"; nothing is overwritten. Returns how many were done."""
    target = _safe_path(base, target_rel)
    if not target.is_dir():
        raise ValueError("The target is not a folder")
    root = Path(base).resolve()
    done = 0
    for rel in rels:
        src = _safe_path(base, rel)
        if src == root or not src.exists():
            raise ValueError(f"Not found: {rel!r}")
        if src.is_dir() and (target == src or target.is_relative_to(src)):
            raise ValueError(f"A folder cannot go into itself: {src.name!r}")
        if move and src.parent == target:
            continue                                      # already there
        dest = target / free_name(target, src.name)
        if move:
            shutil.move(str(src), str(dest))
        elif src.is_dir():
            shutil.copytree(src, dest, symlinks=True,
                            ignore=lambda d, names: [n for n in names if _hidden(n)])
        else:
            shutil.copy2(src, dest)
        done += 1
    return done


def trash_paths(base: Path, rels: list[str], trash_root: Path) -> int:
    """Delete by moving to trash_root/<date>/<path> (as the sync does), so a wrong
    click can be undone by hand."""
    from datetime import date, datetime
    root = Path(base).resolve()
    done = 0
    for rel in rels:
        src = _safe_path(base, rel)
        if src == root or not src.exists():
            raise ValueError(f"Not found: {rel!r}")
        dst = Path(trash_root) / date.today().isoformat() / rel_of(base, src)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            dst = dst.with_name(f"{dst.stem}-{datetime.now():%H%M%S%f}{dst.suffix}")
        shutil.move(str(src), str(dst))
        done += 1
    return done
