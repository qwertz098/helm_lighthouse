"""Helm-side client: push issues to Lighthouse, pull back edits.

Pushes that fail (Lighthouse unreachable, wrong token) are remembered in a small
state file and repeated by the background loop until they arrive, so an issue
saved while offline still reaches the Lighthouse.

A Lighthouse seen for the first time (or with a new token) gets the whole history:
every issue and report, the archived ones included, queued the same way.
"""
import asyncio
import hashlib
import json
import logging
from pathlib import Path

from .fsutil import atomic_write_text
from .issue_store import archive_dir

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
    kind: "pending_push" | "pending_delete" | "pending_archived"."""
    state = _load_state()
    ids = state.setdefault(kind, {}).setdefault(target_url, [])
    if pending and issue_id not in ids:
        ids.append(issue_id)
    elif not pending and issue_id in ids:
        ids.remove(issue_id)
    else:
        return
    _save_state()


# ── Status per Lighthouse (shown in the Helm's settings) ──────────────────────

_HTTP_MEANING = {
    401: "token unknown or revoked on the Lighthouse",
    403: "refused (proxy rule, or this token belongs to another Helm)",
    404: "no Lighthouse at this address (proxy or URL)",
    413: "too large for the Lighthouse or its proxy",
    429: "too many requests",
    502: "proxy cannot reach the Lighthouse",
    503: "Lighthouse not available",
    504: "proxy timed out waiting for the Lighthouse",
}


def http_problem(status: int) -> str:
    meaning = _HTTP_MEANING.get(status) or ("Lighthouse error" if status >= 500 else "")
    return f"HTTP {status}" + (f": {meaning}" if meaning else "")


def exception_problem(e: Exception) -> str:
    """A failed connection in words: unreachable, TLS, timeout."""
    import httpx
    text = str(e).strip() or type(e).__name__
    if isinstance(e, httpx.TimeoutException):
        return "timed out: " + text
    if "SSL" in text or "CERTIFICATE" in text.upper() or "TLS" in text:
        return "TLS: " + text
    if isinstance(e, httpx.ConnectError):
        return "not reachable: " + text
    return text


def note(target, ok: bool, problem: str = "", release: str = "") -> None:
    """Remember how the last exchange with a Lighthouse went."""
    from .issue_store import now_iso
    st = _load_state().setdefault("status", {}).setdefault(target.url, {})
    if ok:
        st["ok_at"] = now_iso()
        if release:
            st["release"] = release[:64]
    else:
        st["problem"], st["problem_at"] = problem[:300], now_iso()
    _save_state()


def status(cfg) -> list[dict]:
    """For each configured Lighthouse: last success, last problem, whether the
    problem is the newer of the two (still failing)."""
    out = []
    all_status = _load_state().get("status", {})
    for t in cfg.lighthouses:
        st = all_status.get(t.url, {}) if t.url else {}
        ok_at, problem_at = st.get("ok_at", ""), st.get("problem_at", "")
        out.append({"name": t.name or t.url, "url": t.url, "configured": bool(t.url and t.token),
                    "ok_at": ok_at, "problem": st.get("problem", ""), "problem_at": problem_at,
                    "failing": bool(problem_at) and problem_at >= ok_at, "release": st.get("release", "")})
    return out


async def check(cfg) -> None:
    """Ask each Lighthouse now (the settings' "Check now"): the same request the
    background pull makes, then its release."""
    import httpx
    for target in _targets(cfg):
        base = target.url.rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=15, headers=_headers(target)) as client:
                resp = await client.get(base + "/api/sync/issues", params={"site": cfg.site_id})
                if resp.status_code != 200:
                    note(target, False, http_problem(resp.status_code))
                    continue
                release = ""
                v = await client.get(base + "/api/sync/version")
                if v.status_code == 200:
                    release = str(v.json().get("release") or "")
                    _features[target.url] = list(v.json().get("features") or [])
            note(target, True, release=release)
        except Exception as e:
            note(target, False, exception_problem(e))


def _headers(target) -> dict:
    """Token, and our release: the Lighthouse shows it (and whether an update is
    recommended) on its overview."""
    from ..compat import RELEASE
    return {"Authorization": f"Bearer {target.token}", "X-Helm-Release": RELEASE}


_features: dict[str, list] = {}       # Lighthouse URL -> what it can do (once known)


async def _supports(target, feature: str) -> bool:
    """Does the Lighthouse know `feature` (GET /api/sync/version)? An older one
    has no such endpoint: asked again next round, so it is used once it is updated."""
    if feature in _features.get(target.url, []):
        return True
    try:
        import httpx
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(target.url.rstrip("/") + "/api/sync/version", headers=_headers(target))
        if resp.status_code == 200:
            _features[target.url] = list(resp.json().get("features") or [])
            st = _load_state().setdefault("status", {}).setdefault(target.url, {})
            if (release := str(resp.json().get("release") or "")[:64]) and st.get("release") != release:
                st["release"] = release
                _save_state()
    except Exception as e:
        log.debug("Lighthouse '%s' version check failed: %s", target.name or target.url, e)
    return feature in _features.get(target.url, [])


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


async def _push_issue_to(target, site_id: str, zip_path: Path, archived: bool = False) -> str:
    name = target.name or target.url
    try:
        import httpx
        # Read first: the file may be replaced by the next save while we upload
        data = Path(zip_path).read_bytes()
        url = target.url.rstrip("/") + "/api/sync/issues"
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.post(
                url,
                headers=_headers(target),
                files={"zip_file": (Path(zip_path).name, data, "application/zip")},
                data={"site_id": site_id, **({"archived": "1"} if archived else {})},
            )
        outcome = _outcome(resp.status_code)
        note(target, outcome == "ok", http_problem(resp.status_code))
        if outcome != "ok":
            log.warning("Lighthouse '%s' push of %s failed (%s): HTTP %s %s", name, Path(zip_path).name,
                        "will retry" if outcome == "retry" else "given up", resp.status_code, resp.text[:200])
        return outcome
    except Exception as e:
        note(target, False, exception_problem(e))
        log.warning("Lighthouse '%s' push of %s failed (will retry): %s", name, Path(zip_path).name, e)
    return "retry"


async def push_issue(cfg, zip_path: Path, archived: bool = False) -> None:
    """POST a ZIP to all configured Lighthouse instances; failures are retried later.
    archived: the ZIP is in the archive, and the Lighthouse files it there too."""
    issue_id = _issue_id(zip_path)
    kind = "pending_archived" if archived else "pending_push"
    # One push per issue at a time, each sending the file as it is when its turn
    # comes: two changes in quick succession (picture, then save) would otherwise
    # travel side by side and the older state could arrive last.
    lock = _push_locks.setdefault(issue_id, asyncio.Lock())
    try:
        async with lock:
            for target in _targets(cfg):
                if not Path(zip_path).exists():
                    return
                if archived and not await _supports(target, "archived-history"):
                    _mark(kind, target.url, issue_id, pending=True)    # sent once it is updated
                    continue
                outcome = await _push_issue_to(target, cfg.site_id, zip_path, archived)
                _mark(kind, target.url, issue_id, pending=outcome == "retry")
    finally:
        if not lock.locked() and not getattr(lock, "_waiters", None):
            _push_locks.pop(issue_id, None)


async def push_backup(cfg, path: Path) -> dict[str, str]:
    """Send a backup ZIP to every Lighthouse that keeps backups: {name: "ok" | error}.
    Streamed from the file: a backup can be larger than the memory of the device."""
    import httpx
    out = {}
    for target in _targets(cfg):
        name = target.name or target.url
        if not await _supports(target, "backup"):
            out[name] = "the Lighthouse is too old for backups"
            continue

        async def chunks():
            with open(path, "rb") as f:
                while block := f.read(1 << 20):
                    yield block
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(30, write=600)) as client:
                resp = await client.post(
                    target.url.rstrip("/") + "/api/sync/backup",
                    params={"site": cfg.site_id, "name": Path(path).name},
                    headers={**_headers(target), "Content-Type": "application/zip",
                             "Content-Length": str(Path(path).stat().st_size)},
                    content=chunks())
            out[name] = "ok" if resp.status_code == 200 else f"HTTP {resp.status_code} {resp.text[:150]}"
        except Exception as e:
            out[name] = f"failed: {e}"
        if out[name] != "ok":
            log.warning("Backup %s to Lighthouse '%s': %s", Path(path).name, name, out[name])
    return out


async def _push_delete_to(target, site_id: str, issue_id: str) -> bool:
    name = target.name or target.url
    try:
        import httpx
        url = target.url.rstrip("/") + f"/api/sync/issues/{issue_id}"
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.delete(
                url,
                headers=_headers(target),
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
        archived_queue = state.get("pending_archived", {}).get(target.url, [])
        if archived_queue and not await _supports(target, "archived-history"):
            continue                       # an older Lighthouse would list them as open: wait for its update
        for issue_id in list(archived_queue):
            zip_path = archive_dir(cfg.issues_dir) / f"issue-{issue_id}.zip"
            if not zip_path.exists():      # restored in the meantime: goes up as a normal issue
                _mark("pending_archived", target.url, issue_id, pending=False)
                continue
            if await _push_issue_to(target, cfg.site_id, zip_path, archived=True) == "retry":
                break
            _mark("pending_archived", target.url, issue_id, pending=False)


def _token_mark(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


def _issue_ids(folder: Path) -> list[str]:
    """Ids of the issue ZIPs in `folder`, oldest first."""
    try:
        zips = sorted(Path(folder).glob("issue-*.zip"), key=lambda p: p.stat().st_mtime)
    except OSError:
        return []
    return [_issue_id(p) for p in zips]


def seed_new_targets(cfg) -> int:
    """Queue the whole history for every Lighthouse that has not had it yet: one
    added in the settings, or one whose token changed (a new registration there).
    Pushing what the Lighthouse already has does no harm - it keeps the newer copy
    and answers 409. Returns the number of Lighthouses seeded."""
    state = _load_state()
    seeded = state.setdefault("seeded", {})
    count = 0
    for target in _targets(cfg):
        mark = _token_mark(target.token)
        if seeded.get(target.url) == mark:
            continue
        active = _issue_ids(cfg.issues_dir)
        archived = [i for i in _issue_ids(archive_dir(cfg.issues_dir)) if i not in set(active)]
        for kind, ids in (("pending_push", active), ("pending_archived", archived)):
            queue = state.setdefault(kind, {}).setdefault(target.url, [])
            queue.extend(i for i in ids if i not in queue)
        seeded[target.url] = mark
        count += 1
        log.info("Lighthouse '%s' is new: sending %d issue(s) and %d archived",
                 target.name or target.url, len(active), len(archived))
    if count:
        _save_state()
    return count


async def push_dashboard(cfg, force: bool = False) -> None:
    """Send dashboard.yaml to every Lighthouse as a backup. Called on every sync
    round and after each edit: a Lighthouse gets it when its content differs from
    what last reached it (sha256 in the sync state), so a failed send is repeated
    the next round. `force` sends it anyway (first round after a start: the
    Lighthouse may have lost its copy)."""
    import hashlib
    dashboard_path = Path(cfg.dashboard_file)
    if not dashboard_path.exists():
        return
    try:
        import httpx
        content = dashboard_path.read_text(encoding="utf-8")
    except Exception as e:
        log.warning("Dashboard push skipped: %s", e)
        return
    sha = hashlib.sha256(content.encode("utf-8")).hexdigest()
    sent = _load_state().setdefault("dashboard_sent", {})
    for target in _targets(cfg):
        if not force and sent.get(target.url) == sha:
            continue
        name = target.name or target.url
        url = target.url.rstrip("/") + "/api/sync/dashboard"
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                resp = await client.post(
                    url,
                    headers=_headers(target),
                    data={"site_id": cfg.site_id, "content": content},
                )
            if resp.status_code in (200, 201):
                sent[target.url] = sha
                note(target, True)
            else:
                note(target, False, "dashboard: " + http_problem(resp.status_code))
                log.warning("Lighthouse '%s' dashboard push failed: HTTP %s", name, resp.status_code)
        except Exception as e:
            note(target, False, exception_problem(e))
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
    async with db.execute("SELECT id, modified, signed_at, type FROM issues") as cur:
        local = {r["id"]: r for r in await cur.fetchall()}

    base = target.url.rstrip("/")
    headers = _headers(target)
    pulled = 0
    async with httpx.AsyncClient(timeout=30, headers=headers) as client:
        resp = await client.get(base + "/api/sync/issues", params={"site": cfg.site_id})
        if resp.status_code != 200:
            note(target, False, http_problem(resp.status_code))
            log.warning("Lighthouse '%s' pull failed: HTTP %s", target.name or target.url, resp.status_code)
            return 0
        note(target, True)
        if target.url not in _features:      # once per start: its release and what it can do
            await _supports(target, "")

        for item in resp.json():
            issue_id = str(item.get("id", ""))
            lh_local_id = str(item.get("local_id", ""))
            # both end up in a file name / URL path
            if not is_safe_id(issue_id) or not is_safe_id(lh_local_id):
                continue
            lh_modified = str(item.get("modified", ""))

            have = local.get(issue_id)
            if have is not None and ((have["modified"] or "") >= lh_modified or (
                    have["signed_at"] and have["type"] != "contract")):
                continue   # ours is at least as new, or signed (locked); a signed contract
                           # still takes the countersignature (checked in store_incoming)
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
            note(target, False, exception_problem(e))
            log.warning("Lighthouse '%s' pull failed: %s", target.name or target.url, e)


async def sync_docs(cfg) -> None:
    """Files in the Helm's folder on each Lighthouse (both directions, as set)."""
    if not (cfg.docs_sync.send or cfg.docs_sync.receive):
        return
    from . import docs_sync
    for target in _targets(cfg):
        try:
            if await _supports(target, "docs-sync"):
                await docs_sync.sync(cfg, target, _headers(target))
        except Exception as e:
            log.warning("Lighthouse '%s' files sync failed: %s", target.name or target.url, e)


async def sync_loop(get_cfg_fn, get_db_fn) -> None:
    """Background sync: right after start and then every `sync_interval_minutes`,
    repeat failed pushes and (Helm mode) pull what changed on the Lighthouses."""
    first = True
    while True:
        try:
            cfg = get_cfg_fn()
            if cfg.lighthouses:
                seed_new_targets(cfg)
                await retry_pending(cfg)
                if cfg.mode == "helm":
                    from . import provision
                    await provision.pull(cfg)
                    await pull_changes(cfg, await get_db_fn(), cfg.issues_dir)
                    await sync_docs(cfg)
                    await push_dashboard(cfg, force=first)
            first = False
            minutes = cfg.sync_interval_minutes
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Background sync failed")
            minutes = 5
        await asyncio.sleep(max(0.1, minutes) * 60)
