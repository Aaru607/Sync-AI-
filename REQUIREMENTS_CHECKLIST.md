# Requirements Checklist, Fixture Walkthrough & Design Review

> **Sources reviewed:**
> - Brief: `/Users/mac/Downloads/Synq AI - FDE Candidate Exercise (1).md`
> - Fixtures: `/Users/mac/Downloads/events.jsonl`
> - Design: `/Users/mac/Downloads/Untitled_Document.md` (`DESIGN.md` content)

---

## 1. Requirements Checklist Mapped to `DESIGN.md`

Legend: **Covered** | **Partially Covered (GAP)** | **Not Covered (GAP)**

### A. Stack, Packaging, Database & Deployment Foundations

1. **Build the service in Python** (web framework and DB driver chosen by candidate).
   - **DESIGN.md:** `Stack` (`FastAPI, sync endpoints`, `psycopg 3 + psycopg_pool`).
   - **Status:** Covered.
2. **Use Neon Postgres for the deployed database.**
   - **DESIGN.md:** `Stack` (`Local DB` matches Neon major version), `Connections` (Neon `-pooler` vs direct host), `The /events transaction` (transaction-scoped advisory lock for Neon PgBouncer).
   - **Status:** Covered.
3. **Use versioned SQL migrations.**
   - **DESIGN.md:** `Stack` (plain numbered `.sql` files + ~50-line Python runner with checksum verification and one transaction per file), `Schema (migration 0001_init.sql)`.
   - **Status:** Covered.
4. **Run from a clean checkout with consistent dependency versions.**
   - **DESIGN.md:** `Stack` (`uv with a lockfile`).
   - **Status:** Partially Covered (GAP: `uv` lockfile is specified, but reproducible setup commands / `README` bootstrap workflow are not specified).
5. **Deployable from a container, with local Postgres for repeatable tests.**
   - **DESIGN.md:** `Stack` (`Postgres in docker compose`, `Google Cloud Run (or Fly.io/Render)` container-native hosting).
   - **Status:** Partially Covered (GAP: no `Dockerfile` design details — e.g., non-root runtime, image build/lockfile install, container entrypoint, healthcheck, or local container deployment fallback steps).

### B. Authentication, Credentials & Secrets

6. **Expose `POST /events` for an authenticated feed identity; derive `company_id` solely from the credential (never from request body).**
   - **DESIGN.md:** `Schema` (`companies`, `credentials` with `company_id`, `role`), `The /events transaction` (`Before any database work`: role `feed`, `401` bad token, `403` reader token, `company_id` from credential).
   - **Status:** Covered.
7. **Reader credentials must not be able to ingest events.**
   - **DESIGN.md:** `The /events transaction` (`Before any database work`: non-`feed` authenticated token returns `403`).
   - **Status:** Covered.
8. **Expose `POST /answers` for authenticated reader identities (`operations` and `finance`); feed credentials must not query answers.**
   - **DESIGN.md:** `Schema` (`role IN ('feed','reader_operations','reader_finance')`), `/answers logic` (`role must be reader_*, else 403`).
   - **Status:** Partially Covered (GAP: `/answers logic` specifies `403` for wrong role, but omits explicitly stating `401` for missing/malformed/unknown tokens).
9. **Generate server-side demo credentials for 2 feeds (`alder_feed` → Alder, `birch_feed` → Birch) and 4 readers (operations + finance per company).**
   - **DESIGN.md:** `Schema` (`credentials` table with `token_sha256`, `company_id`, `role`, `label`).
   - **Status:** Partially Covered (GAP: schema supports these 6 identities, but `DESIGN.md` does not specify how demo credentials are generated, seeded into Postgres, or supplied to the fixture replay script without committing plaintext secrets).
10. **Keep secrets out of source control, README, logs, and screenshots.**
    - **DESIGN.md:** `Stack` (`secret manager`), `Schema` (SHA-256 token hashing), `Logging` (never log tokens or `Authorization` header).
    - **Status:** Partially Covered (GAP: does not specify `.env.example` / `.gitignore` conventions, local secret injection, or safeguards against leaking DB URLs / headers in unhandled exception tracebacks and server access logs).

