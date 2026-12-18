from __future__ import annotations

import copy
import json

import pytest

from app.events import (
    MAX_BIGINT,
    EventValidationError,
    UpsertEvent,
    WithdrawEvent,
    business_hash,
    canonical_payload,
    normalize_supplier,
    parse_event_json,
    validate_event_payload,
)

BASE_UPSERT = {
    "event_id": "evt-001",
    "document_id": "terms-01",
    "revision": 1,
    "operation": "upsert",
    "supplier": "Kite Bearings",
    "visibility": "operations",
    "excerpt": "Payment terms: net 30 days.",
}

BASE_WITHDRAW = {
    "event_id": "evt-002",
    "document_id": "terms-01",
    "revision": 2,
    "operation": "withdraw",
}


def _mutate(base: dict[str, object], **updates: object) -> dict[str, object]:
    payload = copy.deepcopy(base)
    payload.update(updates)
    return payload


def _omit(base: dict[str, object], *keys: str) -> dict[str, object]:
    payload = copy.deepcopy(base)
    for key in keys:
        payload.pop(key, None)
    return payload


@pytest.mark.parametrize(
    ("case_name", "payload"),
    [
        ("extra_company_on_upsert", _mutate(BASE_UPSERT, company="alder")),
        ("extra_company_id_on_upsert", _mutate(BASE_UPSERT, company_id="alder")),
        ("extra_unknown_on_upsert", _mutate(BASE_UPSERT, unexpected=123)),
        ("extra_unknown_on_withdraw", _mutate(BASE_WITHDRAW, company="alder")),
        ("revision_string", _mutate(BASE_UPSERT, revision="3")),
        ("revision_float", _mutate(BASE_UPSERT, revision=3.0)),
        ("revision_bool_true", _mutate(BASE_UPSERT, revision=True)),
        ("revision_bool_false", _mutate(BASE_UPSERT, revision=False)),
        ("revision_zero", _mutate(BASE_UPSERT, revision=0)),
        ("revision_negative", _mutate(BASE_UPSERT, revision=-1)),
        ("revision_above_bigint", _mutate(BASE_UPSERT, revision=MAX_BIGINT + 1)),
        ("revision_null", _mutate(BASE_UPSERT, revision=None)),
        ("missing_event_id", _omit(BASE_UPSERT, "event_id")),
        ("missing_document_id", _omit(BASE_UPSERT, "document_id")),
        ("missing_revision", _omit(BASE_UPSERT, "revision")),
        ("missing_operation", _omit(BASE_UPSERT, "operation")),
        ("invalid_operation", _mutate(BASE_UPSERT, operation="delete")),
        ("empty_event_id", _mutate(BASE_UPSERT, event_id="")),
        ("whitespace_event_id", _mutate(BASE_UPSERT, event_id="   \t\n")),
        ("empty_document_id", _mutate(BASE_UPSERT, document_id="")),
        ("whitespace_document_id", _mutate(BASE_UPSERT, document_id="  ")),
        ("empty_supplier", _mutate(BASE_UPSERT, supplier="")),
        ("whitespace_supplier", _mutate(BASE_UPSERT, supplier="  \n ")),
        ("empty_excerpt", _mutate(BASE_UPSERT, excerpt="")),
        ("nul_in_event_id", _mutate(BASE_UPSERT, event_id="evt-\x001")),
        ("nul_in_document_id", _mutate(BASE_UPSERT, document_id="doc-\x001")),
        ("nul_in_supplier", _mutate(BASE_UPSERT, supplier="Kite\x00Bearings")),
        ("nul_in_excerpt", _mutate(BASE_UPSERT, excerpt="net 30\x00 days.")),
        ("invalid_visibility", _mutate(BASE_UPSERT, visibility="public")),
        ("upsert_missing_supplier", _omit(BASE_UPSERT, "supplier")),
        ("upsert_missing_visibility", _omit(BASE_UPSERT, "visibility")),
        ("upsert_missing_excerpt", _omit(BASE_UPSERT, "excerpt")),
        ("withdraw_with_supplier_str", _mutate(BASE_WITHDRAW, supplier="Kite")),
        ("withdraw_with_supplier_null", _mutate(BASE_WITHDRAW, supplier=None)),
        ("withdraw_with_visibility_str", _mutate(BASE_WITHDRAW, visibility="operations")),
        ("withdraw_with_visibility_null", _mutate(BASE_WITHDRAW, visibility=None)),
        ("withdraw_with_excerpt_str", _mutate(BASE_WITHDRAW, excerpt="text")),
        ("withdraw_with_excerpt_null", _mutate(BASE_WITHDRAW, excerpt=None)),
        ("non_object_list", ["evt-001"]),
        ("non_object_scalar", "hello"),
        ("non_object_null", None),
    ],
)
def test_malformed_event_payloads_rejected_without_echoing_input(
    case_name: str, payload: object
) -> None:
    with pytest.raises(EventValidationError) as exc_info:
        validate_event_payload(payload)
    assert exc_info.value.details
    for detail in exc_info.value.details:
        assert set(detail.keys()) == {"field", "message"}


@pytest.mark.parametrize("raw_bytes", [b"", b"{not-json", b"\xff\xfe\xfd"])
def test_parse_event_json_rejects_invalid_bytes(raw_bytes: bytes) -> None:
    with pytest.raises(EventValidationError) as exc_info:
        parse_event_json(raw_bytes)
    for detail in exc_info.value.details:
        assert set(detail.keys()) == {"field", "message"}


@pytest.mark.parametrize("rev", [1, MAX_BIGINT])
def test_valid_revision_boundaries(rev: int) -> None:
    event = validate_event_payload(_mutate(BASE_UPSERT, revision=rev))
    assert isinstance(event, UpsertEvent)
    assert event.revision == rev


def test_valid_withdraw_payload() -> None:
    event = validate_event_payload(BASE_WITHDRAW)
    assert isinstance(event, WithdrawEvent)


def test_canonical_payload_and_business_hash_are_key_order_independent() -> None:
    payload_a = {
        "event_id": "evt-001",
        "document_id": "terms-01",
        "revision": 1,
        "operation": "upsert",
        "supplier": "Kite Bearings",
        "visibility": "operations",
        "excerpt": "Payment terms: net 30 days.",
    }
    payload_b = dict(reversed(list(payload_a.items())))

    event_a = validate_event_payload(payload_a)
    event_b = validate_event_payload(payload_b)

    assert canonical_payload(event_a) == canonical_payload(event_b)
    assert business_hash(event_a) == business_hash(event_b)
    assert json.loads(canonical_payload(event_a)) == payload_a


def test_whitespace_not_trimmed_before_canonicalization() -> None:
    untrimmed = validate_event_payload(_mutate(BASE_UPSERT, supplier="  Kite Bearings  "))
    trimmed = validate_event_payload(_mutate(BASE_UPSERT, supplier="Kite Bearings"))

    assert isinstance(untrimmed, UpsertEvent)
    assert untrimmed.supplier == "  Kite Bearings  "
    assert canonical_payload(untrimmed) != canonical_payload(trimmed)
    assert business_hash(untrimmed) != business_hash(trimmed)
    assert normalize_supplier(untrimmed.supplier) == "kite bearings"


def test_upsert_and_withdraw_have_distinct_business_hashes() -> None:
    up = validate_event_payload(BASE_UPSERT)
    wd = validate_event_payload(BASE_WITHDRAW)
    assert business_hash(up) != business_hash(wd)
