"""Data processing agreements: stored as issues of type "contract".

Being issues, they sync with the Lighthouse, are archived and listed like the rest.
The ZIP's front matter holds the contract (meta["contract"]):

    version, supersedes          numbering of versions; a new scope is a new version
    languages                    ["de"] or ["de", "en"]: the first one leads (left column, prevails)
    site, parties                plant name; provider and operator as entered
    fields                       services and sub-processors: [{id, selected, provider, location,
                                 texts: {lang: {label, purpose}}}]
    blocks                       [{id, bilingual_only, texts: {lang: {title, text}}}] with placeholders
    hash                         sha256 of the filled-in content, set when the operator signs
    signer, seal                 operator's name; sha256 over hash, time, name and signature image
    countersigner, countersigned_at, counter_seal   the same for the provider (Lighthouse)

status: "open" (draft), "in_progress" (signed by the operator), "closed" (both signed).
"""
import copy
import hashlib
import json

from . import contract_texts as texts

COUNTERSIGNATURE_PATH = "countersignature.png"
STATUS_DRAFT, STATUS_SIGNED, STATUS_DONE = "open", "in_progress", "closed"


def new_contract(cfg, languages: list[str], version: int = 1, supersedes: str = "",
                 based_on: dict | None = None) -> dict:
    """A draft from the texts as they apply now; `based_on` (an earlier version)
    keeps its parties and field choices."""
    from .provision import party
    langs = [lang for lang in dict.fromkeys(languages) if lang in texts.languages()] or [texts.DEFAULT_LANG]
    eff = {lang: texts.effective(cfg, lang) for lang in langs}
    lead = eff[langs[0]]
    blocks = []
    for b in lead["blocks"]:
        entry = {"id": b["id"], "bilingual_only": b.get("bilingual_only", False), "texts": {}}
        for lang in langs:
            other = next((x for x in eff[lang]["blocks"] if x["id"] == b["id"]), b)
            entry["texts"][lang] = {"title": other["title"], "text": other["text"]}
        blocks.append(entry)
    old_fields = {f["id"]: f for f in (based_on or {}).get("fields") or []}
    fields = []
    for f in lead["fields"]:
        entry = {"id": f["id"], "selected": bool(f.get("selected")), "provider": f.get("provider", ""),
                 "location": f.get("location", ""), "texts": {}}
        for lang in langs:
            other = next((x for x in eff[lang]["fields"] if x["id"] == f["id"]), f)
            entry["texts"][lang] = {"label": other.get("label", ""), "purpose": other.get("purpose", "")}
        if f["id"] in old_fields:
            old = old_fields[f["id"]]
            entry.update(selected=old.get("selected", entry["selected"]), provider=old.get("provider", ""),
                         location=old.get("location", ""))
        fields.append(entry)
    for f in old_fields.values():               # own fields of the earlier version that are gone here
        if not any(x["id"] == f["id"] for x in fields):
            fields.append(copy.deepcopy(f))
    parties = copy.deepcopy((based_on or {}).get("parties")) or {
        "provider": party(cfg.provider), "operator": party(cfg.operator)}
    return {"version": version, "supersedes": supersedes, "languages": langs,
            "site": (based_on or {}).get("site") or cfg.site_name, "parties": parties,
            "fields": fields, "blocks": blocks}


def title_of(c: dict) -> str:
    lead = c["languages"][0]
    return f"{texts.factory(lead).get('title', 'AVV')} – {c.get('site', '')} – v{c.get('version', 1)}"


def rendered(c: dict) -> dict[str, list[tuple[str, str]]]:
    """{lang: [(title, text)]} with the placeholders filled in; the note on the
    language versions only in a two-language contract."""
    langs = c["languages"]
    two = len(langs) > 1
    out = {}
    for lang in langs:
        names = texts.factory(lang).get("language_names") or {}
        prevailing = names.get(langs[0], langs[0])
        chosen = [{"provider": f.get("provider", ""), "location": f.get("location", ""),
                   **(f.get("texts") or {}).get(lang, {})} for f in c.get("fields") or [] if f.get("selected")]
        services = texts.services_text(chosen)
        rows = []
        for b in c.get("blocks") or []:
            if b.get("bilingual_only") and not two:
                continue
            t = (b.get("texts") or {}).get(lang) or {}
            rows.append((t.get("title", ""), texts.fill(t.get("text", ""), c.get("parties") or {},
                                                          c.get("site", ""), services, prevailing).strip()))
        out[lang] = rows
    return out


def body_markdown(c: dict) -> str:
    """The filled-in text as the issue body (search, list, plain view)."""
    parts = []
    for lang, rows in rendered(c).items():
        if len(c["languages"]) > 1:
            parts.append(f"# {texts.factory(lang).get('language_name', lang)}")
        for title, text in rows:
            parts.append(f"## {title}\n\n{text}")
    return "\n\n".join(parts) + "\n"


