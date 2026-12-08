"""Files of a Helm in a folder of its own on the Lighthouse, in both directions.

On the Lighthouse each Helm has docs/Helms/<Helm name>/. The Helm compares three
lists in every sync round: its own files, the files in its folder on the
Lighthouse, and the files both had at the end of the last round (the base). From
them it follows who changed, added or deleted what:

    here and there the same             nothing to do
    only here,  not in the base         new here          -> upload     (send)
    only here,  same in the base        deleted there     -> delete here (receive)
    only there, not in the base         new there         -> download   (receive)
    only there, same in the base        deleted here      -> delete there (send)
    both, one equals the base           the other changed -> copy it over
    both changed                        the newer one wins

"send" (Helm -> Lighthouse) and "receive" (Lighthouse -> Helm) are switched on
separately in the Helm's settings. A file deleted by the sync is not gone: it is
moved to docs-deleted/<date>/ next to the data. Hidden files (".name") are skipped.
"""
import hashlib
import json
import logging
import os
import re
import shutil
from datetime import date, datetime, timezone
from pathlib import Path, PurePosixPath

log = logging.getLogger(__name__)

HELMS_FOLDER = "Helms"
_hash_cache: dict[str, tuple[int, int, str]] = {}


def safe_rel(rel: str) -> str:
    """A relative path inside the docs folder, with "/"; ValueError otherwise."""
    p = PurePosixPath((rel or "").replace("\\", "/"))
    if p.is_absolute() or not p.parts or any(part in ("", ".", "..") or part.startswith(".") for part in p.parts):
        raise ValueError(f"invalid path: {rel!r}")
    return p.as_posix()


def helm_folder_name(site_name: str, site_id: str) -> str:
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", (site_name or "").strip()).strip(". ")
    return name or site_id


def _sha(path: Path) -> str:
    st = path.stat()
    key = str(path)
    hit = _hash_cache.get(key)
    if hit and hit[0] == st.st_size and hit[1] == st.st_mtime_ns:
        return hit[2]
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 20):
            h.update(block)
    _hash_cache[key] = (st.st_size, st.st_mtime_ns, h.hexdigest())
    return h.hexdigest()


def manifest(root: Path, skip_top: tuple[str, ...] = ()) -> dict[str, dict]:
    """{relative path: {"sha", "size", "mtime"}} of all files below root."""
    out = {}
    if not root.is_dir():
        return out
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root)
        dirnames[:] = [d for d in dirnames if not d.startswith(".")
                       and not (rel_dir == Path(".") and d in skip_top)]
        for name in filenames:
            if name.startswith("."):
                continue
            p = Path(dirpath) / name
            try:
                st = p.stat()
                out[(rel_dir / name).as_posix()] = {"sha": _sha(p), "size": st.st_size, "mtime": st.st_mtime}
            except OSError:
                continue
    return out


def trash(root: Path, rel: str, trash_root: Path) -> None:
    """Move a file the sync deletes to trash_root/<date>/<rel>."""
    src = root / rel
    if not src.is_file():
        return
    dst = trash_root / date.today().isoformat() / rel
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst = dst.with_name(f"{dst.stem}-{datetime.now():%H%M%S}{dst.suffix}")
    shutil.move(str(src), str(dst))
    # empty folders left behind go as well
    parent = src.parent
    while parent != root and parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
        parent = parent.parent


def part_file(root: Path, rel: str) -> Path:
    """Where a file being received is written first (hidden, so never listed)."""
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    return target.with_name(f".{target.name}.part")


def finish_file(root: Path, rel: str, mtime: float | None) -> None:
    """Put a completely received file in place, with its modification time."""
    target = root / rel
    os.replace(part_file(root, rel), target)
    if mtime:
        os.utime(target, (float(mtime), float(mtime)))


def trash_root(cfg) -> Path:
    return Path(cfg.db_path).parent / "docs-deleted"


# ── Deciding ───────────────────────────────────────────────────────────────────

