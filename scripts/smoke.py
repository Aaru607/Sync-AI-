from __future__ import annotations

import os
import sys

import httpx


def _require_env(name: str) -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value.strip()


def run_smoke(base_url: str, reader_token: str) -> None:
    headers = {"Authorization": f"Bearer {reader_token}"}
    with httpx.Client(base_url=base_url.rstrip("/"), timeout=15.0) as client:
        r_health = client.get("/healthz")
        print(f"GET /healthz -> {r_health.status_code} {r_health.text}")
        if r_health.status_code != 200:
            raise RuntimeError(f"/healthz returned {r_health.status_code}")

        r_ready = client.get("/readyz")
        print(f"GET /readyz -> {r_ready.status_code} {r_ready.text}")
        if r_ready.status_code != 200:
            raise RuntimeError(f"/readyz returned {r_ready.status_code}")
        if r_ready.json().get("status") != "ready":
            raise RuntimeError("/readyz status was not 'ready'")

        r_ans = client.post(
            "/answers",
            json={
                "supplier": "Kite Bearings",
                "question": "What are the payment terms?",
            },
            headers=headers,
        )
        print(f"POST /answers -> {r_ans.status_code} {r_ans.text}")
        if r_ans.status_code != 200:
            raise RuntimeError(f"/answers returned {r_ans.status_code}")
        if r_ans.json().get("status") not in {
            "answered",
            "insufficient_evidence",
            "conflicting_evidence",
        }:
            raise RuntimeError("Unexpected /answers status")


def main() -> int:
    try:
        base_url = _require_env("BASE_URL")
        reader_token = _require_env("READER_TOKEN")
        run_smoke(base_url, reader_token)
    except Exception as exc:
        print(f"Smoke check failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
