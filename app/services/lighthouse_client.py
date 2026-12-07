"""Helm-side client: push issues to Lighthouse, pull back edits.

Pushes that fail (Lighthouse unreachable, wrong token) are remembered in a small
state file and repeated by the background loop until they arrive, so an issue
saved while offline still reaches the Lighthouse.
"""
import asyncio
import json
import logging
from pathlib import Path

from .fsutil import atomic_write_text

log = logging.getLogger(__name__)

_LEGACY_STATE_FILE = Path("data/.lighthouse_state.json")   # relative to the cwd: outside the Docker volume

_state: dict | None = None
_push_locks: dict[str, asyncio.Lock] = {}     # issue id -> its push queue


def _state_path() -> Path:
    """Next to the database, i.e. on the data volume."""
    from ..config import get_config
    p = Path(get_config().db_path).parent / ".lighthouse_state.json"
    if not p.exists() and _LEGACY_STATE_FILE.exists() and _LEGACY_STATE_FILE.resolve() != p.resolve():
        import shutil
        p.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(_LEGACY_STATE_FILE), str(p))   # may cross filesystems (container -> volume)
    return p


def _load_state() -> dict:
    """The state is read once and then kept in memory: all changes happen on the
    event loop without an await in between, so concurrent pushes cannot lose each
    other's entries."""
    global _state
    if _state is None:
        _state = {}
        p = _state_path()
        if p.exists():
            try:
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    _state = data
            except Exception as e:
                log.warning("Ignoring unreadable sync state %s: %s", p, e)
    return _state


def _save_state() -> None:
    try:
        atomic_write_text(_state_path(), json.dumps(_load_state()))
    except OSError as e:
        log.warning("Could not save sync state: %s", e)


def _mark(kind: str, target_url: str, issue_id: str, pending: bool) -> None:
    """Remember (or forget) that `issue_id` still has to reach `target_url`.
    kind: "pending_push" | "pending_delete"."""
    state = _load_state()
    ids = state.setdefault(kind, {}).setdefault(target_url, [])
    if pending and issue_id not in ids:
        ids.append(issue_id)
    elif not pending and issue_id in ids:
        ids.remove(issue_id)
    else:
        return
    _save_state()


def _targets(cfg) -> list:
    return [t for t in cfg.lighthouses if t.url and t.token]


def _issue_id(zip_path: Path) -> str:
    return Path(zip_path).stem.removeprefix("issue-")


def _outcome(status: int) -> str:
    """What an answer of the Lighthouse means for the queue:
    "ok"    delivered - or 409: the Lighthouse keeps its own copy (signed or newer
            there), which the next pull brings here;
    "retry" not reachable, not authorised or busy: try again later;
    "drop"  refused for good (too large, not an issue ZIP): repeating it cannot
            help and must not hold up the issues queued behind it."""
    if status in (200, 201, 409):
        return "ok"
    if status in (401, 403, 404, 408, 429) or status >= 500:
        return "retry"
    return "drop"


async def _push_issue_to(target, site_id: str, zip_path: Path) -> str:
    name = target.name or target.url
    try:
        import httpx
        # Read first: the file may be replaced by the next save while we upload
        data = Path(zip_path).read_bytes()
        url = target.url.rstrip("/") + "/api/sync/issues"
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                url,
                headers={"Authorization": f"Bearer {target.token}"},
                files={"zip_file": (Path(zip_path).name, data, "application/zip")},
                data={"site_id": site_id},
            )
        outcome = _outcome(resp.status_code)
        if outcome != "ok":
            log.warning("Lighthouse '%s' push of %s failed (%s): HTTP %s %s", name, Path(zip_path).name,
                        "will retry" if outcome == "retry" else "given up", resp.status_code, resp.text[:200])
        return outcome
    except Exception as e:
        log.warning("Lighthouse '%s' push of %s failed (will retry): %s", name, Path(zip_path).name, e)
    return "retry"


