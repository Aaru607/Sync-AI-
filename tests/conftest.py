from __future__ import annotations

from collections.abc import Iterator
import os
import secrets
from urllib.parse import urlparse, urlunparse

from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
import pytest

from app.main import app
from scripts.create_credentials import COMPANIES, CREDENTIAL_SPECS, _sha256_hex
from scripts.migrate import run_migrations


def _require_safe_test_url() -> tuple[str, str, str]:
    test_url = os.environ.get("TEST_DATABASE_URL")
    if test_url is None or not test_url.strip():
        raise RuntimeError("Missing required environment variable: TEST_DATABASE_URL")

    parsed = urlparse(test_url)
    db_name = parsed.path.lstrip("/")
    if parsed.hostname not in {"localhost", "127.0.0.1"} or not db_name.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run tests against non-local or non-test database: {db_name!r}"
        )

    admin_url = urlunparse(parsed._replace(path="/postgres"))
    return test_url, admin_url, db_name


def seed_test_credentials(conn: psycopg.Connection) -> dict[str, str]:
    """Seed companies and fresh in-memory credentials; never write any file."""
    tokens_by_label: dict[str, str] = {}
    for company_id, name in COMPANIES:
        conn.execute(
            "INSERT INTO companies (id, name) VALUES (%s, %s) "
            "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name",
            (company_id, name),
        )

    for label, company_id, role in CREDENTIAL_SPECS:
        token = secrets.token_urlsafe(32)
        digest = _sha256_hex(token)
        tokens_by_label[label] = token
        conn.execute(
            "INSERT INTO credentials (id, token_sha256, company_id, role, label) "
            "VALUES (%s, %s, %s, %s, %s)",
            (label, digest, company_id, role, label),
        )

    return tokens_by_label


@pytest.fixture(scope="session")
def test_db_url() -> str:
    test_url, admin_url, db_name = _require_safe_test_url()
    with psycopg.connect(admin_url, autocommit=True, connect_timeout=10) as conn:
        exists = conn.execute(
            "SELECT 1 FROM pg_database WHERE datname = %s",
            (db_name,),
        ).fetchone()
        if exists is None:
            conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db_name)))

    run_migrations(test_url)
    return test_url


@pytest.fixture(scope="session")
def test_env(test_db_url: str) -> Iterator[str]:
    mp = pytest.MonkeyPatch()
    mp.setenv("DATABASE_URL", test_db_url)
    mp.setenv("MIGRATION_DATABASE_URL", test_db_url)
    try:
        yield test_db_url
    finally:
        mp.undo()


def reset_and_seed_test_db(test_db_url: str) -> dict[str, str]:
    with psycopg.connect(test_db_url, autocommit=False, connect_timeout=10) as conn:
        with conn.transaction():
            rows = conn.execute(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename <> 'schema_migrations' "
                "ORDER BY tablename"
            ).fetchall()
            table_names = [row[0] for row in rows]
            if table_names:
                identifiers = sql.SQL(", ").join(
                    sql.Identifier(name) for name in table_names
                )
                conn.execute(
                    sql.SQL("TRUNCATE TABLE {} RESTART IDENTITY CASCADE").format(identifiers)
                )
            tokens = seed_test_credentials(conn)
    return tokens


@pytest.fixture()
def db_tokens(test_db_url: str, test_env: str) -> dict[str, str]:
    return reset_and_seed_test_db(test_db_url)


@pytest.fixture(scope="session")
def app_client(test_env: str) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def client(app_client: TestClient, db_tokens: dict[str, str]) -> TestClient:
    return app_client