### C. `POST /events` Input Contract & Validation

11. **Accept one JSON event per request, without a `company` field; reject unknown fields.**
    - **DESIGN.md:** `The /events transaction` (`Before any database work`: Pydantic `extra="forbid"`, `company_id` from credential).
    - **Status:** Covered.
12. **Validate required core fields: `event_id` (non-empty string), `document_id` (non-empty string), `revision` (positive integer), `operation` (`upsert` | `withdraw`).**
    - **DESIGN.md:** `The /events transaction` (`Before any database work`: `StrictInt` revision with `1 <= revision <= 2^63-1`, non-empty strings, `Literal` operation).
    - **Status:** Covered (see Section 3 for whitespace-only strings and NUL-byte edge cases).
13. **Validate conditional fields: `supplier`, `visibility` (`operations` | `finance`), and `excerpt` required on `upsert` and omitted on `withdraw`.**
    - **DESIGN.md:** `The /events transaction` (`Before any database work`: `Literal` visibility, three fields required on `upsert` and forbidden on `withdraw`).
    - **Status:** Covered (see Section 3 regarding explicit `null` values on `withdraw`).
14. **Return `4xx` on malformed input without mutating document state.**
    - **DESIGN.md:** `The /events transaction` (`Before any database work`: Pydantic validation + 64 KB body cap → `413`, all before any DB write).
    - **Status:** Covered.

### D. `POST /events` Ordering, Withdrawal, Deduplication & Concurrency Semantics

15. **Higher revision replaces current document state (`applied`); older revision is recorded as `stale` and leaves current state untouched.**
    - **DESIGN.md:** `Schema` (`documents`, `document_revisions`, `events`), `The /events transaction` (Step 4).
    - **Status:** Covered.
16. **Withdrawal at the highest revision leaves a tombstone marker so delayed older records cannot restore the document; a subsequent higher `upsert` may restore it.**
    - **DESIGN.md:** `Schema` (`documents.withdrawn BOOL`, `current_revision`), `The /events transaction` (Step 4: `withdraw` upserts `withdrawn=true`, content `NULL`; lower revisions see `revision < current` → `stale`; higher `upsert` replaces row).
    - **Status:** Covered (verify `ON CONFLICT DO UPDATE` explicitly sets `withdrawn = FALSE` on restore).
17. **Same `event_id` with identical JSON fields and values (ignoring key order) is a `retry`: return `2xx` without reapplying.**
    - **DESIGN.md:** `The /events transaction` (`Canonicalize` with `sort_keys=True`, Step 2: `ON CONFLICT (company_id, event_id) DO NOTHING`, matching `payload_canonical` → `ROLLBACK, 200 {status: "retry", original_status}`).
    - **Status:** Covered.
18. **Same `event_id` with changed contents returns `409`.**
    - **DESIGN.md:** `The /events transaction` (Step 2: mismatching `payload_canonical` → `ROLLBACK, 409 event_id_conflict`).
    - **Status:** Covered.
19. **New `event_id` with the same `(document_id, revision)` and identical business fields (`operation`, `supplier`, `visibility`, `excerpt`) returns `2xx` with status `duplicate_revision`.**
    - **DESIGN.md:** `The /events transaction` (`business_hash`, Step 3).
    - **Status:** Partially Covered (GAP / Bug in pseudocode: Step 3 sets `status = duplicate_revision` but does not explicitly skip Step 4; falling through to Step 4 would overwrite `status` to `stale` for stale duplicates or hit no branch when `revision == current`).
20. **New `event_id` with the same `(document_id, revision)` and different business fields returns `409`, even if that revision is already stale.**
    - **DESIGN.md:** `Schema` (`document_revisions` stores every seen revision including stale), `The /events transaction` (Step 3: different `business_hash` → `ROLLBACK, 409 revision_conflict`).
    - **Status:** Covered.
21. **Make event recording and document update atomic; allow safe retry after a database error.**
    - **DESIGN.md:** `The /events transaction` (single `READ COMMITTED` transaction wrapping Steps 1–5; rollback leaves no partial state; post-commit lost response is handled as `retry`).
    - **Status:** Covered.
