from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import psycopg
import pytest

from app.events import MAX_EVENT_BODY_BYTES

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_events_requires_feed_auth(client: TestClient, db_tokens: dict[str, str]) -> None:
    payload = {
        "event_id": "evt-auth-1",
        "document_id": "doc-1",
        "revision": 1,
        "operation": "withdraw",
    }
    assert client.post("/events", json=payload).status_code == 401
    assert (
        client.post("/events", json=payload, headers=_auth("bad-token")).status_code
        == 401
    )
    assert (
        client.post(
            "/events", json=payload, headers=_auth(db_tokens["alder_operations"])
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/events", json=payload, headers=_auth(db_tokens["birch_finance"])
        ).status_code
        == 403
    )


def test_custom_validation_handler_hides_input_values(
    client: TestClient, db_tokens: dict[str, str], test_db_url: str
) -> None:
    secret_sentinel = "SENSITIVE_EXCERPT_VALUE_DO_NOT_ECHO"
    resp = client.post(
        "/events",
        json={
            "event_id": "evt-bad-1",
            "document_id": "doc-1",
            "revision": "3",
            "operation": "withdraw",
            "supplier": secret_sentinel,
        },
        headers=_auth(db_tokens["alder_feed"]),
    )
    assert resp.status_code == 422
    body = resp.json()
    assert body["error"] == "validation_error"
    assert secret_sentinel not in resp.text
    for detail in body["details"]:
        assert set(detail.keys()) == {"field", "message"}

    with psycopg.connect(test_db_url) as conn:
        count = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    assert count == 0


def test_body_size_cap_enforced_for_standard_and_chunked_requests(
    client: TestClient, db_tokens: dict[str, str], test_db_url: str
) -> None:
    oversized_excerpt = "x" * (MAX_EVENT_BODY_BYTES + 512)
    raw = json.dumps(
        {
            "event_id": "evt-big-1",
            "document_id": "doc-1",
            "revision": 1,
            "operation": "upsert",
            "supplier": "Kite Bearings",
            "visibility": "operations",
            "excerpt": oversized_excerpt,
        }
    ).encode("utf-8")

    resp_len = client.post(
        "/events",
        content=raw,
        headers={**_auth(db_tokens["alder_feed"]), "Content-Type": "application/json"},
    )
    assert resp_len.status_code == 413

    def _chunk_iter():
        step = 8192
        for idx in range(0, len(raw), step):
            yield raw[idx : idx + step]

    # Generator content forces Transfer-Encoding: chunked (no Content-Length header).
    resp_chunked = client.post(
        "/events",
        content=_chunk_iter(),
        headers={**_auth(db_tokens["alder_feed"]), "Content-Type": "application/json"},
    )
    assert resp_chunked.status_code == 413

    with psycopg.connect(test_db_url) as conn:
        count = conn.execute("SELECT count(*) FROM events").fetchone()[0]
    assert count == 0


def test_fixture_replay_fresh_and_second_run_and_final_state(
    client: TestClient, db_tokens: dict[str, str], test_db_url: str
) -> None:
    lines = (FIXTURES_DIR / "events.jsonl").read_text(encoding="utf-8").splitlines()
    expected_fresh = json.loads(
        (FIXTURES_DIR / "expected_replay_fresh.json").read_text(encoding="utf-8")
    )
    expected_second = json.loads(
        (FIXTURES_DIR / "expected_replay_second_run.json").read_text(encoding="utf-8")
    )

    def _run_once() -> list[dict[str, object]]:
        out: list[dict[str, object]] = []
        for idx, line in enumerate(lines, start=1):
            rec = json.loads(line)
            feed = rec["feed"]
            event = rec["event"]
            resp = client.post("/events", json=event, headers=_auth(db_tokens[feed]))
            body = resp.json()
            entry: dict[str, object] = {
                "line": idx,
                "feed": feed,
                "event_id": event["event_id"],
                "http_status": resp.status_code,
                "status": body["status"],
            }
            if "original_status" in body:
                entry["original_status"] = body["original_status"]
            out.append(entry)
        return out

    assert _run_once() == expected_fresh
    assert _run_once() == expected_second

    with psycopg.connect(test_db_url) as conn:
        docs = conn.execute(
            "SELECT company_id, document_id, current_revision, withdrawn, visibility, supplier_norm "
            "FROM documents ORDER BY company_id, document_id"
        ).fetchall()
        events_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]

    assert docs == [
        ("alder", "terms-01", 3, False, "finance", "kite bearings"),
        ("alder", "terms-02", 1, False, "operations", "kite bearings"),
        ("alder", "terms-03", 4, True, None, None),
        ("alder", "terms-04", 1, False, "operations", "cedar components"),
        ("alder", "terms-05", 2, False, "finance", "wren plastics"),
        ("birch", "terms-01", 1, False, "operations", "kite bearings"),
    ]
    # 12 lines: line 5 (evt-002 retry) and line 12 (evt-010 rolled-back 409) are not inserted.
    assert events_count == 10


