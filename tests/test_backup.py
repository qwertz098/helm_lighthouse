"""Backups: what goes in, keeping the last ones, restoring, unsafe members."""
import asyncio
import zipfile

import pytest

from app import config, db as dbmod
from app.services import backup
from app.services import issue_store as store


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    cfg_file = tmp_path / "data" / "config.yaml"
    cfg_file.parent.mkdir()
    cfg_file.write_text("site_name: Plant A\nissues_dir: issues\ndocs_dir: docs\ndb_path: app.db\n"
                        "dashboard_file: dashboard.yaml\ndisable_notifications: true\n", encoding="utf-8")
    monkeypatch.setenv("APP_CONFIG", str(cfg_file))
    for k in ("HELM_MODE", "HELM_SITE_NAME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(dbmod, "_db", None)
    c = config.load_config()
    (c.docs_dir / "manuals").mkdir(parents=True)
    (c.docs_dir / "manuals" / "pump.pdf").write_bytes(b"%PDF pump")
    c.dashboard_file.write_text("groups: []\n", encoding="utf-8")
    store.create_issue_zip(c.issues_dir, {**store.new_issue_meta("First"), "id": "first"}, "hello")
    yield c
    asyncio.run(dbmod.close_db())


def test_backup_holds_everything(cfg):
    async def go():
        await dbmod.get_db()
        return await backup.create(cfg, "manual")
    path = asyncio.run(go())
    names = zipfile.ZipFile(path).namelist()
    assert {"manifest.json", "config/config.yaml", "config/dashboard.yaml", "db/app.db",
            "issues/issue-first.zip", "docs/manuals/pump.pdf"} <= set(names)
    m = backup.manifest(path)
    assert m["site_name"] == "Plant A" and m["reason"] == "manual" and path.parent == cfg.db_path.parent / "backups"
    without = asyncio.run(backup.create(cfg, "manual", include_docs=False))
    assert not any(n.startswith("docs/") for n in zipfile.ZipFile(without).namelist())


def test_prune_keeps_the_newest_auto_backups(cfg, tmp_path):
    folder = tmp_path / "b"
    folder.mkdir()
    for i in range(5):
        for reason in ("auto", "manual"):
            with zipfile.ZipFile(folder / f"{reason}{i}.zip", "w") as zf:
                zf.writestr("manifest.json", f'{{"kind": "helm-backup", "created": "2026-12-0{i + 1}", "reason": "{reason}"}}')
    assert backup.prune(folder, 2) == 3
    names = sorted(p.name for p in folder.glob("*.zip"))
    assert names == ["auto3.zip", "auto4.zip"] + [f"manual{i}.zip" for i in range(5)]


def test_restore_brings_back_the_state_and_keeps_the_paths(cfg):
    async def go():
        db = await dbmod.get_db()
        from app.services.issue_index import sync_index
        await sync_index(db, cfg.issues_dir)
        path = await backup.create(cfg, "manual")
        # afterwards: an issue deleted, one added, a document changed, a setting changed
        (cfg.issues_dir / "issue-first.zip").unlink()
        store.create_issue_zip(cfg.issues_dir, {**store.new_issue_meta("Later"), "id": "later"}, "")
        (cfg.docs_dir / "manuals" / "pump.pdf").write_bytes(b"changed")
        data = config.current_yaml()
        data["site_name"] = "Renamed"
        config.save_yaml(data)
        await backup.restore(config.get_config(), path)
        db = await dbmod.get_db()
        async with db.execute("SELECT id FROM issues") as cur:
            return [r[0] for r in await cur.fetchall()]
    ids = asyncio.run(go())
    now = config.get_config()
    assert ids == ["first"] and now.site_name == "Plant A"
    assert (cfg.docs_dir / "manuals" / "pump.pdf").read_bytes() == b"%PDF pump"
    assert "issues_dir: issues" in config.config_path().read_text(encoding="utf-8")       # paths of this installation
    assert any(b["reason"] == "before-restore" for b in backup.listing(backup.backup_dir(now)))
    assert not list(cfg.issues_dir.parent.glob("*.before-restore-*"))


def test_restore_refuses_the_other_mode_and_unsafe_members(cfg, tmp_path):
    bad = tmp_path / "bad.zip"
    with zipfile.ZipFile(bad, "w") as zf:
        zf.writestr("manifest.json", '{"kind": "helm-backup", "mode": "lighthouse"}')
    with pytest.raises(ValueError):
        asyncio.run(backup.restore(cfg, bad))
    roots = {"issues": cfg.issues_dir}
    assert backup._member_target("issues/../../evil.txt", roots) is None
    assert backup._member_target("other/x", roots) is None
    assert backup._member_target("issues/a/b.zip", roots) == (cfg.issues_dir / "a" / "b.zip").resolve()


def test_opc2influx_configuration_goes_in_and_back(cfg, monkeypatch):
    calls = []

    async def fetch(c):
        return b"PK-o2i-config", ""

    async def give_back(c, data):
        calls.append(data)
        return ""
    monkeypatch.setattr(backup, "_fetch_opc2influx", fetch)
    monkeypatch.setattr(backup, "_restore_opc2influx", give_back)
    cfg.backup.opc2influx = True

    async def go():
        await dbmod.get_db()
        path = await backup.create(cfg, "manual")
        return path, await backup.restore(cfg, path)
    path, m = asyncio.run(go())
    assert zipfile.ZipFile(path).read("opc2influx/config.zip") == b"PK-o2i-config"
    assert backup.listing(path.parent)[0]["opc2influx"] is True
    assert calls == [b"PK-o2i-config"] and m["opc2influx_result"] == ""


def test_unreachable_opc2influx_does_not_stop_the_backup(cfg, monkeypatch):
    async def fetch(c):
        return None, "http://localhost:8000/config/backup: connection refused"
    monkeypatch.setattr(backup, "_fetch_opc2influx", fetch)
    cfg.backup.opc2influx = True
    path = asyncio.run(backup.create(cfg, "manual"))
    entry = backup.listing(path.parent)[0]
    assert entry["opc2influx"] is False and "refused" in entry["opc2influx_error"]
    assert backup.default_opc2influx_url() in ("http://localhost:8000", "http://host.docker.internal:8000")
