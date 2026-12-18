# Neon Migration Rehearsal Evidence

- **Neon Project:** `autumn-recipe-07418777` (org `org-plain-tree-12303885`)
- **Default / Parent Branch:** `production` (`br-morning-dawn-av4vaaof`) — **never modified** during this rehearsal
- **Rehearsal Branch:** `rehearsal-1218` (`br-shiny-fire-avflmpu9`, confirmed `parent_id = br-morning-dawn-av4vaaof`, created `2026-12-18T10:39:11Z`)
- **Security:** All connection strings, passwords, tokens, and hostnames are omitted; credentials were injected via process environment variables only.

---

## Connection Mode Summary

| Step / Command | Env Variable | Endpoint Type | `-pooler` in Host | Why |
| --- | --- | --- | --- | --- |
| `scripts/migrate.py` (apply & no-op) | `MIGRATION_DATABASE_URL` | Direct | `False` | DDL + session advisory lock (`pg_advisory_lock`) |
| `schema_migrations` verification query | Direct URL in process | Direct | `False` | Direct post-migration read |
| `scripts/create_credentials.py` | `MIGRATION_DATABASE_URL` | Direct | `False` | Administrative one-off seed |
| App runtime (`uvicorn app.main:app`) for `/healthz`, `/readyz`, `replay.py`, `smoke.py` | `DATABASE_URL` only | Pooled (PgBouncer) | `True` | Short transactions, transaction-scoped `pg_advisory_xact_lock` & `SET LOCAL` |

---

## Step 1: Create Rehearsal Branch (`rehearsal-1218`)

Confirmed parent branch is `production` (`br-morning-dawn-av4vaaof`):

```json
{
  "name": "rehearsal-1218",
  "id": "br-shiny-fire-avflmpu9",
  "parent_id": "br-morning-dawn-av4vaaof",
  "current_state": "ready",
  "created_at": "2026-12-18T10:39:11Z"
}
```

```text
Name                            ID                        Current State  Created At
rehearsal-1218                  br-shiny-fire-avflmpu9    ready          2026-12-18T10:39:11Z
[default] [current] production  br-morning-dawn-av4vaaof  ready          2026-12-16T11:57:43Z
```

---

## Step 2: Migrations & `schema_migrations` Verification (Direct Connection)

```text
Direct connection verified: host_contains_pooler=False

=== scripts/migrate.py Run 1 (apply) (exit=0) ===
Applied 0001_init.sql (version 1, sha256 0ab90872b7b1)

=== scripts/migrate.py Run 2 (no-op) (exit=0) ===
No pending migrations (1 already applied).

=== schema_migrations rows ===
version=1 filename=0001_init.sql sha256=0ab90872b7b18492ad89378fc77f92c84bf45997ef62128ac57f6ec87defb393 applied_at=2026-12-18T10:42:18.577411+00:00
```

---

## Step 3: Credential Seeding (Direct), App Runtime + Fresh Replay + Smoke Check (Pooled)

```text
direct_host_contains_pooler=False
pooled_host_contains_pooler=True

=== create_credentials.py (exit=0) ===
Created 6 credentials (tokens written to .demo-credentials.rehearsal.json, mode 0600):
  alder_feed         company=alder  role=feed
  birch_feed         company=birch  role=feed
  alder_operations   company=alder  role=reader_operations
  alder_finance      company=alder  role=reader_finance
  birch_operations   company=birch  role=reader_operations
  birch_finance      company=birch  role=reader_finance
credentials_file_mode=0o600

=== replay.py --expect fresh (exit=0) ===
Line  Feed        Event ID  HTTP  Response Status         
----  ----------  --------  ----  ------------------------
1     alder_feed  evt-001   200   applied                 
2     birch_feed  evt-001   200   applied                 
3     alder_feed  evt-002   200   applied                 
4     alder_feed  evt-003   200   stale                   
5     alder_feed  evt-002   200   retry (original=applied)
6     alder_feed  evt-004   200   duplicate_revision      
7     alder_feed  evt-005   200   applied                 
8     alder_feed  evt-006   200   applied                 
9     alder_feed  evt-007   200   stale                   
10    alder_feed  evt-008   200   applied                 
11    alder_feed  evt-009   200   applied                 
12    alder_feed  evt-010   409   revision_conflict

=== smoke.py (exit=0) ===
GET /healthz -> 200 {"status":"ok"}
GET /readyz -> 200 {"status":"ready"}
POST /answers -> 200 {"status":"answered","supplier":"Kite Bearings","net_days":30,"citations":[{"document_id":"terms-02","revision":1,"line":"Payment terms: net 30 days."}]}
```

---

## Step 5: Cleanup

Deleted `rehearsal-1218` (`br-shiny-fire-avflmpu9`) and verified only `production` remains:

```text
$ neon branches delete rehearsal-1218 --project-id autumn-recipe-07418777
Name           rehearsal-1218
ID             br-shiny-fire-avflmpu9
Current State  ready
Created At     2026-12-18T10:39:11Z

$ neon branches list --project-id autumn-recipe-07418777
Name                            ID                        Current State  Created At
[default] [current] production  br-morning-dawn-av4vaaof  ready          2026-12-16T11:57:43Z
```

Deleted `.demo-credentials.rehearsal.json` from the local workspace (`test ! -e .demo-credentials.rehearsal.json` succeeded).
