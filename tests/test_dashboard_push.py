"""The Helm sends its dashboard when it changed or the last send failed."""
import asyncio

import httpx
import pytest

from app import config
from app.services import lighthouse_client as lc


class FakeClient:
    status = 200
    sent: list = []

    def __init__(self, *a, **k):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def post(self, url, headers=None, data=None):
        if FakeClient.status is None:
            raise httpx.ConnectError("down")
        FakeClient.sent.append((url, data["content"]))
        return httpx.Response(FakeClient.status)


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    cfg_file = tmp_path / "data" / "config.yaml"
    cfg_file.parent.mkdir()
    cfg_file.write_text("site_name: Plant A\ndb_path: app.db\ndashboard_file: dashboard.yaml\n"
                        "lighthouses:\n  - {name: LH, url: 'http://lh.example.com', token: t}\n",
                        encoding="utf-8")
    monkeypatch.setenv("APP_CONFIG", str(cfg_file))
    for k in ("HELM_MODE", "HELM_SITE_NAME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(lc, "_state", None)
    monkeypatch.setattr(httpx, "AsyncClient", FakeClient)
    FakeClient.status, FakeClient.sent = 200, []
    return config.load_config()


def push(cfg, force=False):
    asyncio.run(lc.push_dashboard(cfg, force=force))


def test_nothing_without_a_dashboard(cfg):
    push(cfg, force=True)
    assert FakeClient.sent == []


def test_sent_once_then_again_only_after_a_change(cfg):
    cfg.dashboard_file.write_text("groups: []\n", encoding="utf-8")
    push(cfg)
    push(cfg)
    assert len(FakeClient.sent) == 1
    cfg.dashboard_file.write_text("groups: [a]\n", encoding="utf-8")
    push(cfg)
    assert [c for _, c in FakeClient.sent] == ["groups: []\n", "groups: [a]\n"]
    push(cfg, force=True)                      # first round after a start
    assert len(FakeClient.sent) == 3


@pytest.mark.parametrize("failure", [None, 503])
def test_a_failed_send_is_repeated_next_round(cfg, failure):
    cfg.dashboard_file.write_text("groups: []\n", encoding="utf-8")
    FakeClient.status = failure
    push(cfg)
    FakeClient.status = 200
    push(cfg)
    push(cfg)
    assert len(FakeClient.sent) == (1 if failure is None else 2)
    assert lc._load_state()["dashboard_sent"]["http://lh.example.com"]
