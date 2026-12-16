# Practice Desk — High-Level Design

> Scope: what the deployed prototype does today, and how the same design scales to thousands of
> accountants across independent firms. Sections marked **Prototype** describe what runs now;
> **Production** describes the scale-out path. Diagrams are Mermaid (rendered by GitHub).

## 1. Problem and goals

Accounting firms receive invoices, credit notes, registrations, notices and agreements, often scanned,
rotated or annotated by hand. Practice Desk:

1. extracts each document **without losing its structure** (tables, line items, totals, sections) and
   anchors every value to a page region;
2. **never guesses**: ambiguous or illegible regions are flagged, missing cells stay empty, arithmetic
   mismatches are reported but not corrected;
3. processes uploads **in the background** with visible status, safe retries and deduplication;
4. answers plain-language questions **only from evidence** in the selected client workspace, with
   navigable citations, honest "Not found", and visible conflicts;
5. keeps **firms (tenants) and clients (workspaces) strictly isolated**, enforced on the server.

Non-goals for the prototype: billing, email delivery of invites, SSO, real tax-registry lookups.

## 2. System context and trust boundaries

```mermaid
flowchart LR
  subgraph Browser["Browser (accountant / client user)"]
    UI["React SPA<br/>active Firm › Client always shown"]
  end
  subgraph Server["Practice Desk service (one container in the prototype)"]
    API["API (FastAPI)<br/>authn · CSRF · authz on every request"]
    W["Worker process<br/>OCR · extraction · indexing"]
    DB[("SQLite (WAL)<br/>metadata · job queue · FTS5 index · answer cache")]
    BLOB[("Blob store<br/>originals + page renders<br/>blobs/&lt;firm&gt;/&lt;workspace&gt;/&lt;sha256&gt;")]
  end
  LLM["Optional LLM API<br/>(off by default)"]
  UI -- "HTTPS, session cookie + CSRF header" --> API
  API --> DB
  API --> BLOB
  W --> DB
  W --> BLOB
  API -. "cited evidence only, if enabled" .-> LLM
```

**Trust boundaries**

| Boundary | Rule |
|---|---|
| Browser → API | Every request is authenticated (HttpOnly session cookie) and every write carries a CSRF header. The UI hides what you cannot use, but **all** checks are repeated on the server. |
| Firm (tenant) | Every tenant row carries `firm_id`; every query filters by it *and* by the workspace resolved from the caller's membership. Unknown and foreign ids get the same 403. |
| Client workspace | Owners/admins see all workspaces of their firm; accountants and client users only see assigned ones. Search, cache, chat history, export and blobs are all keyed by workspace. |
| Uploaded content | Treated as untrusted data: size/type/page/pixel limits, magic-byte sniffing, filenames sanitised, originals served as attachments with `CSP: sandbox`, document text is never executed or interpreted as instructions. |
| Secrets | Server-side environment only (`DEMO_PASSWORD`, optional `LLM_API_KEY`); never sent to the browser or logged. |

## 3. Logical architecture: upload → processing → indexing → chat

```mermaid
flowchart TB
  subgraph FirmA["Firm A (tenant)"]
    direction TB
    subgraph WS1["Client workspace: Juniper"]
      U1[Upload] --> D1[(documents)]
    end
    subgraph WS2["Client workspace: Meridian"]
      U2[Upload] --> D2[(documents)]
    end
  end
  subgraph FirmB["Firm B (tenant)"]
    subgraph WS3["Client workspace: Lab"]
      U3[Upload] --> D3[(documents)]
    end
  end
  D1 & D2 & D3 --> Q[["Job queue (fair by firm)<br/>queued → running → succeeded / retry_wait / failed"]]
  Q --> X["Extraction stage<br/>text layer · consensus OCR · layout · tables · fields · reconciliation"]
  X --> CK[("Extraction checkpoint<br/>(per document)")]
  CK --> IX["Indexing stage<br/>evidence units → staged chunks → atomic publish"]
  IX --> FTS[("FTS5 index rows<br/>scoped by firm_id + workspace_id")]
  IX --> GEN["workspace.index_generation += 1"]
  subgraph Chat["Ask (per workspace)"]
    QQ[Question] --> C{"Answer cache<br/>key incl. generation"}
    C -- hit --> A[Answer + citations]
    C -- miss --> R["Retrieve (FTS5 BM25, Ready docs only, this workspace)<br/>→ rerank → compose extractive answer"]
    R --> A
  end
  FTS --> R
  GEN --> C
```

Key properties:

* **Ack without waiting.** Upload validates, deduplicates and inserts the document and its job in one
  transaction, then returns `202` with `document_id` + `job_id`.
