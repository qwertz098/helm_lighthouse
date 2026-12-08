"""Backups: all data of this instance in one ZIP, and restoring from one.

    manifest.json       kind, mode, site, release, time, what is in it
    config/…            config.yaml, dashboard.yaml, report templates, contract texts,
                        sync and notification state
    db/app.db           consistent copy of the database (tokens of the Helms on a Lighthouse)
    issues/…            all issue ZIPs incl. the archive
    docs/…, plantdoc/…  Files and the PlanQ documentation (docs optional)

Backups live in backup_dir: made by hand ("manual"), every day ("auto", the last
`keep` are kept) and before each restore ("before-restore"). On a Lighthouse the
backups the Helms send are kept per Helm under backup_dir/helms/<site id>/.
"""
import asyncio
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger(__name__)

KIND = "helm-backup"
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,120}\.zip")
REASONS = ("manual", "auto", "before-restore", "upload")
OPC2INFLUX_ARC = "opc2influx/config.zip"
_lock = asyncio.Lock()          # one backup or restore at a time


def is_safe_name(name: str) -> bool:
    return bool(NAME_RE.fullmatch(name or "")) and ".." not in name


def _config_files(cfg) -> dict[str, Path]:
    from ..config import config_path
    from .contract_texts import own_path
    data = Path(cfg.db_path).parent
    return {"config.yaml": config_path(), "dashboard.yaml": Path(cfg.dashboard_file),
            "report_templates.yaml": Path(cfg.report_templates_file), "contract_texts.yaml": own_path(cfg),
            ".lighthouse_state.json": data / ".lighthouse_state.json",
            ".notifier_state.json": data / ".notifier_state.json"}


def _dirs(cfg, include_docs: bool) -> dict[str, Path]:
    out = {"issues": Path(cfg.issues_dir), "plantdoc": Path(cfg.plantdoc_dir)}
    if include_docs:
        out["docs"] = Path(cfg.docs_dir)
    return out


def _slug(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9-]+", "-", text or "").strip("-")[:40] or "helm"


def default_opc2influx_url() -> str:
    """OPC2Influx on the same host (seen from a container: the host), port 8000."""
    host = "host.docker.internal" if Path("/.dockerenv").exists() else "localhost"
    return f"http://{host}:8000"


def opc2influx_url(cfg) -> str:
    return cfg.backup.opc2influx_url.strip().rstrip("/") or default_opc2influx_url()


async def _fetch_opc2influx(cfg) -> tuple[bytes | None, str]:
    """(ZIP of the OPC2Influx configuration, "" ) or (None, why not)."""
    import httpx
    url = opc2influx_url(cfg) + "/config/backup"
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            resp = await client.get(url)
        if resp.status_code != 200 or not resp.content.startswith(b"PK"):
            return None, f"{url}: HTTP {resp.status_code}"
        return resp.content, ""
    except Exception as e:
        return None, f"{url}: {e}"


async def _restore_opc2influx(cfg, data: bytes) -> str:
    """Hand the configuration back to OPC2Influx; "" or the error."""
    import httpx
    url = opc2influx_url(cfg) + "/config/restore"
    try:
        async with httpx.AsyncClient(timeout=60, follow_redirects=False) as client:
            resp = await client.post(url, files={"file": ("opc2influx_config.zip", data, "application/zip")})
        if resp.status_code in (200, 303):
            return ""
        return f"{url}: HTTP {resp.status_code} {resp.text[:200]}"
    except Exception as e:
        return f"{url}: {e}"


def backup_dir(cfg) -> Path:
    return Path(cfg.backup_dir)


def helm_backup_dir(cfg, site_id: str) -> Path:
    """Lighthouse: the backups a Helm sent."""
    return backup_dir(cfg) / "helms" / site_id


# ── Making one ─────────────────────────────────────────────────────────────────

