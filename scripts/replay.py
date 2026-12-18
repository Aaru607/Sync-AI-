from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_FIXTURES = ROOT_DIR / "fixtures" / "events.jsonl"
DEFAULT_CREDENTIALS = ROOT_DIR / ".demo-credentials.json"
EXPECTATION_FILES = {
    "fresh": ROOT_DIR / "fixtures" / "expected_replay_fresh.json",
    "second": ROOT_DIR / "fixtures" / "expected_replay_second_run.json",
}


def replay_events(
    *,
    base_url: str,
    fixtures_path: Path,
    credentials_path: Path,
    expect: str,
) -> tuple[list[dict[str, object]], list[str]]:
    tokens = json.loads(credentials_path.read_text(encoding="utf-8"))
    expected = json.loads(EXPECTATION_FILES[expect].read_text(encoding="utf-8"))
    lines = [
        line
        for line in fixtures_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]

    actual: list[dict[str, object]] = []
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=15.0) as client:
        for idx, raw_line in enumerate(lines, start=1):
            record = json.loads(raw_line)
            feed = record["feed"]
            event = record["event"]
            event_id = event["event_id"]
            token = tokens[feed]

            resp = client.post(
                "/events",
                json=event,
                headers={"Authorization": f"Bearer {token}"},
            )
            try:
                body = resp.json()
                resp_status = body.get("status")
                original_status = body.get("original_status")
            except ValueError:
                resp_status = None
                original_status = None

            entry: dict[str, object] = {
                "line": idx,
                "feed": feed,
                "event_id": event_id,
                "http_status": resp.status_code,
                "status": resp_status,
            }
            if original_status is not None:
                entry["original_status"] = original_status
            actual.append(entry)

    mismatches: list[str] = []
    if len(actual) != len(expected):
        mismatches.append(f"Expected {len(expected)} results, got {len(actual)}")
    for act, exp in zip(actual, expected):
        for key in ("line", "feed", "event_id", "http_status", "status"):
            if act.get(key) != exp.get(key):
                mismatches.append(
                    f"Line {exp['line']} {key}: expected {exp.get(key)!r}, got {act.get(key)!r}"
                )
        if "original_status" in exp and act.get("original_status") != exp["original_status"]:
            mismatches.append(
                f"Line {exp['line']} original_status: "
                f"expected {exp['original_status']!r}, got {act.get('original_status')!r}"
            )

    return actual, mismatches


def _print_table(rows: list[dict[str, object]]) -> None:
    headers = ("Line", "Feed", "Event ID", "HTTP", "Response Status")
    formatted = [
        (
            str(r["line"]),
            str(r["feed"]),
            str(r["event_id"]),
            str(r["http_status"]),
            (
                f"{r['status']} (original={r['original_status']})"
                if "original_status" in r
                else str(r["status"])
            ),
        )
        for r in rows
    ]
    widths = [
        max(len(h), *(len(row[i]) for row in formatted)) if formatted else len(h)
        for i, h in enumerate(headers)
    ]
    fmt = "  ".join(f"{{:<{w}}}" for w in widths)
    print(fmt.format(*headers))
    print(fmt.format(*("-" * w for w in widths)))
    for row in formatted:
        print(fmt.format(*row))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay fixtures/events.jsonl against POST /events.")
    parser.add_argument(
        "--base-url",
        "--url",
        dest="base_url",
        default="http://127.0.0.1:8000",
        help="Service base URL.",
    )
    parser.add_argument("--fixtures", type=Path, default=DEFAULT_FIXTURES)
    parser.add_argument("--credentials", type=Path, default=DEFAULT_CREDENTIALS)
    parser.add_argument("--expect", choices=("fresh", "second"), required=True)
    args = parser.parse_args(argv)

    rows, mismatches = replay_events(
        base_url=args.base_url,
        fixtures_path=args.fixtures,
        credentials_path=args.credentials,
        expect=args.expect,
    )
    _print_table(rows)
    if mismatches:
        print("\nReplay verification failed:", file=sys.stderr)
        for msg in mismatches:
            print(f"  - {msg}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
