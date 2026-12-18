from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import logging
import time
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
import psycopg
from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    TypeAdapter,
    ValidationError,
    field_validator,
)

from app.auth import AuthContext, require_roles
from app.logging import log_event

MAX_EVENT_BODY_BYTES = 64 * 1024
MAX_BIGINT = (1 << 63) - 1


class EventValidationError(Exception):
    """Validation failure containing only field paths and messages (no raw input)."""

    def __init__(self, details: list[dict[str, str]]) -> None:
        super().__init__("validation_error")
        self.details = details


def _check_non_whitespace_no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("String must not contain NUL bytes")
    if not value.strip():
        raise ValueError("String must not be empty or whitespace-only")
    return value


def _check_non_empty_no_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("String must not contain NUL bytes")
    if len(value) == 0:
        raise ValueError("String must not be empty")
    return value


class _BaseEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    event_id: StrictStr
    document_id: StrictStr
    revision: StrictInt = Field(ge=1, le=MAX_BIGINT)

    @field_validator("event_id", "document_id")
    @classmethod
    def _validate_identifiers(cls, value: str) -> str:
        return _check_non_whitespace_no_nul(value)


class UpsertEvent(_BaseEvent):
    operation: Literal["upsert"]
    supplier: StrictStr
    visibility: Literal["operations", "finance"]
    excerpt: StrictStr

    @field_validator("supplier")
    @classmethod
    def _validate_supplier(cls, value: str) -> str:
        return _check_non_whitespace_no_nul(value)

    @field_validator("excerpt")
    @classmethod
    def _validate_excerpt(cls, value: str) -> str:
        return _check_non_empty_no_nul(value)


class WithdrawEvent(_BaseEvent):
    operation: Literal["withdraw"]


EventPayload = UpsertEvent | WithdrawEvent
_EVENT_ADAPTER: TypeAdapter[EventPayload] = TypeAdapter(
    Annotated[UpsertEvent | WithdrawEvent, Field(discriminator="operation")]
)


def format_pydantic_errors(exc: ValidationError) -> list[dict[str, str]]:
    details: list[dict[str, str]] = []
    for err in exc.errors():
        loc_parts = [
            str(part)
            for part in err["loc"]
            if part not in ("upsert", "withdraw")
        ]
        field_path = ".".join(loc_parts) if loc_parts else "body"
        details.append({"field": field_path, "message": err["msg"]})
    return details


def parse_event_json(raw_body: bytes) -> object:
    try:
        text = raw_body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise EventValidationError(
            [{"field": "body", "message": "Request body must be valid UTF-8"}]
        ) from exc

    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise EventValidationError(
            [{"field": "body", "message": f"Invalid JSON at position {exc.pos}"}]
        ) from exc


def validate_event_payload(data: object) -> EventPayload:
    if not isinstance(data, dict):
        raise EventValidationError(
            [{"field": "body", "message": "Input must be a JSON object"}]
        )
    try:
        return _EVENT_ADAPTER.validate_python(data)
    except ValidationError as exc:
        raise EventValidationError(format_pydantic_errors(exc)) from exc


def canonical_payload(event: EventPayload) -> str:
    return json.dumps(event.model_dump(), sort_keys=True, separators=(",", ":"))