def _make(cfg, reason: str, include_docs: bool, extra: dict[str, bytes] | None = None,
          notes: dict | None = None) -> Path:
    from ..compat import RELEASE
    now = datetime.now(timezone.utc)
    target = backup_dir(cfg)
    target.mkdir(parents=True, exist_ok=True)
    name = f"{cfg.mode}-{_slug(cfg.site_name)}-{now:%Y%m%d-%H%M%S}-{reason}.zip"
    skip = {target.resolve()}
    tmp = target / f".{name}.part"
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
            contents = []
            for arc, path in _config_files(cfg).items():
                if path.is_file():
                    zf.write(path, "config/" + arc)
                    contents.append("config/" + arc)
            with tempfile.TemporaryDirectory() as td:
                copy = Path(td) / "app.db"
                if Path(cfg.db_path).exists():
                    src = sqlite3.connect(str(cfg.db_path))
                    dst = sqlite3.connect(str(copy))
                    try:
                        src.backup(dst)          # consistent even while the app writes
                    finally:
                        dst.close()
                        src.close()
                    zf.write(copy, "db/app.db")
                    contents.append("db/app.db")
            for arc, data in (extra or {}).items():
                zf.writestr(arc, data)
                contents.append(arc)
            for prefix, folder in _dirs(cfg, include_docs).items():
                if not folder.is_dir():
                    continue
                n = 0
                for p in sorted(folder.rglob("*")):
                    if p.is_file() and not any(s in p.resolve().parents for s in skip):
                        zf.write(p, f"{prefix}/{p.relative_to(folder).as_posix()}")
                        n += 1
                contents.append(f"{prefix}/ ({n} files)")
            zf.writestr("manifest.json", json.dumps({
                "kind": KIND, "mode": cfg.mode, "site_name": cfg.site_name, "site_id": cfg.site_id,
                "release": RELEASE, "created": now.isoformat(timespec="seconds"), "reason": reason,
                "include_docs": include_docs, "contents": contents, **(notes or {})}, indent=2))
        os.replace(tmp, target / name)
    finally:
        tmp.unlink(missing_ok=True)
    return target / name


