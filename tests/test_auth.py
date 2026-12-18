from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import psycopg
import pytest

from app.auth import AuthContext, hash_token, require_roles
from app.main import lifespan
from scripts.create_credentials import create_credentials


def _build_test_app() -> FastAPI:
    test_app = FastAPI(lifespan=lifespan)

    @test_app.get("/_test/feed")
    def feed_only(auth: AuthContext = Depends(require_roles("feed"))) -> dict[str, str]:
        label, company_id, role = auth
        return {"label": label, "company_id": company_id, "role": role}

    @test_app.get("/_test/reader")
    def reader_only(
        auth: AuthContext = Depends(require_roles("reader_operations", "reader_finance")),
    ) -> dict[str, str]:
        label, company_id, role = auth
        return {"label": label, "company_id": company_id, "role": role}

    return test_app


@pytest.fixture(scope="module")
def auth_client(test_env: str) -> Iterator[TestClient]:
    with TestClient(_build_test_app()) as test_client:
        yield test_client


def test_missing_authorization_header_returns_401(
    auth_client: TestClient, db_tokens: dict[str, str]
) -> None:
    assert auth_client.get("/_test/feed").status_code == 401
    assert auth_client.get("/_test/reader").status_code == 401


@pytest.mark.parametrize(
    "header_value",
    [
        "",
        "Basic dXNlcjpwYXNz",
        "Token some-token",
        "Bearer",
        "Bearer ",
        "Bearer token extra",
        "Bearer tok\x00en",
        "raw-token-without-scheme",
    ],
)
def test_wrong_scheme_or_malformed_header_returns_401(
    auth_client: TestClient, db_tokens: dict[str, str], header_value: str
) -> None:
    resp_feed = auth_client.get("/_test/feed", headers={"Authorization": header_value})
    resp_reader = auth_client.get("/_test/reader", headers={"Authorization": header_value})
    assert resp_feed.status_code == 401
    assert resp_reader.status_code == 401


def test_unknown_token_returns_401(
    auth_client: TestClient, db_tokens: dict[str, str]
) -> None:
    headers = {"Authorization": "Bearer definitely-not-a-valid-token"}
    assert auth_client.get("/_test/feed", headers=headers).status_code == 401
    assert auth_client.get("/_test/reader", headers=headers).status_code == 401


@pytest.mark.parametrize(
    "reader_label",
    ["alder_operations", "alder_finance", "birch_operations", "birch_finance"],
)
def test_reader_on_feed_route_returns_403(
    auth_client: TestClient, db_tokens: dict[str, str], reader_label: str
) -> None:
    headers = {"Authorization": f"Bearer {db_tokens[reader_label]}"}
    resp = auth_client.get("/_test/feed", headers=headers)
    assert resp.status_code == 403


@pytest.mark.parametrize("feed_label", ["alder_feed", "birch_feed"])
def test_feed_on_reader_route_returns_403(
    auth_client: TestClient, db_tokens: dict[str, str], feed_label: str
) -> None:
    headers = {"Authorization": f"Bearer {db_tokens[feed_label]}"}
    resp = auth_client.get("/_test/reader", headers=headers)
    assert resp.status_code == 403


@pytest.mark.parametrize(
    ("label", "expected_company", "expected_role"),
    [
        ("alder_feed", "alder", "feed"),
        ("birch_feed", "birch", "feed"),
    ],
)
def test_valid_feed_access_returns_right_company(
    auth_client: TestClient,
    db_tokens: dict[str, str],
    label: str,
    expected_company: str,
    expected_role: str,
) -> None:
    headers = {"Authorization": f"Bearer {db_tokens[label]}"}
    resp = auth_client.get("/_test/feed", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {
        "label": label,
        "company_id": expected_company,
        "role": expected_role,
    }


@pytest.mark.parametrize(
    ("label", "expected_company", "expected_role"),
    [
        ("alder_operations", "alder", "reader_operations"),
        ("alder_finance", "alder", "reader_finance"),
        ("birch_operations", "birch", "reader_operations"),
        ("birch_finance", "birch", "reader_finance"),
    ],
)
def test_valid_reader_access_returns_right_company(
    auth_client: TestClient,
    db_tokens: dict[str, str],
    label: str,
    expected_company: str,
    expected_role: str,
) -> None:
    headers = {"Authorization": f"Bearer {db_tokens[label]}"}
    resp = auth_client.get("/_test/reader", headers=headers)
    assert resp.status_code == 200
    assert resp.json() == {
        "label": label,
        "company_id": expected_company,
        "role": expected_role,
    }


def test_only_sha256_hashes_stored_and_duplicate_seed_refused(
    test_db_url: str, db_tokens: dict[str, str], tmp_path: Path
) -> None:
    with psycopg.connect(test_db_url) as conn:
        rows = conn.execute("SELECT label, token_sha256 FROM credentials").fetchall()
    stored = dict(rows)
    for label, token in db_tokens.items():
        assert stored[label] == hash_token(token)
        assert stored[label] != token

    with pytest.raises(RuntimeError, match="already exist"):
        create_credentials(test_db_url, tmp_path / "should-not-write.json", rotate=False)
    assert not (tmp_path / "should-not-write.json").exists()
