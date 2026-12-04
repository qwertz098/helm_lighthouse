"""
Email notifications:
- Due-tomorrow alert  (daily at 07:00)
- Digest              (daily / weekly / monthly / yearly)

Configured in config.yaml under the smtp + notifications keys.
"""
import asyncio
import base64
import json
import logging
import re
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

from html import escape


from .fsutil import atomic_write_text
from .issue_store import read_issue
from .markdown_render import render_markdown

log = logging.getLogger(__name__)


# ── Send helper ───────────────────────────────────────────────────────────────

async def _send(cfg, subject: str, body_html: str) -> None:
    smtp = cfg.smtp
    if not smtp.enabled or not smtp.to_addresses:
        return

    # mail modules are loaded with the first mail (about 2 MB): most installations never send any
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    import aiosmtplib

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = smtp.from_address
    msg["To"] = ", ".join(smtp.to_addresses)
    msg.attach(MIMEText(body_html, "html", "utf-8"))

    try:
        await aiosmtplib.send(
            msg,
            hostname=smtp.host,
            port=smtp.port,
            username=smtp.username,
            password=smtp.password,
            start_tls=smtp.tls,
        )
        log.info("Email sent: %s", subject)
    except Exception as e:
        log.error("Email failed: %s", e)


# ── Issue queries ─────────────────────────────────────────────────────────────

async def _get_due_tomorrow(db) -> list[dict]:
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    cursor = await db.execute(
        "SELECT id, title, status, priority, due FROM issues WHERE due = ? AND status != 'closed'",
        (tomorrow,),
    )
    rows = await cursor.fetchall()
    return [dict(r) for r in rows]


async def _get_open_issues(db, since: date | None = None) -> list[dict]:
    if since:
        cursor = await db.execute(
            "SELECT id, title, status, priority, due FROM issues WHERE status != 'closed' AND modified >= ?",
            (since.isoformat(),),
        )
    else:
        cursor = await db.execute(
            "SELECT id, title, status, priority, due FROM issues WHERE status != 'closed'"
        )
    rows = await cursor.fetchall()
    return [dict(r) for r in rows]


# ── Email builders ────────────────────────────────────────────────────────────

_PRIORITY_COLOR = {"critical": "#dc2626", "high": "#ea580c", "medium": "#d97706", "low": "#16a34a"}

_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
         "gif": "image/gif", "webp": "image/webp", "svg": "image/svg+xml"}

def _embed_images(html: str, zip_path) -> str:
    """Replace /issues/.../images/filename src with inline base64 data URIs."""
    def replacer(m):
        filename = m.group(1)
        ext = Path(filename).suffix.lstrip(".").lower()
        mime = _MIME.get(ext, "image/png")
        try:
            with zipfile.ZipFile(zip_path) as zf:
                data = zf.read(f"images/{filename}")
            b64 = base64.b64encode(data).decode()
            return f'src="data:{mime};base64,{b64}"'
        except Exception:
            return m.group(0)
    return re.sub(r'src="[^"]*?/images/([^"]+)"', replacer, html)


def _render_body(zip_path, base_url: str) -> str:
    try:
        _, body = read_issue(zip_path)
        if not body.strip():
            return ""
        html = render_markdown(body)
        html = _embed_images(html, zip_path)
        return html
    except Exception:
        return ""


def _issue_block(issue: dict, zip_path, base_url: str) -> str:
    color = _PRIORITY_COLOR.get(issue["priority"], "#64748b")
    due = f'<span style="color:#dc2626;font-size:12px">Due: {escape(str(issue["due"]))}</span>' if issue.get("due") else ""
    body_html = _render_body(zip_path, base_url)
    body_section = (
        f'<div style="margin:10px 0 0 0;padding:12px;background:#f8fafc;border-radius:6px;'
        f'font-size:13px;color:#374151;border-left:3px solid #e2e8f0">{body_html}</div>'
        if body_html else ""
    )
    return f"""
<div style="margin-bottom:24px;padding:16px;border:1px solid #e2e8f0;border-radius:8px;background:#fff">
  <div style="display:flex;align-items:center;gap:8px;margin-bottom:4px">
    <a href="{escape(base_url)}/issues/{escape(str(issue['id']))}"
       style="color:#2563eb;text-decoration:none;font-weight:600;font-size:15px">
      {escape(issue['title'] or '(no title)')}
    </a>
    <span style="padding:2px 6px;border-radius:4px;background:{color};color:#fff;font-size:11px">
      {escape(str(issue['priority']))}
    </span>
    {due}
  </div>
  {body_section}
</div>"""


