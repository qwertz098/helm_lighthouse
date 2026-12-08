"""Data processing agreements (Settings › Contract texts, /contract).

The operator signs in Helm; the provider countersigns on the Lighthouse, or in
Helm itself when it is not connected to one. Contracts are issues of type
"contract" and sync like every other issue.
"""
import base64
import logging
import uuid
from pathlib import Path

import yaml
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from ..config import get_config
from ..db import get_db
from ..security import SIGNATURE_MAX_BYTES, read_body
from ..services import contract_texts as texts
from ..services import contracts as C
from ..services import issue_store as store
from ..services.fsutil import content_disposition, spawn
from ..services.issue_index import query_issues, upsert_issue
from ..services.lighthouse_client import push_issue
from ..services.provision import PARTY_FIELDS
from ..templates import templates
from ..web import Form, HTTPException, Request, Router

router = Router(prefix="/contract")
log = logging.getLogger(__name__)
PDF_NAME = "contract.pdf"


def _see_other(url: str) -> RedirectResponse:
    return RedirectResponse(url, status_code=303)


def _texts_locked(cfg) -> bool:
    """On a Helm whose settings come from the Lighthouse, the texts are edited there."""
    return cfg.mode != "lighthouse" and cfg.settings_from_lighthouse \
        and "contract_texts" in (cfg.managed_by_lighthouse or [])


def can_countersign(cfg) -> bool:
    """The provider signs on the Lighthouse; on a Helm only if it has none."""
    return cfg.mode == "lighthouse" or not cfg.lighthouses


def _zip_path(contract_id: str) -> Path:
    if not store.is_safe_id(contract_id):
        raise HTTPException(404)
    p = get_config().issues_dir / f"issue-{contract_id}.zip"
    if not p.exists():
        raise HTTPException(404, "Contract not found")
    return p


def _read(contract_id: str) -> tuple[Path, dict, str]:
    p = _zip_path(contract_id)
    meta, body = store.read_issue(p)
    if meta.get("type") != "contract" or not isinstance(meta.get("contract"), dict):
        raise HTTPException(404, "Not a contract")
    return p, meta, body


async def _changed(meta: dict, zip_path: Path) -> None:
    db = await get_db()
    await upsert_issue(db, meta, str(zip_path))
    await db.commit()
    spawn(push_issue(get_config(), zip_path))


def _lang(value: str) -> str:
    return value if value in texts.languages() else texts.DEFAULT_LANG


# ─── List ────────────────────────────────────────────────────────────────────

@router.get("")
async def contract_list(request: Request):
    cfg = get_config()
    db = await get_db()
    items = await query_issues(db, type="contract", sort="modified", order="desc")
    site_names = {}
    if cfg.mode == "lighthouse":
        async with db.execute("SELECT site_name, site_id FROM sync_instances") as cur:
            site_names = {r[1]: r[0] for r in await cur.fetchall() if r[1]}
    return templates.TemplateResponse(request, "contract/list.html", {
        "active": "contract", "items": items, "languages": texts.languages(), "site_names": site_names,
        "lighthouse": cfg.mode == "lighthouse", "can_create": cfg.mode != "lighthouse",
    })


@router.post("/new")
async def contract_new(lead: str = Form("de"), second: str = Form("")):
    cfg = get_config()
    if cfg.mode == "lighthouse":
        raise HTTPException(403, "Contracts are created in Helm by the operator")
    langs = [_lang(lead)] + ([_lang(second)] if second and _lang(second) != _lang(lead) else [])
    return _see_other(f"/contract/{await _create(cfg, C.new_contract(cfg, langs))}")


async def _create(cfg, contract: dict) -> str:
    meta = store.new_issue_meta(C.title_of(contract), "contract")
    meta["contract"] = contract
    path = store.create_issue_zip(Path(cfg.issues_dir), meta, C.body_markdown(contract))
    await _changed(meta, path)
    return meta["id"]


# ─── Texts (factory + own, per language) ─────────────────────────────────────

@router.get("/texts")
async def texts_page(request: Request, lang: str = "de", ref: str = ""):
    cfg = get_config()
    lang = _lang(lang)
    ref = _lang(ref) if ref and ref != lang else ""
    eff = texts.effective(cfg, lang)
    ref_blocks = {b["id"]: b for b in texts.effective(cfg, ref)["blocks"]} if ref else {}
    ref_fields = {f["id"]: f for f in texts.effective(cfg, ref)["fields"]} if ref else {}
    return templates.TemplateResponse(request, "contract/texts.html", {
        "active": "contract", "lang": lang, "ref": ref, "languages": texts.languages(), "eff": eff,
        "ref_blocks": ref_blocks, "ref_fields": ref_fields, "locked": _texts_locked(cfg),
    })