22. **Simultaneous valid requests must preserve both deduplication rules and the highest revision.**
    - **DESIGN.md:** `The /events transaction` (Step 1 `pg_advisory_xact_lock` per `(company_id, document_id)` + Step 2 `events` PK `(company_id, event_id)` + `READ COMMITTED`).
    - **Status:** Covered (see Section 3 for concurrent same-`event_id` across different `document_id`s).
23. **Return machine-readable `2xx` statuses for `applied`, `stale`, `retry`, and `duplicate_revision`.**
    - **DESIGN.md:** `The /events transaction` (Step 2 and Step 5/COMMIT return `200` JSON with `status`).
    - **Status:** Covered (minor inconsistency: Step 2 `retry` payload omits `event_id`, `document_id`, `revision`).
24. **Isolate companies completely even when `event_id`, `document_id`, and `supplier` overlap.**
    - **DESIGN.md:** `Schema` (all composite PKs start with `company_id`), `The /events transaction`, `/answers logic`.
    - **Status:** Covered.

### E. `POST /answers` Semantics & Access Control

25. **Support `"What are the payment terms?"` ignoring case and surrounding whitespace; reject out-of-scope questions with a documented `4xx`.**
    - **DESIGN.md:** `/answers logic` (`extra="forbid"`, `question.strip().casefold() == "what are the payment terms?"`, else `400 unsupported_question`).
    - **Status:** Covered.
26. **Match `supplier` by case-insensitive exact match after trimming.**
    - **DESIGN.md:** `Schema` (`supplier_norm`), `/answers logic` (`WHERE company_id=%s AND supplier_norm=%s ...`).
    - **Status:** Covered (explicitly standardize `supplier.strip().casefold()` on both write and read and reject empty/whitespace-only supplier).
27. **Use only the latest revision of each document; withdrawn documents and inaccessible latest revisions must never contribute evidence (no fallback to older revisions).**
    - **DESIGN.md:** `Schema` (`documents` holds only the latest revision), `/answers logic` (`AND NOT withdrawn AND visibility = ANY(%s)`).
    - **Status:** Covered.
28. **Enforce role visibility: Finance sees `operations` and `finance`; Operations sees only `operations`.**
    - **DESIGN.md:** `/answers logic` (`operations` → `{operations}`, `finance` → `{operations, finance}`).
    - **Status:** Covered.
29. **Return identical response shape and HTTP status when the supplier is absent, withdrawn, or only has inaccessible evidence.**
    - **DESIGN.md:** `/answers logic` (always `200 {status, supplier, net_days, citations}`; explicitly notes non-leakage design).
    - **Status:** Covered.
30. **Extract payment terms only from lines matching `Payment terms: net N days.` (`N` positive integer); treat all other text as document content.**
    - **DESIGN.md:** `/answers logic` (`splitlines()` + regex `^Payment terms: net ([1-9][0-9]*) days\.$`).
    - **Status:** Covered.
31. **Aggregate visible supporting lines across documents: all agree → `answered` (`net_days` + `citations`); none → `insufficient_evidence`; disagree → `conflicting_evidence` (`citations`, `net_days: null`). Each citation contains `document_id`, `revision`, and exact supporting line. A newer revision replaces only its own document, never another document.**
    - **DESIGN.md:** `/answers logic` & `Schema` (`documents` keyed by `(company_id, document_id)`).
    - **Status:** Covered (see Section 3 for deterministic citation ordering and multi-line excerpts).
32. **Never return other companies' records or restricted evidence in responses or logs.**
    - **DESIGN.md:** `Schema`, `/answers logic`, `Logging` (structured JSON logs excluding excerpts, tokens, `Authorization` header, and citations, plus a log-capture assertion test).
    - **Status:** Covered.

### F. Deployment, Evidence, Testing & Operations (Section 3, Fixture Replay, Live Review)

