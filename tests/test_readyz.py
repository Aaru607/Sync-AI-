from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from psycopg_pool import PoolTimeout
import pytest

from app.main import app


def test_healthz_is_200(client: TestClient) -> None:
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_readyz_returns_200_when_db_and_migrations_match(client: TestClient) -> None:
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ready"}


def test_readyz_returns_503_when_migrations_behind(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "0001_init.sql").write_text("SELECT 1;", encoding="utf-8")
    (tmp_path / "0002_extra.sql").write_text("SELECT 1;", encoding="utf-8")
    monkeypatch.setattr(app.state, "migrations_dir", tmp_path)

    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json() == {
        "status": "not_ready",
        "failed_check": "schema_migrations",
    }
    for forbidden in ("localhost", "127.0.0.1", "5432", "postgresql://", "synq_test"):
        assert forbidden not in resp.text


def test_readyz_returns_503_when_db_unavailable_while_healthz_stays_200(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FailingPool:
        def connection(self, timeout: float = 3.0):
            raise PoolTimeout("pool unavailable")

    monkeypatch.setattr(app.state, "pool", _FailingPool())

    resp_ready = client.get("/readyz")
    assert resp_ready.status_code == 503
    assert resp_ready.json() == {
        "status": "not_ready",
        "failed_check": "database_connectivity",
    }
    for forbidden in ("localhost", "127.0.0.1", "5432", "postgresql://", "synq_test"):
        assert forbidden not in resp_ready.text

    resp_health = client.get("/healthz")
    assert resp_health.status_code == 200
    assert resp_health.json() == {"status": "ok"}
