# Operations Runbook

## Readiness & Liveness

| Endpoint | Checks Performed | Healthy Response | Unhealthy Response |
| --- | --- | --- | --- |
| `GET /healthz` | Process liveness only (no DB access) | `200 {"status":"ok"}` | Process unreachable |
| `GET /readyz` | 1. Bundled `migrations/*.sql` version readable<br>2. Pool checkout + `SELECT 1` (`3s` statement timeout)<br>3. `SELECT MAX(version) FROM schema_migrations` equals highest bundled migration version | `200 {"status":"ready"}` | `503 {"status":"not_ready","failed_check":"<check>"}` (`database_connectivity`, `schema_migrations`, or `migrations_files`), with no connection strings or host details |

Use `/healthz` for container liveness restarts so transient DB/Neon wakeups do not cause crash loops. Gate traffic and smoke checks on `/readyz`.

---

## Diagnosing Repeated Errors After a Deploy

1. **Correlate with `request_id`:** Every response sets `X-Request-Id` and every structured JSON log line emits `request_id`, `company_id`, `event_id` (for `/events`), `document_id` (for `/events`), `status`, `http_status`, and `latency_ms`. Filter logs by `request_id` or `company_id` to isolate affected callers.
2. **Aggregate JSON log counts by `http_status` and `status`:**
   - **Rising `503` (`service_unavailable` / `readyz_checked` `not_ready`):** Indicates database connectivity issues, Neon compute suspend/timeout, `lock_timeout` (`5s`) contention on hot documents, or `statement_timeout` (`10s`) / `PoolTimeout`.
   - **Rising `401` / `403`:** Credential rotation mismatch, wrong role (`feed` calling `/answers` or reader calling `/events`), or missing `Bearer` header.
   - **Rising `409` (`event_id_conflict` / `revision_conflict`):** Upstream feed re-using an `event_id` with modified payload or re-publishing a conflicting revision payload.
   - **Rising `422` / `400` (`validation_error` / `unsupported_question`):** Upstream schema drift or unsupported prompt phrasing (validation responses deliberately return field paths and messages only, never raw input values).
3. **Inspect `/readyz`:**
   - `failed_check: "schema_migrations"` → the new release shipped a migration file that has not yet been applied to Neon via `scripts/migrate.py`.
   - `failed_check: "database_connectivity"` → check Neon compute status, pooled `DATABASE_URL` secret configuration, and connection latency.
4. **Compare against the previous deploy:** Compare the `status`, `http_status`, and `latency_ms` breakdown in JSON logs against the prior healthy revision to distinguish a deploy regression (e.g., validation change or unapplied migration) from an upstream feed anomaly.

---

## Helping a Customer Verify an Answer

*(Customer-facing explanation for a non-technical procurement user)*

When you ask for a supplier's payment terms, every answer comes back with exact source references (`citations`) showing where the number came from:

- **How to verify a result:** Look at each item in `citations`:
  - **`document_id`:** The supplier document ID in your company's records (for example, `terms-02`).
  - **`revision`:** The latest document version on file for that document. Older superseded revisions are never used.
  - **`line`:** The exact line copied verbatim from that document (for example, `Payment terms: net 30 days.`).
- **What each `status` means:**
  - **`answered`:** Every accessible, active document for that supplier agrees on the same payment terms (`net_days`).
  - **`conflicting_evidence`:** Two or more active documents you are allowed to see list different payment terms (for example, `net 45 days` in `terms-01` and `net 30 days` in `terms-02`). The service lists all matching citations and leaves `net_days` blank so procurement does not guess.
  - **`insufficient_evidence`:** No active document visible to your role contains a `Payment terms: net N days.` line — either the supplier has no documents yet, the document was withdrawn, the excerpt had no formal payment-terms line, or the document is restricted to Finance.
- **Why Operations and Finance can see different answers:**  
  Documents marked `finance` are confidential and visible only to Finance readers; Operations readers see only `operations` documents. If the latest revision of a document is updated to `finance` visibility, Operations stops seeing that document immediately and will not fall back to an older `operations` revision — so Operations may see `answered` from another document (or `insufficient_evidence`) while Finance sees `conflicting_evidence` or a different `net_days`.

---

## Stopping a Bad Release Without Losing Ingested Records

