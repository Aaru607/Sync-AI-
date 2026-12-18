from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from typing import Any

LOGGER_NAME = "synq.app"

ALLOWED_LOG_FIELDS = (
    "request_id",
    "company_id",
    "event_id",
    "document_id",
    "status",
    "http_status",
    "latency_ms",
)


class JsonFormatter(logging.Formatter):
    """Structured JSON formatter that strictly emits allowlisted metadata only."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for field in ALLOWED_LOG_FIELDS:
            value = getattr(record, field, None)
            if value is not None:
                payload[field] = value
        return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def configure_logging() -> logging.Logger:
    logger = logging.getLogger(LOGGER_NAME)
    logger.setLevel(logging.INFO)
    if not any(isinstance(getattr(h, "formatter", None), JsonFormatter) for h in logger.handlers):
        handler = logging.StreamHandler()
        handler.setFormatter(JsonFormatter())
        logger.addHandler(handler)
    return logger


def log_event(
    message: str,
    *,
    level: int = logging.INFO,
    request_id: str | None = None,
    company_id: str | None = None,
    event_id: str | None = None,
    document_id: str | None = None,
    status: str | None = None,
    http_status: int | None = None,
    latency_ms: float | None = None,
) -> None:
    extra: dict[str, Any] = {
        "request_id": request_id,
        "company_id": company_id,
        "event_id": event_id,
        "document_id": document_id,
        "status": status,
        "http_status": http_status,
        "latency_ms": round(latency_ms, 3) if latency_ms is not None else None,
    }
    logging.getLogger(LOGGER_NAME).log(level, message, extra=extra)