def test_withdraw_followed_by_higher_upsert_restores_document(
    client: TestClient, db_tokens: dict[str, str], test_db_url: str
) -> None:
    headers = _auth(db_tokens["alder_feed"])
    r1 = client.post(
        "/events",
        json={
            "event_id": "evt-w-1",
            "document_id": "doc-restore",
            "revision": 5,
            "operation": "withdraw",
        },
        headers=headers,
    )
    assert r1.status_code == 200
    assert r1.json()["status"] == "applied"

    r2 = client.post(
        "/events",
        json={
            "event_id": "evt-w-2",
            "document_id": "doc-restore",
            "revision": 4,
            "operation": "upsert",
            "supplier": "Finch Metals",
            "visibility": "operations",
            "excerpt": "Payment terms: net 60 days.",
        },
        headers=headers,
    )
    assert r2.status_code == 200
    assert r2.json()["status"] == "stale"

    r3 = client.post(
        "/events",
        json={
            "event_id": "evt-w-3",
            "document_id": "doc-restore",
            "revision": 6,
            "operation": "upsert",
            "supplier": "  Finch Metals ",
            "visibility": "finance",
            "excerpt": "Payment terms: net 45 days.",
        },
        headers=headers,
    )
    assert r3.status_code == 200
    assert r3.json()["status"] == "applied"

    with psycopg.connect(test_db_url) as conn:
        row = conn.execute(
            "SELECT current_revision, withdrawn, supplier, supplier_norm, visibility, excerpt "
            "FROM documents WHERE company_id = 'alder' AND document_id = 'doc-restore'"
        ).fetchone()
    assert row == (
        6,
        False,
        "  Finch Metals ",
        "finch metals",
        "finance",
        "Payment terms: net 45 days.",
    )


def test_retry_key_order_independent_and_event_id_conflict_409(
    client: TestClient, db_tokens: dict[str, str]
) -> None:
    headers = _auth(db_tokens["alder_feed"])
    body1 = (
        '{"event_id":"evt-ko-1","document_id":"doc-ko","revision":1,'
        '"operation":"upsert","supplier":"Kite Bearings","visibility":"operations",'
        '"excerpt":"Payment terms: net 30 days."}'
    )
    body2_reordered = (
        '{"excerpt":"Payment terms: net 30 days.","visibility":"operations",'
        '"supplier":"Kite Bearings","operation":"upsert","revision":1,'
        '"document_id":"doc-ko","event_id":"evt-ko-1"}'
    )
    body3_conflict = (
        '{"event_id":"evt-ko-1","document_id":"doc-ko","revision":1,'
        '"operation":"upsert","supplier":"Kite Bearings","visibility":"operations",'
        '"excerpt":"Payment terms: net 99 days."}'
    )

    r1 = client.post(
        "/events",
        content=body1,
        headers={**headers, "Content-Type": "application/json"},
    )
    assert r1.status_code == 200
    assert r1.json() == {
        "status": "applied",
        "event_id": "evt-ko-1",
        "document_id": "doc-ko",
        "revision": 1,
    }

    r2 = client.post(
        "/events",
        content=body2_reordered,
        headers={**headers, "Content-Type": "application/json"},
    )
    assert r2.status_code == 200
    assert r2.json() == {
        "status": "retry",
        "event_id": "evt-ko-1",
        "document_id": "doc-ko",
        "revision": 1,
        "original_status": "applied",
    }

    r3 = client.post(
        "/events",
        content=body3_conflict,
        headers={**headers, "Content-Type": "application/json"},
    )
    assert r3.status_code == 409
    assert r3.json()["status"] == "event_id_conflict"


def test_db_error_returns_503_with_retry_after_and_allows_clean_retry(
    client: TestClient,
    db_tokens: dict[str, str],
    test_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import events as events_mod

    original_ingest = events_mod.ingest_event

    def _fail_once(*args, **kwargs):
        raise psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    monkeypatch.setattr(events_mod, "ingest_event", _fail_once)
    payload = {
        "event_id": "evt-db-err-1",
        "document_id": "doc-db-err",
        "revision": 1,
        "operation": "upsert",
        "supplier": "Kite Bearings",
        "visibility": "operations",
        "excerpt": "Payment terms: net 30 days.",
    }
    resp_err = client.post("/events", json=payload, headers=_auth(db_tokens["alder_feed"]))
    assert resp_err.status_code == 503
    assert resp_err.headers["Retry-After"] == "1"
    body_err = resp_err.json()
    assert body_err["status"] == "service_unavailable"
    assert body_err["request_id"]

    with psycopg.connect(test_db_url) as conn:
        count = conn.execute(
            "SELECT count(*) FROM events WHERE event_id = 'evt-db-err-1'"
        ).fetchone()[0]
    assert count == 0

    monkeypatch.setattr(events_mod, "ingest_event", original_ingest)
    resp_ok = client.post("/events", json=payload, headers=_auth(db_tokens["alder_feed"]))
    assert resp_ok.status_code == 200
    assert resp_ok.json()["status"] == "applied"
