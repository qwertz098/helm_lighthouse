"""Small file and task helpers shared by the stores."""
import asyncio
import os
import tempfile
from pathlib import Path
from urllib.parse import quote


def atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write `data` to `path` so that a crash or power loss leaves either the old
    or the new file, never a truncated one: temp file in the same folder, fsync,
    then rename over the target."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, encoding: str = "utf-8") -> None:
    atomic_write_bytes(path, text.encode(encoding))


_background: set[asyncio.Task] = set()


def spawn(coro) -> asyncio.Task:
    """asyncio.create_task that keeps a reference: the event loop itself only holds
    weak references, so an unreferenced task can be garbage-collected mid-run."""
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)
    return task


def content_disposition(kind: str, filename: str) -> str:
    """Content-Disposition value for any file name. Headers are latin-1 only, so the
    real name goes into filename* (RFC 5987) next to an ASCII fallback."""
    filename = filename.replace("\r", " ").replace("\n", " ")
    fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in filename) or "file"
    return f"{kind}; filename=\"{fallback}\"; filename*=UTF-8''{quote(filename, safe='')}"
