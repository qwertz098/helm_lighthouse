import asyncio
from contextlib import asynccontextmanager

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse, RedirectResponse
from starlette.routing import Mount

from .assets import CachedStaticFiles, CompressMiddleware
from .config import load_config, get_config
from .db import get_db, close_db
from .routers import backup, contract, issues, docs, plantdoc, settings
from .services.issue_index import sync_index
from .services.notifier import start_scheduler


@asynccontextmanager
async def lifespan(app: Starlette):
    cfg = load_config()
    db = await get_db()
    await sync_index(db, cfg.issues_dir)

    # Files are read in worker threads. The default of 40 is far more than a small
    # device serves at once, and every thread that has run keeps its memory.
    import anyio.to_thread
    anyio.to_thread.current_default_thread_limiter().total_tokens = 8

    # Lighthouse sync runs in the background (first round right away), so an
    # unreachable Lighthouse does not hold up the start. The loop reads the config
    # each round: Lighthouses added in the settings are picked up without a restart.
    from .services.lighthouse_client import sync_loop
    sync_task = asyncio.create_task(sync_loop(get_config, get_db))

    from .services.backup import backup_loop
    backup_task = asyncio.create_task(backup_loop(get_config))

    scheduler = None
    if not cfg.disable_notifications:
        scheduler = start_scheduler(get_db, get_config)

    yield

    sync_task.cancel()
    backup_task.cancel()
    if scheduler:
        scheduler.cancel()
    await close_db()


import os as _os
_cfg_path = _os.environ.get("APP_CONFIG", "config.yaml")
try:
    import yaml as _yaml
    from pathlib import Path as _Path
    _raw = _yaml.safe_load(_Path(_cfg_path).read_text(encoding="utf-8")) if _Path(_cfg_path).exists() else {}
except Exception:
    _raw = {}

# Must mirror load_config(): the HELM_MODE env var overrides the file
_is_lighthouse = (_os.environ.get("HELM_MODE") or (_raw or {}).get("mode")) == "lighthouse"

from .security import RequestGuard
from .web import HTTPException, Router, error_response

root_router = Router()


@root_router.get("/")
async def root():
    return RedirectResponse("/overview" if _is_lighthouse else "/dashboard")


routes = [Mount("/static", CachedStaticFiles(directory="static"), name="static"),
          *root_router.routes, *issues.router.routes, *docs.router.routes, *plantdoc.router.routes,
          *settings.router.routes, *contract.router.routes, *backup.router.routes]
exception_handlers = {HTTPException: error_response}

if not _is_lighthouse:
    from .routers import dashboard as _dashboard
    from .services.dashboard_store import DashboardBroken
    routes += _dashboard.router.routes

    async def _dashboard_broken(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=409)
    exception_handlers[DashboardBroken] = _dashboard_broken
else:
    from .routers import overview as _overview, sync as _sync
    routes += _sync.router.routes + _overview.router.routes

# the first middleware is the outermost: compression, then size / login / origin
app = Starlette(routes=routes, lifespan=lifespan, exception_handlers=exception_handlers,
                middleware=[Middleware(CompressMiddleware), Middleware(RequestGuard)])
