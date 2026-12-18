# Synq Procurement Payment Terms Service

This service ingests multi-tenant supplier document feeds (`POST /events`) with idempotent retries, strict revision ordering, and withdrawal tombstones so delayed or duplicate records never resurrect old state. It answers structured procurement queries (`POST /answers`) about supplier payment terms using only each document's latest revision and the caller's role visibility (`operations` vs. `finance`), returning exact citations without leaking restricted or cross-company data. Built with FastAPI, `psycopg` 3 (`psycopg_pool`), plain numbered SQL migrations, and Neon Postgres; see [DESIGN.md](DESIGN.md) for the full architecture and [docs/OPERATIONS.md](docs/OPERATIONS.md) for the operations runbook.

**Deployed Demo:** https://sync-ai-7m3d.onrender.com  
*(Render's free tier spins down when idle, so the first request after inactivity can take up to 60 seconds while the service wakes.)*

---

## Prerequisites

- Python 3.12 and [`uv`](https://docs.astral.sh/uv/)
- Docker and Docker Compose (for Postgres 17 and local container builds)
- `make` and `curl`

---

## Clean-Checkout Setup (Local Development)

1. **Create local `.env` from the template** (`.env` is gitignored):
   ```bash
   cp .env.example .env
   ```
2. **Start local Postgres 17 and install pinned dependencies:**
   ```bash
   make up
   uv sync
   ```
3. **Apply versioned SQL migrations** (uses `MIGRATION_DATABASE_URL` from `.env`):
   ```bash
   make migrate
   ```
4. **Seed companies (`alder`, `birch`) and 6 demo credentials** (writes plaintext tokens once to gitignored `.demo-credentials.json`, mode `0600`):
   ```bash
   set -a; . ./.env; set +a
   uv run python scripts/create_credentials.py
   ```
   *(Re-running refuses unless `--rotate` is passed.)*
5. **Start the API server** (uses `DATABASE_URL` from `.env`):
   ```bash
   make run
   ```

### Fixture Replay

- **Local fresh DB run** (11 `200` responses + 1 intentional `409` on `evt-010`):
  ```bash
  make replay
  ```
- **Local second run** (expects `retry` for `evt-001`–`evt-009` and `409` for `evt-010`):
  ```bash
  EXPECT=second make replay
  ```
- **Deployed production demo** (the initial fresh replay has already been run against production, so later runs must use `--expect second`):
  ```bash
  uv run python scripts/replay.py \
    --base-url https://sync-ai-7m3d.onrender.com \
    --credentials .demo-credentials.neon.json \
    --expect second
  ```

---

## Tests

Tests run against an isolated `synq_test` database configured via `TEST_DATABASE_URL` (auto-created, migrated, truncated between tests except `schema_migrations`, and seeded in-process so dev data and `.demo-credentials*.json` are never touched):

```bash
PYTEST_ADDOPTS="-v" make test
```

Run the concurrency suite directly with verbose counts and final DB rows:

```bash
set -a; . ./.env; set +a
uv run pytest -v -s tests/test_concurrency.py
```

**What `tests/test_concurrency.py` proves and why it uses real Postgres:**  
`tests/test_concurrency.py` launches a live `uvicorn` subprocess against `synq_test` and fires barrier-synchronized threads (`ThreadPoolExecutor` + `threading.Barrier` + `httpx`) across four scenarios from `fixtures/concurrency_events.jsonl` (3 rounds each):
- 20 simultaneous requests with the same `event_id` → `1 applied`, `19 retry`
- 30 shuffled revisions (`1..30`) for one document → `current_revision = 30`, `30` revision rows, `applied + stale = 30`
- 10 simultaneous requests with distinct `event_id`s and identical `(document_id, revision, business_fields)` → `1 applied`, `9 duplicate_revision`
- 2 simultaneous requests with distinct `event_id`s, identical `(document_id, revision)`, and conflicting excerpts → `1 applied (200)`, `1 revision_conflict (409)`

An in-memory mock cannot prove these invariants because correctness depends on PostgreSQL's `pg_advisory_xact_lock`, unique primary-key wait/conflict resolution on `(company_id, event_id)`, and `READ COMMITTED` snapshot freshness after lock acquisition.

---

## Container Build & Deployment (Render + Neon)

### Local Container Build & Run

The multi-stage [Dockerfile](Dockerfile) installs locked dependencies with `uv`, bundles `app/`, `migrations/`, and `scripts/`, drops privileges to non-root `appuser`, and binds `0.0.0.0` on `${PORT:-8000}`:

```bash
docker build -t synq-service:local .
set -a; . ./.env; set +a
docker run --rm -p 8000:8000 --network <compose_network> -e DATABASE_URL="$DATABASE_URL" synq-service:local
```

The web process requires **only** `DATABASE_URL` (`MIGRATION_DATABASE_URL` is used only by `scripts/migrate.py` and `scripts/create_credentials.py`).

### Render + Neon Deployment Flow

1. Deploy the repository as a Docker web service on Render (using [Dockerfile](Dockerfile)).
2. Configure `DATABASE_URL` in Render's secret environment settings using Neon's **pooled** endpoint (`-pooler`).
3. From a trusted admin environment with `MIGRATION_DATABASE_URL` set to Neon's **direct** endpoint:
   ```bash
   uv run python scripts/migrate.py
   uv run python scripts/create_credentials.py --output .demo-credentials.neon.json
   ```
4. Verify readiness and seed/smoke-check the deployed service:
   ```bash
   uv run python scripts/replay.py \
     --base-url https://sync-ai-7m3d.onrender.com \
     --credentials .demo-credentials.neon.json \
     --expect fresh
   ```
   ```bash
   BASE_URL=https://sync-ai-7m3d.onrender.com \
   READER_TOKEN="$TOKEN" \
     uv run python scripts/smoke.py
   ```

---

## Database Connections (`DATABASE_URL` vs. `MIGRATION_DATABASE_URL`)

| Workload | Env Variable | Neon Endpoint | Why |
| --- | --- | --- | --- |
| FastAPI web service | `DATABASE_URL` | **Pooled** (`-pooler`) | PgBouncer transaction pooling handles many short transactions safely because `/events` and `/answers` use only transaction-scoped state (`pg_advisory_xact_lock`, `SET LOCAL lock_timeout`, `SET LOCAL statement_timeout`, `READ COMMITTED`), `prepare_threshold=None`, checkout validation (`check_connection`), `connect_timeout=10`, and `max_size=5`. |
| Migrations & credential seeding | `MIGRATION_DATABASE_URL` | **Direct** (non-pooler) | DDL transactions and `scripts/migrate.py`'s session-level `pg_advisory_lock` require a direct session without PgBouncer transaction-mode multiplexing. |
| Automated tests | `TEST_DATABASE_URL` | Local `synq_test` | Isolates schema setup, truncation, and concurrency runs from dev and Neon databases. |

---

## Secrets Management

- **Platform secrets:** Supply `DATABASE_URL` via Render's secret environment variables (and `MIGRATION_DATABASE_URL` only in the operator shell during migrations/seeding).
- **API tokens:** Generated server-side with `secrets.token_urlsafe(32)`, stored in PostgreSQL solely as SHA-256 hex digests, written once to gitignored `0600` files (`.demo-credentials*.json`), and shared privately.
- **Zero-leak rule:** Never commit or paste tokens, passwords, DB URLs, or `Authorization` headers into git, `README.md`, logs, or screenshots. Application logs emit allowlisted metadata (`request_id`, `company_id`, `event_id`, `document_id`, `status`, `http_status`, `latency_ms`) and never log excerpts, citations, or auth headers.

---

## `curl` Examples

Set `BASE_URL` and `$TOKEN` in your shell first (tokens are never hardcoded):

```bash
export BASE_URL="https://sync-ai-7m3d.onrender.com"
export TOKEN="<paste-feed-or-reader-token>"
```

**Liveness and readiness:**

```bash
curl -sS -i --max-time 90 "$BASE_URL/healthz"
curl -sS -i --max-time 90 "$BASE_URL/readyz"
```

**Ingest an upsert or withdrawal (`POST /events` with a feed token):**

```bash
curl -sS -i -X POST "$BASE_URL/events" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"event_id":"demo-001","document_id":"terms-99","revision":1,"operation":"upsert","supplier":"Kite Bearings","visibility":"operations","excerpt":"Schedule A.\nPayment terms: net 30 days."}'
```

```bash
curl -sS -i -X POST "$BASE_URL/events" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"event_id":"demo-002","document_id":"terms-99","revision":2,"operation":"withdraw"}'
```

**Query payment terms (`POST /answers` with an `operations` or `finance` reader token):**

```bash
curl -sS -i -X POST "$BASE_URL/answers" \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer $TOKEN" \
  -d '{"supplier":"Kite Bearings","question":"What are the payment terms?"}'
```

---

## Migration Rehearsal Summary

A full end-to-end migration rehearsal was executed on a disposable Neon branch (`rehearsal-1218`) branched from `production` (leaving `production` untouched during rehearsal):
1. Applied `0001_init.sql` with `scripts/migrate.py` over the **direct** connection, verified the idempotent second run (`No pending migrations`), and inspected `schema_migrations`.
2. Seeded `.demo-credentials.rehearsal.json` over the **direct** connection.
3. Ran the app locally against `rehearsal-1218`'s **pooled** connection and verified `replay.py --expect fresh` and `smoke.py` passed.
4. Deleted `rehearsal-1218` and `.demo-credentials.rehearsal.json`, confirming only `production` remained.

Full sanitized outputs are recorded in [docs/evidence/neon_rehearsal.md](docs/evidence/neon_rehearsal.md).

---

## Offline Fallback

If the hosted demo is offline or unreachable:

1. Start the full stack locally with Docker Compose (`make up`, `make migrate`, `create_credentials.py`, `make run`) and run `make replay` / `EXPECT=second make replay` / `make test`.
2. Review pre-recorded sanitized evidence in:
   - [docs/evidence/deploy_smoke.md](docs/evidence/deploy_smoke.md) — live Render `/healthz`, `/readyz`, fresh replay, `smoke.py`, and role/visibility isolation checks
   - [docs/evidence/neon_rehearsal.md](docs/evidence/neon_rehearsal.md) — Neon branch migration rehearsal and cleanup evidence
