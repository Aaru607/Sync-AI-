from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.answers import extract_payment_terms

FIXTURES_DIR = Path(__file__).resolve().parent.parent / "fixtures"
QUESTION = "What are the payment terms?"


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def replayed_client(client: TestClient, db_tokens: dict[str, str]) -> TestClient:
    lines = (FIXTURES_DIR / "events.jsonl").read_text(encoding="utf-8").splitlines()
    for line in lines:
        if not line.strip():
            continue
        rec = json.loads(line)
        client.post(
            "/events",
            json=rec["event"],
            headers=_auth(db_tokens[rec["feed"]]),
        )
    return client


def test_alder_operations_kite_bearings_answers_30_without_fallback(
    replayed_client: TestClient, db_tokens: dict[str, str]
) -> None:
    resp = replayed_client.post(
        "/answers",
        json={"supplier": "Kite Bearings", "question": QUESTION},
        headers=_auth(db_tokens["alder_operations"]),
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "answered",
        "supplier": "Kite Bearings",
        "net_days": 30,
        "citations": [
            {
                "document_id": "terms-02",
                "revision": 1,
                "line": "Payment terms: net 30 days.",
            }
        ],
    }


def test_alder_finance_kite_bearings_conflicting_evidence(
    replayed_client: TestClient, db_tokens: dict[str, str]
) -> None:
    resp = replayed_client.post(
        "/answers",
        json={"supplier": "Kite Bearings", "question": QUESTION},
        headers=_auth(db_tokens["alder_finance"]),
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "conflicting_evidence",
        "supplier": "Kite Bearings",
        "net_days": None,
        "citations": [
            {
                "document_id": "terms-01",
                "revision": 3,
                "line": "Payment terms: net 45 days.",
            },
            {
                "document_id": "terms-02",
                "revision": 1,
                "line": "Payment terms: net 30 days.",
            },
        ],
    }


@pytest.mark.parametrize("reader_label", ["birch_operations", "birch_finance"])
def test_birch_readers_kite_bearings_answered_90(
    replayed_client: TestClient, db_tokens: dict[str, str], reader_label: str
) -> None:
    resp = replayed_client.post(
        "/answers",
        json={"supplier": "Kite Bearings", "question": QUESTION},
        headers=_auth(db_tokens[reader_label]),
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "answered",
        "supplier": "Kite Bearings",
        "net_days": 90,
        "citations": [
            {
                "document_id": "terms-01",
                "revision": 1,
                "line": "Payment terms: net 90 days.",
            }
        ],
    }


@pytest.mark.parametrize("supplier", ["Finch Metals", "Cedar Components"])
@pytest.mark.parametrize("reader_label", ["alder_operations", "alder_finance"])
def test_withdrawn_and_decoy_suppliers_return_insufficient_evidence(
    replayed_client: TestClient,
    db_tokens: dict[str, str],
    reader_label: str,
    supplier: str,
) -> None:
    resp = replayed_client.post(
        "/answers",
        json={"supplier": supplier, "question": QUESTION},
        headers=_auth(db_tokens[reader_label]),
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "insufficient_evidence",
        "supplier": supplier,
        "net_days": None,
        "citations": [],
    }


def test_wren_plastics_hidden_from_operations_and_visible_to_finance(
    replayed_client: TestClient, db_tokens: dict[str, str]
) -> None:
    ops_wren = replayed_client.post(
        "/answers",
        json={"supplier": "Wren Plastics", "question": QUESTION},
        headers=_auth(db_tokens["alder_operations"]),
    )
    ops_unknown = replayed_client.post(
        "/answers",
        json={"supplier": "Unknown Supplier Co", "question": QUESTION},
        headers=_auth(db_tokens["alder_operations"]),
    )
    assert ops_wren.status_code == 200
    assert ops_unknown.status_code == 200
    wren_body = ops_wren.json()
    unknown_body = ops_unknown.json()
    assert wren_body["supplier"] == "Wren Plastics"
    assert unknown_body["supplier"] == "Unknown Supplier Co"
    wren_without_supplier = {k: v for k, v in wren_body.items() if k != "supplier"}
    unknown_without_supplier = {k: v for k, v in unknown_body.items() if k != "supplier"}
    assert wren_without_supplier == unknown_without_supplier == {
        "status": "insufficient_evidence",
        "net_days": None,
        "citations": [],
    }

    fin_wren = replayed_client.post(
        "/answers",
        json={"supplier": "Wren Plastics", "question": QUESTION},
        headers=_auth(db_tokens["alder_finance"]),
    )
    assert fin_wren.status_code == 200
    assert fin_wren.json() == {
        "status": "answered",
        "supplier": "Wren Plastics",
        "net_days": 75,
        "citations": [
            {
                "document_id": "terms-05",
                "revision": 2,
                "line": "Payment terms: net 75 days.",
            }
        ],
    }

    # Cross-company isolation: Birch finance never sees Alder's Wren Plastics evidence.
    birch_fin_wren = replayed_client.post(
        "/answers",
        json={"supplier": "Wren Plastics", "question": QUESTION},
        headers=_auth(db_tokens["birch_finance"]),
    )
    assert birch_fin_wren.status_code == 200
    assert birch_fin_wren.json() == {
        "status": "insufficient_evidence",
        "supplier": "Wren Plastics",
        "net_days": None,
        "citations": [],
    }


