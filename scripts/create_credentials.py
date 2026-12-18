from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys

import psycopg

DEFAULT_OUTPUT_PATH = Path(__file__).resolve().parent.parent / ".demo-credentials.json"

COMPANIES: tuple[tuple[str, str], ...] = (
    ("alder", "Alder"),
    ("birch", "Birch"),
)

CREDENTIAL_SPECS: tuple[tuple[str, str, str], ...] = (
    ("alder_feed", "alder", "feed"),
    ("birch_feed", "birch", "feed"),
    ("alder_operations", "alder", "reader_operations"),
    ("alder_finance", "alder", "reader_finance"),
    ("birch_operations", "birch", "reader_operations"),
    ("birch_finance", "birch", "reader_finance"),
)


def _load_database_url() -> str:
    url = os.environ.get("MIGRATION_DATABASE_URL")
    if url is None or not url.strip():
        raise RuntimeError("Missing required environment variable: MIGRATION_DATABASE_URL")
    return url


def _sha256_hex(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _write_credentials_file(path: Path, tokens_by_label: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(tokens_by_label, indent=2, sort_keys=True) + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
    except Exception:
        try:
            os.close(fd)
        except OSError:
            pass
        raise


def create_credentials(
    database_url: str,
    output_path: Path = DEFAULT_OUTPUT_PATH,
    *,
    rotate: bool = False,
) -> list[tuple[str, str, str]]:
    labels = [label for label, _, _ in CREDENTIAL_SPECS]
    tokens_by_label: dict[str, str] = {}

    with psycopg.connect(database_url, autocommit=False, connect_timeout=10) as conn:
        with conn.transaction():
            for company_id, name in COMPANIES:
                conn.execute(
                    "INSERT INTO companies (id, name) VALUES (%s, %s) "
                    "ON CONFLICT (id) DO UPDATE SET name = EXCLUDED.name",
                    (company_id, name),
                )

            existing_rows = conn.execute(
                "SELECT label FROM credentials WHERE label = ANY(%s) ORDER BY label",
                (labels,),
            ).fetchall()
            existing_labels = {row[0] for row in existing_rows}

            if existing_labels and not rotate:
                existing_list = ", ".join(sorted(existing_labels))
                raise RuntimeError(
                    f"Credentials already exist for label(s): {existing_list}. "
                    "Pass --rotate to replace their hashes and rewrite the credentials file."
                )

            for label, company_id, role in CREDENTIAL_SPECS:
                token = secrets.token_urlsafe(32)
                digest = _sha256_hex(token)
                tokens_by_label[label] = token

                if label in existing_labels:
                    conn.execute(
                        "UPDATE credentials "
                        "SET token_sha256 = %s, company_id = %s, role = %s, created_at = now() "
                        "WHERE label = %s",
                        (digest, company_id, role, label),
                    )
                else:
                    conn.execute(
                        "INSERT INTO credentials (id, token_sha256, company_id, role, label) "
                        "VALUES (%s, %s, %s, %s, %s)",
                        (label, digest, company_id, role, label),
                    )

    _write_credentials_file(output_path, tokens_by_label)
    return list(CREDENTIAL_SPECS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed companies and demo credentials.")
    parser.add_argument(
        "--rotate",
        action="store_true",
        help="Replace existing credential hashes and rewrite the credentials file.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT_PATH,
        help="Output path for plaintext demo tokens (default: .demo-credentials.json).",
    )
    args = parser.parse_args(argv)

    try:
        specs = create_credentials(_load_database_url(), args.output, rotate=args.rotate)
    except Exception as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    action = "Rotated" if args.rotate else "Created"
    print(f"{action} {len(specs)} credentials (tokens written to {args.output.name}, mode 0600):")
    for label, company_id, role in specs:
        print(f"  {label:<18} company={company_id:<6} role={role}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
