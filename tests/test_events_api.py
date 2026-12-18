from __future__ import annotations

from collections import Counter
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
    second_run = _run_once()
    assert second_run == expected_second

    with psycopg.connect(test_db_url) as conn:
        docs = conn.execute(
            "SELECT company_id, document_id, current_revision, withdrawn, visibility, supplier_norm "
            "FROM documents ORDER BY company_id, document_id"
        ).fetchall()
        events_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]

    print(
        "\n[fixture_replay] fresh_counts=",
        dict(Counter((r["http_status"], r["status"]) for r in expected_fresh)),
        "second_counts=",
        dict(Counter((r["http_status"], r["status"]) for r in second_run)),
    )
    print("[fixture_replay] final_documents=", docs)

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
    feed_headers = _auth(db_tokens["alder_feed"])
    reader_headers = _auth(db_tokens["alder_finance"])
    counts: Counter[tuple[int, str]] = Counter()

    def _ask() -> dict[str, object]:
        resp = client.post(
            "/answers",
            json={"supplier": "Finch Metals", "question": "What are the payment terms?"},
            headers=reader_headers,
        )
        assert resp.status_code == 200
        return resp.json()

    # 1. upsert r1 -> applied, visible in answers
    r1 = client.post(
        "/events",
        json={
            "event_id": "evt-w-1",
            "document_id": "doc-restore",
            "revision": 1,
            "operation": "upsert",
            "supplier": "Finch Metals",
            "visibility": "operations",
            "excerpt": "Payment terms: net 30 days.",
        },
        headers=feed_headers,
    )
    counts[(r1.status_code, r1.json()["status"])] += 1
    assert r1.status_code == 200 and r1.json()["status"] == "applied"
    assert _ask()["status"] == "answered"
    assert _ask()["net_days"] == 30

    # 2. withdraw r3 -> applied, answers show insufficient_evidence
    r3 = client.post(
        "/events",
        json={
            "event_id": "evt-w-3",
            "document_id": "doc-restore",
            "revision": 3,
            "operation": "withdraw",
        },
        headers=feed_headers,
    )
    counts[(r3.status_code, r3.json()["status"])] += 1
    assert r3.status_code == 200 and r3.json()["status"] == "applied"
    assert _ask()["status"] == "insufficient_evidence"

    # 3. upsert r2 -> stale, answers still show insufficient_evidence
    r2 = client.post(
        "/events",
        json={
            "event_id": "evt-w-2",
            "document_id": "doc-restore",
            "revision": 2,
            "operation": "upsert",
            "supplier": "Finch Metals",
            "visibility": "operations",
            "excerpt": "Payment terms: net 60 days.",
        },
        headers=feed_headers,
    )
    counts[(r2.status_code, r2.json()["status"])] += 1
    assert r2.status_code == 200 and r2.json()["status"] == "stale"
    assert _ask()["status"] == "insufficient_evidence"

    # 4. upsert r4 -> applied and visible again
    r4 = client.post(
        "/events",
        json={
            "event_id": "evt-w-4",
            "document_id": "doc-restore",
            "revision": 4,
            "operation": "upsert",
            "supplier": "  Finch Metals ",
            "visibility": "finance",
            "excerpt": "Payment terms: net 45 days.",
        },
        headers=feed_headers,
    )
    counts[(r4.status_code, r4.json()["status"])] += 1
    assert r4.status_code == 200 and r4.json()["status"] == "applied"
    ans = _ask()
    assert ans["status"] == "answered"
    assert ans["net_days"] == 45

    with psycopg.connect(test_db_url) as conn:
        row = conn.execute(
            "SELECT current_revision, withdrawn, supplier, supplier_norm, visibility, excerpt "
            "FROM documents WHERE company_id = 'alder' AND document_id = 'doc-restore'"
        ).fetchone()
    print("\n[withdraw_then_stale] status_counts=", dict(counts), "final_doc=", row)
    assert row == (
        4,
        False,
        "  Finch Metals ",
        "finch metals",
        "finance",
        "Payment terms: net 45 days.",
    )