def business_hash(event: EventPayload) -> str:
    if isinstance(event, UpsertEvent):
        business_fields: dict[str, object] = {
            "operation": event.operation,
            "supplier": event.supplier,
            "visibility": event.visibility,
            "excerpt": event.excerpt,
        }
    else:
        business_fields = {
            "operation": event.operation,
            "supplier": None,
            "visibility": None,
            "excerpt": None,
        }
    canonical = json.dumps(business_fields, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_supplier(supplier: str) -> str:
    return supplier.strip().casefold()


async def read_bounded_body(request: Request) -> bytes:
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared = int(content_length)
        except ValueError as exc:
            raise EventValidationError(
                [{"field": "content-length", "message": "Invalid Content-Length header"}]
            ) from exc
        if declared > MAX_EVENT_BODY_BYTES:
            raise HTTPException(status_code=413, detail="payload_too_large")

    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > MAX_EVENT_BODY_BYTES:
            raise HTTPException(status_code=413, detail="payload_too_large")
        chunks.append(chunk)
    return b"".join(chunks)


@dataclass(frozen=True)
class IngestOutcome:
    http_status: int
    body: dict[str, object]


class _RollbackWithOutcome(Exception):
    """Internal control-flow signal to roll back the transaction and return an outcome."""

    def __init__(self, outcome: IngestOutcome) -> None:
        super().__init__(outcome.body.get("status", "rollback"))
        self.outcome = outcome


def ingest_event(
    pool: ConnectionPool,
    company_id: str,
    event: EventPayload,
    payload_canon: str,
    biz_hash: str,
) -> IngestOutcome:
    """Execute the atomic /events ingestion transaction per DESIGN.md."""
    try:
        with pool.connection() as conn:
            with conn.transaction():
                # 0. Transaction-scoped timeouts only (never session-level SET; safe with PgBouncer).
                conn.execute("SET LOCAL lock_timeout = '5s'")
                conn.execute("SET LOCAL statement_timeout = '10s'")

                # 1. Serialize all writers for this (company_id, document_id) for this transaction.
                lock_key = f"{company_id}:{event.document_id}"
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (lock_key,),
                )

                # 2. Idempotency check on (company_id, event_id).
                inserted = conn.execute(
                    "INSERT INTO events "
                    "(company_id, event_id, document_id, revision, payload_canonical, status) "
                    "VALUES (%s, %s, %s, %s, %s, 'pending') "
                    "ON CONFLICT (company_id, event_id) DO NOTHING "
                    "RETURNING 1",
                    (
                        company_id,
                        event.event_id,
                        event.document_id,
                        event.revision,
                        payload_canon,
                    ),
                ).fetchone()

                if inserted is None:
                    existing = conn.execute(
                        "SELECT payload_canonical, status FROM events "
                        "WHERE company_id = %s AND event_id = %s",
                        (company_id, event.event_id),
                    ).fetchone()
                    if existing is None:
                        raise psycopg.OperationalError("Conflicting event row vanished")
                    existing_canon, original_status = existing
                    if existing_canon == payload_canon:
                        raise _RollbackWithOutcome(
                            IngestOutcome(
                                http_status=200,
                                body={
                                    "status": "retry",
                                    "event_id": event.event_id,
                                    "document_id": event.document_id,
                                    "revision": event.revision,
                                    "original_status": original_status,
                                },
                            )
                        )
                    raise _RollbackWithOutcome(
                        IngestOutcome(
                            http_status=409,
                            body={
                                "status": "event_id_conflict",
                                "event_id": event.event_id,
                                "document_id": event.document_id,
                                "revision": event.revision,
                            },
                        )
                    )

                # 3. Revision deduplication / conflict check across all seen revisions (even stale).
                rev_row = conn.execute(
                    "SELECT business_hash FROM document_revisions "
                    "WHERE company_id = %s AND document_id = %s AND revision = %s",
                    (company_id, event.document_id, event.revision),
                ).fetchone()

                if rev_row is not None:
                    if rev_row[0] == biz_hash:
                        # Short-circuit: duplicate_revision skips step 4 and jumps straight to step 5.
                        final_status = "duplicate_revision"
                    else:
                        raise _RollbackWithOutcome(
                            IngestOutcome(
                                http_status=409,
                                body={
                                    "status": "revision_conflict",
                                    "event_id": event.event_id,
                                    "document_id": event.document_id,
                                    "revision": event.revision,
                                },
                            )
                        )
                else:
                    if isinstance(event, UpsertEvent):
                        supplier_val: str | None = event.supplier
                        supplier_norm_val: str | None = normalize_supplier(event.supplier)
                        visibility_val: str | None = event.visibility
                        excerpt_val: str | None = event.excerpt
                    else:
                        supplier_val = None
                        supplier_norm_val = None
                        visibility_val = None
                        excerpt_val = None

                    conn.execute(
                        "INSERT INTO document_revisions "
                        "(company_id, document_id, revision, operation, supplier, visibility, "
                        "excerpt, business_hash, first_event_id) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (
                            company_id,
                            event.document_id,
                            event.revision,
                            event.operation,
                            supplier_val,
                            visibility_val,
                            excerpt_val,
                            biz_hash,
                            event.event_id,
                        ),
                    )

                    # 4. Update latest-revision document state (revision == current cannot reach here).
                    doc_row = conn.execute(
                        "SELECT current_revision FROM documents "
                        "WHERE company_id = %s AND document_id = %s",
                        (company_id, event.document_id),
                    ).fetchone()

                    if doc_row is None or event.revision > doc_row[0]:
                        withdrawn_val = not isinstance(event, UpsertEvent)
                        conn.execute(
                            "INSERT INTO documents "
                            "(company_id, document_id, current_revision, withdrawn, supplier, "
                            "supplier_norm, visibility, excerpt, updated_at) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, now()) "
                            "ON CONFLICT (company_id, document_id) DO UPDATE SET "
                            "current_revision = EXCLUDED.current_revision, "
                            "withdrawn = EXCLUDED.withdrawn, "
                            "supplier = EXCLUDED.supplier, "
                            "supplier_norm = EXCLUDED.supplier_norm, "
                            "visibility = EXCLUDED.visibility, "
                            "excerpt = EXCLUDED.excerpt, "
                            "updated_at = now()",
                            (
                                company_id,
                                event.document_id,
                                event.revision,
                                withdrawn_val,
                                supplier_val,
                                supplier_norm_val,
                                visibility_val,
                                excerpt_val,
                            ),
                        )
                        final_status = "applied"
                    else:
                        final_status = "stale"

                # 5. Record final outcome status on the events row, then COMMIT on context exit.
                conn.execute(
                    "UPDATE events SET status = %s WHERE company_id = %s AND event_id = %s",
                    (final_status, company_id, event.event_id),
                )

        return IngestOutcome(
            http_status=200,
            body={
                "status": final_status,
                "event_id": event.event_id,
                "document_id": event.document_id,
                "revision": event.revision,
            },
        )
    except _RollbackWithOutcome as signal:
        return signal.outcome


