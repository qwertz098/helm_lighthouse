"""Lighthouse: history for a new Lighthouse, archived history, versions, overview."""
import asyncio
import io
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

from app import compat, config
from app.services import lighthouse_client as lc


def _issue_zip(folder: Path, issue_id: str):
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(folder / f"issue-{issue_id}.zip", "w") as zf:
        zf.writestr("issue.md", f"---\nid: {issue_id}\ntitle: t\nmodified: '2026-01-01T00:00:00+00:00'\n---\nbody")


@pytest.fixture
def helm(tmp_path, monkeypatch):
    cfg = config.Config(issues_dir=tmp_path / "issues", db_path=tmp_path / "app.db",
                        lighthouses=[config.LighthouseTarget(name="LH", url="http://lh", token="t1")])
    monkeypatch.setattr(config, "_config", cfg)
    monkeypatch.setattr(lc, "_state", None)
    monkeypatch.setattr(lc, "_features", {})
    return cfg


def test_new_lighthouse_gets_the_whole_history_once(helm):
    _issue_zip(helm.issues_dir, "a")
    _issue_zip(helm.issues_dir, "b")
    _issue_zip(helm.issues_dir / "archive", "old")
    assert lc.seed_new_targets(helm) == 1
    state = lc._load_state()
    assert sorted(state["pending_push"]["http://lh"]) == ["a", "b"]
    assert state["pending_archived"]["http://lh"] == ["old"]
    assert lc.seed_new_targets(helm) == 0                      # once
    helm.lighthouses[0].token = "t2"                           # registered anew there
    state["pending_push"]["http://lh"].clear()
    assert lc.seed_new_targets(helm) == 1 and len(state["pending_push"]["http://lh"]) == 2


def test_archived_history_waits_for_a_lighthouse_that_knows_it(helm, monkeypatch):
    _issue_zip(helm.issues_dir / "archive", "old")
    lc.seed_new_targets(helm)
    sent = []

    async def push(target, site, path, archived=False):
        sent.append((path.name, archived))
        return "ok"

    async def unsupported(target, feature):
        return False
    monkeypatch.setattr(lc, "_push_issue_to", push)
    monkeypatch.setattr(lc, "_supports", unsupported)
    asyncio.run(lc.retry_pending(helm))
    assert sent == [] and lc._load_state()["pending_archived"]["http://lh"] == ["old"]

    async def supported(target, feature):
        return True
    monkeypatch.setattr(lc, "_supports", supported)
    asyncio.run(lc.retry_pending(helm))
    assert sent == [("issue-old.zip", True)] and lc._load_state()["pending_archived"]["http://lh"] == []


@pytest.mark.parametrize("release,version,older", [
    ("v0.1.0", "0.2.0", True), ("v0.2.0-3-gabc", "0.2.0", False), ("0.10.0", "0.2.0", False),
    ("dev", "0.2.0", False), ("", "0.2.0", False),
])
def test_release_comparison(release, version, older):
    assert compat.older_than(release, version) is older


def test_overview_counts_per_helm(tmp_path, monkeypatch):
    import aiosqlite
    from app import db as dbmod
    from app.routers.overview import collect
    monkeypatch.setattr(config, "_config", config.Config(db_path=tmp_path / "lh.db"))
    monkeypatch.setattr(dbmod, "_db", None)

    async def run():
        db = await dbmod.get_db()
        await db.execute("INSERT INTO sync_instances (site_name, site_id, token_hash, created, last_seen, release) "
                         "VALUES ('Plant A', 's1', 'h', '2026-01-01', ?, 'v0.1.0')",
                         (datetime.now(timezone.utc).isoformat(),))
        rows = [("1", "open", "critical", "2026-01-01", "standard", "s1"),
                ("2", "closed", "high", "2026-01-01", "standard", "s1"),
                ("3", "open", "low", "", "report", "s1"),
                ("4", "in_progress", "medium", "2099-01-01", "standard", "")]
        for i, st, pr, due, typ, site in rows:
            await db.execute("INSERT INTO issues (id, title, status, priority, due, created, modified, zip_path, "
                             "origin_site, type) VALUES (?, ?, ?, ?, ?, '2026-12-01', '2026-12-0' || ?, 'x', ?, ?)",
                             (i, f"I{i}", st, pr, due, i, site, typ))
        await db.commit()
        data = await collect(db, date(2026, 12, 8), datetime.now(timezone.utc))
        await dbmod.close_db()
        return data

    data = asyncio.run(run())
    plant = next(s for s in data["sites"] if s["name"] == "Plant A")
    assert (plant["open"], plant["overdue"], plant["critical"], plant["reports"]) == (2, 1, 1, 1)
    assert plant["online"] and plant["update_recommended"] and not plant["unsupported"]
    assert any(s.get("own") and s["open"] == 1 for s in data["sites"])
    assert data["totals"]["open"] == 3 and [d["id"] for d in data["due"]] == ["1"]
    assert [(r["id"], r["site_name"]) for r in data["recent"][:2]] == [("4", "Lighthouse"), ("3", "Plant A")]
