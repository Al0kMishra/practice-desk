# Practice Desk — Low-Level Design

Contents: 1 module map · 2 data model · 3 API contracts · 4 access checks · 5 job states ·
6 retry & dedupe rules · 7 extraction output contract · 8 evidence units & citation mapping ·
9 retrieval & answer pipeline · 10 answer cache · 11 upload-to-search sequence · 12 limits.

## 1. Module map

```
backend/app/
  config.py          Settings from environment (limits, concurrency, TTLs, feature flags)
  db.py              SQLite schema, per-thread connections, tx() helper, audit()
  security.py        scrypt password hashes, sessions (token hash + CSRF token)
  authz.py           current_user, require_firm, require_workspace, require_document  ← every tenant route
  storage.py         content-addressed blobs + page renders, path validation
  api/auth.py        signup, login, logout, me, invites (inspect/accept)
  api/firms.py       firm, workspaces, members, invites, assignments, ops signals
  api/workspaces.py  upload/ingest, documents, pages, extraction JSON, retry, delete, export, search, ask, chat
  extraction/        sources.py (text layer, consensus OCR, rotation, handwriting) → layout.py (lines, tables,
                     reading order) → pages.py (page assembly, flags) → fields.py (doc type, key-values, parties,
                     line items, totals, reconciliation) → pipeline.py (orchestration, limits)
  jobs/queue.py      enqueue, fair claim, heartbeat, lease reaper, fail_or_retry, manual_retry
  jobs/worker.py     run_extraction, run_indexing (staged + atomic publish), WorkerPool, `python -m app.jobs.worker`
  retrieval/         chunker.py (evidence units) · search.py (FTS5 + rerank) · answer.py (composer) ·
                     cache.py (answer cache) · llm.py (optional rewording)
  seed.py            demo firms/users/workspaces + fixture uploads (idempotent)
frontend/src/        React SPA (pages: Auth, Firm, Workspace (Documents/Ask), DocumentView)
```

## 2. Data model

```mermaid
erDiagram
  users ||--o{ memberships : has
  firms ||--o{ memberships : has
  firms ||--o{ workspaces : owns
  workspaces ||--o{ workspace_assignments : grants
  users ||--o{ workspace_assignments : receives
  firms ||--o{ invites : issues
  workspaces ||--o{ documents : contains
  documents ||--o{ jobs : processed_by
  jobs ||--o{ job_events : logs
  documents ||--o| extractions : checkpoint
  documents ||--o{ pages : renders
  documents ||--o{ chunks : indexed_as
  workspaces ||--o{ query_cache : caches
  workspaces ||--o{ chat_messages : history
  users ||--o{ sessions : has

  users {
    text id PK
    text email UK
    text password_hash "scrypt"
  }
  sessions {
    text token_hash PK "sha256(token)"
    text user_id
    text csrf_token
    real expires_at
  }
  firms {
    text id PK
    text name
  }
  memberships {
    text firm_id PK
    text user_id PK
    text role "owner|admin|accountant|client"
  }
  workspaces {
    text id PK
    text firm_id
    text name "unique per firm"
    int index_generation
  }
  workspace_assignments {
    text workspace_id PK
    text user_id PK
    text firm_id
  }
  invites {
    text id PK
    text firm_id
    text email
    text role
    text workspace_id
    text token_hash UK
    real expires_at
    real accepted_at
  }
  documents {
    text id PK
    text firm_id
    text workspace_id
    text filename
    text kind
    text sha256 "unique per workspace"
    text status
    text stage
    text failed_stage
    text error_code
    int page_count
    text doc_type
  }
  jobs {
    text id PK
    text document_id
    text firm_id
    text status
    text stage
    int attempts
    int max_attempts
    real run_after
    text lease_owner
    real lease_expires_at
    text fault_plan
  }
  job_events {
    int id PK
    text job_id
    text document_id
    real at
    text event
    text detail
  }
  extractions {
    text document_id PK
    text firm_id
    text workspace_id
    text pipeline_version
    text result_json
  }
  pages {
    text document_id PK
    int page_no PK
    real width
    real height
    text image_path
  }
  chunks {
    int rowid PK
    text id UK
    text document_id
    text firm_id
    text workspace_id
    int page_no
    text kind
    text section
    text text
    text context
    text bbox
    text meta
    int ordinal
  }
  query_cache {
    text cache_key PK
    text firm_id
    text workspace_id
    int generation
    text payload
    real expires_at
    int hits
  }
  chat_messages {
    text id PK
    text firm_id
    text workspace_id
    text user_id
    text role
    text content
    text payload
  }
  audit_log {
    int id PK
    real at
    text user_id
    text firm_id
    text action
    text target
    text outcome
  }
```