def _build_email(title: str, intro: str, issues: list[dict], zip_dir, base_url: str, site_name: str = "Helm") -> str:
    from pathlib import Path
    blocks = ""
    for issue in issues:
        zip_path = Path(zip_dir) / f"issue-{issue['id']}.zip"
        blocks += _issue_block(issue, zip_path, base_url)
    return f"""
<html><body style="font-family:system-ui,sans-serif;color:#1e293b;max-width:640px;margin:0 auto;padding:24px">
<h2 style="color:#2563eb;margin-bottom:4px">☸ {escape(site_name)} — {escape(title)}</h2>
<p style="color:#64748b;margin-top:0">{escape(intro)}</p>
{blocks}
<p style="margin-top:24px;font-size:12px;color:#94a3b8">
  <a href="{escape(base_url)}/issues" style="color:#2563eb">Open {escape(site_name)}</a>
</p>
</body></html>"""


# ── Scheduled checks ──────────────────────────────────────────────────────────

async def check_due_tomorrow(db, cfg) -> None:
    issues = await _get_due_tomorrow(db)
    if not issues:
        return
    base_url = cfg.notifications.base_url
    site = cfg.site_name
    html = _build_email(
        "Issues due tomorrow",
        f"{len(issues)} issue(s) are due tomorrow ({(date.today() + timedelta(days=1)).isoformat()}):",
        issues, cfg.issues_dir, base_url, site,
    )
    await _send(cfg, f"[{site}] {len(issues)} issue(s) due tomorrow", html)


async def send_digest(db, cfg, period: str) -> None:
    """period: daily | weekly | monthly | yearly"""
    since_map = {"daily": 1, "weekly": 7, "monthly": 30, "yearly": 365}
    days = since_map.get(period, 1)
    since = date.today() - timedelta(days=days)
    issues = await _get_open_issues(db, since=since)
    if not issues:
        return
    base_url = cfg.notifications.base_url
    site = cfg.site_name
    label = {"daily": "Daily", "weekly": "Weekly", "monthly": "Monthly", "yearly": "Yearly"}[period]
    html = _build_email(
        f"{label} Digest",
        f"{len(issues)} open issue(s) updated in the last {days} day(s):",
        issues, cfg.issues_dir, base_url, site,
    )
    await _send(cfg, f"[{site}] {label} digest — {len(issues)} open issue(s)", html)


# ── Background scheduler ──────────────────────────────────────────────────────

def _state_file(cfg) -> Path:
    return Path(cfg.db_path).parent / ".notifier_state.json"


def _load_last_run(cfg) -> dict[str, str]:
    """Day (ISO date) each job last ran. Kept on disk so a restart during the
    trigger hour does not send the same mails again."""
    try:
        data = json.loads(_state_file(cfg).read_text(encoding="utf-8"))
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception:
        return {}


def _due_jobs(notif, now: datetime, last_run: dict[str, str]) -> list[str]:
    """Jobs to run now: "due" and/or "digest_<period>"."""
    if now.hour != notif.trigger_hour:
        return []
    today = now.date()
    candidates = [
        ("due", notif.due_tomorrow),
        ("digest_daily", notif.digest_daily),
        ("digest_weekly", notif.digest_weekly and now.weekday() == 0),
        ("digest_monthly", notif.digest_monthly and today.day == 1),
        ("digest_yearly", notif.digest_yearly and today.month == 1 and today.day == 1),
    ]
    return [job for job, wanted in candidates if wanted and last_run.get(job) != today.isoformat()]


async def _scheduler_loop(get_db_fn, get_cfg_fn) -> None:
    """Runs forever, waking every minute to check if any job is due."""
    log.info("Notification scheduler started")
    last_run: dict[str, str] | None = None

    while True:
        # One failing round (database busy, a broken issue file, ...) must not end
        # the scheduler for good: log it and try again next minute.
        try:
            cfg = get_cfg_fn()
            if cfg.smtp.enabled:
                if last_run is None:
                    last_run = _load_last_run(cfg)
                now = datetime.now()
                for job in _due_jobs(cfg.notifications, now, last_run):
                    last_run[job] = now.date().isoformat()
                    try:
                        atomic_write_text(_state_file(cfg), json.dumps(last_run))
                    except OSError as e:
                        log.warning("Could not save notifier state: %s", e)
                    db = await get_db_fn()
                    if job == "due":
                        await check_due_tomorrow(db, cfg)
                    else:
                        await send_digest(db, cfg, job.removeprefix("digest_"))
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Notification scheduler: round failed")

        await asyncio.sleep(60)


def start_scheduler(get_db_fn, get_cfg_fn) -> asyncio.Task:
    return asyncio.create_task(_scheduler_loop(get_db_fn, get_cfg_fn))

