"""The plant documentation of PlanQ ("Anlagendoku"), shown in Helm under PlanQ.

PlanQ writes it (Output › Plant documentation) as one HTML file: the PlanQ app
itself with the project embedded, read only. With the articles' documents it is
a ZIP: that page as the start page, datasheets and manuals in folders beside it.

Helm keeps one at a time in `plantdoc_dir`. A new upload is unpacked next to it
and only then takes its place, so a broken upload leaves the old one in force.
"""
import gzip
import json
import shutil
import tempfile
from pathlib import Path

from ..config import get_config
from .doc_store import _safe_path, unpack_zip
from .issue_store import now_iso

META = ".helm-plantdoc.json"        # what Helm knows about it: name, start page, date
_UNREAD = object()
_meta = _UNREAD


def folder() -> Path:
    return Path(get_config().plantdoc_dir)


def current() -> dict | None:
    """{"name", "start", "uploaded", "size"} of the plant documentation, or None."""
    global _meta
    if _meta is _UNREAD:
        try:
            _meta = json.loads((folder() / META).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            _meta = None
    return _meta


def _start_page(root: Path) -> str | None:
    """The page to open: the HTML file nearest the top of the archive; of several,
    index.html, else the largest (PlanQ's page carries the whole project)."""
    pages = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in (".html", ".htm")]
    if not pages:
        return None
    best = min(pages, key=lambda p: (len(p.relative_to(root).parts),
                                     p.name.lower() not in ("index.html", "index.htm"),
                                     -p.stat().st_size))
    return best.relative_to(root).as_posix()


def store(filename: str, source, max_bytes: int) -> dict:
    """Take an uploaded HTML file or ZIP (a file object) as the plant documentation.
    ValueError when it is neither or holds no HTML page."""
    global _meta
    name = Path((filename or "").replace("\\", "/")).name
    target = folder()
    target.parent.mkdir(parents=True, exist_ok=True)
    for left in target.parent.glob(".plantdoc-*"):       # left over by an interrupted upload
        shutil.rmtree(left, ignore_errors=True)
    tmp = Path(tempfile.mkdtemp(dir=target.parent, prefix=".plantdoc-new-"))
    old = None
    try:
        if name.lower().endswith(".zip"):
            unpack_zip(source, tmp, max_bytes)
        elif name.lower().endswith((".html", ".htm")):
            with open(tmp / name, "wb") as out:
                shutil.copyfileobj(source, out, 1024 * 1024)
        else:
            raise ValueError("Expected the plant documentation from PlanQ: an .html file or a .zip")
        start = _start_page(tmp)
        if not start:
            raise ValueError("The archive contains no HTML page")
        # the page is large (the whole project) and opened often: compressed once here
        with open(tmp / start, "rb") as src, gzip.open(tmp / (start + ".gz"), "wb", compresslevel=6) as out:
            shutil.copyfileobj(src, out, 1024 * 1024)
        size = sum(p.stat().st_size for p in tmp.rglob("*") if p.is_file() and not p.name.endswith(".gz"))
        meta = {"name": name, "start": start, "uploaded": now_iso(), "size": size}
        (tmp / META).write_text(json.dumps(meta), encoding="utf-8")

        if target.exists():
            old = Path(tempfile.mkdtemp(dir=target.parent, prefix=".plantdoc-old-"))
            target.replace(old / "doc")
        tmp.replace(target)
    except BaseException:
        if old is not None and not target.exists():
            (old / "doc").replace(target)                 # the old one stays in force
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)
    _meta = meta
    return meta


def remove() -> None:
    global _meta
    shutil.rmtree(folder(), ignore_errors=True)
    _meta = None


def file(rel: str) -> Path:
    """A file of the plant documentation; FileNotFoundError outside it or for Helm's own."""
    base = folder()
    target = _safe_path(base, rel)
    if target.name == META or not target.is_file():
        raise FileNotFoundError(rel)
    return target