* **Two stages, one checkpoint.** Extraction writes a per-document checkpoint; indexing reads it. A
  failure is reported as *extraction* or *indexing*; a manual retry after an indexing failure resumes at
  indexing without re-running OCR.
* **No partial index is ever visible.** Search only returns chunks of documents whose status is `ready`.
  Indexing stages chunks, then flips the document to `ready` and bumps the workspace's
  `index_generation` in a single transaction.
* **Old documents stay searchable** while new ones process (the index is per row, not rebuilt).
* **Cache correctness.** The answer cache key includes the index generation, so a newly Ready (or deleted)
  document makes old answers unreachable.

## 4. Extraction design (summary — details in `LLD/` and `docs/IMPLEMENTATION_NOTES.md`)

| Step | Choice | Why |
|---|---|---|
| Page routing | Text layer if present; OCR if not; *mixed* pages (large images) OCR only outside text boxes | Text layers are exact; scans need OCR; mixed packets (digital cover + handwritten register) need both. |
| OCR | **Consensus of two engines**: Tesseract 5 (word boxes, confidence, orientation) + RapidOCR (ONNX) | Agreement → `ok`; disagreement → `uncertain` with both readings; low confidence → `illegible`. Digits must match exactly. This is how "never guess" is implemented. |
| Rotation | Tesseract OSD + confidence fallback across 4 orientations | Rotated JPEG fixture. |
| Handwriting | Coloured-ink ratio + skewed glyph runs → `handwritten` lines, never merged with printed lines | Annotations are shown as ✎ notes and flags, not mixed into values. |
| Layout | Line building that follows tilted baselines, column segmentation, header-driven table detection, multi-page table merge, XY-cut reading order | Preserves tables, line items and section order. |
| Fields | Labelled key-values with role regions (seller / buyer / consignee / registrant); GSTIN format validation with all candidates kept | Separates bill-to, seller, manufacturer, registrant; never infers relationships. |
| Totals | Printed totals kept as printed; checks rows vs subtotal vs tax/charges vs total, per page and overall | Reports `TOTAL_MISMATCH` instead of correcting. |

Every value carries an **anchor**: `{document_id, page, bbox (0..1 on the upright page image), ref}`.

## 5. Retrieval and answering (summary)

* **Evidence units** instead of fixed-size chunks: one clause/paragraph (with heading path), one table
  row rendered as "Header: value; …", one handwritten annotation, and derived *facts* (party roles,
  invoice summary). Long agreements are therefore matched at clause level; the whole document is never
  sent as context.
* **Ranking:** SQLite FTS5 BM25 (porter stemming) restricted in SQL to the firm, workspace and Ready
  documents (optionally one document), then a re-rank: 0.5 × IDF-weighted term coverage (with
  accounting synonyms) + 0.3 × normalised BM25 + 0.15 × section-heading match; repeated boilerplate is
  down-weighted. The best 1–2 sentence window is quoted.
* **Composition (extractive):** questions are split into sub-questions; party questions (seller,
  bill-to, manufacturer, GSTIN) are answered from labelled facts with explicit role names; a GSTIN is
  only attributed to the same legal entity. Unsupported questions → "Not found in the indexed
  documents". Conflicting durations and precedence language are shown side by side with citations.
* **Optional LLM** (`LLM_PROVIDER`): rewords the extractive answer using only cited evidence; citations
  are validated; any failure or timeout falls back to the extractive answer. Off in the demo, so the
  system works with no paid API.

## 6. Production-scale assumptions

| Quantity | Assumption | Notes |
|---|---|---|
| Firms | 2,000 independent firms | median 5 accountants, p99 200 |
| Active accountants | 10,000 registered, 3,000 daily active, 600 concurrent at peak | month-end and GST filing dates are 3–5× normal |
| Client workspaces | ~200,000 (≈ 20 per accountant) | |
| Document inflow | 300,000 docs/day average (≈ 30/accountant/day), peak 60/s for 30-min bursts | ~3 pages/doc avg; 40% scans (OCR) |
| Pages to OCR | ~360,000 pages/day average, 5–10× at month-end peaks | OCR dominates compute cost |
| Queries | 50,000 questions/day, peak 30 QPS | 30–40% repeats within 15 min (same client review) |
| Storage growth | ~300 KB original + ~250 KB renders + ~40 KB JSON + ~20 KB index per page → ~0.6 TB/day raw | renders can be regenerated; lifecycle to cold storage after 90 days |