33. **Provide a fixture replay command/script that replays `events.jsonl` in file order (unwrapping `feed` and `event`, sending only `event` with the matching feed credential) and continues past expected errors (like `evt-010`'s `409`) on subsequent runs.**
    - **DESIGN.md:** **Not Covered (GAP).** `DESIGN.md` mentions `evt-010` only to justify `document_revisions`; it does not design the replay script, credential mapping config, or continue-on-expected-error behavior.
34. **Document DB connections (`DATABASE_URL` vs `MIGRATION_DATABASE_URL`), pooled vs direct rationale, and whether transactions depend on session state.**
    - **DESIGN.md:** `Connections`, `The /events transaction` (`_xact_` advisory lock, `prepare_threshold=None`, small app pool max 5).
    - **Status:** Covered.
35. **Deploy to a sandbox backed by Neon and run a real smoke check proving it can read Neon.**
    - **DESIGN.md:** **Partially Covered (GAP).** Hosting (`Cloud Run` / `Fly.io` / `Render`) and Neon URLs are listed, but no `/healthz` or `/readyz` endpoint (executing a live DB check such as `SELECT 1`) and no smoke-check command are specified.
36. **Run and show a short migration rehearsal on a disposable database or Neon branch.**
    - **DESIGN.md:** **Not Covered (GAP).** No Neon branch / disposable DB migration rehearsal procedure or verification checklist is specified.
37. **Document how to stop a bad release without losing newly ingested records.**
    - **DESIGN.md:** **Partially Covered (GAP).** `Stack` mentions Cloud Run "revision rollback" in passing, but does not design backward-compatible (expand/contract) schema changes, traffic rollback steps, or data-preservation guarantees for records ingested during the bad release.
38. **Provide CLI examples and a local fallback if the live demo is offline.**
    - **DESIGN.md:** **Not Covered (GAP).**
39. **Provide executable tests for: (a) higher-revision withdrawal followed by stale update, (b) retries and conflicting revisions, (c) wrong-company and wrong-role isolation, and (d) concurrent requests / separate real Postgres connections using an extra concurrency fixture showing actual statuses and final state.**
    - **DESIGN.md:** **Not Covered (GAP).** `DESIGN.md` only mentions local Postgres in `docker compose`, using `MIGRATION_DATABASE_URL` for session-behavior tests, and one log-redaction test — no test suite plan or extra concurrency fixture is defined.
40. **Add an operations note covering: readiness checks, diagnosing repeated post-deploy errors, helping a customer verify an answer, known gaps & next priority, one implementation decision example, and one test that caught/would catch a mistake.**
    - **DESIGN.md:** **Not Covered (GAP).** Structured JSON logging helps with error diagnosis, and rationale points exist, but there is no readiness endpoint, no customer answer-verification workflow (especially given citations/excerpts are redacted from logs), and no ops runbook structure.
41. **Briefly disclose coding assistant usage and which behavior was personally verified (Live review requirement).**
    - **DESIGN.md:** **Not Covered (GAP — submission/README item).**

---

## 2. Line-by-Line Walkthrough of `fixtures/events.jsonl`

> **Assumptions under `DESIGN.md`:**
> - `alder_feed` resolves to `company_id = alder`; `birch_feed` resolves to `company_id = birch`.
> - **Important caveat on Line 6 (`evt-004`):** Assumes the Step 3 → Step 4 pseudocode bug in `DESIGN.md` is fixed so that a matching `business_hash` in Step 3 (`status = duplicate_revision`) **skips Step 4** and proceeds straight to Step 5. (Without that fix, Line 6 would fall into Step 4, see `2 < 3`, and erroneously return `stale`.)
> - On the **second replay**, the database retains all committed rows from the first run, and the replay client continues through all 12 lines in file order.

| Line | Feed (Company) | `event_id` | `document_id` | Rev | Op | Key Payload Summary | Fresh DB: HTTP & Response `status` | Fresh DB State Transition | Second Replay: HTTP & Response `status` | Why (Second Replay) |
| ---: | --- | --- | --- | ---: | --- | --- | --- | --- | --- | --- |
| **1** | `alder_feed` (`alder`) | `evt-001` | `terms-01` | 1 | `upsert` | `Kite Bearings`, `operations`, `net 30 days.` | **`200` — `applied`** | Inserts `events(alder, evt-001)`, `document_revisions(alder, terms-01, 1)`, and `documents(alder, terms-01, rev=1, ops)`. | **`200` — `retry`** (`original_status: "applied"`) | `(alder, evt-001)` already in `events` with identical canonical payload → Step 2 rollback + `retry`. |
| **2** | `birch_feed` (`birch`) | `evt-001` | `terms-01` | 1 | `upsert` | `Kite Bearings`, `operations`, `net 90 days.` | **`200` — `applied`** | Distinct `company_id` (`birch`), so no collision with Line 1. Inserts `events`, `document_revisions`, and `documents(birch, terms-01, rev=1, ops)`. | **`200` — `retry`** (`original_status: "applied"`) | `(birch, evt-001)` already in `events` with identical canonical payload → Step 2 `retry`. |
| **3** | `alder_feed` (`alder`) | `evt-002` | `terms-01` | 3 | `upsert` | `Kite Bearings`, `finance`, `net 45 days.` | **`200` — `applied`** | `3 > 1` → replaces `documents(alder, terms-01)` with `rev=3, finance, net 45` (hiding `terms-01` from `operations` readers with no fallback to rev 1). | **`200` — `retry`** (`original_status: "applied"`) | `(alder, evt-002)` already in `events` with identical canonical payload → Step 2 `retry`. |
| **4** | `alder_feed` (`alder`) | `evt-003` | `terms-01` | 2 | `upsert` | `Kite Bearings`, `operations`, `net 60 days.` | **`200` — `stale`** | Records `(alder, terms-01, 2)` in `document_revisions` (crucial for Lines 6 & 12), sees `2 < 3`, leaves `documents` untouched at rev 3. | **`200` — `retry`** (`original_status: "stale"`) | `(alder, evt-003)` already in `events` with identical canonical payload → Step 2 `retry`. |
| **5** | `alder_feed` (`alder`) | `evt-002` | `terms-01` | 3 | `upsert` | Identical to Line 3 | **`200` — `retry`** (`original_status: "applied"`) | Step 2 PK conflict on `(alder, evt-002)` with identical `payload_canonical` → `ROLLBACK`, not re-inserted, `documents` untouched. | **`200` — `retry`** (`original_status: "applied"`) | Same Step 2 PK conflict on `(alder, evt-002)` with identical payload → `retry`. |
| **6** | `alder_feed` (`alder`) | `evt-004` | `terms-01` | 2 | `upsert` | New `event_id`; identical business fields to Line 4 | **`200` — `duplicate_revision`** *(requires skipping Step 4)* | Step 2 inserts `(alder, evt-004)`; Step 3 finds `(alder, terms-01, 2)` in `document_revisions` with matching `business_hash` → sets `duplicate_revision`, skips Step 4, commits `events`. | **`200` — `retry`** (`original_status: "duplicate_revision"`) | `(alder, evt-004)` WAS committed in `events` on run 1, so Step 2 fires **before** Step 3 and returns `retry` with `original_status: "duplicate_revision"`. |
| **7** | `alder_feed` (`alder`) | `evt-005` | `terms-02` | 1 | `upsert` | `Kite Bearings`, `operations`, `net 30 days.` | **`200` — `applied`** | New document `terms-02` for Alder → inserts `documents(alder, terms-02, rev=1, ops, net 30)`. Does not overwrite `terms-01`. | **`200` — `retry`** (`original_status: "applied"`) | `(alder, evt-005)` already in `events` with identical canonical payload → Step 2 `retry`. |
| **8** | `alder_feed` (`alder`) | `evt-006` | `terms-03` | 4 | `withdraw` | No `supplier`/`visibility`/`excerpt` | **`200` — `applied`** | No prior row in `documents` → inserts tombstone `documents(alder, terms-03, rev=4, withdrawn=true, content=NULL)` and `document_revisions(alder, terms-03, 4)`. | **`200` — `retry`** (`original_status: "applied"`) | `(alder, evt-006)` already in `events` with identical canonical payload → Step 2 `retry`. |
| **9** | `alder_feed` (`alder`) | `evt-007` | `terms-03` | 3 | `upsert` | `Finch Metals`, `operations`, `net 60 days.` | **`200` — `stale`** | Records rev 3 in `document_revisions`; `3 < 4` → `documents(alder, terms-03)` stays withdrawn (tombstone blocks resurrection). | **`200` — `retry`** (`original_status: "stale"`) | `(alder, evt-007)` already in `events` with identical canonical payload → Step 2 `retry`. |
| **10** | `alder_feed` (`alder`) | `evt-008` | `terms-04` | 1 | `upsert` | `Cedar Components`, `operations`, no `Payment terms: net N days.` line | **`200` — `applied`** | Valid upsert; inserts `documents(alder, terms-04, rev=1, ops)` (term extraction happens at query time, not ingest). | **`200` — `retry`** (`original_status: "applied"`) | `(alder, evt-008)` already in `events` with identical canonical payload → Step 2 `retry`. |
| **11** | `alder_feed` (`alder`) | `evt-009` | `terms-05` | 2 | `upsert` | `Wren Plastics`, `finance`, `net 75 days.` | **`200` — `applied`** | First seen at rev 2 → inserts `documents(alder, terms-05, rev=2, finance, net 75)`. | **`200` — `retry`** (`original_status: "applied"`) | `(alder, evt-009)` already in `events` with identical canonical payload → Step 2 `retry`. |
| **12** | `alder_feed` (`alder`) | `evt-010` | `terms-01` | 2 | `upsert` | `Kite Bearings`, `operations`, `net 61 days.` (conflicts with Line 4's rev 2) | **`409` — `revision_conflict`** | Step 3 finds `(alder, terms-01, 2)` in `document_revisions` with **different** `business_hash` (even though rev 2 is stale) → **`ROLLBACK`** (`evt-010` is **not** stored in `events`). | **`409` — `revision_conflict`** | Because `409`s are rolled back and not persisted in `events`, Step 2 inserts `evt-010` fresh, Step 3 hits the exact same `business_hash` mismatch against `document_revisions(alder, terms-01, 2)`, and rolls back with `409` again. |

### Resulting Expected `/answers` State After Replay (Cross-Check)

| Reader Identity | Supplier | Expected HTTP & `status` | `net_days` | Citations |
| --- | --- | --- | --- | --- |
| Alder Operations | `Kite Bearings` | `200` — `answered` | `30` | `[terms-02 rev 1]` (`terms-01` rev 3 is `finance`-only; no fallback to rev 1) |
| Alder Finance | `Kite Bearings` | `200` — `conflicting_evidence` | `null` | `[terms-01 rev 3 ("net 45"), terms-02 rev 1 ("net 30")]` |
| Birch Operations / Finance | `Kite Bearings` | `200` — `answered` | `90` | `[terms-01 rev 1]` |
| Alder Operations / Finance | `Finch Metals` | `200` — `insufficient_evidence` | `null` | `[]` (`terms-03` withdrawn at rev 4; rev 3 was stale) |
| Alder Operations / Finance | `Cedar Components` | `200` — `insufficient_evidence` | `null` | `[]` (no matching `Payment terms: net N days.` line) |
| Alder Operations | `Wren Plastics` | `200` — `insufficient_evidence` | `null` | `[]` (`terms-05` is `finance`-only; indistinguishable from absent supplier) |
| Alder Finance | `Wren Plastics` | `200` — `answered` | `75` | `[terms-05 rev 2]` |

---

## 3. Edge Cases Missed by `DESIGN.md`

### A. `/events` Transaction & Concurrency Edge Cases

1. **Step 3 → Step 4 fall-through bug on `duplicate_revision` (and missing `revision == current` branch).**
   - `DESIGN.md` sets `status = duplicate_revision` in Step 3 when `business_hash` matches, then proceeds to Step 4 (`no row OR revision > current` / `revision < current`).
   - Falling through corrupts the status of stale duplicate revisions (e.g., `evt-004` would become `stale` instead of `duplicate_revision`) and leaves `revision == current` unhandled.
   - **Mitigation:** Short-circuit directly from Step 3 to Step 5 (`UPDATE events SET status = 'duplicate_revision'`) whenever `document_revisions` already contains `(company_id, document_id, revision)` with a matching `business_hash`.
2. **Same `event_id` submitted concurrently for two *different* `document_id`s.**
   - Step 1 locks `(company_id, document_id)`. Two concurrent requests with the same `event_id` and different `document_id`s acquire different advisory locks and race at Step 2 (`INSERT INTO events ... ON CONFLICT DO NOTHING`).
   - Postgres still serializes them on the `(company_id, event_id)` PK index, and `ON CONFLICT DO NOTHING` waits for the first transaction to commit or roll back. However, `DESIGN.md` omits the explicit `SELECT payload_canonical, status FROM events WHERE company_id = %s AND event_id = %s` after `DO NOTHING` returns 0 rows. (Note: under `READ COMMITTED`, if the first transaction rolls back on `409`, the second transaction's `INSERT` succeeds normally; if the first commits, `DO NOTHING` returns 0 rows and the subsequent `SELECT` reads the committed row.)
3. **Restoring a previously withdrawn document at a higher `upsert` revision.**
   - Step 4 explicitly mentions setting `withdrawn = true` and content `NULL` on `withdraw`, but does not explicitly state that a higher-revision `upsert` must reset `withdrawn = false` alongside updating `supplier`, `supplier_norm`, `visibility`, and `excerpt`.
4. **Inconsistent `retry` response schema.**
   - Step 2 returns `{status: "retry", original_status}`, omitting `event_id`, `document_id`, and `revision` that Step 5 returns on `applied`/`stale`/`duplicate_revision`. Returning a uniform shape (`{status, event_id, document_id, revision, original_status?}`) avoids brittle callers.
5. **Advisory lock key delimiter & lock/statement timeouts.**
   - `company_id || ':' || document_id` has a minor delimiter ambiguity if IDs contain `:` (use a length-prefixed or NUL-delimited key; hash collisions only over-serialize and cannot deadlock because each transaction acquires at most one advisory lock).
   - No `SET LOCAL lock_timeout` or `SET LOCAL statement_timeout` is specified; a stalled connection holding a document lock could block writers indefinitely.

### B. Validation, Canonicalization & HTTP Payload Edge Cases

6. **Whitespace-only strings and NUL bytes (`\x00`).**
   - Checking only `min_length=1` allows `"   "` for `event_id`, `document_id`, or `supplier`.
   - PostgreSQL `TEXT` columns reject strings containing `\x00` with a database error (`500`) unless rejected a                     s `4xx` during Pydantic validation.
7. **Explicit `null` fields on `withdraw` vs omitted fields.**
   - The brief states: *"Omit these three fields on `withdraw`."* A naive Pydantic model with `supplier: Optional[str] = None` accepts `{"operation":"withdraw","supplier":null}` and could canonicalize it identically to an omitted-field payload. Use discriminated unions (`UpsertEvent | WithdrawEvent`) with `extra="forbid"` so presence of `supplier`/`visibility`/`excerpt` (even as `null`) on `withdraw` is strictly rejected with `4xx`.
8. **Trimming before canonicalization / `business_hash` would break retry & conflict semantics.**
   - `supplier` (and `excerpt`) must **not** be trimmed or casefolded before computing `payload_canonical` or `business_hash`; otherwise `"Kite Bearings"` and `" Kite Bearings "` would be misclassified as a retry or duplicate instead of a `409` conflict. Compute `supplier_norm = supplier.strip().casefold()` only for the `documents.supplier_norm` column.
9. **Duplicate JSON keys in raw payloads and non-object JSON bodies.**
   - Standard `json.loads` silently accepts duplicate keys (keeping the last), e.g., `{"revision": 1, "revision": 2}`. Decide whether to reject duplicate keys with a custom parser hook or document standard JSON behavior.
   - Ensure non-object JSON (`[]`, `"str"`, `null`), invalid JSON, and invalid UTF-8 cleanly return `400`/`422`, not `500`.
10. **Chunked request bodies bypassing `Content-Length` size cap.**
    - Enforcing the 64 KB (`413`) limit solely via the `Content-Length` header fails for `Transfer-Encoding: chunked` requests or spoofed headers. Enforce the cap while streaming the request body before JSON parsing.

### C. `/answers` Query, Parsing & Information-Leakage Edge Cases

11. **Multiple `Payment terms:` lines inside a single document excerpt.**
    - One document can contain two matching lines with **different** values (must return `conflicting_evidence` with both lines cited, not short-circuit on the first match) or two **identical** lines (must decide and document whether duplicate identical lines from the same document emit two citations or are deduplicated).
12. **Python `str.splitlines()` Unicode line-break quirks & extreme `N` values.**
    - `str.splitlines()` splits on control/Unicode characters (`\x0b`, `\x0c`, `\x1c`–`\x1e`, `\x85`, `\u2028`, `\u2029`), not just `\n`/`\r\n`/`\r`. Splitting on normalized `\r\n`/`\r`/`\n` is more predictable.
    - Very large `N` (e.g., thousands of digits) matches `^[1-9][0-9]*$` and may hit Python's `sys.set_int_max_str_digits` limit (`4300` digits) or break 64-bit JSON consumers unless bounded or documented.
13. **Non-deterministic `citations` ordering.**
    - The `/answers` SQL query has no `ORDER BY` clause, so Postgres can return documents in arbitrary order depending on heap layout or `VACUUM`. Add `ORDER BY document_id ASC` (and preserve excerpt line order).
14. **Supplier casing echo leak & empty `supplier` validation on `POST /answers`.**
    - `DESIGN.md` does not specify validating `supplier` on `POST /answers` (empty/whitespace `supplier` should return `4xx`, not `200 insufficient_evidence`).
    - The echoed `supplier` field in the response must echo the caller's (trimmed) input string — never a stored `supplier` string from `documents` — so differing capitalization can never reveal whether a hidden/finance-only supplier exists.
15. **Missing explicit `401` vs `403` specification on `POST /answers`.**
    - `/answers logic` only mentions `else 403`; ensure missing/invalid/malformed `Authorization` headers return `401`, while a valid `feed` credential returns `403`.
16. **Python `casefold()` vs Postgres `LOWER()` consistency.**
    - `DESIGN.md` does not explicitly define how `supplier_norm` is populated. Always compute `supplier.strip().casefold()` in Python on both ingest and query so matching is locale-independent and guaranteed consistent.

### D. Schema, Migrations, Pool & Operational Edge Cases

17. **Missing secondary index and DB `CHECK` constraints.**
    - `documents` has no index on `(company_id, supplier_norm)` (e.g., partial index `WHERE NOT withdrawn`), causing full per-company scans on `/answers`.
    - Add DB-level `CHECK` constraints (`revision >= 1`, valid `operation`/`visibility`/`status` enums, and `withdrawn` vs content-column nullability invariant) as defense-in-depth.
18. **Concurrent migration execution & cross-OS checksum drift.**
    - Running migrations on app startup can race across multiple Cloud Run instances unless guarded by a migration advisory lock (on direct `MIGRATION_DATABASE_URL`) or executed as a dedicated pre-deploy migration job.
    - Normalize line endings (`\r\n` → `\n`) before computing migration checksums to avoid false mismatch failures across OS environments.
19. **Neon scale-to-zero cold starts, stale pooled connections & missing readiness endpoint.**
    - Neon suspends idle compute; `psycopg_pool` needs appropriate `connect_timeout`, `max_lifetime`/`max_idle`, and `check=ConnectionPool.check_connection` to recover cleanly from server-closed connections.
    - Add `/healthz` (process alive) and `/readyz` (live `SELECT 1` against Neon) for deployment probes and the required smoke check.
20. **Accidental secret/excerpt leakage in `422` error responses or unhandled exception logs.**
    - FastAPI's default `RequestValidationError` handler echoes offending input values in the HTTP response and can surface request payloads in error logs. Override validation/unhandled exception handlers so raw request bodies, `excerpt` text, `Authorization` headers, and DB connection strings are never logged.
21. **Credential revocation / auditability.**
    - `credentials` has no `revoked_at` column; revoking a compromised token requires deleting the row rather than soft-disabling it.
