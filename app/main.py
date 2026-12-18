from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import logging
from pathlib import Path
import re
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
import psycopg
from psycopg_pool import PoolClosed, PoolTimeout

from app.answers import router as answers_router
from app.config import load_settings
from app.db import create_pool
from app.events import EventValidationError, router as events_router
from app.logging import configure_logging, log_event

DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
MIGRATION_FILE_RE = re.compile(r"^(\d+)_.*\.sql$")


def highest_bundled_migration_version(migrations_dir: Path) -> int:
    versions: list[int] = []
    for path in migrations_dir.glob("*.sql"):
        match = MIGRATION_FILE_RE.match(path.name)
        if match:
            versions.append(int(match.group(1)))
    if not versions:
        raise RuntimeError("No bundled migration files found")
    return max(versions)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = load_settings()
    pool = create_pool(settings.database_url)
    pool.open()
    app.state.settings = settings
    app.state.pool = pool
    app.state.migrations_dir = DEFAULT_MIGRATIONS_DIR
    try:
        yield
    finally:
        pool.close()


app = FastAPI(title="Synq Procurement Service", lifespan=lifespan)


@app.middleware("http")
async def attach_request_id(request: Request, call_next):
    request_id = str(uuid.uuid4())
    request.state.request_id = request_id
    response = await call_next(request)
    response.headers["X-Request-Id"] = request_id
    return response


@app.exception_handler(EventValidationError)
def handle_event_validation_error(
    request: Request, exc: EventValidationError
) -> JSONResponse:
    return JSONResponse(
        status_code=422,
        content={"error": "validation_error", "details": exc.details},
    )


@app.exception_handler(RequestValidationError)
def handle_request_validation_error(
    request: Request, exc: RequestValidationError
) -> JSONResponse:
    details = [
        {
            "field": ".".join(str(part) for part in err["loc"]) if err.get("loc") else "body",
            "message": str(err.get("msg", "Invalid input")),
        }
        for err in exc.errors()
    ]
    return JSONResponse(
        status_code=422,
        content={"error": "validation_error", "details": details},
    )


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/readyz")
def readyz(request: Request) -> JSONResponse:
    started = time.perf_counter()
    request_id = getattr(request.state, "request_id", "")

    def _fail(failed_check: str) -> JSONResponse:
        latency_ms = (time.perf_counter() - started) * 1000.0
        log_event(
            "readyz_checked",
            level=logging.WARNING,
            request_id=request_id,
            status=f"not_ready:{failed_check}",
            http_status=503,
            latency_ms=latency_ms,
        )
        return JSONResponse(
            status_code=503,
            content={"status": "not_ready", "failed_check": failed_check},
        )

    migrations_dir = getattr(request.app.state, "migrations_dir", DEFAULT_MIGRATIONS_DIR)
    try:
        expected_version = highest_bundled_migration_version(migrations_dir)
    except OSError:
        return _fail("migrations_files")
    except RuntimeError:
        return _fail("migrations_files")

    try:
        with request.app.state.pool.connection(timeout=3.0) as conn:
            with conn.transaction():
                conn.execute("SET LOCAL statement_timeout = '3s'")
                conn.execute("SELECT 1").fetchone()
                try:
                    row = conn.execute(
                        "SELECT MAX(version) FROM schema_migrations"
                    ).fetchone()
                except psycopg.errors.UndefinedTable:
                    return _fail("schema_migrations")
    except (psycopg.Error, PoolTimeout, PoolClosed):
        return _fail("database_connectivity")

    applied_max = int(row[0]) if row is not None and row[0] is not None else None
    if applied_max != expected_version:
        return _fail("schema_migrations")

    latency_ms = (time.perf_counter() - started) * 1000.0
    log_event(
        "readyz_checked",
        request_id=request_id,
        status="ready",
        http_status=200,
        latency_ms=latency_ms,
    )
    return JSONResponse(status_code=200, content={"status": "ready"})


app.include_router(events_router)
app.include_router(answers_router)