def test_retry_key_order_independent_and_event_id_conflict_409(
    client: TestClient, db_tokens: dict[str, str], test_db_url: str
) -> None:
    headers = _auth(db_tokens["alder_feed"])
    counts: Counter[tuple[int, str]] = Counter()

    def _fetch_doc() -> tuple[object, ...] | None:
        with psycopg.connect(test_db_url) as conn:
            return conn.execute(
                "SELECT current_revision, withdrawn, supplier, visibility, excerpt "
                "FROM documents WHERE company_id = 'alder' AND document_id = 'doc-ko'"
            ).fetchone()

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
    counts[(r1.status_code, r1.json()["status"])] += 1
    assert r1.status_code == 200 and r1.json()["status"] == "applied"
    snap_r1 = _fetch_doc()

    # Same event_id, keys reordered -> retry
    r2 = client.post(
        "/events",
        content=body2_reordered,
        headers={**headers, "Content-Type": "application/json"},
    )
    counts[(r2.status_code, r2.json()["status"])] += 1
    assert r2.status_code == 200
    assert r2.json() == {
        "status": "retry",
        "event_id": "evt-ko-1",
        "document_id": "doc-ko",
        "revision": 1,
        "original_status": "applied",
    }
    assert _fetch_doc() == snap_r1

    # Same event_id, changed excerpt -> 409 event_id_conflict, documents unchanged
    r3 = client.post(
        "/events",
        content=body3_conflict,
        headers={**headers, "Content-Type": "application/json"},
    )
    counts[(r3.status_code, r3.json()["status"])] += 1
    assert r3.status_code == 409 and r3.json()["status"] == "event_id_conflict"
    assert _fetch_doc() == snap_r1

    # New event_id, same doc/revision/business -> duplicate_revision
    r4 = client.post(
        "/events",
        json={
            "event_id": "evt-ko-2",
            "document_id": "doc-ko",
            "revision": 1,
            "operation": "upsert",
            "supplier": "Kite Bearings",
            "visibility": "operations",
            "excerpt": "Payment terms: net 30 days.",
        },
        headers=headers,
    )
    counts[(r4.status_code, r4.json()["status"])] += 1
    assert r4.status_code == 200 and r4.json()["status"] == "duplicate_revision"
    assert _fetch_doc() == snap_r1

    # New event_id, same doc/revision, different excerpt -> 409 revision_conflict
    r5 = client.post(
        "/events",
        json={
            "event_id": "evt-ko-3",
            "document_id": "doc-ko",
            "revision": 1,
            "operation": "upsert",
            "supplier": "Kite Bearings",
            "visibility": "operations",
            "excerpt": "Payment terms: net 99 days.",
        },
        headers=headers,
    )
    counts[(r5.status_code, r5.json()["status"])] += 1
    assert r5.status_code == 409 and r5.json()["status"] == "revision_conflict"
    assert _fetch_doc() == snap_r1

    # Advance to rev 3, record stale rev 2, then verify stale duplicate & stale 409 conflict
    r6 = client.post(
        "/events",
        json={
            "event_id": "evt-ko-4",
            "document_id": "doc-ko",
            "revision": 3,
            "operation": "upsert",
            "supplier": "Kite Bearings",
            "visibility": "operations",
            "excerpt": "Payment terms: net 45 days.",
        },
        headers=headers,
    )
    counts[(r6.status_code, r6.json()["status"])] += 1
    assert r6.status_code == 200 and r6.json()["status"] == "applied"
    snap_r3 = _fetch_doc()

    r7 = client.post(
        "/events",
        json={
            "event_id": "evt-ko-5",
            "document_id": "doc-ko",
            "revision": 2,
            "operation": "upsert",
            "supplier": "Kite Bearings",
            "visibility": "operations",
            "excerpt": "Payment terms: net 60 days.",
        },
        headers=headers,
    )
    counts[(r7.status_code, r7.json()["status"])] += 1
    assert r7.status_code == 200 and r7.json()["status"] == "stale"
    assert _fetch_doc() == snap_r3

    r8 = client.post(
        "/events",
        json={
            "event_id": "evt-ko-6",
            "document_id": "doc-ko",
            "revision": 2,
            "operation": "upsert",
            "supplier": "Kite Bearings",
            "visibility": "operations",
            "excerpt": "Payment terms: net 60 days.",
        },
        headers=headers,
    )
    counts[(r8.status_code, r8.json()["status"])] += 1
    assert r8.status_code == 200 and r8.json()["status"] == "duplicate_revision"
    assert _fetch_doc() == snap_r3

    # New event_id, stale rev 2, different excerpt -> 409 revision_conflict, documents unchanged
    r9 = client.post(
        "/events",
        json={
            "event_id": "evt-ko-7",
            "document_id": "doc-ko",
            "revision": 2,
            "operation": "upsert",
            "supplier": "Kite Bearings",
            "visibility": "operations",
            "excerpt": "Payment terms: net 61 days.",
        },
        headers=headers,
    )
    counts[(r9.status_code, r9.json()["status"])] += 1
    assert r9.status_code == 409 and r9.json()["status"] == "revision_conflict"
    assert _fetch_doc() == snap_r3

    print("\n[retries_and_conflicts] status_counts=", dict(counts), "final_doc=", snap_r3)