`chunks_fts` is an FTS5 *external-content* table over `chunks(text, section)` with `porter unicode61`
tokenisation, kept in sync by insert/delete triggers. Every tenant table carries `firm_id` (and
`workspace_id` where applicable) so every query can filter on both.

Indexes: `documents(workspace_id, status)`, `jobs(status, run_after)`, `job_events(document_id, id)`,
`chunks(document_id)`, `chunks(workspace_id)`, `chat_messages(workspace_id, user_id, created_at)`,
`query_cache(workspace_id, created_at)`.

Blob layout: `blobs/<firm_id>/<workspace_id>/<sha256>` (originals), `renders/<document_id>/<page>.jpg`.
All ids are validated (`prefix_<32 hex>`) before being used in a path.

## 3. API contracts

All endpoints are JSON under `/api`. Auth = session cookie `pd_session` (HttpOnly, SameSite=Lax, Secure in
deployment). Every non-GET request must send `X-CSRF-Token` (value from login/signup/`/auth/me`).
Errors: `{"detail": "<message>"}` with 400 (validation), 401 (no session), 403 (no access / CSRF),
404 (not available yet), 409 (conflict), 429 (rate limit).

### Auth and tenancy

| Method & path | Who | Request | Response |
|---|---|---|---|
| `POST /auth/signup` | anyone | `{name, email, password(≥10), firm_name?, invite_token?}` | `Me`; without invite → **new firm, role owner**; with invite → joins that firm with the invited role |
| `POST /auth/login` | anyone | `{email, password}` | `Me` (8 failures / 10 min per client IP + email → 429) |
| `POST /auth/logout` | user | – | `{ok}` |
| `GET /auth/me` | user | – | `Me = {user, firms:[{id,name,role,workspaces:[{id,name}]}], csrf_token}` (only accessible workspaces) |
| `GET /invites/{token}` | anyone | – | `{email, role, firm_name, workspace_name}` or 404 if invalid/expired/used |
| `POST /invites/accept` | user (email must match) | `{token}` | `Me` without csrf |
| `GET /firms/{fid}` | member | – | firm + role + accessible workspaces |
| `GET /firms/{fid}/workspaces` | member | – | `[{id,name,documents:{status:count},assignees}]` |
| `POST /firms/{fid}/workspaces` | owner/admin | `{name}` | `{id,name}` (409 duplicate name) |
| `GET /firms/{fid}/members` | owner/admin | – | `{members:[{id,name,email,role,workspaces}], invites:[…]}` |
| `POST /firms/{fid}/invites` | owner/admin (admin invites: owner only) | `{email, role: admin|accountant|client, workspace_id?}` | `{id, token, link:"/invite/<token>", expires_at}` — token shown once |
| `POST /firms/{fid}/assignments` | owner/admin | `{workspace_id, user_id}` | `{ok}` (client users: max one workspace) |
| `DELETE /firms/{fid}/assignments/{wid}/{uid}` | owner/admin | – | `{ok}` |
| `GET /firms/{fid}/ops` | owner/admin | – | `{firm_jobs:{status:{count,oldest_age_s}}, global_backlog, global_running, worker_concurrency, per_firm_concurrency, query_latency:{count,p50_ms,p95_ms,max_ms}}` |

### Documents