router = APIRouter()


@router.post("/events")
def post_events(
    request: Request,
    auth: AuthContext = Depends(require_roles("feed")),
    raw_body: bytes = Depends(read_bounded_body),
) -> JSONResponse:
    started = time.perf_counter()
    _, company_id, _ = auth
    raw_data = parse_event_json(raw_body)
    event = validate_event_payload(raw_data)
    payload_canon = canonical_payload(event)
    biz_hash = business_hash(event)

    request_id = getattr(request.state, "request_id", "")
    try:
        outcome = ingest_event(
            request.app.state.pool,
            company_id,
            event,
            payload_canon,
            biz_hash,
        )
    except (psycopg.Error, PoolTimeout, PoolClosed):
        latency_ms = (time.perf_counter() - started) * 1000.0
        log_event(
            "events_db_error",
            level=logging.ERROR,
            request_id=request_id,
            company_id=company_id,
            event_id=event.event_id,
            document_id=event.document_id,
            status="service_unavailable",
            http_status=503,
            latency_ms=latency_ms,
        )
        return JSONResponse(
            status_code=503,
            content={
                "status": "service_unavailable",
                "detail": "database_error",
                "request_id": request_id,
            },
            headers={"Retry-After": "1"},
        )

    latency_ms = (time.perf_counter() - started) * 1000.0
    log_event(
        "events_processed",
        request_id=request_id,
        company_id=company_id,
        event_id=event.event_id,
        document_id=event.document_id,
        status=str(outcome.body.get("status", "")),
        http_status=outcome.http_status,
        latency_ms=latency_ms,
    )
    return JSONResponse(status_code=outcome.http_status, content=outcome.body)