def test_malformed_input_leaves_existing_documents_unchanged(
    client: TestClient, db_tokens: dict[str, str], test_db_url: str
) -> None:
    headers = _auth(db_tokens["alder_feed"])
    valid = client.post(
        "/events",
        json={
            "event_id": "evt-keep-1",
            "document_id": "doc-keep",
            "revision": 1,
            "operation": "upsert",
            "supplier": "Kite Bearings",
            "visibility": "operations",
            "excerpt": "Payment terms: net 30 days.",
        },
        headers=headers,
    )
    assert valid.status_code == 200 and valid.json()["status"] == "applied"

    with psycopg.connect(test_db_url) as conn:
        before_docs = conn.execute(
            "SELECT company_id, document_id, current_revision, withdrawn, supplier, visibility, excerpt "
            "FROM documents ORDER BY company_id, document_id"
        ).fetchall()
        before_events_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]

    bad_requests = [
        ("invalid_json", b"{not-json", None),
        ("string_revision", None, {"event_id": "evt-bad-a", "document_id": "doc-keep", "revision": "2", "operation": "withdraw"}),
        ("extra_field", None, {"event_id": "evt-bad-b", "document_id": "doc-keep", "revision": 2, "operation": "withdraw", "company": "alder"}),
        ("withdraw_null_supplier", None, {"event_id": "evt-bad-c", "document_id": "doc-keep", "revision": 2, "operation": "withdraw", "supplier": None}),
        ("whitespace_supplier", None, {"event_id": "evt-bad-d", "document_id": "doc-keep", "revision": 2, "operation": "upsert", "supplier": "   ", "visibility": "operations", "excerpt": "Payment terms: net 99 days."}),
        ("oversized_body", json.dumps({"event_id": "evt-bad-e", "document_id": "doc-keep", "revision": 2, "operation": "upsert", "supplier": "Kite Bearings", "visibility": "operations", "excerpt": "x" * (MAX_EVENT_BODY_BYTES + 100)}).encode("utf-8"), None),
    ]
    http_counts: Counter[int] = Counter()
    for _, raw_content, json_body in bad_requests:
        if raw_content is not None:
            resp = client.post("/events", content=raw_content, headers={**headers, "Content-Type": "application/json"})
        else:
            resp = client.post("/events", json=json_body, headers=headers)
        assert 400 <= resp.status_code < 500
        http_counts[resp.status_code] += 1

    with psycopg.connect(test_db_url) as conn:
        after_docs = conn.execute(
            "SELECT company_id, document_id, current_revision, withdrawn, supplier, visibility, excerpt "
            "FROM documents ORDER BY company_id, document_id"
        ).fetchall()
        after_events_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]

    print("\n[malformed_unchanged] 4xx_counts=", dict(http_counts), "final_docs=", after_docs)
    assert after_docs == before_docs
    assert after_events_count == before_events_count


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