Targets (SLOs): upload ack p99 < 500 ms; text-PDF Ready p95 < 30 s; scanned page Ready p95 < 2 min
outside peaks; query p95 < 800 ms extractive (< 4 s with LLM); zero cross-tenant reads.

## 7. What scales separately

```mermaid
flowchart LR
  LB[Load balancer] --> API1[API pods<br/>stateless, autoscale on RPS/latency]
  API1 --> PG[(Postgres<br/>metadata, jobs outbox, RLS by firm_id)]
  API1 --> OS[(Search cluster<br/>OpenSearch / Postgres FTS<br/>routing key = firm_id)]
  API1 --> RC[(Redis<br/>answer cache, rate limits)]
  API1 --> S3[(Object storage<br/>per-firm prefixes, SSE-KMS)]
  PG --> QD[Queue / dispatcher<br/>per-firm token buckets]
  QD --> TXT[Text-layer workers<br/>cheap CPU, high concurrency]
  QD --> OCR[OCR workers<br/>CPU pool, autoscale on backlog age]
  QD --> IDX[Indexing workers]
  OCR --> S3
  IDX --> OS
  API1 -.-> LLMGW[LLM gateway<br/>timeouts, circuit breaker, budget per firm]
```

| Component | Scales on | Why separate |
|---|---|---|
| API | requests/s, p95 latency | stateless; must stay fast while OCR is saturated |
| Text-layer extraction | queue depth | ~0.1–0.5 s/doc, cheap; should not wait behind scans |
| OCR workers | **backlog age** of OCR jobs | 2–10 s/page CPU; the cost driver; spot/preemptible capacity is fine because jobs are leased and idempotent |
| Indexing | queue depth | I/O bound; batches writes |
| Search | index size, QPS | shard/route by firm; per-firm deletion is a routing-key delete |
| Cache | memory | per-workspace namespaces, TTL |

In the prototype all of this is one container: API (uvicorn) and a **separate worker process** (so OCR
never blocks API threads — measured: with workers inside the API process, query latency rose to
seconds during OCR; as a separate process Firm B's queries stayed at ~10 ms p50 while Firm A's
4-page scan was processing, see `docs/EVALUATION.md` S2).

## 8. Fairness: bounding OCR so one busy firm cannot starve others

Prototype (implemented, tested in `tests/test_jobs.py::test_fair_claiming_across_firms` and live check S2):

* Jobs are claimed with an atomic SQL claim that orders candidates by **the number of jobs that firm
  already has running** (fewest first), then by age; a firm may run at most `PER_FIRM_CONCURRENCY`
  jobs at once. A firm that uploads 500 scans gets one worker slot; a firm that uploads one invoice gets
  the next free slot.
* Hard per-document limits: 25 MB, 60 PDF pages, 40 MP per image, per-page OCR timeout (90 s), 50 PDFs
  per workspace, 20 files per request.

Production:

* **Weighted fair queuing by firm** (deficit round robin over per-firm queues) with a per-firm token
  bucket in *pages per minute* sized by plan; bursts beyond the bucket wait, they are never dropped.
* **Separate pools** for text-layer and OCR work so cheap documents never wait behind scans.
* **Per-firm concurrency caps** (e.g. ≤ 10% of the OCR pool) and **page-level jobs** for large PDFs so a
  300-page scan is interleaved with other firms' work.
* Admission control: if a firm's backlog exceeds N hours, new uploads are still accepted and
  acknowledged, but the UI shows an estimated start time.

## 9. Signals: detecting a growing backlog or slower queries

| Signal | Source (prototype) | Alert (production) |
|---|---|---|
| Queue depth by state and firm | `GET /api/firms/{id}/ops`, `GET /api/health` (`queued`, `running`, `retry_wait`, oldest age) | oldest queued OCR job age > 10 min for 10 min |
| Backlog age per firm | same, `oldest_age_s` | one firm > 1 h while others < 5 min → fairness misconfigured |
| Throughput | `job_events` (started/ready timestamps) | pages/min drops 50% vs 1 h baseline |
| Retry and failure rate by `error_code` and stage | `job_events`, `documents.failed_stage` | `ocr_timeout` > 5% → OCR pool saturated or bad input class |
| Query latency p50/p95 and cache hit rate | in-process ring buffer → `/ops` (`query_latency`) | p95 > 800 ms for 5 min; hit-rate collapse after deploy |
| Lease expiries | `lease_expired` events | any spike → worker crashes/OOM |
| Access denials | `audit_log` (`outcome=denied`) | unusual denial bursts per user → probing |

The Ops page in the UI shows the firm's own backlog and the anonymous global backlog and latency.

