"""Texts of the data processing agreement: as shipped, plus own changes, per language.

The shipped texts (app/contract/avv_<lang>.yaml, one file per language with the
same block ids) are replaced by every update. Own changes live in
contract_texts.yaml next to dashboard.yaml and only hold what differs:

    blocks:        {block id: {lang: {title, text, base_rev}}}     changed shipped blocks
    added_blocks:  [{id, after, texts: {lang: {title, text}}}]     own blocks
    fields:        {field id: {provider, location, selected, base_rev,
                                texts: {lang: {label, purpose}}}}  changed shipped fields
    added_fields:  [{id, provider, location, selected, texts: {lang: {label, purpose}}}]

Merging the two each time means a block or field added by an update simply
appears, and an own text stays as it is; when the shipped text was revised after
it was changed here (higher `rev`), the own text is marked so it can be compared.
"""
import copy
import re
import uuid
from pathlib import Path

import yaml

from .fsutil import atomic_write_text

FACTORY_DIR = Path(__file__).resolve().parent.parent / "contract"
FIELD_TEXT_KEYS = ("label", "purpose")
FIELD_KEYS = ("provider", "location")
DEFAULT_LANG = "de"

_factory_cache: dict[str, dict] = {}


def languages() -> dict[str, str]:
    """{"de": "Deutsch", "en": "English", ...} - one per shipped file, German first."""
    out = {}
    for p in sorted(FACTORY_DIR.glob("avv_*.yaml"), key=lambda p: (p.stem != "avv_de", p.stem)):
        lang = p.stem.removeprefix("avv_")
        out[lang] = factory(lang).get("language_name") or lang
    return out


def factory(lang: str) -> dict:
    if lang not in _factory_cache:
        p = FACTORY_DIR / f"avv_{lang}.yaml"
        if not re.fullmatch(r"[a-z]{2}", lang) or not p.exists():
            p = FACTORY_DIR / f"avv_{DEFAULT_LANG}.yaml"
        _factory_cache[lang] = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return copy.deepcopy(_factory_cache[lang])


def own_path(cfg) -> Path:
    return Path(cfg.dashboard_file).parent / "contract_texts.yaml"


def _clean(data) -> dict:
    data = data if isinstance(data, dict) else {}
    return {"blocks": dict(data.get("blocks") or {}), "added_blocks": list(data.get("added_blocks") or []),
            "fields": dict(data.get("fields") or {}), "added_fields": list(data.get("added_fields") or [])}


def own_texts(cfg) -> dict:
    p = own_path(cfg)
    try:
        return _clean(yaml.safe_load(p.read_text(encoding="utf-8")) if p.exists() else {})
    except (OSError, yaml.YAMLError):
        return _clean({})


def _save(cfg, data: dict) -> None:
    p = own_path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(p, yaml.safe_dump(data, allow_unicode=True, sort_keys=False))


def replace_own_texts(cfg, data: dict) -> bool:
    """Take over the own texts of the Lighthouse (settings_from_lighthouse)."""
    new = _clean(data)
    if new == own_texts(cfg):
        return False
    _save(cfg, new)
    return True


def _pick(texts: dict, lang: str) -> tuple[dict, bool]:
    """The texts of `lang`, else of another language (missing=True)."""
    texts = texts if isinstance(texts, dict) else {}
    if isinstance(texts.get(lang), dict):
        return texts[lang], False
    for other in (DEFAULT_LANG, *texts):
        if isinstance(texts.get(other), dict):
            return texts[other], True
    return {}, True