| Method & path | Request | Response |
|---|---|---|
| `GET /workspaces/{wid}` | – | `{id,name,firm_id,firm_name,role,index_generation,documents,limits,demo_faults,llm_enabled,cache}` |
| `POST /workspaces/{wid}/documents` | multipart `files[]` (≤ 20), `simulate?` (demo faults) | **202** `{results:[{filename, status: accepted|duplicate|rejected, document_id?, job_id?, sha256?, reason?}]}` |
| `GET /workspaces/{wid}/documents` | – | `[Doc]` newest first |
| `GET /documents/{id}` | – | `Doc + {firm_name, workspace_name, pages:[{page_no,width,height}]}` |
| `GET /documents/{id}/events` | – | `[{at, event, detail}]` (queued, started, extracted, stage:indexing, retry_scheduled, lease_expired, failed, manual_retry, ready) |
| `GET /documents/{id}/extraction[?download=1]` | – | extraction JSON (§7) or 404 until extracted |
| `GET /documents/{id}/pages/{n}/image` | – | JPEG of the upright page (coordinates of all anchors refer to it) |
| `GET /documents/{id}/original` | – | original bytes, `Content-Disposition: attachment`, `CSP: sandbox`, `nosniff` |
| `POST /documents/{id}/retry` | not client role | `{ok, job_id}`; 409 unless status is failed |
| `DELETE /documents/{id}` | owner/admin/accountant | `{ok}`; removes chunks/extraction/renders/blob (if unreferenced), bumps generation |
| `GET /workspaces/{wid}/export.json` | – | `{firm, workspace, exported_at, documents:[{document_id, filename, status, doc_type, page_count, pipeline_version, invoice, parties, key_values, tables, sections, warnings, flags}]}` |

`Doc = {id, filename, kind, content_type, sha256, size_bytes, page_count, status, stage, failed_stage,
error_code, error_message, doc_type, title, created_at, updated_at, ready_at, workspace_id,
job:{attempts, max_attempts, status, next_retry_in_s}}`

### Search and ask

| Method & path | Request | Response |
|---|---|---|
| `GET /workspaces/{wid}/search?q=&document_id=` | – | `{query_terms, results:[Evidence]}` (debug/inspection) |
| `POST /workspaces/{wid}/ask` | `{question (2–1000 chars), document_id?, no_cache?}` | see below |
| `GET /workspaces/{wid}/chat` / `DELETE` | – | the caller's own history in this workspace |

```json
{
  "answer": "markdown text with [n] citation markers",
  "status": "answered | partial | not_found | conflict",
  "citations": [{"n": 1, "document_id": "doc_…", "filename": "…", "page": 13, "bbox": [x0,y0,x1,y1],
                 "quote": "exact sentence", "section": "13. Claims > 13.2 …", "context": "surrounding text",
                 "kind": "clause|table_row|fact|annotation", "uncertain": false,
                 "link": "/documents/doc_…?page=13&hl=x0,y0,x1,y1"}],
  "evidence": [Evidence], "sub_questions": ["…"], "mode": "extractive|llm", "answerer": "extractive-2026.12-1",
  "cache": {"status": "hit|miss|bypass", "key": "first 16 hex", "generation": 7, "age_s": 3.1, "hits": 2, "ttl_s": 900},
  "index": {"generation": 7, "documents_still_processing": 1, "note": "1 document(s) are still processing and are not searched yet."},
  "scope": {"firm": "…", "workspace": "…", "document_id": null},
  "elapsed_ms": 4.2, "searched_documents": 3
}
```

## 4. Access checks

```mermaid
flowchart TD
  R[Request] --> S{valid session cookie?}
  S -- no --> E401[401]
  S -- yes --> C{non-GET?}
  C -- yes --> T{"X-CSRF-Token matches session<br/>(constant-time)"}
  T -- no --> E403a[403]
  C -- no --> K
  T -- yes --> K{resource kind}
  K -- firm --> F{"membership in firm?"}
  F -- no --> D["403 no access + audit: denied"]
  F -- yes --> M{manage action?}
  M -- yes --> O{role in owner/admin?} -- no --> D
  K -- workspace --> W1[load workspace by id] --> W2{"exists and caller is a member of its firm?"} -- no --> D
  W2 -- yes --> W3{"owner/admin, or assigned to this workspace?"} -- no --> D
  K -- document --> D1[load document] --> D2["require_workspace of the document"] --> D3{"document firm == workspace firm?"} -- no --> D
  W3 -- yes --> OK[handler; every SQL also filters firm_id AND workspace_id]
  O -- yes --> OK
  D3 -- yes --> OK
```

Rules:
* Unknown id and foreign id return the **same** 403 body (no existence oracle). Tested.
* Signup never grants access to an existing firm; only an invite (hashed token, 7-day expiry, single use,
  bound to the invited email) does.