def _guard_texts():
    cfg = get_config()
    if _texts_locked(cfg):
        raise HTTPException(403, "The contract texts of this Helm are managed by the Lighthouse")
    return cfg


@router.post("/texts/block/{block_id}")
async def texts_block_save(block_id: str, lang: str = Form("de"), title: str = Form(""), text: str = Form(""),
                           action: str = Form("save")):
    cfg = _guard_texts()
    lang = _lang(lang)
    try:
        if action == "reset":
            texts.reset_block(cfg, block_id, lang)
        elif action == "delete":
            texts.delete_block(cfg, block_id)
        else:
            texts.save_block(cfg, block_id, lang, title.strip(), text)
    except KeyError:
        raise HTTPException(404, "No such block")
    return _see_other(f"/contract/texts?lang={lang}#b-{block_id}")


@router.post("/texts/block-add")
async def texts_block_add(lang: str = Form("de"), after: str = Form(""), title: str = Form(""),
                          text: str = Form("")):
    cfg = _guard_texts()
    lang = _lang(lang)
    if not title.strip():
        raise HTTPException(400, "Title is required")
    block_id = texts.add_block(cfg, after, lang, title.strip(), text)
    return _see_other(f"/contract/texts?lang={lang}#b-{block_id}")


@router.post("/texts/field/{field_id}")
async def texts_field_save(request: Request, field_id: str):
    cfg = _guard_texts()
    form = await request.form()
    lang = _lang(str(form.get("lang") or "de"))
    action = str(form.get("action") or "save")
    try:
        if action == "reset":
            texts.reset_field(cfg, field_id)
        elif action == "delete":
            texts.delete_field(cfg, field_id)
        else:
            texts.save_field(cfg, field_id, lang, _field_values(form))
    except KeyError:
        raise HTTPException(404, "No such field")
    return _see_other(f"/contract/texts?lang={lang}#fields")


@router.post("/texts/field-add")
async def texts_field_add(request: Request):
    cfg = _guard_texts()
    form = await request.form()
    lang = _lang(str(form.get("lang") or "de"))
    values = _field_values(form)
    if not values["label"].strip():
        raise HTTPException(400, "Label is required")
    texts.add_field(cfg, lang, values)
    return _see_other(f"/contract/texts?lang={lang}#fields")


def _field_values(form, prefix: str = "") -> dict:
    return {"label": str(form.get(prefix + "label") or ""), "purpose": str(form.get(prefix + "purpose") or ""),
            "provider": str(form.get(prefix + "provider") or ""),
            "location": str(form.get(prefix + "location") or ""),
            "selected": bool(form.get(prefix + "selected"))}


@router.get("/texts/ai-hint")
async def texts_ai_hint(source: str = "de", target: str = "en"):
    """The hint for an LLM plus the texts to translate, ready to paste."""
    cfg = get_config()
    source, target = _lang(source), _lang(target)
    eff = texts.effective(cfg, source)
    data = {"blocks": [{"id": b["id"], "title": b["title"], "text": b["text"]} for b in eff["blocks"]],
            "fields": [{"id": f["id"], "label": f.get("label", ""), "purpose": f.get("purpose", "")}
                       for f in eff["fields"]]}
    return PlainTextResponse(C.ai_hint(source, target) + "\nINPUT\n"
                             + yaml.safe_dump(data, allow_unicode=True, sort_keys=False, width=100))


# ─── One contract ────────────────────────────────────────────────────────────

@router.get("/{contract_id}")
async def contract_detail(request: Request, contract_id: str):
    cfg = get_config()
    zip_path, meta, _ = _read(contract_id)
    c = meta["contract"]
    sig = store.get_signature(zip_path) if meta.get("signed_at") else None
    try:
        counter = store.get_file_from_zip(zip_path, C.COUNTERSIGNATURE_PATH) if c.get("countersigned_at") else None
    except KeyError:
        counter = None
    b64 = lambda b: base64.b64encode(b).decode() if b else ""   # noqa: E731
    names = texts.languages()
    return templates.TemplateResponse(request, "contract/detail.html", {
        "active": "contract", "meta": meta, "c": c, "rows": C.rows(c),
        "lang_names": [names.get(lang, lang) for lang in c["languages"]],
        "draft": not meta.get("signed_at"), "check": C.verify(meta, sig, counter),
        "current_hash": C.content_hash(c), "signature_b64": b64(sig), "countersignature_b64": b64(counter),
        "can_countersign": can_countersign(cfg) and meta.get("signed_at") and not c.get("countersigned_at"),
        "helm": cfg.mode != "lighthouse", "party_fields": PARTY_FIELDS,
        "has_pdf": "contract.pdf" in store.list_attachments(zip_path),
    })