def effective(cfg, lang: str = DEFAULT_LANG) -> dict:
    """The texts as they apply here in `lang`: blocks in order, each with its origin
    ("factory", "changed", "own"), whether the shipped text is newer, and whether
    an own text lacks this language (`missing`, shown in another one)."""
    fac, own = factory(lang), own_texts(cfg)
    blocks, fields = [], []
    added = list(own["added_blocks"])
    for b in fac.get("blocks") or []:
        mine = (own["blocks"].get(b["id"]) or {}).get(lang)
        base = {"id": b["id"], "bilingual_only": bool(b.get("bilingual_only")), "factory_title": b["title"],
                "factory_text": b["text"], "missing": False}
        if isinstance(mine, dict):
            blocks.append({**base, "title": mine.get("title", b["title"]), "text": mine.get("text", b["text"]),
                           "origin": "changed", "factory_newer": int(mine.get("base_rev") or 0) < int(b.get("rev") or 1)})
        else:
            blocks.append({**base, "title": b["title"], "text": b["text"], "origin": "factory", "factory_newer": False})
        for a in [a for a in added if a.get("after") == b["id"]]:
            blocks.append(_own_block(a, lang))
            added.remove(a)
    # own blocks whose anchor no longer exists: before the closing words
    tail = [_own_block(a, lang) for a in added]
    if tail:
        pos = next((i for i, b in enumerate(blocks) if b["id"] == "closing"), len(blocks))
        blocks[pos:pos] = tail
    for f in fac.get("fields") or []:
        mine = own["fields"].get(f["id"])
        item = {**f, "origin": "factory", "factory_newer": False, "missing": False}
        if isinstance(mine, dict):
            item.update({k: mine[k] for k in (*FIELD_KEYS, "selected") if k in mine})
            texts = (mine.get("texts") or {}).get(lang)
            if isinstance(texts, dict):
                item.update({k: texts[k] for k in FIELD_TEXT_KEYS if k in texts})
            item.update(origin="changed", factory_newer=int(mine.get("base_rev") or 0) < int(f.get("rev") or 1))
        fields.append(item)
    for f in own["added_fields"]:
        texts, missing = _pick(f.get("texts"), lang)
        fields.append({"id": f.get("id"), "provider": f.get("provider", ""), "location": f.get("location", ""),
                       "selected": bool(f.get("selected", True)), "label": texts.get("label", ""),
                       "purpose": texts.get("purpose", ""), "origin": "own", "factory_newer": False,
                       "missing": missing})
    return {"lang": lang, "language_name": fac.get("language_name", lang), "title": fac.get("title", ""),
            "blocks": blocks, "fields": fields}


def _own_block(a: dict, lang: str) -> dict:
    texts, missing = _pick(a.get("texts"), lang)
    return {"id": a.get("id"), "after": a.get("after"), "title": texts.get("title", ""), "text": texts.get("text", ""),
            "origin": "own", "factory_newer": False, "missing": missing, "bilingual_only": False}


def _factory_block(block_id: str, lang: str) -> dict | None:
    return next((b for b in factory(lang).get("blocks") or [] if b["id"] == block_id), None)


def _factory_field(field_id: str, lang: str = DEFAULT_LANG) -> dict | None:
    return next((f for f in factory(lang).get("fields") or [] if f["id"] == field_id), None)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def save_block(cfg, block_id: str, lang: str, title: str, text: str) -> None:
    own = own_texts(cfg)
    fac = _factory_block(block_id, lang)
    if fac is not None:
        per_lang = dict(own["blocks"].get(block_id) or {})
        if title == fac["title"] and _norm(text) == _norm(fac["text"]):
            per_lang.pop(lang, None)                       # back to the shipped text
        else:
            per_lang[lang] = {"title": title, "text": text, "base_rev": int(fac.get("rev") or 1)}
        if per_lang:
            own["blocks"][block_id] = per_lang
        else:
            own["blocks"].pop(block_id, None)
    else:
        a = next((a for a in own["added_blocks"] if a.get("id") == block_id), None)
        if a is None:
            raise KeyError(block_id)
        a.setdefault("texts", {})[lang] = {"title": title, "text": text}
    _save(cfg, own)


def reset_block(cfg, block_id: str, lang: str) -> None:
    own = own_texts(cfg)
    per_lang = dict(own["blocks"].get(block_id) or {})
    per_lang.pop(lang, None)
    if per_lang:
        own["blocks"][block_id] = per_lang
    else:
        own["blocks"].pop(block_id, None)
    _save(cfg, own)


def add_block(cfg, after: str, lang: str, title: str, text: str) -> str:
    own = own_texts(cfg)
    block_id = "own-" + uuid.uuid4().hex[:8]
    own["added_blocks"].append({"id": block_id, "after": after, "texts": {lang: {"title": title, "text": text}}})
    _save(cfg, own)
    return block_id