## 10. Dependency outages and slowness

| Dependency | Failure mode | Behaviour |
|---|---|---|
| Tesseract (primary OCR) | missing / crash / slow | Missing → `ocr_unavailable` (permanent, clear message). Per-page timeout → `ocr_timeout` (transient, retried with backoff up to 3 attempts, then Failed with stage). Text-layer documents are unaffected. |
| RapidOCR (secondary) | unavailable | Degrades to single-engine OCR; agreement can't be confirmed, so more words are flagged `uncertain` rather than trusted. Never silently "more confident". |
| LLM API (optional) | slow / down / bad output | Hard timeout (25 s), then the extractive answer is returned; citations from the LLM are validated against retrieved evidence. A circuit breaker and per-firm budget in production. |
| Database | locked / unavailable | SQLite busy timeout; API returns 5xx without partial writes (transactions). Production: Postgres HA, jobs survive in the DB. |
| Worker crash / restart | lease expires | The reaper returns the job to `retry_wait` (counted as an attempt); stage outputs are replaced, not appended, so the retry is idempotent. |

**What survives a restart:** everything committed — users, firms, documents, blobs, jobs (with attempt
counts), extraction checkpoints, published index, cache. In-flight jobs are recovered by lease expiry.
The free deployment (Oracle Cloud Always Free VM, `deploy/oracle/`) keeps the data dir on a named Docker
volume, so it also survives container restarts and redeploys (`docs/DEPLOYMENT.md`).

## 11. Storage, indexing and cost trade-offs

| Decision | Prototype | Production | Trade-off |
|---|---|---|---|
| Metadata + queue | SQLite WAL, one file | Postgres (+ row-level security on `firm_id`) | SQLite = zero ops, one writer; fine for a demo, not for multi-node. |
| Search | SQLite FTS5 BM25 + rerank | OpenSearch/Postgres FTS with firm routing; optional vector index | Lexical search is exact for amounts, GSTINs, SKUs and clause numbers — the things accountants ask about. Embeddings help paraphrases but cost GPU/API and need a model in the dependency budget; they would be added as a second retriever, not a replacement. |
| Evidence units | clause / table row / fact | same | Small units → precise citations and small LLM context; more rows to index. |
| Page renders | JPEG q85 at 150 DPI stored | regenerate on demand from originals + CDN cache | Storage vs CPU. |
| Dedupe | sha256 per workspace | same + optional cross-workspace blob dedupe *inside a firm* | Never across firms (would leak existence). |
| Answer cache | SQLite table, TTL 15 min, 200 entries/workspace | Redis per-workspace namespace | Saves retrieval + LLM cost on repeated review questions. |
| OCR | two CPU engines | same; GPU OCR only if volume justifies | CPU is cheap and elastic; consensus doubles OCR CPU but is what makes "never guess" credible. |

**Rough cost at the assumed volume** (cloud list prices, order of magnitude): OCR 360k pages/day ×
~4 CPU-s/page ≈ 400 CPU-h/day ≈ 17 vCPU average, ~80 vCPU at peak on spot instances; object storage grows
~0.6 TB/day before lifecycle; search ~1 KB index/evidence unit. An LLM per question would dominate cost —
hence extractive-first, LLM optional, and the answer cache.

## 12. Security summary

scrypt password hashing; session tokens stored only as SHA-256 hashes; HttpOnly + SameSite=Lax (+Secure
in deployment) cookie; CSRF token required on writes (constant-time compare); login rate limit; uniform
403 for unknown/foreign ids; audit log of denials and admin actions; CSP and security headers; uploads
size/type/page/pixel-limited and sniffed by magic bytes; originals served as `attachment` with
`Content-Security-Policy: sandbox`; filenames sanitised; secrets only in server env; invites hashed,
expiring, single-use, bound to the invited email; signup always creates a *new* firm.

## 13. Capacity plan (prototype → production)

| Stage | Users | Deployment |
|---|---|---|
| Prototype (now) | demo reviewers | 1 container: API + worker process, SQLite, local disk; 2 worker threads, 1 job per firm |
| Pilot | ≤ 20 firms | 1 API VM + 1 worker VM, Postgres, S3; same code with DB swap |
| Production | thousands of accountants | §7: autoscaled API, separate text/OCR/index pools, Postgres + search cluster + Redis + S3, per-firm WFQ |

Sizing rule for the OCR pool: `vCPUs ≈ peak pages/s × CPU-s per page × 1.3 headroom`; e.g. 20 pages/s ×
4 s × 1.3 ≈ 104 vCPU at the month-end peak, scaled from backlog age.
