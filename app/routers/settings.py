from ..templates import templates
import os
from pathlib import Path

import yaml
import secrets

from ..web import Form, HTTPException, Request, Router
from starlette.responses import HTMLResponse

from ..config import get_config
from ..db import get_db
from ..services.fsutil import content_disposition
from ..services.issue_index import sync_index
from ..services.issue_store import archive_dir
from .sync import hash_token

router = Router(prefix="/settings")


from ..config import current_yaml as _current_yaml, save_yaml as _save   # noqa: E402


@router.post("/sync", response_class=HTMLResponse)
async def manual_sync(request: Request):
    cfg = get_config()
    db = await get_db()
    added, removed = await sync_index(db, cfg.issues_dir)
    await db.commit()
    return HTMLResponse(f'<span class="save-ok">✓ Sync complete — {added} added, {removed} removed</span>')


def _archive_dir() -> Path:
    return archive_dir(get_config().issues_dir)


@router.get("/archive", response_class=HTMLResponse)
async def list_archive(request: Request):
    archive = _archive_dir()
    items = []
    if archive.exists():
        from ..services.issue_store import read_issue
        for zp in sorted(archive.glob("issue-*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
            try:
                meta, _ = read_issue(zp)
                items.append({"id": meta.get("id", zp.stem), "title": meta.get("title") or "(no title)",
                               "modified": (meta.get("modified") or "")[:10], "filename": zp.name})
            except Exception:
                items.append({"id": zp.stem, "title": zp.name, "modified": "", "filename": zp.name})
    return templates.TemplateResponse(request, "settings/_archive.html", {"items": items})


@router.post("/archive/{filename}/restore", response_class=HTMLResponse)
async def restore_issue(request: Request, filename: str):
    archive = _archive_dir()
    src = archive / filename
    # only an archived issue ZIP by its plain name: nothing with a path in it
    if Path(filename).name != filename or not filename.endswith(".zip") or not src.is_file():
        return HTMLResponse('<span style="color:#dc2626">File not found</span>')
    dst = Path(get_config().issues_dir) / filename
    src.rename(dst)
    # Re-index the restored issue
    from ..services.issue_store import read_issue
    db = await get_db()
    meta, _ = read_issue(dst)
    if meta.get("id"):
        await sync_index(db, Path(get_config().issues_dir))
        await db.commit()
    return await list_archive(request)


@router.get("", response_class=HTMLResponse)
async def settings_page(request: Request):
    from ..services.areas import group_names
    cfg = get_config()
    return templates.TemplateResponse(request, "settings/settings.html",
                                      {"cfg": cfg, "area_names": group_names(cfg.tile_areas)})


# ── Parties of the data processing agreement ─────────────────────────────────

@router.post("/parties", response_class=HTMLResponse)
async def save_parties(request: Request):
    """Provider and operator (Helm), or the provider only (Lighthouse); on a Helm
    also whether these come from the Lighthouse."""
    from ..services.provision import PARTY_FIELDS
    form = await request.form()
    cfg = get_config()
    data = _current_yaml()
    roles = ("provider",) if cfg.mode == "lighthouse" else ("provider", "operator")
    managed = set(cfg.managed_by_lighthouse) if cfg.settings_from_lighthouse else set()
    for role in roles:
        if role not in managed:
            data[role] = {k: str(form.get(f"{role}_{k}", "")).strip() for k in PARTY_FIELDS}
    if cfg.mode != "lighthouse":
        data["settings_from_lighthouse"] = form.get("settings_from_lighthouse") == "on"
        if not data["settings_from_lighthouse"]:
            data.pop("managed_by_lighthouse", None)
    _save(data)
    return HTMLResponse('<span class="save-ok">✓ Saved</span>')


@router.get("/lighthouse/instances/{site_name}/provision", response_class=HTMLResponse)
async def instance_provision_form(request: Request, site_name: str):
    from ..services import provision as prov
    db = await get_db()
    async with db.execute("SELECT site_name, provision FROM sync_instances WHERE site_name = ?", (site_name,)) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404)
    p = prov.load_instance(row["provision"])
    return templates.TemplateResponse(request, "settings/_instance_provision.html",
                                      {"site_name": site_name, "operator": p["operator"], "smtp": p["smtp"]})


@router.post("/lighthouse/instances/{site_name}/provision", response_class=HTMLResponse)
async def save_instance_provision(request: Request, site_name: str):
    """Operator and (optionally) email settings handed to this Helm."""
    import json as _json
    from ..services import provision as prov
    form = await request.form()
    value = {"operator": {k: str(form.get(f"operator_{k}", "")).strip() for k in prov.PARTY_FIELDS}}
    if form.get("send_smtp") == "on":
        value["smtp"] = prov.smtp({
            "enabled": form.get("smtp_enabled") == "on", "host": form.get("smtp_host"),
            "port": form.get("smtp_port"), "tls": form.get("smtp_tls") == "on",
            "username": form.get("smtp_username"), "password": form.get("smtp_password"),
            "from_address": form.get("smtp_from_address"), "to_addresses": str(form.get("smtp_to_addresses", ""))})
    db = await get_db()
    await db.execute("UPDATE sync_instances SET provision = ? WHERE site_name = ?",
                     (_json.dumps(value), site_name))
    await db.commit()
    return HTMLResponse('<span class="save-ok">✓ Saved — the Helm takes it with its next sync, '
                        'if "Take from Lighthouse" is on there</span>')


# ── Device areas ─────────────────────────────────────────────────────────────

@router.post("/areas", response_class=HTMLResponse)
async def save_areas(request: Request):
    """Group names per dashboard area; "reset" goes back to the built-in defaults."""
    from ..services.areas import KEYS
    form = await request.form()
    data = _current_yaml()
    if form.get("reset"):
        data.pop("tile_areas", None)
        _save(data)
        return HTMLResponse('<span class="save-ok">✓ Defaults restored — reload the page to see them</span>')
    data["tile_areas"] = {
        k: [n.strip() for n in str(form.get(f"names_{k}", "")).split(",") if n.strip()] for k in KEYS
    }
    _save(data)
    return HTMLResponse('<span class="save-ok">✓ Saved</span>')


# ── General ──────────────────────────────────────────────────────────────────

@router.post("/general", response_class=HTMLResponse)
async def save_general(
    request: Request,
    site_name: str = Form("Helm"),
    host: str = Form("0.0.0.0"),
    port: int = Form(8081),
    issues_dir: str = Form("./data/issues"),
    docs_dir: str = Form("./data/docs"),
    db_path: str = Form("./data/Helm.db"),
):
    data = _current_yaml()
    data.update(site_name=site_name, host=host, port=port, issues_dir=issues_dir, docs_dir=docs_dir, db_path=db_path)
    _save(data)
    return HTMLResponse('<span class="save-ok">✓ Saved — restart to apply path changes</span>')


# ── SMTP ─────────────────────────────────────────────────────────────────────

@router.post("/smtp", response_class=HTMLResponse)
async def save_smtp(
    request: Request,
    enabled: str = Form("off"),
    host: str = Form(""),
    port: int = Form(587),
    tls: str = Form("off"),
    username: str = Form(""),
    password: str = Form(""),
    from_address: str = Form(""),
    to_addresses: str = Form(""),
):
    data = _current_yaml()
    data.setdefault("smtp", {})
    data["smtp"] = {
        "enabled": enabled == "on",
        "host": host,
        "port": port,
        "tls": tls == "on",
        "username": username,
        "password": password,
        "from_address": from_address,
        "to_addresses": [a.strip() for a in to_addresses.splitlines() if a.strip()],
    }
    _save(data)
    return HTMLResponse('<span class="save-ok">✓ Saved</span>')


@router.post("/smtp/test", response_class=HTMLResponse)
async def test_smtp(request: Request):
    cfg = get_config()
    smtp = cfg.smtp
    if not smtp.enabled:
        return HTMLResponse('<span style="color:#dc2626">SMTP is disabled — save first</span>')
    try:
        import aiosmtplib
        from email.mime.text import MIMEText
        msg = MIMEText("This is a test email from Helm.", "plain", "utf-8")
        msg["Subject"] = "[Helm] Test email"
        msg["From"] = smtp.from_address
        msg["To"] = ", ".join(smtp.to_addresses)
        await aiosmtplib.send(
            msg,
            hostname=smtp.host,
            port=smtp.port,
            username=smtp.username,
            password=smtp.password,
            start_tls=smtp.tls,
        )
        return HTMLResponse('<span class="save-ok">✓ Test email sent</span>')
    except Exception as e:
        return HTMLResponse(f'<span style="color:#dc2626">✗ {e}</span>')


# ── Notifications ─────────────────────────────────────────────────────────────

@router.post("/notifications", response_class=HTMLResponse)
async def save_notifications(
    request: Request,
    base_url: str = Form("http://localhost:8081"),
    trigger_hour: int = Form(7),
    due_tomorrow: str = Form("off"),
    digest_daily: str = Form("off"),
    digest_weekly: str = Form("off"),
    digest_monthly: str = Form("off"),
    digest_yearly: str = Form("off"),
):
    data = _current_yaml()
    data["notifications"] = {
        "base_url": base_url,
        "trigger_hour": trigger_hour,
        "due_tomorrow": due_tomorrow == "on",
        "digest_daily": digest_daily == "on",
        "digest_weekly": digest_weekly == "on",
        "digest_monthly": digest_monthly == "on",
        "digest_yearly": digest_yearly == "on",
    }
    _save(data)
    return HTMLResponse('<span class="save-ok">✓ Saved</span>')


# ── Security ─────────────────────────────────────────────────────────────────

@router.post("/security", response_class=HTMLResponse)
async def save_security(
    request: Request,
    admin_user: str = Form(""),
    admin_password: str = Form(""),
):
    data = _current_yaml()
    data.update(admin_user=admin_user, admin_password=admin_password)
    _save(data)
    return HTMLResponse('<span class="save-ok">✓ Saved</span>')


# ── Lighthouse ────────────────────────────────────────────────────────────────

@router.post("/lighthouse", response_class=HTMLResponse)
async def save_lighthouse(
    request: Request,
    disable_notifications: str = Form("off"),
    docs_send: str = Form("off"),
    docs_receive: str = Form("off"),
    lh_name: list[str] = Form(default=[]),
    lh_url: list[str] = Form(default=[]),
    lh_token: list[str] = Form(default=[]),
):
    data = _current_yaml()
    lighthouses = [
        {"name": n, "url": u, "token": t}
        for n, u, t in zip(lh_name, lh_url, lh_token)
        if u.strip()
    ]
    data.update(
        disable_notifications=(disable_notifications == "on"),
        lighthouses=lighthouses,
    )
    if get_config().mode != "lighthouse":
        data["docs_sync"] = {"send": docs_send == "on", "receive": docs_receive == "on"}
    # Remove legacy single-instance keys
    data.pop("lighthouse_url", None)
    data.pop("lighthouse_token", None)
    _save(data)
    return HTMLResponse('<span class="save-ok">✓ Saved — restart to apply mode change</span>')


def _lh_status(request: Request):
    from datetime import datetime, timezone
    from ..services import lighthouse_client
    from .overview import _ago
    now = datetime.now(timezone.utc)
    items = lighthouse_client.status(get_config())
    for s in items:
        s["ok_ago"] = _ago(s["ok_at"], now)[1] if s["ok_at"] else ""
        s["problem_ago"] = _ago(s["problem_at"], now)[1] if s["problem_at"] else ""
    return templates.TemplateResponse(request, "settings/_lh_status.html", {"items": items})


@router.get("/lighthouse/status", response_class=HTMLResponse)
async def lighthouse_status(request: Request):
    """Helm: how the last exchange with each Lighthouse went."""
    return _lh_status(request)


@router.post("/lighthouse/check", response_class=HTMLResponse)
async def lighthouse_check(request: Request):
    """Helm: ask each Lighthouse now."""
    from ..services import lighthouse_client
    await lighthouse_client.check(get_config())
    return _lh_status(request)


@router.get("/lighthouse/instances", response_class=HTMLResponse)
async def lighthouse_instances(request: Request):
    db = await get_db()
    async with db.execute(
        """SELECT s.site_name, s.site_id, s.url, s.created, s.last_seen, s.revoked, s.read_only,
                  COUNT(i.id) AS issue_count
           FROM sync_instances s
           LEFT JOIN issues i ON s.site_id IS NOT NULL AND s.site_id != '' AND i.origin_site = s.site_id
           GROUP BY s.site_name
           ORDER BY s.created"""
    ) as cur:
        items = [dict(r) for r in await cur.fetchall()]
    from datetime import datetime
    from .sync import dashboard_backup_path
    for item in items:
        # when the Helm last sent its dashboard; no button without a backup
        path = dashboard_backup_path(item["site_id"]) if item["site_id"] else None
        item["dashboard_at"] = (datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
                                if path and path.exists() else "")
    return templates.TemplateResponse(request, "settings/_instances.html", {"items": items})


@router.get("/lighthouse/instances/{site_id}/dashboard")
async def download_dashboard_backup(site_id: str):
    from starlette.responses import FileResponse
    from .sync import dashboard_backup_path
    db = await get_db()
    async with db.execute(
        "SELECT site_id, site_name FROM sync_instances WHERE site_id = ?", (site_id,)
    ) as cur:
        row = await cur.fetchone()
    # site_id comes from the DB row, so it cannot steer the path
    if not row or not dashboard_backup_path(row["site_id"]).exists():
        raise HTTPException(404, "No dashboard backup for this instance")
    safe = "".join(c if c.isalnum() or c in " -_" else "_" for c in row["site_name"]).strip() or "site"
    return FileResponse(
        str(dashboard_backup_path(row["site_id"])),
        media_type="application/x-yaml",
        headers={"Content-Disposition": content_disposition("attachment", f"dashboard-{safe}.yaml")},
    )


@router.post("/lighthouse/register", response_class=HTMLResponse)
async def register_instance(
    request: Request,
    site_name: str = Form(...),
    url: str = Form(""),
    read_only: str = Form("off"),
):
    from datetime import datetime, timezone
    db = await get_db()
    token = secrets.token_urlsafe(32)
    token_hash = hash_token(token)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    ro = 1 if read_only == "on" else 0
    await db.execute(
        """INSERT INTO sync_instances (site_name, url, token_hash, created, last_seen, revoked, read_only)
           VALUES (?, ?, ?, ?, NULL, 0, ?)
           ON CONFLICT(site_name) DO UPDATE SET url=excluded.url, token_hash=excluded.token_hash,
           created=excluded.created, revoked=0, read_only=excluded.read_only""",
        (site_name, url, token_hash, now, ro),
    )
    await db.commit()
    return templates.TemplateResponse(
        request, "settings/_instance_token.html",
        {"site_name": site_name, "token": token},
    )


@router.post("/lighthouse/instances/{site_name}/revoke", response_class=HTMLResponse)
async def revoke_instance(request: Request, site_name: str):
    db = await get_db()
    await db.execute("UPDATE sync_instances SET revoked = 1 WHERE site_name = ?", (site_name,))
    await db.commit()
    return await lighthouse_instances(request)


@router.get("/report/templates", response_class=HTMLResponse)
async def report_templates(request: Request):
    from ..services.report_store import load_templates
    cfg = get_config()
    tpls = load_templates(cfg.report_templates_file)
    return templates.TemplateResponse(request, "settings/_report_templates.html", {"templates": tpls})


@router.post("/report/templates", response_class=HTMLResponse)
async def create_report_template(
    request: Request,
    name: str = Form(""),
    body: str = Form(""),
    tags: str = Form(""),
    priority: str = Form("medium"),
):
    from ..services.report_store import add_template
    cfg = get_config()
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    tpls = add_template(cfg.report_templates_file, name or "Vorlage", body, tag_list, priority)
    return templates.TemplateResponse(request, "settings/_report_templates.html", {"templates": tpls})


@router.post("/report/templates/{template_id}", response_class=HTMLResponse)
async def update_report_template(
    request: Request,
    template_id: str,
    name: str = Form(""),
    body: str = Form(""),
    tags: str = Form(""),
    priority: str = Form("medium"),
):
    from ..services.report_store import update_template
    cfg = get_config()
    tag_list = [t.strip() for t in tags.split(",") if t.strip()]
    tpls = update_template(cfg.report_templates_file, template_id, name or "Vorlage", body, tag_list, priority)
    return templates.TemplateResponse(request, "settings/_report_templates.html", {"templates": tpls})


@router.delete("/report/templates/{template_id}", response_class=HTMLResponse)
async def delete_report_template(request: Request, template_id: str):
    from ..services.report_store import delete_template
    cfg = get_config()
    tpls = delete_template(cfg.report_templates_file, template_id)
    return templates.TemplateResponse(request, "settings/_report_templates.html", {"templates": tpls})


@router.post("/lighthouse/instances/{site_name}/regenerate", response_class=HTMLResponse)
async def regenerate_token(request: Request, site_name: str):
    db = await get_db()
    token = secrets.token_urlsafe(32)
    token_hash = hash_token(token)
    await db.execute(
        "UPDATE sync_instances SET token_hash = ?, revoked = 0 WHERE site_name = ?",
        (token_hash, site_name),
    )
    await db.commit()
    return templates.TemplateResponse(
        request, "settings/_instance_token.html",
        {"site_name": site_name, "token": token},
    )


