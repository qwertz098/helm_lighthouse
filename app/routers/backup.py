"""Settings › Backup: make, download, send to the Lighthouse, upload, restore."""
import logging
import shutil
from pathlib import Path

from starlette.responses import FileResponse, HTMLResponse

from ..config import current_yaml, get_config, save_yaml
from ..db import get_db
from ..services import backup
from ..services.fsutil import content_disposition
from ..services.issue_store import is_safe_id
from ..templates import templates
from ..web import File, Form, HTTPException, Request, Router, UploadFile

router = Router(prefix="/settings/backup")
log = logging.getLogger(__name__)


async def _card(request: Request, message: str = "", error: str = "") -> HTMLResponse:
    cfg = get_config()
    helms = []
    if cfg.mode == "lighthouse":
        db = await get_db()
        async with db.execute("SELECT site_name, site_id FROM sync_instances WHERE site_id != ''") as cur:
            names = {r[1]: r[0] for r in await cur.fetchall()}
        root = backup.backup_dir(cfg) / "helms"
        for d in sorted(root.iterdir()) if root.is_dir() else []:
            if d.is_dir() and is_safe_id(d.name):
                items = backup.listing(d)
                if items:
                    helms.append({"site_id": d.name, "name": names.get(d.name) or items[0]["site_name"],
                                  "backups": items})
    return templates.TemplateResponse(request, "settings/_backup.html", {
        "cfg": cfg, "items": backup.listing(backup.backup_dir(cfg)), "helms": helms,
        "message": message, "error": error, "folder": str(backup.backup_dir(cfg)),
        "lighthouse": cfg.mode == "lighthouse", "opc2influx_default": backup.default_opc2influx_url(),
    })


def _file(name: str, site_id: str = "") -> Path:
    cfg = get_config()
    if not backup.is_safe_name(name) or (site_id and not is_safe_id(site_id)):
        raise HTTPException(404)
    folder = backup.helm_backup_dir(cfg, site_id) if site_id else backup.backup_dir(cfg)
    p = folder / name
    if not p.is_file():
        raise HTTPException(404, "No such backup")
    return p


@router.get("")
async def backup_card(request: Request):
    return await _card(request)


@router.post("/config")
async def backup_config(request: Request, enabled: str = Form(""), hour: int = Form(2), keep: int = Form(7),
                        include_docs: str = Form(""), to_lighthouse: str = Form(""),
                        opc2influx: str = Form(""), opc2influx_url: str = Form("")):
    data = current_yaml()
    data["backup"] = {"enabled": enabled == "on", "hour": min(max(hour, 0), 23), "keep": min(max(keep, 1), 365),
                      "include_docs": include_docs == "on", "to_lighthouse": to_lighthouse == "on",
                      "opc2influx": opc2influx == "on", "opc2influx_url": opc2influx_url.strip()}
    save_yaml(data)
    return await _card(request, "Saved.")


@router.post("/create")
async def backup_create(request: Request, send: str = Form("")):
    cfg = get_config()
    try:
        path = await backup.create(cfg, "manual")
    except Exception as e:
        log.exception("Backup failed")
        return await _card(request, error=f"Backup failed: {e}")
    msg = f"Backup {path.name} written."
    o2i = backup.manifest(path).get("opc2influx") or {}
    if o2i.get("error"):
        return await _card(request, error=msg + f" Without the OPC2Influx configuration: {o2i['error']}")
    if send and cfg.mode != "lighthouse":
        from ..services.lighthouse_client import push_backup
        result = await push_backup(cfg, path)
        if not result:
            return await _card(request, error=msg + " No Lighthouse is set up.")
        bad = {k: v for k, v in result.items() if v != "ok"}
        if bad:
            return await _card(request, error=msg + " Sending failed: "
                               + "; ".join(f"{k}: {v}" for k, v in bad.items()))
        msg += " Sent to " + ", ".join(result) + "."
    return await _card(request, msg)


@router.post("/download-new")
async def backup_download_new():
    """Make a backup and hand it over (it is also kept on the server)."""
    path = await backup.create(get_config(), "manual")
    return FileResponse(path, media_type="application/zip",
                        headers={"Content-Disposition": content_disposition("attachment", path.name)})


@router.get("/file/{name}")
async def backup_download(name: str, site: str = ""):
    p = _file(name, site)
    return FileResponse(p, media_type="application/zip",
                        headers={"Content-Disposition": content_disposition("attachment", p.name)})


@router.delete("/file/{name}")
async def backup_delete(request: Request, name: str, site: str = ""):
    _file(name, site).unlink(missing_ok=True)
    return await _card(request, "Deleted.")


@router.post("/file/{name}/restore")
async def backup_restore(request: Request, name: str):
    p = _file(name)
    try:
        m = await backup.restore(get_config(), p)
    except ValueError as e:
        return await _card(request, error=f"Not restored: {e}")
    except Exception as e:
        log.exception("Restore failed")
        return await _card(request, error=f"Restore failed, the previous state was kept: {e}")
    text = (f"Restored the backup of {m.get('site_name')} from {m.get('created', '')[:16]}. "
            "A backup of the state before is in the list.")
    if m.get("opc2influx_result") == "":
        text += " OPC2Influx configuration restored as well."
    elif m.get("opc2influx_result"):
        resp = await _card(request, error=text + f" OPC2Influx configuration NOT restored: {m['opc2influx_result']}")
        resp.headers["HX-Refresh"] = "true"
        return resp
    resp = await _card(request, text)
    resp.headers["HX-Refresh"] = "true"
    return resp


@router.post("/upload")
async def backup_upload(request: Request, file: UploadFile = File(None)):
    """A backup file from elsewhere (download, other device, Lighthouse) into the list."""
    if file is None or not file.filename:
        return await _card(request, error="Choose a backup file.")
    cfg = get_config()
    folder = backup.backup_dir(cfg)
    folder.mkdir(parents=True, exist_ok=True)
    name = Path(file.filename.replace("\\", "/")).name
    if not backup.is_safe_name(name):
        name = "uploaded-backup.zip"
    tmp = folder / f".{name}.part"
    try:
        with open(tmp, "wb") as f:
            await file.seek(0)
            shutil.copyfileobj(file.file, f)
        m = backup.manifest(tmp)
        target = folder / name
        if target.exists():
            target = folder / f"{target.stem}-uploaded.zip"
        tmp.replace(target)
    except ValueError as e:
        return await _card(request, error=f"Not a backup: {e}")
    finally:
        tmp.unlink(missing_ok=True)
    return await _card(request, f"Uploaded {target.name} ({m.get('mode')} {m.get('site_name')}, "
                                f"{m.get('created', '')[:16]}). Restore it from the list.")