async def push_issue(cfg, zip_path: Path) -> None:
    """POST a ZIP to all configured Lighthouse instances; failures are retried later."""
    issue_id = _issue_id(zip_path)
    # One push per issue at a time, each sending the file as it is when its turn
    # comes: two changes in quick succession (picture, then save) would otherwise
    # travel side by side and the older state could arrive last.
    lock = _push_locks.setdefault(issue_id, asyncio.Lock())
    try:
        async with lock:
            for target in _targets(cfg):
                if not Path(zip_path).exists():
                    return
                outcome = await _push_issue_to(target, cfg.site_id, zip_path)
                _mark("pending_push", target.url, issue_id, pending=outcome == "retry")
    finally:
        if not lock.locked() and not getattr(lock, "_waiters", None):
            _push_locks.pop(issue_id, None)


async def _push_delete_to(target, site_id: str, issue_id: str) -> bool:
    name = target.name or target.url
    try:
        import httpx
        url = target.url.rstrip("/") + f"/api/sync/issues/{issue_id}"
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.delete(
                url,
                headers={"Authorization": f"Bearer {target.token}"},
                params={"site": site_id},
            )
        if resp.status_code == 200:
            return True
        log.warning("Lighthouse '%s' delete of %s failed: HTTP %s", name, issue_id, resp.status_code)
    except Exception as e:
        log.warning("Lighthouse '%s' delete of %s failed: %s", name, issue_id, e)
    return False


async def push_delete(cfg, issue_id: str) -> None:
    """Notify all Lighthouses that an issue was archived; failures are retried later."""
    for target in _targets(cfg):
        _mark("pending_push", target.url, issue_id, pending=False)
        ok = await _push_delete_to(target, cfg.site_id, issue_id)
        _mark("pending_delete", target.url, issue_id, pending=not ok)


async def retry_pending(cfg) -> None:
    """Repeat the pushes and delete notices that did not get through."""
    state = _load_state()
    for target in _targets(cfg):
        for issue_id in list(state.get("pending_push", {}).get(target.url, [])):
            zip_path = Path(cfg.issues_dir) / f"issue-{issue_id}.zip"
            if not zip_path.exists():      # archived or removed in the meantime
                _mark("pending_push", target.url, issue_id, pending=False)
                continue
            if await _push_issue_to(target, cfg.site_id, zip_path) == "retry":
                break                      # still unreachable: try the rest next time
            _mark("pending_push", target.url, issue_id, pending=False)
        for issue_id in list(state.get("pending_delete", {}).get(target.url, [])):
            if not await _push_delete_to(target, cfg.site_id, issue_id):
                break
            _mark("pending_delete", target.url, issue_id, pending=False)


async def push_dashboard(cfg) -> None:
    """Push dashboard.yaml to all configured Lighthouse instances as a backup."""
    dashboard_path = Path(cfg.dashboard_file)
    if not dashboard_path.exists():
        return
    try:
        import httpx
        content = dashboard_path.read_text(encoding="utf-8")
    except Exception as e:
        log.warning("Dashboard push skipped: %s", e)
        return
    for target in _targets(cfg):
        name = target.name or target.url
        url = target.url.rstrip("/") + "/api/sync/dashboard"
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {target.token}"},
                    data={"site_id": cfg.site_id, "content": content},
                )
            if resp.status_code not in (200, 201):
                log.warning("Lighthouse '%s' dashboard push failed: HTTP %s", name, resp.status_code)
        except Exception as e:
            log.warning("Lighthouse '%s' dashboard push failed: %s", name, e)


