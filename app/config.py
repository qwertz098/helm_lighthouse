import dataclasses
import os
import typing
from dataclasses import dataclass, field
from pathlib import Path

import yaml


def _coerce(tp, value):
    """`value` from YAML or the environment as the type a field declares."""
    origin = typing.get_origin(tp)
    if dataclasses.is_dataclass(tp):
        return value if isinstance(value, tp) else _from_dict(tp, value or {})
    if origin is list:
        (item,) = typing.get_args(tp)
        return [_coerce(item, v) for v in (value or [])]
    if origin is dict:
        _, item = typing.get_args(tp)
        return {str(k): _coerce(item, v) for k, v in (value or {}).items()}
    if tp is bool:
        return value.strip().lower() in ("1", "true", "yes", "on") if isinstance(value, str) else bool(value)
    if tp in (int, float, str, Path):
        return tp(value)
    return value


def _from_dict(cls, data: dict):
    """A settings object from a mapping: unknown keys are ignored, empty values
    (key without value in the YAML) keep the default."""
    if not isinstance(data, dict):
        raise ValueError(f"{cls.__name__}: expected a mapping, got {type(data).__name__}")
    hints = typing.get_type_hints(cls)
    known = {}
    for f in dataclasses.fields(cls):
        if data.get(f.name) is not None:
            try:
                known[f.name] = _coerce(hints[f.name], data[f.name])
            except (TypeError, ValueError, AttributeError) as e:
                raise ValueError(f"config: {f.name} has an invalid value ({data[f.name]!r}): {e}") from None
    return cls(**known)


@dataclass
class SmtpConfig:
    enabled: bool = False
    host: str = "mail.gmx.net"
    port: int = 587
    tls: bool = True
    username: str = ""
    password: str = ""
    from_address: str = ""
    to_addresses: list[str] = field(default_factory=list)


@dataclass
class BackupConfig:
    """Backups of all data as one ZIP in backup_dir (Settings › Backup)."""
    enabled: bool = False          # one every day at `hour`
    hour: int = 2
    keep: int = 7                  # automatic backups kept here (and per Helm on a Lighthouse)
    include_docs: bool = True      # the Files folder can be large
    to_lighthouse: bool = False    # Helm: send each automatic backup to the Lighthouse(s)
    # OPC2Influx: its configuration (GET /config/backup) goes into the backup and is
    # restored with it (POST /config/restore). Empty url: on the same host, port 8000
    opc2influx: bool = False
    opc2influx_url: str = ""


@dataclass
class DocsSyncConfig:
    """Helm: Files in the Helm's own folder on the Lighthouse (docs/Helms/<name>/)."""
    send: bool = False             # Helm -> Lighthouse
    receive: bool = False          # Lighthouse -> Helm (files copied into the folder there)


@dataclass
class NotificationsConfig:
    base_url: str = "http://localhost:8081"
    trigger_hour: int = 7          # hour of day (0-23) to send emails
    due_tomorrow: bool = True      # alert for issues due the next day
    digest_daily: bool = False
    digest_weekly: bool = False
    digest_monthly: bool = False
    digest_yearly: bool = False


@dataclass
class PartyConfig:
    """A party of the data processing agreement (Settings › Parties)."""
    company: str = ""
    address: str = ""          # several lines
    contact: str = ""          # person, e.g. "Jane Doe, plant manager"
    email: str = ""
    phone: str = ""


@dataclass
class LighthouseTarget:
    name: str = ""
    url: str = ""
    token: str = ""