def test_supplier_case_and_whitespace_normalization_and_verbatim_echo(
    replayed_client: TestClient, db_tokens: dict[str, str]
) -> None:
    resp = replayed_client.post(
        "/answers",
        json={
            "supplier": "  kite BEARINGS ",
            "question": "  WHAT ARE THE PAYMENT TERMS?  ",
        },
        headers=_auth(db_tokens["alder_operations"]),
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "status": "answered",
        "supplier": "  kite BEARINGS ",
        "net_days": 30,
        "citations": [
            {
                "document_id": "terms-02",
                "revision": 1,
                "line": "Payment terms: net 30 days.",
            }
        ],
    }


def test_answers_validation_auth_and_error_cases(
    client: TestClient, db_tokens: dict[str, str]
) -> None:
    # Missing / bad token -> 401
    assert (
        client.post(
            "/answers", json={"supplier": "Kite Bearings", "question": QUESTION}
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/answers",
            json={"supplier": "Kite Bearings", "question": QUESTION},
            headers=_auth("wrong-token"),
        ).status_code
        == 401
    )

    # Feed token -> 403
    for feed_label in ("alder_feed", "birch_feed"):
        assert (
            client.post(
                "/answers",
                json={"supplier": "Kite Bearings", "question": QUESTION},
                headers=_auth(db_tokens[feed_label]),
            ).status_code
            == 403
        )

    # Unsupported question -> 400
    resp_q = client.post(
        "/answers",
        json={"supplier": "Kite Bearings", "question": "Who is the CEO?"},
        headers=_auth(db_tokens["alder_operations"]),
    )
    assert resp_q.status_code == 400
    assert resp_q.json() == {"error": "unsupported_question"}

    # Extra field -> 422 (no input echo)
    sentinel = "SECRET_SENTINEL_VALUE"
    resp_extra = client.post(
        "/answers",
        json={
            "supplier": "Kite Bearings",
            "question": QUESTION,
            "extra_field": sentinel,
        },
        headers=_auth(db_tokens["alder_operations"]),
    )
    assert resp_extra.status_code == 422
    assert sentinel not in resp_extra.text
    assert resp_extra.json()["error"] == "validation_error"


def test_extract_payment_terms_line_splitting_and_regex() -> None:
    assert extract_payment_terms("Header\nPayment terms: net 30 days.") == [
        (30, "Payment terms: net 30 days.")
    ]
    assert extract_payment_terms("Header\r\nPayment terms: net 45 days.\r\nFooter") == [
        (45, "Payment terms: net 45 days.")
    ]
    # Double CR leaves one trailing \r, so fullmatch must reject it.
    assert extract_payment_terms("Payment terms: net 30 days.\r\r\n") == []
    # Unicode line separators must not split lines (unlike str.splitlines()).
    assert extract_payment_terms("Note\u2028Payment terms: net 30 days.") == []
    assert extract_payment_terms("Note\x85Payment terms: net 30 days.") == []
    # Leading zeros and case mismatches rejected.
    assert extract_payment_terms("Payment terms: net 030 days.") == []
    assert extract_payment_terms("payment terms: net 30 days.") == []
    assert extract_payment_terms("Payment terms: net 30 days") == []
