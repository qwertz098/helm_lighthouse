"""Lighthouse-mode API: receive pushes from Helm instances.

Every endpoint here requires a per-instance Bearer token. Instance management
(register / revoke / regenerate / dashboard backup download) lives in the
settings router, which is behind Basic Auth.
"""
import hashlib
import uuid
from pathlib import Path

from ..web import File, Form, HTTPException, Request, Router, UploadFile
from starlette.responses import FileResponse

from ..config import get_config
from ..db import get_db
from ..security import read_upload, upload_limit
from ..services.fsutil import atomic_write_text, spawn
from ..services.issue_index import upsert_issue
from ..services import issue_store as store
from ..services.issue_store import is_safe_id, now_iso

router = Router(prefix="/api/sync")


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def dashboard_backup_path(site_id: str) -> Path:
    return Path(get_config().dashboard_file).parent / "dashboards" / f"{site_id}.yaml"


async def token_known(authorization: str) -> bool:
    """Is this the Authorization header of a registered, not revoked instance?
    Asked before a request body is received (security.RequestGuard)."""
    if not authorization.startswith("Bearer "):
        return False
    db = await get_db()
    async with db.execute("SELECT revoked FROM sync_instances WHERE token_hash = ?",
                          (hash_token(authorization.removeprefix("Bearer ").strip()),)) as cur:
        row = await cur.fetchone()
    return bool(row) and not row["revoked"]


async def _check_auth(request: Request, db, provided_site_id: str = "") -> dict:
    """Verify Bearer token, return instance row or raise 401.

    If the instance has no site_id yet and the caller provides one,
    it is stored now — this happens on first contact from a Helm instance.
    """
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        raise HTTPException(401, "Missing token")
    token = auth.removeprefix("Bearer ").strip()
    async with db.execute(
        "SELECT * FROM sync_instances WHERE token_hash = ?", (hash_token(token),)
    ) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(401, "Unknown token")
    if row["revoked"]:
        raise HTTPException(401, "Token revoked")

    instance = dict(row)

    if provided_site_id:
        # site_id ends up in file names — never accept anything path-like
        if not is_safe_id(provided_site_id):
            raise HTTPException(400, "Invalid site_id")
        if not instance["site_id"]:
            # first contact binds the id; an id that another instance already uses
            # would give this token access to that instance's issues
            async with db.execute("SELECT 1 FROM sync_instances WHERE site_id = ? AND site_name != ?",
                                  (provided_site_id, instance["site_name"])) as cur:
                if await cur.fetchone():
                    raise HTTPException(403, "site_id belongs to another instance")
            await db.execute(
                "UPDATE sync_instances SET site_id = ? WHERE site_name = ?",
                (provided_site_id, instance["site_name"]),
            )
            instance["site_id"] = provided_site_id
        elif instance["site_id"] != provided_site_id:
            raise HTTPException(403, "site_id mismatch")

    if not instance["site_id"]:
        raise HTTPException(403, "Instance has no site_id yet")

    # the Helm's release, for the overview (older Helms do not send it)
    release = request.headers.get("X-Helm-Release", "")[:64]
    await db.execute(
        "UPDATE sync_instances SET last_seen = ?, release = COALESCE(NULLIF(?, ''), release) WHERE site_name = ?",
        (now_iso(), release, instance["site_name"]),
    )
    await db.commit()
    return instance


@router.get("/version")
async def version(request: Request):
    """Our release, and what we can do: a Helm asks before it sends things an older
    Lighthouse would not understand (archived history)."""
    from ..compat import FEATURES, RELEASE
    await _check_auth(request, await get_db())
    return {"release": RELEASE, "features": FEATURES}


@router.get("/provision")
async def provision(request: Request, site: str = ""):
    """Settings for the asking Helm: parties, email settings (if set here for it),
    contract texts. Only for read-write instances: the token is the Helm's own."""
    from ..services import provision as prov
    db = await get_db()
    instance = await _check_auth(request, db, provided_site_id=site)
    return prov.payload(get_config(), instance.get("provision"))


# ── Issue sync ────────────────────────────────────────────────────────────────