def plan(local: dict, remote: dict, base: dict[str, str], send: bool, receive: bool) -> list[tuple[str, str]]:
    """[(action, path)] with action upload | download | delete_local | delete_remote."""
    actions = []
    for rel in sorted(set(local) | set(remote)):
        mine, theirs, was = local.get(rel), remote.get(rel), base.get(rel)
        if mine and theirs:
            if mine["sha"] == theirs["sha"]:
                continue
            if mine["sha"] == was:
                act = "download"                     # changed there
            elif theirs["sha"] == was:
                act = "upload"                       # changed here
            else:
                act = "upload" if mine["mtime"] >= theirs["mtime"] else "download"
        elif mine:
            act = "delete_local" if mine["sha"] == was else "upload"
        else:
            act = "delete_remote" if theirs["sha"] == was else "download"
        # one direction only: the other side is the copy, what it deleted comes back
        if act in ("upload", "delete_remote") and not send:
            if act == "delete_remote" and receive:
                act = "download"
            else:
                continue
        if act in ("download", "delete_local") and not receive:
            if act == "delete_local" and send:
                act = "upload"
            else:
                continue
        actions.append((act, rel))
    return actions


# ── Helm side ──────────────────────────────────────────────────────────────────

def _state_file(cfg) -> Path:
    return Path(cfg.db_path).parent / ".docs_sync_state.json"


def _load_base(cfg, url: str) -> dict[str, str]:
    try:
        return json.loads(_state_file(cfg).read_text(encoding="utf-8")).get(url, {})
    except (OSError, ValueError):
        return {}


def _save_base(cfg, url: str, base: dict[str, str]) -> None:
    p = _state_file(cfg)
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[url] = base
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, p)


async def sync(cfg, target, headers: dict) -> dict:
    """One round with one Lighthouse. Returns counts per action."""
    import httpx
    send, receive = cfg.docs_sync.send, cfg.docs_sync.receive
    counts = {"upload": 0, "download": 0, "delete_local": 0, "delete_remote": 0, "failed": 0}
    if not (send or receive):
        return counts
    root = Path(cfg.docs_dir)
    base_url = target.url.rstrip("/") + "/api/sync/docs"
    params = {"site": cfg.site_id}
    async with httpx.AsyncClient(timeout=httpx.Timeout(30, read=300, write=300), headers=headers) as client:
        resp = await client.get(base_url, params=params)
        resp.raise_for_status()
        answer = resp.json()
        if answer.get("read_only"):
            receive = False                          # the Lighthouse sends nothing to a read-only Helm
        remote = answer.get("files") or {}
        local = manifest(root)
        base = _load_base(cfg, target.url)
        for act, rel in plan(local, remote, base, send, receive):
            try:
                rel = safe_rel(rel)
                if act == "upload":
                    async def chunks(path=root / rel):
                        with open(path, "rb") as f:
                            while block := f.read(1 << 20):
                                yield block
                    r = await client.put(base_url + "/file", params={**params, "path": rel,
                                                                     "mtime": str(local[rel]["mtime"])},
                                         content=chunks(), headers={"Content-Type": "application/octet-stream"})
                    r.raise_for_status()
                    base[rel] = local[rel]["sha"]
                elif act == "download":
                    tmp = part_file(root, rel)
                    try:
                        async with client.stream("GET", base_url + "/file", params={**params, "path": rel}) as r:
                            r.raise_for_status()
                            with open(tmp, "wb") as f:
                                async for chunk in r.aiter_bytes():
                                    f.write(chunk)
                        finish_file(root, rel, remote[rel].get("mtime"))
                    finally:
                        tmp.unlink(missing_ok=True)
                    base[rel] = remote[rel]["sha"]
                elif act == "delete_local":
                    trash(root, rel, trash_root(cfg))
                    base.pop(rel, None)
                elif act == "delete_remote":
                    r = await client.delete(base_url + "/file", params={**params, "path": rel})
                    r.raise_for_status()
                    base.pop(rel, None)
                counts[act] += 1
            except Exception as e:
                counts["failed"] += 1
                log.warning("Files sync with '%s': %s %s failed: %s", target.name or target.url, act, rel, e)
        # the base: what both sides had in common at the end of this round; files
        # left as they were (one direction off, or failed) keep their old entry
        local = manifest(root)
        for rel in list(base):
            if rel not in local and rel not in remote:
                base.pop(rel)
        for rel, info in local.items():
            if rel in remote and remote[rel]["sha"] == info["sha"]:
                base[rel] = info["sha"]
        _save_base(cfg, target.url, base)
    if any(v for k, v in counts.items()):
        log.info("Files sync with '%s': %s", target.name or target.url, counts)
    return counts