@dataclass
class Config:
    site_name: str = "Helm"
    site_id: str = ""                         # stable UUID, auto-generated on first run
    mode: str = "helm"                       # "helm" | "lighthouse"
    lighthouses: list[LighthouseTarget] = field(default_factory=list) # Helm-side: connected Lighthouse instances
    # legacy single-lighthouse fields (migrated on load)
    lighthouse_url: str = ""
    lighthouse_token: str = ""
    disable_notifications: bool = False
    # Lighthouse sync in the background: retry failed pushes, pull changes (minutes)
    sync_interval_minutes: float = 5
    # Web UI basic auth (empty = disabled)
    admin_user: str = ""
    admin_password: str = ""
    # Access link for the web UI (empty = off): without the cookie handed out by
    # opening /?access=<token> once, every page answers 404. Not for /api/sync.
    access_token: str = ""
    # Largest accepted upload (document, attachment, synced issue) in MB
    max_upload_mb: int = 200
    # Largest backup accepted (restore upload, backup sent by a Helm) in MB
    max_backup_mb: int = 10000
    # Changing requests are only accepted from Helm's own pages (CSRF guard).
    # trusted_origins: further addresses under which Helm is reached, e.g. behind a
    # proxy that rewrites the Host header: ["https://helm.example.com"]
    csrf_check: bool = True
    trusted_origins: list[str] = field(default_factory=list)
    issues_dir: Path = Path("./data/issues")
    docs_dir: Path = Path("./data/docs")
    db_path: Path = Path("./data/Helm.db")
    dashboard_file: Path = Path("./data/dashboard.yaml")
    report_templates_file: Path = Path("./data/report_templates.yaml")
    # PlanQ plant documentation ("Anlagendoku"), uploaded under Settings; menu item PlanQ
    plantdoc_dir: Path = Path("./data/plantdoc")
    host: str = "0.0.0.0"
    port: int = 8080
    smtp: SmtpConfig = field(default_factory=SmtpConfig)
    notifications: NotificationsConfig = field(default_factory=NotificationsConfig)
    # group names per dashboard area (Settings › Device areas); missing areas use the defaults
    tile_areas: dict[str, list[str]] = field(default_factory=dict)
    # Parties of the data processing agreement: the provider of Helm/Lighthouse and the
    # remote service (processor), the operator of the plant (controller)
    provider: PartyConfig = field(default_factory=PartyConfig)
    operator: PartyConfig = field(default_factory=PartyConfig)
    # Helm: take parties, email settings and contract texts from the (first) Lighthouse
    settings_from_lighthouse: bool = False
    # what the Lighthouse set last time ("provider", "operator", "smtp", "contract_texts"):
    # shown read-only in the settings
    managed_by_lighthouse: list[str] = field(default_factory=list)
    backup: BackupConfig = field(default_factory=BackupConfig)
    docs_sync: DocsSyncConfig = field(default_factory=DocsSyncConfig)
    # where backups are kept; default: "backups" next to the database
    backup_dir: Path = Path("")


_config: Config | None = None

_DEFAULT_CONFIG = """\
# Helm configuration
# Edit this file and restart the app to apply changes.

issues_dir: /data/issues
docs_dir: /data/docs
db_path: /data/Helm.db
dashboard_file: /data/dashboard.yaml
report_templates_file: /data/report_templates.yaml
plantdoc_dir: /data/plantdoc
host: 0.0.0.0
port: 8080

smtp:
  enabled: false
  host: mail.gmx.net
  port: 587
  tls: true
  username: user@example.com
  # password can also be set via SMTP_PASSWORD environment variable
  password: ""
  from_address: user@example.com
  to_addresses:
    - recipient@example.com

notifications:
  base_url: http://localhost:8081   # address of this Helm in email links, e.g. http://192.168.1.20:8081
  trigger_hour: 7                   # hour of day to send emails (0-23)
  due_tomorrow: true                # alert for issues due the next day
  digest_daily: false
  digest_weekly: false
  digest_monthly: false
  digest_yearly: false
"""


def _resolve_data_path(p: Path, base: Path, legacy: Path | None = None) -> Path:
    """Anchor a relative path at `base`. Data still at its old place (relative to the
    working directory, i.e. inside the container) is moved there once."""
    p = Path(p)
    new = p if p.is_absolute() else base / p
    old = legacy if legacy is not None else (None if p.is_absolute() else Path.cwd() / p)
    # Only the old default place, ./data/... in the working directory, is moved. Any
    # other folder that happens to have the configured name (a checkout's own docs/
    # with "docs_dir: docs") is not ours to move.
    if old is not None and Path("data") not in Path(p).parents and legacy is None:
        old = None
    if old is not None and not new.exists() and old.exists() and old.resolve() != new.resolve():
        import shutil
        new.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(old), str(new))   # may cross filesystems (container -> volume)
    return new


_PATH_FIELDS = ("issues_dir", "docs_dir", "db_path", "dashboard_file", "report_templates_file", "plantdoc_dir",
                "backup_dir")