* Client users: one workspace; can upload, view and ask; cannot retry or delete documents or use fault simulation.
* Defence in depth: after the access check, data queries still filter on `firm_id` and `workspace_id`;
  FTS search joins `chunks` with `documents` and filters `firm_id`, `workspace_id`, `status='ready'`.
* The answer cache key includes `firm_id` and `workspace_id`, and lookups also check both columns.

## 5. Job states

```mermaid
stateDiagram-v2
  [*] --> queued: upload accepted (same tx as document row)
  queued --> running: claim (fair, lease 300 s, attempts+1)
  retry_wait --> running: claim when run_after <= now
  running --> running: stage extraction → indexing (checkpoint written)
  running --> succeeded: indexing published (doc ready, generation+1)
  running --> retry_wait: transient error and attempts < 3 (backoff 3 s·2^(n-1))
  running --> retry_wait: lease expired (worker lost), attempts < 3
  running --> failed: permanent error (e.g. unreadable_pdf) or attempts exhausted
  failed --> queued: manual retry (attempts reset; resumes at indexing if checkpoint exists)
  succeeded --> [*]
```

Document status shown to users: `queued`, `processing` (+ `stage`: extraction | indexing),
`retrying` (documented equivalent of "Processing — will retry", with attempt n/3 and next retry time),
`ready`, `failed` (+ `failed_stage`, `error_code`, `error_message`).

## 6. Retry, recovery and deduplication rules

| Rule | Implementation |
|---|---|
| Ack | `ingest()` validates → sha256 → dedupe → writes blob (atomic rename) → inserts document + job + `queued` event in one transaction → 202. |
| Dedupe key | `(workspace_id, sha256 of bytes)`; DB `UNIQUE(workspace_id, sha256)`. Same bytes again → `duplicate` with the original `document_id`, no new job, no new index rows. Different bytes with the same filename → a new document. Never across workspaces/firms. |
| Permanent errors | `ExtractionError(transient=False)`: unreadable/encrypted PDF, too many pages, unsupported/oversized image, OCR engine missing → `failed` after 1 attempt. |
| Transient errors | OCR timeout/crash, injected faults, unknown exceptions → `retry_wait` with exponential backoff; max 3 attempts (no infinite loop). |
| Lease | `running` jobs carry `lease_expires_at` (300 s), renewed by a heartbeat every 15 s. The reaper moves expired leases to `retry_wait` (or `failed` when exhausted). |
| Idempotent extraction | Writes the checkpoint with *delete-then-insert* in one transaction; renders are overwritten. |
| Idempotent indexing | Deletes any chunks staged by a previous attempt, writes new chunks in batches of 40 (invisible: document not `ready`), then one transaction sets `ready`, bumps `index_generation`, marks the job `succeeded`. A crash after a partial write therefore leaves nothing searchable and the retry starts clean (tested: chunk count equal to a clean run). |
| Manual retry | Only from `failed`; resumes at `indexing` if an extraction checkpoint exists. |
| Fault injection (demo) | `simulate` upload field (disabled with `DEMO_FAULTS=0`, never for client users): `extraction_transient`, `indexing_transient`, `indexing_partial_transient`, `indexing_always`. |
| Fair claim | `BEGIN IMMEDIATE`; candidates `status IN (queued, retry_wait) AND run_after <= now` whose firm has fewer than `PER_FIRM_CONCURRENCY` running jobs, ordered by that firm's running count, then `run_after`, then age. |

## 7. Extraction output contract (`GET /documents/{id}/extraction`)

