"""Data processing agreements: texts, hash and seals, the sync rule for signed contracts."""
from pathlib import Path

import pytest

from app import config
from app.services import contract_texts as T
from app.services import contracts as C
from app.services import issue_store as store


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    c = config.Config(issues_dir=tmp_path / "issues", db_path=tmp_path / "app.db",
                      dashboard_file=tmp_path / "dashboard.yaml", site_name="Plant A",
                      provider=config.PartyConfig(company="Provider GmbH"),
                      operator=config.PartyConfig(company="Operator SpA", address="Via 1\n20100 Milano"))
    monkeypatch.setattr(config, "_config", c)
    return c


def test_shipped_languages_have_the_same_blocks_and_fields():
    ids = {lang: ([b["id"] for b in T.factory(lang)["blocks"]], [f["id"] for f in T.factory(lang)["fields"]])
           for lang in T.languages()}
    assert set(ids) >= {"de", "en", "it"}
    assert len({repr(v) for v in ids.values()}) == 1


def test_own_change_survives_and_new_factory_block_appears(cfg, monkeypatch):
    T.save_block(cfg, "intro", "de", "Einleitung", "Eigener Text")
    own = T.add_block(cfg, "tom", "de", "§ 5a Video", "Kameras")
    eff = T.effective(cfg, "de")
    ids = [b["id"] for b in eff["blocks"]]
    assert ids[ids.index("tom") + 1] == own
    assert next(b for b in eff["blocks"] if b["id"] == "intro")["text"] == "Eigener Text"
    # an update ships a revised intro and a new block
    fac = T.factory("de")
    fac["blocks"][0]["rev"] = 2
    fac["blocks"].insert(3, {"id": "new", "rev": 1, "title": "Neu", "text": "ab Werk"})
    monkeypatch.setattr(T, "factory", lambda lang: fac)
    eff = T.effective(cfg, "de")
    intro = next(b for b in eff["blocks"] if b["id"] == "intro")
    assert intro["text"] == "Eigener Text" and intro["factory_newer"]
    assert "new" in [b["id"] for b in eff["blocks"]]
    # own block shown in English too, marked as not translated
    assert next(b for b in T.effective(cfg, "en")["blocks"] if b["id"] == own)["missing"]


def test_one_or_two_languages(cfg):
    one = C.new_contract(cfg, ["it"])
    two = C.new_contract(cfg, ["de", "en"])
    assert all(len(r["cells"]) == 1 for r in C.rows(one))
    assert all(len(r["cells"]) == 2 for r in C.rows(two))
    titles = lambda c: [r["cells"][0] for r in C.rows(c) if r["kind"] == "title"]   # noqa: E731
    assert "Sprachfassungen" in titles(two) and len(titles(one)) == len(titles(two)) - 1
    text = "\n".join(r["cells"][0] for r in C.rows(two))
    assert "Operator SpA" in text and "Via 1, 20100 Milano" in text and "{operator" not in text
    assert "Deutsch" in text            # the prevailing language


def test_services_follow_the_choice(cfg):
    c = C.new_contract(cfg, ["de"])
    infl = next(f for f in c["fields"] if f["id"] == "influxdb")
    assert "InfluxDB" not in C.body_markdown(c)
    infl["selected"], infl["provider"] = True, "Example Cloud"
    assert "Externe InfluxDB (OPC2Influx) (Example Cloud)" in C.body_markdown(c)


def test_hash_and_seals(cfg):
    c = C.new_contract(cfg, ["de", "it"])
    c["hash"], c["signer"] = C.content_hash(c), "Op"
    meta = {"signed_at": "2026-12-08T10:00:00+00:00", "contract": c}
    c["seal"] = C.seal(c["hash"], meta["signed_at"], "Op", b"png1")
    c["countersigned_at"], c["countersigner"] = "2026-12-09T10:00:00+00:00", "Prov"
    c["counter_seal"] = C.seal(c["seal"], c["countersigned_at"], "Prov", b"png2")
    assert C.verify(meta, b"png1", b"png2") == {"content": True, "signature": True, "countersignature": True}
    assert C.verify(meta, b"other", b"png2")["signature"] is False
    c["parties"]["operator"]["company"] = "Someone else"
    assert C.verify(meta, b"png1", b"png2")["content"] is False


def _contract_zip(cfg, c, **meta_extra) -> Path:
    meta = store.new_issue_meta("AVV", "contract")
    meta.update(contract=c, **meta_extra)
    cfg.issues_dir.mkdir(parents=True, exist_ok=True)
    return store.create_issue_zip(cfg.issues_dir, meta, "")


def test_signed_contract_only_takes_its_countersignature(cfg):
    c = C.new_contract(cfg, ["de"])
    c.update(hash=C.content_hash(c), seal="sha256:s", signer="Op")
    p = _contract_zip(cfg, c, signed_at="2026-12-08T10:00:00+00:00", modified="2026-12-08T10:00:00+00:00")
    here, body = store.read_issue(p)

    changed = {**here, "modified": "2026-12-09T00:00:00+00:00",
               "contract": {**c, "site": "Other", "countersigned_at": "x"}}
    with pytest.raises(store.IssueConflict):
        store.store_incoming(p, changed, body, {})
    not_counter = {**here, "modified": "2026-12-09T00:00:00+00:00", "title": "renamed"}
    with pytest.raises(store.IssueConflict):
        store.store_incoming(p, not_counter, body, {})
    counter = {**here, "modified": "2026-12-09T00:00:00+00:00", "status": "closed",
               "contract": {**c, "countersigned_at": "2026-12-09T00:00:00+00:00", "counter_seal": "sha256:c"}}
    store.store_incoming(p, counter, body, {C.COUNTERSIGNATURE_PATH: b"png"})
    assert store.read_issue(p)[0]["contract"]["counter_seal"] == "sha256:c"


def test_contract_pdf_one_and_two_columns(cfg):
    from app.services.pdf_export import build_contract_pdf
    for langs in (["de"], ["it", "en"]):
        c = C.new_contract(cfg, langs)
        pdf = build_contract_pdf({}, C.rows(c), [T.factory(l)["title"] for l in langs], ["Hash: x"],
                                 [{"label": "Operator", "name": "Op", "when": "today"}, {"label": "Provider"}], "f")
        assert pdf.startswith(b"%PDF") and len(pdf) > 3000


def test_ai_hint_names_languages_and_placeholders():
    hint = C.ai_hint("de", "it")
    assert "German" in hint and "Italian" in hint and "{operator.company}" in hint and "GDPR" in hint
