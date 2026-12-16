Part 1: Design decisions (your DESIGN.md content)
Stack
Choice	Pick	Why (your interview answer)
Framework	FastAPI, sync endpoints	Pydantic validation built in; sync code with a thread pool is easier to reason about for transactions
Driver	psycopg 3 + psycopg_pool	Native Postgres driver, explicit transactions, no ORM hiding the SQL
Migrations	Plain numbered .sql files + a ~50-line Python runner	You can explain every line. It records a checksum to detect edited migrations and runs each file in one transaction
Packaging	uv with a lockfile	Satisfies "consistent dependency versions"
Local DB	Postgres in docker compose, same major version as your Neon project	Repeatable tests
Hosting	Google Cloud Run (or Fly.io/Render)	Container-native, revision rollback, secret manager
Schema (migration 0001_init.sql)
companies(id PK, name)

credentials(id PK, token_sha256 UNIQUE, company_id FK, role, label, created_at)
  role IN ('feed','reader_operations','reader_finance')

events(company_id, event_id, PRIMARY KEY(company_id, event_id),
       document_id, revision BIGINT, payload_canonical TEXT,
       status TEXT, received_at)
  -- every successfully processed event; retries are not re-inserted

document_revisions(company_id, document_id, revision BIGINT,
       PRIMARY KEY(company_id, document_id, revision),
       operation, supplier, visibility, excerpt,
       business_hash TEXT, first_event_id)
  -- every revision ever seen, INCLUDING stale ones

documents(company_id, document_id, PRIMARY KEY(company_id, document_id),
       current_revision BIGINT, withdrawn BOOL,
       supplier, supplier_norm, visibility, excerpt, updated_at)
  INDEX (company_id, supplier_norm)
  -- exactly one row per document = its latest revision

Every key starts with company_id. That is how two companies can share terms-01 and evt-001 without colliding.

Three design points you must be able to explain:

Why document_revisions exists. The brief says a new event ID with the same document and revision but different business fields returns 409 even if that revision is stale. So you must remember stale revisions too. That is exactly what the fixture's final event (evt-010) tests.
Why documents holds only the latest revision. The rule that answers must "never fall back to an older revision" is then guaranteed by the data model, not by query cleverness. There's nothing older in that table to fall back to.
Why tokens are stored as SHA-256 hashes, not bcrypt. The tokens are 32+ random bytes, so there's nothing to brute-force. Slow hashing protects low-entropy passwords. Lookup is by hash, so there's no timing leak on comparison.
The /events transaction (memorize this order)

Before any database work:

Authenticate. The credential must have role feed, otherwise 401 (bad token) or 403 (reader token). company_id comes from the credential and never from the body.
Validate with Pydantic: extra="forbid", StrictInt revision (rejects "3", 3.0 and true), 1 ≤ revision ≤ 2^63−1 (fits BIGINT, so an oversized number is a 4xx, not a 500), non-empty strings (reject whitespace-only event_id, document_id, supplier; reject any string containing \x00), operation and visibility as Literals, the three fields required on upsert and forbidden on withdraw (reject supplier, visibility or excerpt if the key is present on withdraw, even as null). Cap body size (e.g. 64 KB, else 413) enforced while reading the body so chunked requests are covered. Use a custom validation error handler that returns field paths and messages only, never input values. Malformed input returns a 4xx before any DB write.
Canonicalize: json.dumps(event, sort_keys=True, separators=(",",":")). Never trim or alter values before canonicalization or storage; trimming is only used to compute supplier_norm. This is why key order doesn't matter. business_hash = hash of the canonical JSON of {operation, supplier, visibility, excerpt}.

Then one transaction, at READ COMMITTED:

