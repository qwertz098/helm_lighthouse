"""Lighthouse: one page over all connected Helms - totals, a card per Helm, what
is due soon and what changed last. Read from the index only (no ZIP is opened)."""
from datetime import date, datetime, timedelta, timezone

from ..compat import MIN_HELM, RECOMMENDED_HELM, RELEASE_SENT_SINCE, older_than
from ..db import get_db
from ..templates import templates
from ..web import Request, Router

router = Router(prefix="/overview")

ONLINE_MINUTES = 15          # a Helm asks every few minutes (sync_interval_minutes)
OWN = ""                     # origin_site of issues made on the Lighthouse itself


def _ago(stamp: str | None, now: datetime) -> tuple[bool, str]:
    """(online, "5 min ago") for a last_seen time stamp."""
    if not stamp:
        return False, "never"
    try:
        seen = datetime.fromisoformat(stamp)
    except ValueError:
        return False, stamp
    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)
    minutes = max(0, int((now - seen).total_seconds() // 60))
    if minutes < 1:
        text = "just now"
    elif minutes < 60:
        text = f"{minutes} min ago"
    elif minutes < 48 * 60:
        text = f"{minutes // 60} h ago"
    else:
        text = f"{minutes // 1440} days ago"
    return minutes < ONLINE_MINUTES, text


async def collect(db, today: date, now: datetime) -> dict:
    day = today.isoformat()
    week = (today + timedelta(days=7)).isoformat()
    month_ago = (today - timedelta(days=30)).isoformat()

    async with db.execute("SELECT site_name, site_id, last_seen, read_only, release FROM sync_instances "
                          "WHERE revoked = 0 ORDER BY site_name") as cur:
        instances = [dict(r) for r in await cur.fetchall()]

    # one pass over the index, counted per site
    async with db.execute(
        """SELECT origin_site AS site,
                  SUM(status != 'closed')                                         AS open,
                  SUM(status != 'closed' AND COALESCE(due, '') != '' AND due < ?) AS overdue,
                  SUM(status != 'closed' AND priority = 'critical')               AS critical,
                  SUM(type = 'report' AND created >= ?)                           AS reports,
                  COUNT(*)                                                        AS total,
                  MAX(modified)                                                   AS last_change
           FROM issues GROUP BY origin_site""", (day, month_ago)) as cur:
        counts = {r["site"]: dict(r) for r in await cur.fetchall()}

    empty = {"open": 0, "overdue": 0, "critical": 0, "reports": 0, "total": 0, "last_change": None}
    names = {i["site_id"]: i["site_name"] for i in instances if i["site_id"]}
    sites = []
    for inst in instances:
        online, seen = _ago(inst["last_seen"], now)
        sites.append({"name": inst["site_name"], "id": inst["site_id"], "online": online, "seen": seen,
                      "connected": bool(inst["site_id"]), "read_only": bool(inst["read_only"]),
                      "release": inst["release"], "unsupported": older_than(inst["release"], MIN_HELM),
                      "update_recommended": older_than(inst["release"], RECOMMENDED_HELM),
                      # not connected yet: no site id, and '' would be the Lighthouse's own issues
                      **((counts.get(inst["site_id"]) if inst["site_id"] else None) or empty)})
    if OWN in counts:
        sites.append({"name": "Lighthouse", "id": OWN, "own": True, **counts[OWN]})
    for site_id, c in counts.items():        # issues of a Helm whose token was revoked
        if site_id != OWN and site_id not in names:
            sites.append({"name": site_id, "id": site_id, "former": True, **c})

    totals = {k: sum((c[k] or 0) for c in counts.values()) for k in ("open", "overdue", "critical", "reports")}
    totals["online"] = sum(1 for s in sites if s.get("online"))
    totals["helms"] = len(instances)

    def site_name(site_id: str) -> str:
        return "Lighthouse" if site_id == OWN else names.get(site_id, site_id)

    async with db.execute(
        """SELECT id, title, status, priority, type, due, origin_site FROM issues
           WHERE status != 'closed' AND COALESCE(due, '') != '' AND due <= ?
           ORDER BY due, CASE priority WHEN 'critical' THEN 0 WHEN 'high' THEN 1 ELSE 2 END
           LIMIT 25""", (week,)) as cur:
        due = [{**dict(r), "site_name": site_name(r["origin_site"])} for r in await cur.fetchall()]

    async with db.execute(
        """SELECT id, title, status, priority, type, modified, origin_site, signed_at FROM issues
           ORDER BY modified DESC LIMIT 15""") as cur:
        recent = [{**dict(r), "site_name": site_name(r["origin_site"])} for r in await cur.fetchall()]

    return {"sites": sites, "totals": totals, "due": due, "recent": recent, "today": day,
            "recommended_helm": RECOMMENDED_HELM, "release_sent_since": RELEASE_SENT_SINCE}


@router.get("")
async def overview(request: Request):
    data = await collect(await get_db(), date.today(), datetime.now(timezone.utc))
    return templates.TemplateResponse(request, "overview/overview.html", {"active": "overview", **data})