1. **Roll back the container immediately:** In Render, redeploy/roll back to the previous known-good container revision so incoming requests stop hitting the faulty code.
2. **Keep migrations additive and backward-compatible:** Only add nullable columns, new tables, or new indexes before code depends on them, and defer destructive column/table drops until after the prior release is retired.
3. **Never run destructive down-migrations or database resets:** Rolling back schema changes or restoring snapshots discards events ingested while the bad release was live. Keep the database intact.
4. **Rely on idempotent feed retries:** Because `POST /events` commits `events`, `document_revisions`, and `documents` in one atomic transaction:
   - Any event committed during the bad release remains safely persisted; if the feed retries it, `POST /events` returns `200 retry` without reapplying.
   - Any event that failed with `500`/`503` (or timed out) rolled back cleanly and can be retried safely by the upstream feed after rollback.

---

## Known Gaps and Next Priority

- **Known gaps:**
  - **Soft credential revocation:** `credentials` lacks a `revoked_at` column; revoking a compromised token currently requires deleting its row.
  - **Rejected-event audit log:** `409` conflicts are rolled back cleanly and logged with `event_id`/`document_id`, but are not persisted in a separate `rejected_events` table for post-hoc upstream debugging.
  - **Metrics & alerting:** Structured JSON logs record `latency_ms` and `status`, but there is no Prometheus/OpenTelemetry metrics endpoint or automated alert threshold yet.
  - **Per-credential rate limiting:** No request-rate throttling protects against a misbehaving feed loop.
- **Next priority:** Add `revoked_at` + a lightweight `rejected_events` audit table via an additive migration (`0002_...sql`), followed by log-based/metric alerting on sustained `503` and `409` spikes.

---

## Implementation decision

- **Split storage across `events`, `document_revisions`, and `documents` under a single `READ COMMITTED` transaction (`app/events.py`):**
  - `documents` stores **only the latest revision** per `(company_id, document_id)`. This guarantees at the data-model level that `POST /answers` can never fall back to an older revision when the latest revision is withdrawn or restricted to `finance`.
  - `document_revisions` stores **every revision ever seen (including stale ones)** with its `business_hash`, enabling `409 revision_conflict` detection even when a conflicting event targets an already-stale revision (as tested by `evt-010`).
  - `events` stores `(company_id, event_id)` and `payload_canonical` for key-order-independent `retry` (`200`) vs `event_id_conflict` (`409`).
- **Transaction-scoped concurrency control for Neon PgBouncer compatibility:** Per-document serialization uses `pg_advisory_xact_lock` and `SET LOCAL lock_timeout` / `SET LOCAL statement_timeout` under `READ COMMITTED`, with `prepare_threshold=None` on `psycopg_pool`. Using only transaction-scoped state makes the app safe behind Neon's `-pooler` endpoint while reserving the direct `MIGRATION_DATABASE_URL` for DDL and `scripts/migrate.py`.

---

## Test that caught my mistake

- **`duplicate_revision` vs. `stale` ordering (`tests/test_events_api.py::test_fixture_replay_fresh_and_second_run_and_final_state`):** In the initial pseudocode design (`DESIGN.md` / `REQUIREMENTS_CHECKLIST.md`), Step 3 set `status = duplicate_revision` on a matching `business_hash` in `document_revisions` without explicitly skipping Step 4. If execution falls through to Step 4 on a stale revision (such as `evt-004` on `terms-01` rev 2 after rev 3 is already applied), `2 < 3` overwrites `status` to `stale`. Short-circuiting Step 3 directly to Step 5 fixes this, and the fixture replay test verifies both runs end-to-end.
- **Real-Postgres concurrency verification (`tests/test_concurrency.py`):** Launches a live `uvicorn` process against Postgres 17 and fires barrier-synchronized threads across 3 rounds (`20` identical `event_id`s, `30` shuffled revisions, `10` duplicate revisions, and `2` conflicting revisions) to verify advisory-lock serialization, `READ COMMITTED` snapshot freshness, and PK wait/conflict handling that an in-memory mock cannot test.

---

## AI assistance

- **Where coding assistants helped:** Drafting the requirements/edge-case review (`REQUIREMENTS_CHECKLIST.md`), scaffolding the FastAPI service, Pydantic models, SQL migration runner, helper scripts, test suite, and documentation (`README.md`, `docs/OPERATIONS.md`).
- **What was executed and verified:**
  - Full automated test suite (`PYTEST_ADDOPTS="-v" make test`: `105 passed`, including `tests/test_concurrency.py` against local Docker Postgres 17, `tests/test_logging.py` log-redaction checks, and `tests/test_readyz.py`).
  - Disposable Neon branch migration rehearsal (`docs/evidence/neon_rehearsal.md`: `scripts/migrate.py` apply + idempotent re-run, `create_credentials.py`, `replay.py --expect fresh`, `smoke.py`, and branch cleanup).
  - Live Render + Neon verification (`docs/evidence/deploy_smoke.md`: `/healthz`, `/readyz`, fresh fixture replay, `smoke.py`, and cross-company/role isolation checks).
