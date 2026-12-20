from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.requests import Request

from app.config import settings
from app.logging_conf import configure_logging, get_logger
from app.metrics import PrometheusMiddleware
from app.routers import members, ingest, admin, health, exports

configure_logging()
logger = get_logger("app")


@asynccontextmanager
async def lifespan(app: FastAPI):
    run_startup_bootstrap()
    yield


def run_startup_bootstrap() -> None:
    # Applies pending Alembic migrations, then idempotently seeds the
    # default tenant/API key and ingests the bundled export files. Safe to
    # run on every boot (including Render cold starts and redeploys) because
    # every step here is itself idempotent. Disable via RUN_BOOTSTRAP_ON_STARTUP=false
    # (e.g. if migrations/ingestion are handled by a separate one-off job).
    if not settings.run_bootstrap_on_startup:
        return
    try:
        from alembic import command
        from alembic.config import Config
        import os

        backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        alembic_cfg = Config(os.path.join(backend_dir, "alembic.ini"))
        alembic_cfg.set_main_option("script_location", os.path.join(backend_dir, "alembic"))
        command.upgrade(alembic_cfg, "head")
    except Exception:
        logger.error("startup_migration_failed", exc_info=True)
        raise

    try:
        from app.bootstrap import main as bootstrap_main

        bootstrap_main()
    except Exception:
        # Do not crash the web process if bootstrap ingestion fails; the
        # service can still serve reads/health checks, and ingestion can be
        # retried via POST /v1/ingest.
        logger.error("startup_bootstrap_failed", exc_info=True)

    if settings.run_worker_inprocess:
        # Free-tier Render deployments get one web service and no separate
        # background-worker dyno, so POST /v1/ingest still needs something
        # to drain the RQ queue. Run it in-thread here; disable with
        # RUN_WORKER_INPROCESS=false when a dedicated `worker` process/service
        # (see docker-compose.yml) is available instead.
        from app.worker.queue import start_in_process_worker_thread

        start_in_process_worker_thread()


DEMO_API_DESCRIPTION = """
Tenant-scoped member data platform API for the Coastal Bend ACO export.

### 🔑 Demo tenant key (for this evaluation deployment only)

Every `/v1/members*`, `/v1/ingest`, and `/v1/outreach*` request requires an
`Authorization: Bearer <tenant-api-key>` header. For this demo deployment,
use:

```
Authorization: Bearer ftLf76nbrDVYQpHkGNTsuqA8X5CEOLo6
```

**This key is published here for demo/reviewer convenience only** — it is
not a secret in any real sense (rotate/remove it before treating this as a
production deployment). `/v1/admin/*` and this docs page itself require no
key at all in demo mode (see README "Demo-mode auth tradeoff").
""".strip()

app = FastAPI(
    title="Coastal Bend Member Data Platform",
    version="1.0.0",
    description=DEMO_API_DESCRIPTION,
    lifespan=lifespan,
)
app.add_middleware(PrometheusMiddleware)
# The admin SPA is deployed on a separate origin (split frontend/backend
# hosts on Render's free tier). All auth is via API keys in headers (no
# cookies), so allowing all origins doesn't weaken the real auth boundary.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(health.router)
app.include_router(members.router)
app.include_router(ingest.router)
app.include_router(admin.router)
app.include_router(exports.router)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    # Never leak PHI or raw internals in an error response; log an opaque
    # error reference instead (no request body, no path params logged).
    logger.error("unhandled_exception", path=request.url.path, error_type=type(exc).__name__)
    return JSONResponse(status_code=500, content={"error": "internal_error"})


@app.get("/")
def root():
    return {"service": "healthcare-member-data-platform", "status": "ok"}