async def _pull_from(target, cfg, db, issues_dir: Path) -> int:
    import httpx
    from ..services.issue_index import upsert_issue
    from ..security import upload_limit
    from ..services.issue_store import IssueConflict, archive_dir, import_issue_zip, is_safe_id
    limit = upload_limit()

    # What we have, from the index. Every pull compares the Lighthouse's whole list
    # with it instead of asking for "changes since the last pull": that needed both
    # clocks to agree and lost an issue for good when its download failed once.
    async with db.execute("SELECT id, modified, signed_at FROM issues") as cur:
        local = {r["id"]: r for r in await cur.fetchall()}

    base = target.url.rstrip("/")
    headers = {"Authorization": f"Bearer {target.token}"}
    pulled = 0
    async with httpx.AsyncClient(timeout=30, headers=headers) as client:
        resp = await client.get(base + "/api/sync/issues", params={"site": cfg.site_id})
        if resp.status_code != 200:
            log.warning("Lighthouse '%s' pull failed: HTTP %s", target.name or target.url, resp.status_code)
            return 0

        for item in resp.json():
            issue_id = str(item.get("id", ""))
            lh_local_id = str(item.get("local_id", ""))
            # both end up in a file name / URL path
            if not is_safe_id(issue_id) or not is_safe_id(lh_local_id):
                continue
            lh_modified = str(item.get("modified", ""))

            have = local.get(issue_id)
            if have is not None and (have["signed_at"] or (have["modified"] or "") >= lh_modified):
                continue   # ours is signed (locked) or at least as new
            # archived here; the Lighthouse just has not heard of it yet
            if (archive_dir(issues_dir) / f"issue-{issue_id}.zip").exists():
                continue

            # Build the URL ourselves so the token only goes to the configured host
            # Same limits as for an issue pushed to us (routers/sync.py): at most
            # one upload's size is taken into memory
            async with client.stream("GET", f"{base}/api/sync/issues/{lh_local_id}/zip") as dl:
                data = bytearray()
                if dl.status_code == 200:
                    async for chunk in dl.aiter_bytes():
                        data += chunk
                        if len(data) > limit:
                            break
            if dl.status_code != 200 or len(data) > limit:
                log.warning("Lighthouse '%s': download of %s failed: %s", target.name or target.url, issue_id,
                            f"HTTP {dl.status_code}" if dl.status_code != 200 else "larger than max_upload_mb")
                continue   # listed again by the next pull

            local_zip = issues_dir / f"issue-{issue_id}.zip"
            try:
                # The Lighthouse copy carries its own local id; restore ours
                meta = import_issue_zip(local_zip, bytes(data), {"id": issue_id},
                                        remove=("origin_site", "origin_id"), max_bytes=4 * limit)
            except IssueConflict:
                continue   # saved or signed here while the download ran: ours goes up with the next push
            except Exception as e:
                log.warning("Lighthouse '%s': %s is not a usable issue ZIP: %s",
                            target.name or target.url, issue_id, e)
                continue
            await upsert_issue(db, meta, str(local_zip))
            pulled += 1

    await db.commit()
    return pulled


async def pull_changes(cfg, db, issues_dir: Path) -> None:
    """Pull issues that are newer on a Lighthouse than here, apply locally."""
    for target in _targets(cfg):
        try:
            n = await _pull_from(target, cfg, db, Path(issues_dir))
            if n:
                log.info("Pulled %d issue(s) from Lighthouse '%s'", n, target.name or target.url)
        except Exception as e:
            log.warning("Lighthouse '%s' pull failed: %s", target.name or target.url, e)


async def sync_loop(get_cfg_fn, get_db_fn) -> None:
    """Background sync: right after start and then every `sync_interval_minutes`,
    repeat failed pushes and (Helm mode) pull what changed on the Lighthouses."""
    first = True
    while True:
        try:
            cfg = get_cfg_fn()
            if cfg.lighthouses:
                await retry_pending(cfg)
                if cfg.mode == "helm":
                    await pull_changes(cfg, await get_db_fn(), cfg.issues_dir)
                    if first:
                        await push_dashboard(cfg)
            first = False
            minutes = cfg.sync_interval_minutes
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Background sync failed")
            minutes = 5
        await asyncio.sleep(max(0.1, minutes) * 60)
