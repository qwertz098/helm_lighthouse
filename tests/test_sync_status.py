"""The Helm remembers how the last exchange with each Lighthouse went."""
import httpx
import pytest

from app import config
from app.services import lighthouse_client as lc


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("site_name: Plant A\ndb_path: app.db\n"
                        "lighthouses:\n  - {name: LH, url: 'https://lh.example.com', token: t}\n"
                        "  - {name: New, url: '', token: ''}\n", encoding="utf-8")
    monkeypatch.setenv("APP_CONFIG", str(cfg_file))
    for k in ("HELM_MODE", "HELM_SITE_NAME"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(lc, "_state", None)
    return config.load_config()


def test_status_follows_the_last_exchange(cfg, monkeypatch):
    t = cfg.lighthouses[0]
    stamps = iter(["2026-12-09T10:00:00+00:00", "2026-12-09T10:05:00+00:00", "2026-12-09T10:10:00+00:00"])
    monkeypatch.setattr("app.services.issue_store.now_iso", lambda: next(stamps))
    first, unset = lc.status(cfg)
    assert not first["ok_at"] and not first["failing"] and first["configured"] and not unset["configured"]
    lc.note(t, True, release="v0.1.1")
    lc.note(t, False, "HTTP 401: token unknown or revoked on the Lighthouse")
    s = lc.status(cfg)[0]
    assert s["failing"] and s["ok_at"].endswith("10:00:00+00:00") and s["release"] == "v0.1.1"
    lc.note(t, True)
    s = lc.status(cfg)[0]
    assert not s["failing"] and s["problem"]          # the old problem stays visible as history


@pytest.mark.parametrize("status, words", [(401, "token"), (403, "refused"), (404, "no Lighthouse"),
                                           (413, "too large"), (502, "proxy"), (500, "Lighthouse error"), (418, "HTTP 418")])
def test_http_problem_in_words(status, words):
    assert words in lc.http_problem(status)


def test_connection_problems_in_words():
    assert lc.exception_problem(httpx.ConnectError("[SSL: TLSV1_UNRECOGNIZED_NAME] tlsv1 unrecognized name")).startswith("TLS:")
    assert lc.exception_problem(httpx.ConnectError("[Errno 111] Connection refused")).startswith("not reachable:")
    assert lc.exception_problem(httpx.ReadTimeout("read")).startswith("timed out:")

