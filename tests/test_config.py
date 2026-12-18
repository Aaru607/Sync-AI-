from __future__ import annotations

import pytest

from app.config import load_settings
from scripts.migrate import _load_migration_url
from tests.conftest import _require_safe_test_url


def test_app_config_requires_only_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql://user:pass@localhost:5432/appdb")
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)

    settings = load_settings()
    assert settings.database_url == "postgresql://user:pass@localhost:5432/appdb"
    assert "pass" not in repr(settings)

    monkeypatch.delenv("DATABASE_URL")
    with pytest.raises(RuntimeError) as exc_info:
        load_settings()
    msg = str(exc_info.value)
    assert "DATABASE_URL" in msg
    assert "MIGRATION_DATABASE_URL" not in msg
    assert "TEST_DATABASE_URL" not in msg


def test_migrate_requires_only_migration_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError) as exc_info:
        _load_migration_url()
    msg = str(exc_info.value)
    assert "MIGRATION_DATABASE_URL" in msg
    assert "DATABASE_URL" not in msg.replace("MIGRATION_DATABASE_URL", "")
    assert "TEST_DATABASE_URL" not in msg


def test_tests_require_only_test_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TEST_DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError) as exc_info:
        _require_safe_test_url()
    msg = str(exc_info.value)
    assert "TEST_DATABASE_URL" in msg
    assert "MIGRATION_DATABASE_URL" not in msg
    assert "DATABASE_URL" not in msg.replace("TEST_DATABASE_URL", "")
