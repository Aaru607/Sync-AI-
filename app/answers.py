from __future__ import annotations

import logging
import re
import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
import psycopg
from psycopg_pool import ConnectionPool, PoolClosed, PoolTimeout
from pydantic import BaseModel, ConfigDict, StrictStr, field_validator

from app.auth import AuthContext, require_roles
from app.events import normalize_supplier
from app.logging import log_event

SUPPORTED_QUESTION_NORM = "what are the payment terms?"
PAYMENT_TERM_RE = re.compile(r"^Payment terms: net ([1-9][0-9]*) days\.$")

ROLE_VISIBILITIES: dict[str, list[str]] = {
    "reader_operations": ["operations"],
    "reader_finance": ["operations", "finance"],
}


class AnswerRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    supplier: StrictStr
    question: StrictStr

    @field_validator("supplier")
    @classmethod
    def _validate_supplier(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("String must not contain NUL bytes")
        if not value.strip():
            raise ValueError("String must not be empty or whitespace-only")
        return value

    @field_validator("question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("String must not contain NUL bytes")
        return value


def extract_payment_terms(excerpt: str) -> list[tuple[int, str]]:
    """Extract (net_days, exact_line) pairs using explicit LF/CRLF splitting."""
    matches: list[tuple[int, str]] = []
    for raw_line in excerpt.split("\n"):
        line = raw_line[:-1] if raw_line.endswith("\r") else raw_line
        matched = PAYMENT_TERM_RE.fullmatch(line)
        if matched is not None:
            matches.append((int(matched.group(1)), line))
    return matches


def query_visible_documents(
    pool: ConnectionPool,
    company_id: str,
    supplier_norm: str,
    allowed_visibilities: list[str],
) -> list[tuple[str, int, str]]:
    """Query only the latest-revision documents table for visible, non-withdrawn rows."""
    with pool.connection() as conn:
        with conn.transaction():
            conn.execute("SET LOCAL statement_timeout = '10s'")
            rows = conn.execute(
                "SELECT document_id, current_revision, excerpt "
                "FROM documents "
                "WHERE company_id = %s "
                "  AND supplier_norm = %s "
                "  AND NOT withdrawn "
                "  AND visibility = ANY(%s)",
                (company_id, supplier_norm, allowed_visibilities),
            ).fetchall()
    return [(row[0], int(row[1]), row[2]) for row in rows]


def build_answer_response(
    supplier: str, rows: list[tuple[str, int, str]]
) -> dict[str, object]:
    citations: list[dict[str, object]] = []
    distinct_days: set[int] = set()

    for document_id, revision, excerpt in rows:
        for net_days, line in extract_payment_terms(excerpt):
            distinct_days.add(net_days)
            citations.append(
                {
                    "document_id": document_id,
                    "revision": revision,
                    "line": line,
                }
            )

    citations.sort(
        key=lambda c: (str(c["document_id"]), int(c["revision"]), str(c["line"]))
    )

    if not distinct_days:
        return {
            "status": "insufficient_evidence",
            "supplier": supplier,
            "net_days": None,
            "citations": [],
        }

    if len(distinct_days) == 1:
        return {
            "status": "answered",
            "supplier": supplier,
            "net_days": next(iter(distinct_days)),
            "citations": citations,
        }

    return {
        "status": "conflicting_evidence",
        "supplier": supplier,
        "net_days": None,
        "citations": citations,
    }


router = APIRouter()


@router.post("/answers")
def post_answers(
    request: Request,
    payload: AnswerRequest,
    auth: AuthContext = Depends(require_roles("reader_operations", "reader_finance")),
) -> JSONResponse:
    started = time.perf_counter()
    _, company_id, role = auth
    request_id = getattr(request.state, "request_id", "")

    if payload.question.strip().casefold() != SUPPORTED_QUESTION_NORM:
        latency_ms = (time.perf_counter() - started) * 1000.0
        log_event(
            "answers_unsupported_question",
            request_id=request_id,
            company_id=company_id,
            status="unsupported_question",
            http_status=400,
            latency_ms=latency_ms,
        )
        return JSONResponse(
            status_code=400,
            content={"error": "unsupported_question"},
        )

    allowed_visibilities = ROLE_VISIBILITIES[role]
    supplier_norm = normalize_supplier(payload.supplier)

    try:
        rows = query_visible_documents(
            request.app.state.pool,
            company_id,
            supplier_norm,
            allowed_visibilities,
        )
    except (psycopg.Error, PoolTimeout, PoolClosed):
        latency_ms = (time.perf_counter() - started) * 1000.0
        log_event(
            "answers_db_error",
            level=logging.ERROR,
            request_id=request_id,
            company_id=company_id,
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

    response_body = build_answer_response(payload.supplier, rows)
    latency_ms = (time.perf_counter() - started) * 1000.0
    log_event(
        "answers_processed",
        request_id=request_id,
        company_id=company_id,
        status=str(response_body["status"]),
        http_status=200,
        latency_ms=latency_ms,
    )
    return JSONResponse(status_code=200, content=response_body)
