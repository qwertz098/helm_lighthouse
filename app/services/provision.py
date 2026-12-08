"""Settings a Lighthouse hands to its Helms: the parties of the data processing
agreement, optionally the email settings, and the contract texts.

On the Lighthouse they are kept per Helm (sync_instances.provision, JSON); the
provider is the Lighthouse's own. A Helm with `settings_from_lighthouse` asks for
them every sync round (GET /api/sync/provision) and writes what it gets into its
config.yaml - only when something changed, so the file is not rewritten each time.
"""
import dataclasses
import json
import logging

log = logging.getLogger(__name__)

PARTY_FIELDS = ("company", "address", "contact", "email", "phone")
SMTP_FIELDS = ("enabled", "host", "port", "tls", "username", "password", "from_address", "to_addresses")


def party(data) -> dict:
    """A party as a plain dict with exactly the known fields."""
    if dataclasses.is_dataclass(data):
        data = dataclasses.asdict(data)
    data = data if isinstance(data, dict) else {}
    return {k: str(data.get(k) or "") for k in PARTY_FIELDS}


def smtp(data) -> dict:
    if dataclasses.is_dataclass(data):
        data = dataclasses.asdict(data)
    data = data if isinstance(data, dict) else {}
    to = data.get("to_addresses") or []
    if isinstance(to, str):
        to = [a.strip() for a in to.replace(",", "\n").splitlines() if a.strip()]
    try:
        port = int(data.get("port") or 587)
    except (TypeError, ValueError):
        port = 587
    return {"enabled": bool(data.get("enabled")), "host": str(data.get("host") or ""), "port": port,
            "tls": bool(data.get("tls", True)), "username": str(data.get("username") or ""),
            "password": str(data.get("password") or ""), "from_address": str(data.get("from_address") or ""),
            "to_addresses": [str(a) for a in to]}


# ── Lighthouse side ───────────────────────────────────────────────────────────

def load_instance(raw: str | None) -> dict:
    """The stored provision of one Helm: {"operator": {...}, "smtp": {...} | None}."""
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        data = {}
    return {"operator": party(data.get("operator")),
            "smtp": smtp(data["smtp"]) if isinstance(data.get("smtp"), dict) else None}


def payload(cfg, instance_raw: str | None) -> dict:
    """What a Helm gets: our provider, its operator, its email settings if set here,
    and the contract texts as they are here."""
    from . import contract_texts
    inst = load_instance(instance_raw)
    out = {"provider": party(cfg.provider), "operator": inst["operator"],
           "contract_texts": contract_texts.own_texts(cfg)}
    if inst["smtp"] is not None:
        out["smtp"] = inst["smtp"]
    return out


# ── Helm side ─────────────────────────────────────────────────────────────────

def apply(data: dict) -> bool:
    """Write what the Lighthouse sent into config.yaml (and the contract texts into
    their file). Returns True if anything changed."""
    from ..config import current_yaml, get_config, save_yaml
    from . import contract_texts
    if not isinstance(data, dict):
        return False
    yml = current_yaml()
    changed = False
    managed = [k for k in ("provider", "operator", "smtp", "contract_texts") if isinstance(data.get(k), dict)]
    if list(yml.get("managed_by_lighthouse") or []) != managed:
        yml["managed_by_lighthouse"] = managed
        changed = True
    for key in ("provider", "operator"):
        if isinstance(data.get(key), dict):
            new = party(data[key])
            if party(yml.get(key)) != new:
                yml[key] = new
                changed = True
    if isinstance(data.get("smtp"), dict):
        new = smtp(data["smtp"])
        if smtp(yml.get("smtp")) != new:
            yml["smtp"] = new
            changed = True
    if changed:
        save_yaml(yml)
    if isinstance(data.get("contract_texts"), dict):
        changed |= contract_texts.replace_own_texts(get_config(), data["contract_texts"])
    return changed


async def pull(cfg) -> None:
    """Helm: fetch the settings from the first Lighthouse and apply them."""
    from .lighthouse_client import _headers, _targets
    targets = _targets(cfg)
    if not cfg.settings_from_lighthouse or not targets:
        return
    target = targets[0]
    try:
        import httpx
        async with httpx.AsyncClient(timeout=15) as client:
            resp = await client.get(target.url.rstrip("/") + "/api/sync/provision",
                                    params={"site": cfg.site_id}, headers=_headers(target))
        if resp.status_code != 200:
            log.warning("Lighthouse '%s': settings not available (HTTP %s)", target.name or target.url,
                        resp.status_code)
            return
        if apply(resp.json()):
            log.info("Settings taken from Lighthouse '%s'", target.name or target.url)
    except Exception as e:
        log.warning("Lighthouse '%s': taking the settings failed: %s", target.name or target.url, e)