@router.post("/{contract_id}/save")
async def contract_save(request: Request, contract_id: str):
    """Draft: parties, chosen services and the texts of this contract."""
    zip_path, meta, _ = _read(contract_id)
    if meta.get("signed_at"):
        raise HTTPException(403, "The contract is signed and locked")
    form = await request.form()
    c = meta["contract"]
    c["site"] = str(form.get("site") or c.get("site") or "").strip()
    for role in ("provider", "operator"):
        c.setdefault("parties", {})[role] = {k: str(form.get(f"{role}_{k}") or "").strip() for k in PARTY_FIELDS}
    for f in c.get("fields") or []:
        p = f"f.{f['id']}."
        if p + "present" not in form:
            continue
        f["selected"] = bool(form.get(p + "selected"))
        f["provider"] = str(form.get(p + "provider") or "").strip()
        f["location"] = str(form.get(p + "location") or "").strip()
        for lang in c["languages"]:
            f.setdefault("texts", {})[lang] = {"label": str(form.get(f"{p}{lang}.label") or "").strip(),
                                               "purpose": str(form.get(f"{p}{lang}.purpose") or "").strip()}
    if str(form.get("new.label") or "").strip():
        label = str(form.get("new.label")).strip()
        purpose = str(form.get("new.purpose") or "").strip()
        c.setdefault("fields", []).append({
            "id": "own-" + uuid.uuid4().hex[:8], "selected": True,
            "provider": str(form.get("new.provider") or "").strip(),
            "location": str(form.get("new.location") or "").strip(),
            "texts": {lang: {"label": label, "purpose": purpose} for lang in c["languages"]}})
    for b in c.get("blocks") or []:
        for lang in c["languages"]:
            key = f"b.{b['id']}.{lang}."
            if key + "text" in form:
                b["texts"][lang] = {"title": str(form.get(key + "title") or "").strip(),
                                    "text": str(form.get(key + "text") or "")}
    meta["title"] = C.title_of(c)
    store.write_issue(zip_path, meta, C.body_markdown(c))
    meta, _ = store.read_issue(zip_path)
    await _changed(meta, zip_path)
    return _see_other(f"/contract/{contract_id}#{form.get('anchor') or 'top'}")


@router.post("/{contract_id}/reload-texts")
async def contract_reload_texts(contract_id: str):
    """Draft: take the texts as they apply now (Settings), keep parties and choices."""
    zip_path, meta, _ = _read(contract_id)
    if meta.get("signed_at"):
        raise HTTPException(403, "The contract is signed and locked")
    old = meta["contract"]
    c = C.new_contract(get_config(), old["languages"], old.get("version", 1), old.get("supersedes", ""), old)
    meta["contract"], meta["title"] = c, C.title_of(c)
    store.write_issue(zip_path, meta, C.body_markdown(c))
    meta, _ = store.read_issue(zip_path)
    await _changed(meta, zip_path)
    return _see_other(f"/contract/{contract_id}")