```text
{
  document_id, filename, doc_type: invoice|credit_note|registration|register|agreement|notice|receiving_log|other,
  title, page_count, pipeline_version, processing: {seconds, pages:[…]},
  parties: [{role: seller|buyer|consignee|registrant|manufacturer, name, aliases[], gstin, gstin_format_valid,
             gstin_resolved_by?: "format_check", gstin_candidates[], attributes{}, evidence:[Anchor+field]}],
  key_values: [{key, value, role, status: ok|uncertain|illegible, display, anchor}],
  invoice: {vendor, invoice_number, date{value(ISO), raw}, currency, bill_to, vendor_gstin, referenced_document: Value,
            line_items: [{id, page, bbox, description, sku, hsn, quantity, uom, unit_price, tax_rate, amount, handwritten}],
            totals: {total, subtotal, taxes[], charges[], page_subtotals[]},
            reconciliation: {status: match|mismatch|incomplete|not_applicable, rows_sum, checks:[{check, displayed,
                             computed, difference, status, note, anchors}]}},
  tables: [{id, header[], pages[], parts[], row_count, columns{field:index}, continued_across_pages}],
  sections: [{level, title, page, line_id, bbox}],
  warnings: [{code: TOTAL_MISMATCH|REVIEW_REGIONS|HANDWRITING_PRESENT|FIELD_MISSING|…, message, page, bbox, ref}],
  flags: [{id, page, type: uncertain|illegible|handwritten_annotation, bbox, reading, alternatives[], reason, location, ref}],
  pages: [{page, width, height, source: text|ocr|mixed, rotation_applied, image_coverage,
           lines:[{id, text, plain, segments[], bbox, status, conf, kind: printed|handwritten, heading, word_boxes}],
           tables:[{id, header[], rows:[{id, bbox, kind, cells:[{text, plain, status, bbox}]}]}],
           blocks[], flags[], transcription, stats}]
}
Value  = {value: string|null, missing?: true, needs_review?: true, candidates?: [], raw?, anchor: Anchor}
Anchor = {document_id, page, bbox: [x0,y0,x1,y1] normalised 0..1 on the upright page image, ref: line/row id, text}
Amounts are decimal strings with 2 places ("11890.00"); never floats.
```

Representation rules: `[unclear: A | alt: B]` in text = engines disagree (both readings kept);
`[illegible]` = no reliable reading; `✎` prefix = handwritten line. A missing cell is `null` +
`missing: true`; an ambiguous cell is `null` + `needs_review: true` + `candidates`.

## 8. Evidence units and citation mapping

| Kind | Built from | Text indexed | Anchor |
|---|---|---|---|
| `clause` | consecutive lines of one block under a heading | paragraph text; `section` = heading path ("13. Claims > 13.2 Temperature excursions") | union bbox of its lines + per-line boxes in `meta` |
| `table_row` | one table row | "Header1: v1; Header2: v2; …" with the table's section | row bbox |
| `annotation` | handwritten / skewed line | "Handwritten note: …" | line bbox |
| `fact` | parties and invoice summary from the extraction | "Seller: X; GSTIN: …" | anchor of the labelled field |

Citation mapping:
1. Retrieval returns chunk rows with page and bbox (normalised to the upright render).
2. The answerer picks the best 1–2 sentence window; `quote_boxes` are the boxes of the lines that contain
   the quote (for clauses) or the row bbox (rows/facts), so the highlight covers the quoted words, not the
   whole paragraph.
3. Each citation gets `link = /documents/{id}?page={p}&hl={x0,y0,x1,y1}`. The SPA route renders
   `/api/documents/{id}/pages/{p}/image` and draws an absolutely positioned overlay at
   `left=x0·100%, top=y0·100%, width=(x1−x0)·100%, height=(y1−y0)·100%`. Because renders are upright and
   bboxes normalised, the overlay is independent of zoom, DPI and rotation of the original scan.
4. The link is authorised like any document request (same 403 for other firms/unassigned users).

## 9. Retrieval and answer pipeline

1. **Normalise & split** the question into sub-questions on question words; imperative sentences ("Cite …")
   become formatting hints, not searches.
2. **Terms:** lower-case, stop-words removed, light stemming, accounting synonyms (e.g. supplier ↔ seller ↔
   vendor, deadline ↔ within/days).
3. **Candidate retrieval:** FTS5 `MATCH` (OR of terms) `JOIN documents` filtered by firm, workspace,
   `status='ready'`, optional `document_id`; `ORDER BY bm25 LIMIT 80`.
4. **Rerank:** `0.5·coverage(IDF-weighted, synonyms) + 0.3·bm25_norm + 0.15·section_match`, ×0.5 for boilerplate
   (text repeated ≥ 3× in the workspace).
