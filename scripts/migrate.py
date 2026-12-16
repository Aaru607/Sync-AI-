from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import sys

import psycopg

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"
MIGRATION_FILE_RE = re.compile(r"^(\d+)_.*\.sql$")
MIGRATION_LOCK_KEY = 7_391_042_851  # fixed 64-bit key for session advisory lock

CREATE_SCHEMA_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version BIGINT PRIMARY KEY,
    filename TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL,
    applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def _load_migration_url() -> str:
    url = os.environ.get("MIGRATION_DATABASE_URL")
    if url is None or not url.strip():
        raise RuntimeError("Missing required environment variable: MIGRATION_DATABASE_URL")
    return url


def _discover_migrations(migrations_dir: Path) -> list[tuple[int, str, str, str]]:
    found: dict[int, tuple[int, str, str, str]] = {}
    for path in sorted(migrations_dir.glob("*.sql")):
        match = MIGRATION_FILE_RE.match(path.name)
        if not match:
            raise RuntimeError(f"Invalid migration filename (expected NNNN_name.sql): {path.name}")
        version = int(match.group(1))
        if version in found:
            raise RuntimeError(
                f"Duplicate migration version {version}: {found[version][1]} and {path.name}"
            )
        sql = path.read_text(encoding="utf-8").replace("\r\n", "\n")
        digest = hashlib.sha256(sql.encode("utf-8")).hexdigest()
        found[version] = (version, path.name, sql, digest)
    return [found[v] for v in sorted(found)]


def run_migrations(database_url: str, migrations_dir: Path = MIGRATIONS_DIR) -> list[str]:
    migrations = _discover_migrations(migrations_dir)
    applied_now: list[str] = []

    with psycopg.connect(database_url, autocommit=True, connect_timeout=10) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (MIGRATION_LOCK_KEY,))
        try:
            conn.execute(CREATE_SCHEMA_MIGRATIONS_SQL)
            rows = conn.execute(
                "SELECT version, filename, sha256 FROM schema_migrations ORDER BY version"
            ).fetchall()
            existing = {version: (filename, sha256) for version, filename, sha256 in rows}

            disk_by_version = {version: (filename, digest) for version, filename, _, digest in migrations}
            for version, (applied_name, applied_sha) in existing.items():
                if version not in disk_by_version:
                    raise RuntimeError(
                        f"Applied migration {version} ({applied_name}) is missing from {migrations_dir}"
                    )
                disk_name, disk_sha = disk_by_version[version]
                if disk_name != applied_name:
                    raise RuntimeError(
                        f"Filename mismatch for migration {version}: "
                        f"applied {applied_name!r}, found {disk_name!r}"
                    )
                if disk_sha != applied_sha:
                    raise RuntimeError(
                        f"Checksum mismatch for migration {version} ({applied_name}): "
                        f"applied {applied_sha}, found {disk_sha}. Refusing to run."
                    )

            for version, filename, sql, digest in migrations:
                if version in existing:
                    continue
                with conn.transaction():
                    conn.execute(sql)
                    conn.execute(
                        "INSERT INTO schema_migrations (version, filename, sha256) "
                        "VALUES (%s, %s, %s)",
                        (version, filename, digest),
                    )
                applied_now.append(filename)
                print(f"Applied {filename} (version {version}, sha256 {digest[:12]})")

            if not applied_now:
                print(f"No pending migrations ({len(existing)} already applied).")
        finally:
            conn.execute("SELECT pg_advisory_unlock(%s)", (MIGRATION_LOCK_KEY,))

    return applied_now


def main() -> int:
    try:
        run_migrations(_load_migration_url())
    except Exception as exc:
        print(f"Migration failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