@router.post("/issues")
async def receive_issue(
    request: Request,
    zip_file: UploadFile = File(...),
    site_id: str = Form(...),
    archived: str = Form(""),
):
    """Helm pushes a ZIP; Lighthouse stores it tagged with origin_site (= site_id).
    archived=1: an issue from the Helm's archive (its history, sent once when it
    first connects) - filed in our archive, not in the list."""
    db = await get_db()
    await _check_auth(request, db, provided_site_id=site_id)

    cfg = get_config()
    data = await read_upload(zip_file)

    try:
        meta, body, files = store.parse_issue_zip(data, max_bytes=4 * upload_limit())
    except ValueError:
        raise HTTPException(400, "Invalid issue ZIP")

    origin_id = str(meta.get("id") or "")
    if not is_safe_id(origin_id):
        raise HTTPException(400, "Invalid issue ZIP")

    # Match by origin id, or — for issues created here and pulled by the Helm —
    # by our own local id (those rows have no origin_id).
    async with db.execute(
        """SELECT id FROM issues WHERE origin_site = ?
           AND (origin_id = ? OR (COALESCE(origin_id, '') = '' AND id = ?))""",
        (site_id, origin_id, origin_id),
    ) as cur:
        existing = await cur.fetchone()
    if archived and not existing:
        # Its own id derived from the origin: sending the history again (new token)
        # finds the same file instead of adding a second copy to the archive.
        local_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"helm-archive:{site_id}:{origin_id}"))
    else:
        local_id = existing["id"] if existing else str(uuid.uuid4())

    meta["origin_site"] = site_id
    meta["origin_id"] = origin_id
    meta["id"] = local_id

    if archived:
        return await _store_archived(db, cfg, meta, body, files, existing)

    zip_path = Path(cfg.issues_dir) / f"issue-{local_id}.zip"
    try:
        store.store_incoming(zip_path, meta, body, files)
    except store.IssueConflict as why:
        # Our copy is signed or newer (edited here after the sender's last pull): it
        # stays, and the sender gets it with its next pull. 409 = "do not send again".
        raise HTTPException(409, f"Not stored: the issue is {why}")

    await upsert_issue(db, meta, str(zip_path))
    await db.commit()

    # Chain: forward to all upstream Lighthouses
    if cfg.lighthouses:
        from ..services.lighthouse_client import push_issue
        spawn(push_issue(cfg, zip_path))

    return {"status": "ok", "local_id": local_id}


async def _store_archived(db, cfg, meta: dict, body: str, files: dict, existing) -> dict:
    """An archived issue of the Helm: it goes to our archive. One that is still in
    our list is archived here as well, as a delete notice from the Helm would."""
    issues_dir = Path(cfg.issues_dir)
    if existing:
        zip_path = issues_dir / f"issue-{meta['id']}.zip"
        try:
            store.store_incoming(zip_path, meta, body, files)
        except store.IssueConflict:
            pass                # ours is newer or signed: that copy goes to the archive
        store.archive_issue(zip_path)
        await db.execute("DELETE FROM issues WHERE id = ?", (meta["id"],))
        await db.commit()
    else:
        zip_path = store.archive_dir(issues_dir) / f"issue-{meta['id']}.zip"
        zip_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            store.store_incoming(zip_path, meta, body, files)
        except store.IssueConflict as why:
            raise HTTPException(409, f"Not stored: the issue is {why}")
    if cfg.lighthouses:       # chain: upstream Lighthouses file it in their archive too
        from ..services.lighthouse_client import push_issue
        archived_path = store.archive_dir(issues_dir) / f"issue-{meta['id']}.zip"
        spawn(push_issue(cfg, archived_path, archived=True))
    return {"status": "archived", "local_id": meta["id"]}


@router.delete("/issues/{origin_id}")
async def archive_issue(request: Request, origin_id: str, site: str = ""):
    """Helm notified that an issue was archived — archive it on Lighthouse too."""
    db = await get_db()
    instance = await _check_auth(request, db, provided_site_id=site)

    async with db.execute(
        """SELECT id, zip_path FROM issues WHERE origin_site = ?
           AND (origin_id = ? OR (COALESCE(origin_id, '') = '' AND id = ?))""",
        (instance["site_id"], origin_id, origin_id),
    ) as cur:
        row = await cur.fetchone()
    if not row:
        return {"status": "not_found"}

    store.archive_issue(Path(row["zip_path"]))

    await db.execute("DELETE FROM issues WHERE id = ?", (row["id"],))
    await db.commit()

    # Chain: upstream Lighthouses know this issue under our local id
    cfg = get_config()
    if cfg.lighthouses:
        from ..services.lighthouse_client import push_delete
        spawn(push_delete(cfg, row["id"]))

    return {"status": "archived"}


@router.get("/issues")
async def get_changed_issues(request: Request, site: str = "", since: str = "1970-01-01T00:00:00+00:00"):
    """Return issues (from this site) changed since timestamp — for bidirectional pull."""
    db = await get_db()
    instance = await _check_auth(request, db, provided_site_id=site)
    # read_only instances: Lighthouse never pushes back to them
    if instance.get("read_only"):
        return []

    async with db.execute(
        "SELECT id, origin_id, modified FROM issues WHERE origin_site = ? AND modified > ?",
        (instance["site_id"], since),
    ) as cur:
        rows = await cur.fetchall()

    return [
        {
            # Helm-originated: origin_id is Helm's UUID. Lighthouse-created issues
            # assigned to this site have no origin_id, so our local id is used.
            "id": r["origin_id"] or r["id"],
            "local_id": r["id"],
            "modified": r["modified"],
        }
        for r in rows
    ]