5. **Compose:**
   * party questions → facts with explicit roles; subject resolution ("steel", "timber") picks the documents
     whose table rows mention the subject; manufacturer from labelled `Manufacturer:` fields, corroborated
     by a registration record if present; GSTIN only if the registration belongs to the same legal entity
     (name similarity ≥ 0.75), otherwise "not established" + what *is* printed;
   * generic questions → extractive quote + source; answerable only if coverage ≥ 0.5 of content terms and
     one of the two rarest terms is matched — otherwise **"Not found in the indexed documents"** with the
     closest passages named;
   * conflicts → durations (days/weeks/months) that differ between top passages are listed side by side
     with precedence language ("overrides", "prevails") and status `conflict`.
6. **Optional LLM** rewrite constrained to the cited evidence, citations validated, fallback on any error.

## 10. Answer cache

* Key = `sha256(firm_id, workspace_id, normalised question, document scope, index_generation,
  answerer version, LLM provider/model)`. Normalisation: case-fold, collapse whitespace, strip trailing `?.!`.
* Stored in `query_cache` with `firm_id`, `workspace_id`, `generation`; lookups require all to match and
  `expires_at > now`.
* Limits: TTL 900 s; at most 200 entries per workspace (oldest evicted); entries for older generations
  are purged on write.
* Write guard: a result is cached only if `index_generation` is unchanged after computing (no caching of
  an answer computed while the index changed).
* Invalidation: any document becoming Ready or being deleted bumps the generation → new key.
  Changing the document filter changes the key. A different answerer version/LLM model changes the key.
  `no_cache: true` bypasses read and reports `bypass`.
* Visibility: every response has `cache.status` (`hit`/`miss`/`bypass`), key prefix, generation, age, hits.

## 11. Upload-to-search sequence

```mermaid
sequenceDiagram
  autonumber
  actor U as Accountant (browser)
  participant API as API
  participant DB as SQLite (docs, jobs, chunks, FTS)
  participant BS as Blob store
  participant W as Worker process
  U->>API: POST /workspaces/{wid}/documents (files, CSRF)
  API->>API: require_workspace (firm membership + assignment)
  API->>API: size/type/magic-byte checks, sha256
  API->>DB: SELECT document WHERE workspace_id, sha256
  alt same bytes already in workspace
    API-->>U: 202 {status: duplicate, document_id: existing}
  else new
    API->>BS: put blobs/firm/ws/sha256 (atomic)
    API->>DB: BEGIN, INSERT document(queued), INSERT job(queued), event queued, COMMIT
    API-->>U: 202 {status: accepted, document_id, job_id}
  end
  loop every 1.5 s while not terminal
    U->>API: GET /workspaces/{wid}/documents
    API-->>U: statuses (queued / processing·stage / retrying / ready / failed)
  end
  W->>DB: BEGIN IMMEDIATE, claim fairest job, lease, doc=processing(extraction), COMMIT
  W->>BS: read original
  W->>W: text layer / consensus OCR / layout / fields / reconciliation
  W->>BS: save page renders
  W->>DB: BEGIN, replace extraction checkpoint + pages, COMMIT, stage=indexing
  W->>DB: DELETE staged chunks, INSERT chunks in batches (doc not ready → invisible)
  W->>DB: BEGIN, doc=ready, workspace.index_generation+=1, job=succeeded, COMMIT
  U->>API: POST /workspaces/{wid}/ask {question}
  API->>DB: cache lookup (key includes new generation) → miss
  API->>DB: FTS5 MATCH … firm_id, workspace_id, status='ready'
  API->>API: rerank, compose extractive answer, citations with page+bbox
  API->>DB: store cache entry (if generation unchanged), chat messages
  API-->>U: answer + citations + cache status
  U->>API: GET /documents/{id}/pages/{p}/image (citation click)
  API-->>U: upright page JPEG, SPA overlays bbox highlight
```

## 12. Input limits (documented and enforced)

| Limit | Default (env var) |
|---|---|
| File types | PDF, PNG, JPEG — detected by magic bytes, not extension |
| Max file size | 25 MB (`MAX_FILE_MB`) |
| Files per request | 20 (`MAX_FILES_PER_BATCH`) |
| PDFs per workspace | 50 (`MAX_PDFS_PER_WORKSPACE`); images 100 |
| Pages per PDF | 60 (`MAX_PDF_PAGES`) — the 24-page agreement is well within |
| Image size | 40 megapixels (`MAX_IMAGE_MEGAPIXELS`) |
| OCR time | 90 s per page (`OCR_PAGE_TIMEOUT_S`), transient → retried |
| Question length | 2–1000 characters |