async def create(cfg, reason: str = "manual", include_docs: bool | None = None) -> Path:
    """A new backup in backup_dir (in a worker thread: it can take a while)."""
    docs = cfg.backup.include_docs if include_docs is None else include_docs
    extra, notes = {}, {}
    if cfg.backup.opc2influx and cfg.mode != "lighthouse":
        data, error = await _fetch_opc2influx(cfg)
        if data:
            extra[OPC2INFLUX_ARC] = data
        notes["opc2influx"] = {"url": opc2influx_url(cfg), "error": error}
        if error:
            log.warning("Backup: OPC2Influx configuration not included: %s", error)
    async with _lock:
        path = await asyncio.to_thread(_make, cfg, reason, docs, extra, notes)
    log.info("Backup written: %s (%d MB)", path.name, path.stat().st_size // 2**20)
    return path


def manifest(path: Path) -> dict:
    """The manifest of a backup ZIP; ValueError if it is not one."""
    try:
        with zipfile.ZipFile(path) as zf:
            # a backup sent by a Helm is not trusted: never unpack a huge "manifest"
            if zf.getinfo("manifest.json").file_size > 1024 * 1024:
                raise ValueError("manifest too large")
            m = json.loads(zf.read("manifest.json"))
    except (zipfile.BadZipFile, KeyError, ValueError, OSError) as e:
        raise ValueError(f"not a backup: {e}") from None
    if not isinstance(m, dict) or m.get("kind") != KIND:
        raise ValueError("not a backup of Helm or Lighthouse")
    return m


def listing(folder: Path) -> list[dict]:
    """Backups in a folder, newest first."""
    out = []
    for p in folder.glob("*.zip") if folder.is_dir() else []:
        try:
            m = manifest(p)
        except ValueError:
            continue
        st = p.stat()
        out.append({"name": p.name, "size": st.st_size, "created": m.get("created", ""),
                    "reason": m.get("reason", ""), "site_name": m.get("site_name", ""),
                    "release": m.get("release", ""), "mode": m.get("mode", ""),
                    "include_docs": m.get("include_docs", True),
                    "opc2influx": (OPC2INFLUX_ARC in (m.get("contents") or []))
                    if "opc2influx" in m else None,
                    "opc2influx_error": (m.get("opc2influx") or {}).get("error", "")})
    return sorted(out, key=lambda b: b["created"], reverse=True)


def prune(folder: Path, keep: int, reasons: tuple[str, ...] = ("auto",)) -> int:
    """Delete all but the newest `keep` backups made for one of `reasons`."""
    old = [b for b in listing(folder) if b["reason"] in reasons][max(keep, 1):]
    for b in old:
        (folder / b["name"]).unlink(missing_ok=True)
    return len(old)


# ── Restoring ──────────────────────────────────────────────────────────────────

def _member_target(name: str, roots: dict[str, Path]) -> Path | None:
    """Where a ZIP member goes, or None; never outside its folder."""
    prefix, _, rest = name.partition("/")
    root = roots.get(prefix)
    if root is None or not rest or rest.endswith("/"):
        return None
    target = (root / rest).resolve()
    if root.resolve() not in target.parents:
        return None
    return target


def _restore_files(cfg, path: Path) -> None:
    from ..config import _PATH_FIELDS, config_path, current_yaml
    import yaml
    m = manifest(path)
    dirs = _dirs(cfg, include_docs=m.get("include_docs", True))
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    moved: list[tuple[Path, Path]] = []
    try:
        # the folders: the current ones are moved aside, the backup's are unpacked
        for prefix, folder in dirs.items():
            if folder.exists():
                aside = folder.with_name(f"{folder.name}.before-restore-{stamp}")
                try:
                    folder.rename(aside)
                except OSError:                  # a mount point: move its contents
                    aside.mkdir()
                    for child in list(folder.iterdir()):
                        shutil.move(str(child), str(aside / child.name))
                moved.append((folder, aside))
            folder.mkdir(parents=True, exist_ok=True)
        cfg_files = _config_files(cfg)
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                target = _member_target(info.filename, dirs)
                if target is not None:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    continue
                prefix, _, rest = info.filename.partition("/")
                if prefix == "config" and rest in cfg_files and rest != "config.yaml":
                    cfg_files[rest].parent.mkdir(parents=True, exist_ok=True)
                    cfg_files[rest].write_bytes(zf.read(info))
                elif info.filename == "db/app.db":
                    db = Path(cfg.db_path)
                    for extra in (db.with_name(db.name + "-wal"), db.with_name(db.name + "-shm")):
                        extra.unlink(missing_ok=True)
                    tmp = db.with_name(db.name + ".restore")
                    tmp.write_bytes(zf.read(info))
                    os.replace(tmp, db)
            if "config/config.yaml" in zf.namelist():
                # the settings of the backup, with the data paths of this installation
                data = yaml.safe_load(zf.read("config/config.yaml")) or {}
                here = current_yaml()
                for key in (*_PATH_FIELDS, "mode", "host", "port"):
                    if key in here:
                        data[key] = here[key]
                    else:
                        data.pop(key, None)
                p = config_path()
                p.write_text(yaml.dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8")
    except Exception:
        for folder, aside in reversed(moved):           # put the old state back
            if folder.exists():
                for child in list(folder.iterdir()):
                    shutil.rmtree(child) if child.is_dir() else child.unlink()
            folder.mkdir(parents=True, exist_ok=True)
            for child in list(aside.iterdir()):
                shutil.move(str(child), str(folder / child.name))
            shutil.rmtree(aside, ignore_errors=True)
        raise
    for _, aside in moved:
        shutil.rmtree(aside, ignore_errors=True)


async def restore(cfg, path: Path, opc2influx: bool = True) -> dict:
    """Replace all data with the backup. A backup of the current state is made
    first ("before-restore"), so a restore can itself be undone."""
    from .. import config as config_mod
    from .. import db as db_mod
    from .issue_index import sync_index
    m = manifest(path)
    if m.get("mode") != cfg.mode:
        raise ValueError(f"This is a backup of a {m.get('mode')}, not of a {cfg.mode}")
    await create(cfg, "before-restore", include_docs=True)
    async with _lock:
        db_mod.pause()
        try:
            await db_mod.close_db()
            await asyncio.to_thread(_restore_files, cfg, path)
        finally:
            config_mod.load_config(keep_paths=True)
            db_mod.resume()
            db = await db_mod.get_db()
            await sync_index(db, Path(config_mod.get_config().issues_dir))
    m["opc2influx_result"] = None
    if opc2influx and cfg.mode != "lighthouse":
        with zipfile.ZipFile(path) as zf:
            data = zf.read(OPC2INFLUX_ARC) if OPC2INFLUX_ARC in zf.namelist() else None
        if data:
            m["opc2influx_result"] = await _restore_opc2influx(config_mod.get_config(), data)
    log.warning("Restored from backup %s (%s, %s)", path.name, m.get("site_name"), m.get("created"))
    return m


# ── Every day ──────────────────────────────────────────────────────────────────

def _last_run_file(cfg) -> Path:
    return backup_dir(cfg) / ".last_auto"


async def run_due(cfg, now: datetime | None = None) -> Path | None:
    """The daily backup, once per day at the configured hour."""
    now = now or datetime.now()
    if not cfg.backup.enabled or now.hour != cfg.backup.hour:
        return None
    marker = _last_run_file(cfg)
    today = now.date().isoformat()
    if marker.exists() and marker.read_text().strip() == today:
        return None
    path = await create(cfg, "auto")
    marker.write_text(today)
    prune(backup_dir(cfg), cfg.backup.keep)
    if cfg.mode != "lighthouse" and cfg.backup.to_lighthouse and cfg.lighthouses:
        from .lighthouse_client import push_backup
        await push_backup(cfg, path)
    return path


async def backup_loop(get_cfg_fn) -> None:
    while True:
        try:
            await run_due(get_cfg_fn())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Daily backup failed")
        await asyncio.sleep(60)
