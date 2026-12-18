from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import random
import socket
import subprocess
import sys
import threading
import time

import httpx
import psycopg
import pytest

from tests.conftest import reset_and_seed_test_db

CONCURRENCY_FIXTURE = (
    Path(__file__).resolve().parent.parent / "fixtures" / "concurrency_events.jsonl"
)
ROUNDS = 3


def _load_scenario_events(scenario: str) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for raw in CONCURRENCY_FIXTURE.read_text(encoding="utf-8").splitlines():
        if not raw.strip():
            continue
        rec = json.loads(raw)
        if rec["scenario"] == scenario:
            events.append(rec["event"])
    return events


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture(scope="module")
def live_server(test_db_url: str) -> Iterator[str]:
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    env = os.environ.copy()
    env["DATABASE_URL"] = test_db_url
    env["MIGRATION_DATABASE_URL"] = test_db_url

    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stdout, stderr = proc.communicate(timeout=5)
                raise RuntimeError(
                    f"uvicorn exited early ({proc.returncode}): {stdout}\n{stderr}"
                )
            try:
                resp = httpx.get(f"{base_url}/healthz", timeout=1.0)
                if resp.status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.1)
        else:
            raise RuntimeError("Timed out waiting for uvicorn /healthz")

        yield base_url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def _fire_concurrent(
    base_url: str, token: str, events: list[dict[str, object]]
) -> list[tuple[int, str, dict[str, object]]]:
    barrier = threading.Barrier(len(events))
    headers = {"Authorization": f"Bearer {token}"}

    def _send(event: dict[str, object]) -> tuple[int, str, dict[str, object]]:
        with httpx.Client(base_url=base_url, timeout=30.0) as client:
            barrier.wait(timeout=15.0)
            resp = client.post("/events", json=event, headers=headers)
        body = resp.json()
        return (resp.status_code, str(body["status"]), body)

    with ThreadPoolExecutor(max_workers=len(events)) as pool:
        futures = [pool.submit(_send, ev) for ev in events]
        return [f.result() for f in futures]


def test_concurrent_identical_event_id_20_requests(
    live_server: str, test_db_url: str
) -> None:
    events = _load_scenario_events("a")
    assert len(events) == 20

    for attempt in range(1, ROUNDS + 1):
        tokens = reset_and_seed_test_db(test_db_url)
        results = _fire_concurrent(live_server, tokens["alder_feed"], events)
        counts = Counter((http_code, status) for http_code, status, _ in results)

        with psycopg.connect(test_db_url) as conn:
            docs = conn.execute(
                "SELECT company_id, document_id, current_revision, withdrawn, excerpt "
                "FROM documents ORDER BY company_id, document_id"
            ).fetchall()
            rev_count = conn.execute("SELECT count(*) FROM document_revisions").fetchone()[0]
            evt_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]

        print(
            f"\n[concurrency a round {attempt}/{ROUNDS}] counts={dict(counts)} "
            f"events={evt_count} revisions={rev_count} docs={docs}"
        )
        assert counts == Counter({(200, "applied"): 1, (200, "retry"): 19})
        assert evt_count == 1
        assert rev_count == 1
        assert docs == [
            ("alder", "conc-doc-a", 1, False, "Atlas schedule.\nPayment terms: net 30 days.")
        ]


def test_concurrent_shuffled_revisions_1_to_30(
    live_server: str, test_db_url: str
) -> None:
    base_events = _load_scenario_events("b")
    assert len(base_events) == 30

    for attempt in range(1, ROUNDS + 1):
        tokens = reset_and_seed_test_db(test_db_url)
        events = list(base_events)
        random.Random(100 + attempt).shuffle(events)

        results = _fire_concurrent(live_server, tokens["alder_feed"], events)
        counts = Counter((http_code, status) for http_code, status, _ in results)

        with psycopg.connect(test_db_url) as conn:
            docs = conn.execute(
                "SELECT company_id, document_id, current_revision, withdrawn, excerpt "
                "FROM documents ORDER BY company_id, document_id"
            ).fetchall()
            rev_count = conn.execute("SELECT count(*) FROM document_revisions").fetchone()[0]
            evt_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]

        print(
            f"\n[concurrency b round {attempt}/{ROUNDS}] counts={dict(counts)} "
            f"events={evt_count} revisions={rev_count} docs={docs}"
        )
        assert all(http_code == 200 for http_code, _, _ in results)
        applied_count = counts[(200, "applied")]
        stale_count = counts[(200, "stale")]
        assert applied_count >= 1
        assert applied_count + stale_count == 30
        assert evt_count == 30
        assert rev_count == 30
        assert docs == [
            (
                "alder",
                "conc-doc-b",
                30,
                False,
                "Beacon revision 30.\nPayment terms: net 60 days.",
            )
        ]


def test_concurrent_duplicate_revision_10_requests(
    live_server: str, test_db_url: str
) -> None:
    events = _load_scenario_events("c")
    assert len(events) == 10

    for attempt in range(1, ROUNDS + 1):
        tokens = reset_and_seed_test_db(test_db_url)
        results = _fire_concurrent(live_server, tokens["alder_feed"], events)
        counts = Counter((http_code, status) for http_code, status, _ in results)

        with psycopg.connect(test_db_url) as conn:
            docs = conn.execute(
                "SELECT company_id, document_id, current_revision, withdrawn, excerpt "
                "FROM documents ORDER BY company_id, document_id"
            ).fetchall()
            rev_count = conn.execute("SELECT count(*) FROM document_revisions").fetchone()[0]
            evt_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]

        print(
            f"\n[concurrency c round {attempt}/{ROUNDS}] counts={dict(counts)} "
            f"events={evt_count} revisions={rev_count} docs={docs}"
        )
        assert counts == Counter({(200, "applied"): 1, (200, "duplicate_revision"): 9})
        assert evt_count == 10
        assert rev_count == 1
        assert docs == [
            ("alder", "conc-doc-c", 1, False, "Crest schedule.\nPayment terms: net 45 days.")
        ]


def test_concurrent_conflicting_revision_2_requests(
    live_server: str, test_db_url: str
) -> None:
    events = _load_scenario_events("d")
    assert len(events) == 2

    for attempt in range(1, ROUNDS + 1):
        tokens = reset_and_seed_test_db(test_db_url)
        results = _fire_concurrent(live_server, tokens["alder_feed"], events)
        counts = Counter((http_code, status) for http_code, status, _ in results)

        with psycopg.connect(test_db_url) as conn:
            docs = conn.execute(
                "SELECT company_id, document_id, current_revision, withdrawn, excerpt "
                "FROM documents ORDER BY company_id, document_id"
            ).fetchall()
            rev_count = conn.execute("SELECT count(*) FROM document_revisions").fetchone()[0]
            evt_count = conn.execute("SELECT count(*) FROM events").fetchone()[0]

        print(
            f"\n[concurrency d round {attempt}/{ROUNDS}] counts={dict(counts)} "
            f"events={evt_count} revisions={rev_count} docs={docs}"
        )
        assert counts == Counter({(200, "applied"): 1, (409, "revision_conflict"): 1})
        assert evt_count == 1
        assert rev_count == 1
        winner = next(ev for ev in events if ev["event_id"] == next(b["event_id"] for c, _, b in results if c == 200))
        assert docs == [("alder", "conc-doc-d", 1, False, winner["excerpt"])]
