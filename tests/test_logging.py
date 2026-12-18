from __future__ import annotations

import json
import logging

from fastapi.testclient import TestClient
import pytest

from app.logging import LOGGER_NAME, JsonFormatter


def test_logs_are_structured_and_never_contain_excerpts_tokens_or_auth_headers(
    client: TestClient,
    db_tokens: dict[str, str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)

    secret_excerpt_sentinel = "CONFIDENTIAL_EXCERPT_SENTINEL_98765"
    malformed_excerpt_sentinel = "MALFORMED_EXCERPT_SENTINEL_54321"
    fake_token = "FAKE_SECRET_TOKEN_112233"
    payment_line = "Payment terms: net 42 days."
    full_excerpt = f"{secret_excerpt_sentinel}\n{payment_line}"

    # 1. Valid event ingestion
    r_ok = client.post(
        "/events",
        json={
            "event_id": "evt-log-1",
            "document_id": "doc-log-1",
            "revision": 1,
            "operation": "upsert",
            "supplier": "Log Test Corp",
            "visibility": "operations",
            "excerpt": full_excerpt,
        },
        headers={"Authorization": f"Bearer {db_tokens['alder_feed']}"},
    )
    assert r_ok.status_code == 200

    # 2. Malformed event ingestion
    r_bad = client.post(
        "/events",
        json={
            "event_id": "evt-log-bad",
            "document_id": "doc-log-1",
            "revision": "not-an-int",
            "operation": "withdraw",
            "excerpt": malformed_excerpt_sentinel,
        },
        headers={"Authorization": f"Bearer {db_tokens['alder_feed']}"},
    )
    assert r_bad.status_code == 422

    # 3. Valid /answers query producing citations
    r_ans = client.post(
        "/answers",
        json={"supplier": "Log Test Corp", "question": "What are the payment terms?"},
        headers={"Authorization": f"Bearer {db_tokens['alder_operations']}"},
    )
    assert r_ans.status_code == 200
    assert r_ans.json()["status"] == "answered"
    assert r_ans.json()["net_days"] == 42

    # 4. Unauthorized request with a fake token
    r_unauth = client.post(
        "/events",
        json={
            "event_id": "evt-log-unauth",
            "document_id": "doc-log-1",
            "revision": 2,
            "operation": "withdraw",
        },
        headers={"Authorization": f"Bearer {fake_token}"},
    )
    assert r_unauth.status_code == 401

    synq_records = [r for r in caplog.records if r.name == LOGGER_NAME]
    assert len(synq_records) >= 2

    formatter = JsonFormatter()
    formatted_lines = [formatter.format(r) for r in synq_records]
    parsed_logs = [json.loads(line) for line in formatted_lines]

    ingest_logs = [p for p in parsed_logs if p["message"] == "events_processed"]
    assert len(ingest_logs) == 1
    assert ingest_logs[0]["company_id"] == "alder"
    assert ingest_logs[0]["event_id"] == "evt-log-1"
    assert ingest_logs[0]["document_id"] == "doc-log-1"
    assert ingest_logs[0]["status"] == "applied"
    assert ingest_logs[0]["request_id"]
    assert isinstance(ingest_logs[0]["latency_ms"], (int, float))

    answer_logs = [p for p in parsed_logs if p["message"] == "answers_processed"]
    assert len(answer_logs) == 1
    assert answer_logs[0]["company_id"] == "alder"
    assert answer_logs[0]["status"] == "answered"
    assert "citations" not in answer_logs[0]

    combined_logs = "\n".join(formatted_lines) + "\n" + caplog.text
    forbidden_substrings = [
        secret_excerpt_sentinel,
        malformed_excerpt_sentinel,
        payment_line,
        fake_token,
        "Bearer ",
        "Authorization",
        *db_tokens.values(),
    ]
    for secret in forbidden_substrings:
        assert secret not in combined_logs

    print("\n[log_capture] formatted_synq_logs=", formatted_lines)