@router.get("/issues/{local_id}/zip")
async def download_issue_zip(request: Request, local_id: str):
    """Serve issue ZIP for bidirectional pull — only to the site that owns it."""
    db = await get_db()
    instance = await _check_auth(request, db)
    if instance.get("read_only"):
        raise HTTPException(403, "Read-only instance")
    async with db.execute(
        "SELECT zip_path FROM issues WHERE id = ? AND origin_site = ?",
        (local_id, instance["site_id"]),
    ) as cur:
        row = await cur.fetchone()
    if not row or not Path(row["zip_path"]).exists():
        raise HTTPException(404)
    return FileResponse(row["zip_path"], media_type="application/zip")


@router.post("/dashboard")
async def receive_dashboard(
    request: Request,
    site_id: str = Form(...),
    content: str = Form(...),
):
    """Helm pushes its dashboard.yaml content; Lighthouse stores it as a backup."""
    db = await get_db()
    instance = await _check_auth(request, db, provided_site_id=site_id)
    path = dashboard_backup_path(instance["site_id"])
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(path, content)
    return {"status": "ok"}


@router.post("/backup")
async def receive_backup(request: Request, site: str = "", name: str = ""):
    """A Helm sends a backup: kept under backup_dir/helms/<site id>/, the newest
    `backup.keep` per Helm. Streamed to disk."""
    from ..services import backup
    db = await get_db()
    instance = await _check_auth(request, db, provided_site_id=site)
    site_id = instance["site_id"] or site
    if not is_safe_id(site_id) or not backup.is_safe_name(name):
        raise HTTPException(400, "Invalid site or name")
    cfg = get_config()
    folder = backup.helm_backup_dir(cfg, site_id)
    folder.mkdir(parents=True, exist_ok=True)
    tmp = folder / f".{name}.part"
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        m = backup.manifest(tmp)
        if m.get("mode") == "lighthouse":
            raise ValueError("a Lighthouse backup")
        tmp.replace(folder / name)
    except ValueError as e:
        raise HTTPException(400, f"Not stored: {e}")
    finally:
        tmp.unlink(missing_ok=True)
    backup.prune(folder, cfg.backup.keep, reasons=backup.REASONS)
    return {"status": "ok", "name": name}


# ── Files of a Helm: docs/Helms/<Helm>/ (services/docs_sync.py) ──────────────

async def _helm_docs(request: Request, site: str) -> tuple[dict, Path]:
    from ..services import docs_sync
    instance = await _check_auth(request, await get_db(), provided_site_id=site)
    folder = Path(get_config().docs_dir) / docs_sync.HELMS_FOLDER / docs_sync.helm_folder_name(
        instance["site_name"], instance["site_id"] or site)
    return instance, folder


def _rel(path: str) -> str:
    from ..services import docs_sync
    try:
        return docs_sync.safe_rel(path)
    except ValueError:
        raise HTTPException(400, "Invalid path")


@router.get("/docs")
async def helm_docs_list(request: Request, site: str = ""):
    from ..services import docs_sync
    import asyncio as _asyncio
    instance, folder = await _helm_docs(request, site)
    files = await _asyncio.to_thread(docs_sync.manifest, folder)
    return {"read_only": bool(instance.get("read_only")), "files": files}


@router.get("/docs/file")
async def helm_docs_get(request: Request, site: str = "", path: str = ""):
    instance, folder = await _helm_docs(request, site)
    if instance.get("read_only"):
        raise HTTPException(403, "Read-only Helm")
    p = folder / _rel(path)
    if not p.is_file():
        raise HTTPException(404)
    return FileResponse(p)


@router.put("/docs/file")
async def helm_docs_put(request: Request, site: str = "", path: str = "", mtime: str = ""):
    from ..services import docs_sync
    _, folder = await _helm_docs(request, site)
    rel = _rel(path)
    tmp = docs_sync.part_file(folder, rel)
    try:
        with open(tmp, "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
        try:
            when = float(mtime) if mtime else None
        except ValueError:
            when = None
        docs_sync.finish_file(folder, rel, when)
    finally:
        tmp.unlink(missing_ok=True)
    return {"status": "ok"}


@router.delete("/docs/file")
async def helm_docs_delete(request: Request, site: str = "", path: str = ""):
    from ..services import docs_sync
    _, folder = await _helm_docs(request, site)
    docs_sync.trash(folder, _rel(path), docs_sync.trash_root(get_config()))
    return {"status": "ok"}