def load_config(path: str | None = None, keep_paths: bool = False) -> "Config":
    """Read config.yaml (plus environment overrides) into the singleton.

    keep_paths: reload while the app is running. The data paths of the running
    configuration stay in force — the database is open and the index points into
    the issue folder, so new paths only apply after a restart — and no data is
    moved or folders created.
    """
    global _config
    previous = _config if keep_paths else None

    # Docker: config path from env, fallback to local
    cfg_path = path or os.environ.get("APP_CONFIG", "config.yaml")

    if not Path(cfg_path).exists():
        # Auto-create default config (useful for first Docker run)
        Path(cfg_path).parent.mkdir(parents=True, exist_ok=True)
        Path(cfg_path).write_text(_DEFAULT_CONFIG, encoding="utf-8")

    with open(cfg_path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    # ── Environment variable overrides ──────────────────────────────────────
    env = os.environ

    # General
    if v := env.get("HELM_SITE_NAME"):   data["site_name"] = v
    if v := env.get("HELM_MODE"):        data["mode"] = v
    if v := env.get("HELM_ADMIN_USER"):  data["admin_user"] = v
    if v := env.get("HELM_ADMIN_PASSWORD"): data["admin_password"] = v
    if v := env.get("HELM_ACCESS_TOKEN"): data["access_token"] = v
    if v := env.get("HELM_DISABLE_NOTIFICATIONS"): data["disable_notifications"] = v.lower() in ("1", "true", "yes")

    # SMTP
    if v := env.get("SMTP_PASSWORD"):    data.setdefault("smtp", {})["password"] = v
    if v := env.get("SMTP_HOST"):        data.setdefault("smtp", {})["host"] = v
    if v := env.get("SMTP_PORT"):        data.setdefault("smtp", {})["port"] = int(v)
    if v := env.get("SMTP_TLS"):         data.setdefault("smtp", {})["tls"] = v.lower() in ("1", "true", "yes")
    if v := env.get("SMTP_USERNAME"):    data.setdefault("smtp", {})["username"] = v
    if v := env.get("SMTP_FROM"):        data.setdefault("smtp", {})["from_address"] = v
    if v := env.get("SMTP_TO"):          data.setdefault("smtp", {})["to_addresses"] = [a.strip() for a in v.split(",") if a.strip()]
    if v := env.get("SMTP_ENABLED"):     data.setdefault("smtp", {})["enabled"] = v.lower() in ("1", "true", "yes")

    # Lighthouses (JSON array or single-instance shorthand)
    # JSON: LIGHTHOUSES=[{"name":"x","url":"http://...","token":"abc"}]
    # Single: LIGHTHOUSE_URL + LIGHTHOUSE_TOKEN (+ optional LIGHTHOUSE_NAME)
    if v := env.get("LIGHTHOUSES"):
        import json as _json
        data["lighthouses"] = _json.loads(v)
    elif env.get("LIGHTHOUSE_URL"):
        data["lighthouses"] = [{
            "name": env.get("LIGHTHOUSE_NAME", "Lighthouse"),
            "url": env["LIGHTHOUSE_URL"],
            "token": env.get("LIGHTHOUSE_TOKEN", ""),
        }]

    # Migrate legacy single lighthouse_url (YAML) → lighthouses list
    if data.get("lighthouse_url") and not data.get("lighthouses"):
        data["lighthouses"] = [{"name": "Lighthouse", "url": data["lighthouse_url"], "token": data.get("lighthouse_token", "")}]

    new_config = _from_dict(Config, data)
    if previous is not None:
        for field in _PATH_FIELDS:
            setattr(new_config, field, getattr(previous, field))
        if not new_config.site_id:
            new_config.site_id = previous.site_id
        _config = new_config
        return _config
    _config = new_config

    # Relative paths are relative to the config file, not to the working directory:
    # in Docker the config lives on the /data volume while the cwd is /app, so
    # "./data/x" used to end up in the container and was lost when it was recreated.
    base = Path(cfg_path).resolve().parent
    for field in ("issues_dir", "docs_dir", "db_path", "dashboard_file"):
        setattr(_config, field, _resolve_data_path(getattr(_config, field), base))
    if "report_templates_file" in data:
        _config.report_templates_file = _resolve_data_path(_config.report_templates_file, base)
    else:
        # older configs lack the key; the templates belong next to the dashboard
        _config.report_templates_file = _resolve_data_path(
            _config.dashboard_file.parent / "report_templates.yaml", base,
            legacy=Path.cwd() / "data" / "report_templates.yaml")
    # older configs lack the key: the plant documentation sits next to the dashboard
    _config.plantdoc_dir = (_resolve_data_path(_config.plantdoc_dir, base) if "plantdoc_dir" in data
                            else _config.dashboard_file.parent / "plantdoc")

    _config.backup_dir = (_resolve_data_path(_config.backup_dir, base) if data.get("backup_dir")
                          else _config.db_path.parent / "backups")

    # Auto-generate site_id if missing and persist it back to config.yaml
    if not _config.site_id:
        import uuid as _uuid
        _config.site_id = str(_uuid.uuid4())
        cfg_file = Path(cfg_path)
        raw_text = cfg_file.read_text(encoding="utf-8")
        raw_text += f"\nsite_id: {_config.site_id}\n"
        cfg_file.write_text(raw_text, encoding="utf-8")

    for d in [_config.issues_dir, _config.docs_dir, _config.db_path.parent, _config.dashboard_file.parent]:
        Path(d).mkdir(parents=True, exist_ok=True)

    return _config


def config_path() -> Path:
    return Path(os.environ.get("APP_CONFIG", "config.yaml"))


def current_yaml() -> dict:
    """config.yaml as written (without the environment overrides)."""
    path = config_path()
    if path.exists():
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return {}


def save_yaml(data: dict) -> None:
    """Write config.yaml in one go and reload the settings; data paths only change
    with a restart (the database is open)."""
    path = config_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(yaml.dump(data, allow_unicode=True, sort_keys=False, default_flow_style=False), encoding="utf-8")
    os.replace(tmp, path)
    load_config(keep_paths=True)


def get_config() -> "Config":
    if _config is None:
        raise RuntimeError("Config not loaded")
    return _config

