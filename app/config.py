from dataclasses import dataclass, field
import os


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    migration_database_url: str = field(repr=False)


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


def load_settings() -> Settings:
    return Settings(
        database_url=_require_env("DATABASE_URL"),
        migration_database_url=_require_env("MIGRATION_DATABASE_URL"),
    )