def delete_block(cfg, block_id: str) -> None:
    own = own_texts(cfg)
    own["added_blocks"] = [a for a in own["added_blocks"] if a.get("id") != block_id]
    _save(cfg, own)


def save_field(cfg, field_id: str, lang: str, values: dict) -> None:
    """provider, location and selected apply to all languages; label and purpose to `lang`."""
    own = own_texts(cfg)
    common = {k: str(values.get(k) or "") for k in FIELD_KEYS}
    common["selected"] = bool(values.get("selected"))
    texts = {k: str(values.get(k) or "") for k in FIELD_TEXT_KEYS}
    fac = _factory_field(field_id, lang)
    if fac is not None:
        mine = dict(own["fields"].get(field_id) or {})
        same_common = all(common[k] == str(fac.get(k) or "") for k in FIELD_KEYS) \
            and common["selected"] == bool(fac.get("selected"))
        for k in (*FIELD_KEYS, "selected"):
            if same_common:
                mine.pop(k, None)
            else:
                mine[k] = common[k]
        per_lang = dict(mine.get("texts") or {})
        if all(texts[k] == str(fac.get(k) or "") for k in FIELD_TEXT_KEYS):
            per_lang.pop(lang, None)
        else:
            per_lang[lang] = texts
        mine["texts"] = per_lang
        if not per_lang:
            mine.pop("texts")
        if any(k in mine for k in (*FIELD_KEYS, "selected", "texts")):
            mine["base_rev"] = int(fac.get("rev") or 1)
            own["fields"][field_id] = mine
        else:
            own["fields"].pop(field_id, None)
    else:
        f = next((f for f in own["added_fields"] if f.get("id") == field_id), None)
        if f is None:
            raise KeyError(field_id)
        f.update(common)
        f.setdefault("texts", {})[lang] = texts
    _save(cfg, own)


def reset_field(cfg, field_id: str) -> None:
    own = own_texts(cfg)
    own["fields"].pop(field_id, None)
    _save(cfg, own)


def add_field(cfg, lang: str, values: dict) -> str:
    own = own_texts(cfg)
    field_id = "own-" + uuid.uuid4().hex[:8]
    own["added_fields"].append({"id": field_id, **{k: str(values.get(k) or "") for k in FIELD_KEYS},
                                "selected": bool(values.get("selected", True)),
                                "texts": {lang: {k: str(values.get(k) or "") for k in FIELD_TEXT_KEYS}}})
    _save(cfg, own)
    return field_id


def delete_field(cfg, field_id: str) -> None:
    own = own_texts(cfg)
    own["added_fields"] = [f for f in own["added_fields"] if f.get("id") != field_id]
    _save(cfg, own)


# ── Filling in ────────────────────────────────────────────────────────────────

_PLACEHOLDER = re.compile(
    r"\{(provider|operator)\.(company|address|contact|email|phone)\}|\{(site|services|prevailing)\}")


GAP = "……"          # a party detail not entered yet: a gap to fill in, as on paper


def fill(text: str, parties: dict, site: str, services: str, prevailing: str = "") -> str:
    """Replace the placeholders; other braces stay as they are (no format string)."""
    def sub(m):
        if m.group(1):
            value = (parties.get(m.group(1)) or {}).get(m.group(2)) or ""
            if m.group(2) == "address":
                value = ", ".join(line.strip() for line in value.splitlines() if line.strip())
            return value or GAP
        return {"site": site, "services": services, "prevailing": prevailing}[m.group(3)]
    return _PLACEHOLDER.sub(sub, text)


def services_text(fields: list[dict], none: str = "-") -> str:
    lines = []
    for f in fields:
        parts = [p for p in (f.get("provider"), f.get("location")) if p]
        line = f"- {f.get('label') or '?'}"
        if parts:
            line += f" ({', '.join(parts)})"
        if f.get("purpose"):
            line += f": {f['purpose']}"
        lines.append(line)
    return "\n".join(lines) or none
