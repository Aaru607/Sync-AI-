# Deployed Service Smoke & Verification Evidence

- **Deployed Base URL:** `https://sync-ai-7m3d.onrender.com`
- **Database Backend:** Neon `production` branch (credentials sourced locally from `.demo-credentials.neon.json`, omitted here)
- **Security:** No tokens, passwords, connection strings, DB hostnames, or HTTP auth headers are recorded in this file.

---

## Step 1: Liveness (`GET /healthz`) and Readiness (`GET /readyz`)

```http
=== GET /healthz ===
HTTP/2 200 
date: Fri, 18 Dec 2026 11:13:19 GMT
content-type: application/json
rndr-id: fff96ed8-d1b3-4856
server: cloudflare
vary: Accept-Encoding
x-render-origin-server: uvicorn
x-request-id: 92b4b34b-272c-4b75-91f1-98d67e4c5ba8
cf-cache-status: DYNAMIC
cf-ray: a6bdbcd01c89bcd9-DEL
alt-svc: h3=":443"; ma=86400

{"status":"ok"}

=== GET /readyz ===
HTTP/2 200 
date: Fri, 18 Dec 2026 11:13:19 GMT
content-type: application/json
rndr-id: f0baf52d-e29f-48c4
server: cloudflare
vary: Accept-Encoding
x-render-origin-server: uvicorn
x-request-id: e79e64c6-8dca-4b23-9561-d2e26adc0fae
cf-cache-status: DYNAMIC
cf-ray: a6bdbcd1fcd49638-DEL
alt-svc: h3=":443"; ma=86400

{"status":"ready"}
```

---

## Step 2: Fresh Fixture Replay (`scripts/replay.py --expect fresh`)

All 12 events matched `fixtures/expected_replay_fresh.json` (exit code `0`):

```text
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
```

---

## Step 3: Smoke Check (`scripts/smoke.py` with `alder_operations`)

```text
=== scripts/smoke.py (exit=0) ===
GET /healthz -> 200 {"status":"ok"}
GET /readyz -> 200 {"status":"ready"}
POST /answers -> 200 {"status":"answered","supplier":"Kite Bearings","net_days":30,"citations":[{"document_id":"terms-02","revision":1,"line":"Payment terms: net 30 days."}]}
```

---

## Step 4: Role, Visibility & Cross-Company Isolation Checks

```text
=== Step 4: Role, Visibility & Isolation Checks ===
1) alder_operations /answers (Wren Plastics) -> 200 {"status": "insufficient_evidence", "supplier": "Wren Plastics", "net_days": null, "citations": []}
2) alder_finance /answers (Wren Plastics) -> 200 {"status": "answered", "supplier": "Wren Plastics", "net_days": 75, "citations": [{"document_id": "terms-05", "revision": 2, "line": "Payment terms: net 75 days."}]}
3) alder_operations /answers (Unknown Supplier Co) -> 200 {"status": "insufficient_evidence", "supplier": "Unknown Supplier Co", "net_days": null, "citations": []}
4) alder_finance /answers (Kite Bearings) -> 200 {"status": "conflicting_evidence", "supplier": "Kite Bearings", "net_days": null, "citations": [{"document_id": "terms-01", "revision": 3, "line": "Payment terms: net 45 days."}, {"document_id": "terms-02", "revision": 1, "line": "Payment terms: net 30 days."}]}
5) birch_operations /answers (Kite Bearings) -> 200 {"status": "answered", "supplier": "Kite Bearings", "net_days": 90, "citations": [{"document_id": "terms-01", "revision": 1, "line": "Payment terms: net 90 days."}]}
6a) alder_feed /answers -> 403 {"detail": "forbidden"}
6b) alder_operations /events -> 403 {"detail": "forbidden"}
```
