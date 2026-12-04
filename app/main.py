import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI

from .assets import CachedStaticFiles, CompressMiddleware
from .config import load_config, get_config
from .db import get_db, close_db
from .routers import issues, docs, settings
from .services.issue_index import sync_index
from .services.notifier import start_scheduler


@asynccontextmanager
async def lifespan(app: FastAPI):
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

    scheduler = None
    if not cfg.disable_notifications:
        scheduler = start_scheduler(get_db, get_config)

    yield

    sync_task.cancel()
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

app = FastAPI(title="Helm", lifespan=lifespan)
from .security import RequestGuard
# the middleware added last runs first: compression is outermost
app.add_middleware(RequestGuard)
app.add_middleware(CompressMiddleware)
app.mount("/static", CachedStaticFiles(directory="static"), name="static")
app.include_router(issues.router)
app.include_router(docs.router)
app.include_router(settings.router)

if not _is_lighthouse:
    from .routers import dashboard as _dashboard
    from .services.dashboard_store import DashboardBroken
    app.include_router(_dashboard.router)

    @app.exception_handler(DashboardBroken)
    async def _dashboard_broken(request, exc):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": str(exc)}, status_code=409)
else:
    from .routers import sync as _sync
    app.include_router(_sync.router)


@app.get("/")
async def root():
    from fastapi.responses import RedirectResponse
    try:
        cfg = get_config()
        if cfg.mode == "lighthouse":
            return RedirectResponse("/issues")
    except Exception:
        pass
    return RedirectResponse("/dashboard")