BEGIN
 SET LOCAL lock_timeout = '5s'
 SET LOCAL statement_timeout = '10s'
   -> transaction-scoped timeouts only; never use session-level SET
 1. SELECT pg_advisory_xact_lock(hashtextextended(company_id||':'||document_id, 0))
      -> serializes all writers for this one document; released automatically at COMMIT/ROLLBACK
 2. INSERT INTO events (...) VALUES (..., status='pending')
      ON CONFLICT (company_id, event_id) DO NOTHING RETURNING 1
    if no row returned:
      SELECT payload_canonical, status FROM events WHERE (company_id, event_id)
      existing.payload_canonical == ours -> ROLLBACK, 200 {status:"retry", event_id, document_id, revision, original_status}
      else                               -> ROLLBACK, 409 event_id_conflict
 3. SELECT business_hash FROM document_revisions WHERE (company, doc, revision)
    if found:
      same hash -> status = duplicate_revision; skip step 4 (go to step 5)
      different -> ROLLBACK, 409 revision_conflict   (even if stale)
    else: INSERT into document_revisions
 4. SELECT current_revision FROM documents WHERE (company, doc)
    -- revision == current cannot reach step 4 (already handled in step 3)
    no row OR revision > current -> UPSERT documents (upsert: withdrawn=false;
                                    withdraw: withdrawn=true, content NULL), status = applied
    revision < current           -> status = stale (documents untouched)
 5. UPDATE events SET status = <status>
COMMIT -> 200 {status, event_id, document_id, revision}

Why each piece matters:

Atomicity and safe retry after a DB error. Everything happens in one transaction. If anything fails, nothing is recorded, so the client's retry is processed fresh. If the commit succeeded but the response was lost, the retry finds the event and returns retry.
Concurrency. Two different event IDs for the same document serialize on the advisory lock, so the highest revision always wins. Two requests with the same event ID collide on the primary key. The second waits for the first to commit, then sees DO NOTHING and returns retry. No deadlock is possible because a transaction holds at most one document lock and one event key.
Why READ COMMITTED and not REPEATABLE READ. In READ COMMITTED, each statement gets a fresh snapshot, so reads after the lock see the previous writer's committed data. Under REPEATABLE READ, the snapshot could predate the lock wait, and you'd read stale state. If an interviewer asks "why not SERIALIZABLE?", the answer is that it would also work but needs a retry loop on serialization failures; explicit locking is simpler to reason about.
Why a transaction-level lock (_xact_) matters for Neon. Neon's pooled endpoint runs PgBouncer in transaction mode, so your server connection can change between transactions. A session-level advisory lock or SET could leak to another client or vanish. Your design uses only transaction-scoped state, so the pooled URL is safe for the app. Also set prepare_threshold=None in psycopg so you don't depend on prepared-statement behavior through the pooler.
Choice of 409 vs recording. 409s are rolled back and not stored. A later corrected event can then use a different ID cleanly. You could log rejections to a separate table; mention that as an option.
Connections
Use	URL	Why
App runtime	DATABASE_URL, the pooled -pooler host	Many short transactions; no session state used
Migrations, tests needing session behavior	MIGRATION_DATABASE_URL, direct host	DDL and long transactions; avoids pooler surprises

Keep the app's own pool small (e.g. max 5 per instance), since PgBouncer is already pooling. Configure the pool to validate connections on checkout and use a connect_timeout to handle Neon scale-to-zero.

/answers logic
Auth: missing/invalid token -> 401; role must be reader_*, else 403. Visibility allowed: operations reader gets {operations}, finance reader gets {operations, finance}.
Validate: extra="forbid"; question.strip().casefold() == "what are the payment terms?", else 400 unsupported_question.
Query: SELECT document_id, current_revision, excerpt FROM documents WHERE company_id=%s AND supplier_norm=%s AND NOT withdrawn AND visibility = ANY(%s).
For each excerpt, split on "\n" and strip one trailing "\r" (do not use splitlines()), then match each line against ^Payment terms: net ([1-9][0-9]*) days\.$. Decide on strictness (exact case, no leading zeros) and document it.
If there are no matching lines, return insufficient_evidence. If all values are equal, return answered with net_days and all citations. Otherwise return conflicting_evidence with citations and net_days: null. Sort citations by (document_id, revision, line).
Always respond 200 with the same shape: {status, supplier, net_days, citations:[{document_id, revision, line}]}. Echo the supplier string from the request, never the stored name.

An absent supplier, a withdrawn document and a finance-only document seen by an operations reader all look identical in the response. That's deliberate, because distinguishing them would leak that restricted evidence exists.

Logging

Use structured JSON logs containing request_id, company_id, event_id, document_id, status and latency_ms. Never log excerpts, tokens, the Authorization header or answer citations. Add a test that captures logs and asserts no excerpt text appears in them.