async def _signature(request: Request) -> bytes:
    png = await read_body(request, SIGNATURE_MAX_BYTES)
    if not png or not png.startswith(b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(400, "Signature must be a PNG image")
    return png


async def _pdf(meta: dict, sig: bytes | None, counter: bytes | None) -> bytes:
    from ..services.pdf_worker import build_contract_pdf
    c = meta["contract"]
    names = texts.languages()
    labels = {lang: texts.factory(lang).get("signature_labels") or {} for lang in c["languages"]}
    lead = labels[c["languages"][0]]
    parties = c.get("parties") or {}
    info = [f"Version {c.get('version', 1)}" + (f" (replaces {c['supersedes']})" if c.get("supersedes") else "")
            + f" - {c.get('site', '')} - " + " / ".join(names.get(lang, lang) for lang in c["languages"]),
            f"Hash: {c.get('hash') or C.content_hash(c) + ' (draft)'}"]
    signatures = [
        {"label": f"{lead.get('operator', 'Operator')}: {parties.get('operator', {}).get('company', '')}",
         "name": c.get("signer", ""), "when": str(meta.get("signed_at") or ""), "png": sig, "seal": c.get("seal", "")},
        {"label": f"{lead.get('provider', 'Provider')}: {parties.get('provider', {}).get('company', '')}",
         "name": c.get("countersigner", ""), "when": str(c.get("countersigned_at") or ""), "png": counter,
         "seal": c.get("counter_seal", "")},
    ]
    headings = [texts.factory(lang).get("title", "") for lang in c["languages"]]
    return await build_contract_pdf(meta, C.rows(c), headings, info, signatures,
                                    f"{c.get('site', '')} - v{c.get('version', 1)}")


@router.post("/{contract_id}/sign")
async def contract_sign(request: Request, contract_id: str, name: str = ""):
    """The operator signs: the content is hashed and sealed with the signature."""
    zip_path, meta, _ = _read(contract_id)
    if meta.get("signed_at"):
        raise HTTPException(403, "Already signed")
    if get_config().mode == "lighthouse":
        raise HTTPException(403, "The operator signs in Helm")
    if not name.strip():
        raise HTTPException(400, "Name is required")
    png = await _signature(request)
    c = meta["contract"]
    c["hash"] = C.content_hash(c)
    c["signer"] = name.strip()
    meta["signed_at"] = store.now_iso()
    c["seal"] = C.seal(c["hash"], str(meta["signed_at"]), c["signer"], png)
    meta["status"] = C.STATUS_SIGNED
    pdf = None
    try:
        pdf = await _pdf(meta, png, None)
    except Exception:
        log.exception("Contract %s: building the PDF failed", contract_id)
    now_meta, _ = store.read_issue(zip_path)
    if now_meta.get("signed_at") or now_meta.get("modified") != meta.get("modified"):
        raise HTTPException(409, "The contract was changed while it was being signed. Reload and sign again.")
    put = {store.SIGNATURE_PATH: png}
    if pdf:
        put[store.ATTACHMENTS_DIR + PDF_NAME] = pdf
    meta = store._update(zip_path, put=put, meta=meta)
    await _changed(meta, zip_path)
    return {"ok": True, "hash": c["hash"]}


@router.post("/{contract_id}/countersign")
async def contract_countersign(request: Request, contract_id: str, name: str = ""):
    """The provider countersigns what the operator signed, after checking it."""
    cfg = get_config()
    if not can_countersign(cfg):
        raise HTTPException(403, "This Helm is connected to a Lighthouse: the provider countersigns there")
    zip_path, meta, _ = _read(contract_id)
    c = meta["contract"]
    if not meta.get("signed_at"):
        raise HTTPException(409, "The operator has not signed yet")
    if c.get("countersigned_at"):
        raise HTTPException(403, "Already countersigned")
    if not name.strip():
        raise HTTPException(400, "Name is required")
    check = C.verify(meta, store.get_signature(zip_path), None)
    if not (check["content"] and check["signature"]):
        raise HTTPException(409, "Hash or seal do not match: the contract was changed after it was signed")
    png = await _signature(request)
    c["countersigner"] = name.strip()
    c["countersigned_at"] = store.now_iso()
    c["counter_seal"] = C.seal(c["seal"], c["countersigned_at"], c["countersigner"], png)
    meta["status"] = C.STATUS_DONE
    put = {C.COUNTERSIGNATURE_PATH: png}
    try:
        put[store.ATTACHMENTS_DIR + PDF_NAME] = await _pdf(meta, store.get_signature(zip_path), png)
    except Exception:
        log.exception("Contract %s: building the PDF failed", contract_id)
    meta = store._update(zip_path, put=put, meta=meta)
    await _changed(meta, zip_path)
    return {"ok": True}


@router.post("/{contract_id}/amend")
async def contract_amend(contract_id: str):
    """Change the scope: a new version as a draft, based on this one."""
    cfg = get_config()
    if cfg.mode == "lighthouse":
        raise HTTPException(403, "Contracts are created in Helm by the operator")
    _, meta, _ = _read(contract_id)
    old = meta["contract"]
    c = C.new_contract(cfg, old["languages"], int(old.get("version") or 1) + 1,
                       meta.get("origin_id") or meta["id"], old)
    return _see_other(f"/contract/{await _create(cfg, c)}")


@router.get("/{contract_id}/pdf")
async def contract_pdf(contract_id: str):
    zip_path, meta, _ = _read(contract_id)
    try:
        data = store.get_file_from_zip(zip_path, store.ATTACHMENTS_DIR + PDF_NAME)
    except KeyError:
        data = None
    if data is None or not meta.get("signed_at"):
        try:
            counter = store.get_file_from_zip(zip_path, C.COUNTERSIGNATURE_PATH)
        except KeyError:
            counter = None
        data = await _pdf(meta, store.get_signature(zip_path) if meta.get("signed_at") else None, counter)
    c = meta["contract"]
    name = f"AVV-{c.get('site') or 'contract'}-v{c.get('version', 1)}{'' if meta.get('signed_at') else '-draft'}.pdf"
    return Response(data, media_type="application/pdf",
                    headers={"Content-Disposition": content_disposition("inline", name)})