def content_hash(c: dict) -> str:
    """sha256 over what the parties sign: the filled-in text in all languages, the
    parties and the chosen services, version and predecessor."""
    content = {"version": c.get("version"), "supersedes": c.get("supersedes", ""), "languages": c["languages"],
               "site": c.get("site", ""), "parties": c.get("parties"), "text": rendered(c),
               "services": [f for f in c.get("fields") or [] if f.get("selected")]}
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def seal(previous: str, when: str, name: str, png: bytes) -> str:
    """Ties a signature to what was signed: hash (or the first seal), time, name, image."""
    h = hashlib.sha256()
    for part in (previous, when, name):
        h.update(part.encode("utf-8") + b"\0")
    h.update(hashlib.sha256(png or b"").digest())
    return "sha256:" + h.hexdigest()


def verify(meta: dict, signature: bytes | None, countersignature: bytes | None) -> dict:
    """Recompute hash and seals: {"content": bool, "signature": bool|None, "countersignature": bool|None}."""
    c = meta.get("contract") or {}
    if not c.get("hash"):
        return {"content": None, "signature": None, "countersignature": None}
    out = {"content": content_hash(c) == c["hash"], "signature": None, "countersignature": None}
    if meta.get("signed_at"):
        out["signature"] = c.get("seal") == seal(c["hash"], str(meta["signed_at"]), c.get("signer", ""),
                                                  signature or b"")
    if c.get("countersigned_at"):
        out["countersignature"] = c.get("counter_seal") == seal(c.get("seal", ""), str(c["countersigned_at"]),
                                                                 c.get("countersigner", ""), countersignature or b"")
    return out


def ai_hint(source: str, target: str) -> str:
    """Text to copy for an LLM that translates or adapts the contract texts."""
    names = texts.factory("en").get("language_names") or {}
    src, dst = names.get(source, source), names.get(target, target)
    return f"""You are translating and adapting a data processing agreement (DPA) template.

CONTEXT
- The agreement is between the operator of an industrial plant (controller) and the provider of
  the software Helm and its remote service (processor). Helm is an on-site web app for issues,
  documents, a device dashboard and signed service reports; it syncs to a central "Lighthouse"
  of the provider. Optional services: OPC2Influx with an external InfluxDB for process data,
  IXON for remote access (VPN), hosting of the Lighthouse, email notifications.
- Purpose of the processing: support during commissioning and later incidents, monitoring of
  fault-free operation, notification of incidents and due tasks, documentation.
- The text is used in a two-column contract: each block of the {dst} version stands next to the
  same block of the leading version and must say the same thing, paragraph by paragraph.

TASK
- Translate the blocks from {src} into {dst}. Keep the structure: one block per id, the same
  numbered paragraphs (1), (2), ... and list items, so both columns line up.
- Keep these placeholders exactly as they are: {{provider.company}} {{provider.address}}
  {{provider.contact}} {{operator.company}} {{operator.address}} {{operator.contact}} {{site}}
  {{services}} {{prevailing}}.
- Do not change block ids, revision numbers or YAML keys; only titles and texts.

LEGAL ADAPTATION
- Use the legal terms of the target jurisdiction (GDPR wording as published in {dst}, e.g. the
  official terms for controller, processor, sub-processor, data subject).
- Check every article and section reference (Art. 28, 32-36, 33(3), 44 ff. GDPR) against the
  official {dst} version of the GDPR; adjust the citation style to local usage.
- Point out where national law adds requirements (e.g. national data protection acts, employee
  data / works council rules, video surveillance of workplaces, retention duties) and propose
  an additional block or wording for them, marked as a suggestion.
- Do not invent obligations; where unsure, add a short note "to be checked by counsel".

OUTPUT
- The translated blocks as YAML in the same form as the input (id, title, text), followed by a
  short list of legal notes and suggested changes for the target country.
"""


# ── Layout: rows of the two-column contract ─────────────────────────────────

def paragraphs(text: str) -> list[str]:
    """Paragraphs (separated by a blank line) with the source line breaks removed;
    list items ("- ...") stay on lines of their own."""
    import re
    out = []
    for par in re.split(r"\n\s*\n", text or ""):
        lines: list[str] = []
        for raw in par.splitlines():
            s = raw.strip()
            if not s:
                continue
            if not lines or s.startswith(("- ", "* ")):
                lines.append(s)
            else:
                lines[-1] += " " + s
        if lines:
            out.append("\n".join(lines))
    return out


def rows(c: dict) -> list[dict]:
    """[{"kind": "title"|"text", "cells": [text per language]}]: block by block and
    paragraph by paragraph, so both columns of a row start at the same height."""
    from itertools import zip_longest
    langs = c["languages"]
    per_lang = rendered(c)
    out = []
    for blocks in zip_longest(*(per_lang[lang] for lang in langs), fillvalue=("", "")):
        out.append({"kind": "title", "cells": [b[0] for b in blocks]})
        for cells in zip_longest(*(paragraphs(b[1]) for b in blocks), fillvalue=""):
            out.append({"kind": "text", "cells": list(cells)})
    return out
