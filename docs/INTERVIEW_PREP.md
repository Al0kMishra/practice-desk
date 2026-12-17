# Interview preparation

A walkthrough of the design for discussing the submission: what was built, why, what was rejected, and
where it breaks. Every number here comes from `docs/EVALUATION.md` or the code; nothing is aspirational
unless it says "next".

## 1. The 60-second pitch

Practice Desk lets an accounting firm upload client paperwork (clean PDFs, scans, phone photos, notes in
handwriting) and get back:

* a structure-preserving transcription: tables, line items and totals, with every value anchored to a
  page and a box;
* honest flags wherever the paper is ambiguous;
* cited answers to questions, scoped strictly to one client.

The system never guesses. Unreadable cells stay `null` and flagged, total mismatches are reported but not
corrected, and an unsupported question gets "Not found", along with the passages that came closest.

Architecture: one FastAPI service plus a separate worker process. SQLite (WAL) holds tenancy, the job
queue, an FTS5 index and the answer cache. A local blob store holds the originals and page renders. The
React SPA always shows the active firm and client. Two OCR engines vote, and disagreement becomes a flag,
not a pick.

## 2. Architecture in one picture

```
Browser (SPA) ──cookie+CSRF──▶ FastAPI ──▶ access check (firm → membership → workspace assignment)
                                  │                 │
                                  │ upload          │ ask / search
                                  ▼                 ▼
                      blobs/<firm>/<ws>/<sha256>   FTS5 (scoped: firm, ws, status=ready)
                      documents + jobs (queued)     └─ rerank → compose → cache
                                  │
                       Worker process (claims job: BEGIN IMMEDIATE, lease 300 s, heartbeat 15 s)
                                  │
             extraction (text layer | OCR consensus | mixed) → checkpoint → staged index → atomic publish
```

Diagrams: `HLD/HLD.md` (context, flow, scale-out) and `LLD/LLD.md` (ER, access flowchart, job state
machine, sequence).

## 3. Key decisions and the alternatives rejected

| Decision | Why | Alternative and why not |
|---|---|---|
| **SQLite + FTS5** for the prototype | Zero ops, transactional publish of the index and document status in one commit, and BM25 built in | Postgres + pgvector / OpenSearch: right for production (HLD §7), but too much infrastructure for a free single box |
| **DB-backed job queue** | Jobs survive restarts; the claim is atomic (`BEGIN IMMEDIATE`); leases and a reaper recover from crashed workers | Celery/Redis: an extra service with no benefit at this scale; same semantics via SKIP LOCKED in Postgres later |
| **Separate worker process** | OCR is CPU-bound and must never block API latency (S2: p50 8.9 ms while another firm's OCR runs) | Background threads in the API: the GIL and CPU contention hurt query latency |
| **Two-engine consensus OCR** (Tesseract + RapidOCR) | One engine's confidence is poorly calibrated. Agreement is a much stronger signal, and disagreement gives reviewers both readings | A single engine with a confidence threshold misses confident misreads; a cloud OCR API would need a key and data egress, which the brief disallows by default |
| **Exact match on digit-bearing tokens** | Amounts, GSTINs and quantities can't be "close enough": 75.00 vs 76.00 is a different invoice | Fuzzy agreement: hides exactly the errors accountants care about |
| **Extractive answers by default** | Every sentence is a quote or a field with a citation; there is no hallucination surface | LLM generation: optional rewording behind a flag, off by default, and it gets a separate cache key |
| **Evidence units** (clause, table row, annotation, fact) rather than fixed-size chunks | Citations land on the exact clause or row, so the UI highlights one box, not a page | 512-token sliding windows: blurry citations, and splits clauses |
| **Lexical retrieval + rerank** (0.5 coverage + 0.3 BM25 + 0.15 section match) | Deterministic, explainable, and with no model download; coverage makes "Not found" honest | Embeddings: better for paraphrase (listed as next), but the model download was blocked here and recall-oriented matching makes "not found" harder to say honestly |
| **Uniform 403** for unknown and foreign ids | Doesn't leak whether another firm's document exists | 404 vs 403: an existence oracle |
| **Cache key includes `index_generation`** | Invalidation is free and exact: a new Ready document bumps the generation, so old keys are unreachable | TTL-only: serves stale answers that miss the new evidence |

## 4. Core workflows to be able to explain

### Upload → Ready

1. Type is sniffed from bytes, and size, page and pixel limits are enforced. The workspace quota is
   50 PDFs.
2. The SHA-256 dedupe returns the existing document for identical bytes. The same name with new bytes
   becomes a new document.
3. Upload returns `accepted` with document and job ids immediately (P1: 3 ms).
4. The worker extracts and writes a checkpoint.
5. Indexing stages chunks in batches of 40, then one transaction publishes: `status='ready'` and
   `index_generation += 1`.
6. Search filters on `status='ready'`, so a half-written index is never visible (P4, R3).

### Failure handling

* Permanent errors (`unreadable_pdf`, unsupported type) fail at `stage=extraction` after one attempt
  (P3).
* Transient errors retry with backoff 3 s × 2^(n-1), up to 3 attempts.
* `failed_stage` separates extraction from indexing failures (P5).
* A manual retry with a checkpoint resumes at indexing, so it never re-runs OCR. Evidence: only one
  `extracted` event in P5.
* Fault injection (`simulate=`) makes all of this demonstrable live.

### Question → answer

1. Access check.
2. Normalise the question and look up the cache (C1: 6.4 ms bypass → 0.2 ms hit).
3. FTS5 query scoped by firm, workspace and Ready status.
4. Rerank, and split multi-part questions.
5. Compose per sub-question:
   * party questions use labelled roles (seller, buyer, manufacturer, registrant);
   * a GSTIN is only attributed when it belongs to the same entity;
   * duration conflicts across clauses become `status=conflict` with both citations.
6. Below the coverage threshold, return `not_found` with the closest passages and the missing terms (R2).

## 5. Security talking points

* **Tenancy is enforced server-side on every route** through one dependency:
  firm membership → role → workspace assignment for accountants and clients.
  S1 shows 12 denials across same-firm-unassigned and other-firm users.
* **Queries are scoped in SQL**, not filtered afterwards: the FTS query joins on firm and workspace.
  Cache keys include the firm and workspace, so a hit can't cross tenants (C1 asserts different keys).
* **Uploads are untrusted:**
  * magic-byte sniffing and sanitised names;
  * page, pixel and size limits (against decompression bombs);
  * text is never executed or rendered as HTML (the SPA's Markdown renderer builds React nodes, with no
    `innerHTML`);
  * originals are served as `attachment` with `CSP: sandbox`.
* **Prompt injection:** extractive mode has no model to inject into. With the LLM option on, only the cited passages
  are sent, wrapped as untrusted `<evidence>`. The reply may cite only existing citation numbers; on any
  violation, timeout or error the extractive answer is kept (`retrieval/llm.py`).
* **Auth:**
  * scrypt hashes;
  * session tokens stored hashed, in an HttpOnly cookie that is Secure in deployment;
  * CSRF double-submit compared with `hmac.compare_digest`;
  * login rate limiting;
  * an audit log of denials.
* **Secrets:** `DEMO_PASSWORD` comes only from the environment (on the VM, the git-ignored `deploy/oracle/.env`). When it is
  unset, the seed generates a random password and writes it to a file in the data directory rather
  than using a fixed default. No password appears in the logs (checked during the container run).

## 6. Reliability and operations

* **Lease + heartbeat + reaper:** a killed worker's job returns to the queue after its lease expires, and
  attempts are counted.
* **Idempotent stages:** delete-then-write keyed by document id, so a retry after a partial write yields
  the same chunk count (`test_partial_index_write_then_retry_is_idempotent`).
* **Fairness:** the claim prefers the firm with the fewest running jobs (`PER_FIRM_CONCURRENCY=1`), so
  one firm's 50-PDF batch can't starve another (S2).
* **Signals on `/ops` and `/api/health`:** queue depth by state, oldest age, failures by stage, and the
  OCR engines available.
* **A performance bug found and fixed:** Tesseract ran 10× slower under concurrency because of OpenMP
  oversubscription. The fix pins `OMP_THREAD_LIMIT=1` per call, and the image sets it too.

## 7. Scaling to thousands of accountants (HLD §6–§11)

* **Storage:** Postgres with row-level security on `firm_id`, S3 for blobs, and OpenSearch or pgvector for
  retrieval, partitioned by firm.
* **Workers:** stateless; scale horizontally on queue depth. The queue moves to Postgres
  `FOR UPDATE SKIP LOCKED`, or SQS with per-firm fairness via token buckets.
* **OCR cost** dominates. Use the text layer first, and OCR only image pages (routing is per page
  already). Add page-level jobs for large PDFs.
* **Cache:** Redis with the same key design; invalidation still comes from the generation counter.
* **Outages:** if OCR is down, documents queue (not fail), and ready documents stay searchable. If search
  is down, uploads still land.

## 8. Module tour (where to point in the code)

| Path | What to say |
|---|---|
| `backend/app/authz.py` | The single access-check dependency; CSRF; uniform 403 |
| `backend/app/extraction/sources.py` | Per-page routing; Tesseract (OSD rotation, word boxes) + RapidOCR consensus |
| `backend/app/extraction/layout.py` | Tilted line building, header-driven tables, multi-page merge, XY-cut reading order |
| `backend/app/extraction/fields.py` | Parties from labelled fields only; GSTIN format check; line items; reconciliation that reports, never fixes |
| `backend/app/jobs/queue.py`, `worker.py` | Claim, lease, heartbeat, reaper, retry and backoff, checkpoint, atomic publish |
| `backend/app/retrieval/chunker.py` | Evidence units with page and box anchors |
| `backend/app/retrieval/search.py`, `answer.py` | Scoped BM25, rerank, composer, conflicts, not-found |
| `backend/app/retrieval/cache.py` | Key design, TTL, per-workspace cap, generation-based invalidation |
| `frontend/src/pages/DocumentView.tsx` | `?page=&hl=` deep links from citations to highlighted boxes |

## 9. Likely questions and short answers

**How do you know it isn't hard-coded to the fixtures?**
The pytest suite generates unseen invoices, policies and rotated PNGs with random seeds (`docgen.py`):
different vendors, item counts, injected total deltas and missing cells. Extraction must recover them.
Several fixes came from exactly those failures, for example inline "Seller:" labels and "Subtotal"
misclassified as the total.

**What happens with a handwritten amount the engines disagree on?**
The cell gets `uncertain` with both readings, and reconciliation uses neither. The document shows the
flag and the box, and the answer cites the flag instead of a number.

**Why not let the LLM answer?**
Accountants need verifiable answers. Extractive composition guarantees every claim is a quote with a
location. The LLM path exists for fluency, is off by default, and is cached separately.

**How does "Not found" avoid false negatives?**
It is threshold-based on term coverage of the question, not just BM25. It returns the closest passages
and the missing terms so the user can rephrase. Paraphrase gaps are the known weakness; the next step is
hybrid retrieval.

**What would break first at scale?**
The single SQLite writer and local disk, then OCR CPU. Both have a planned path (HLD §7).

**How do you prevent one firm from hogging workers?**
Fair claiming by fewest-running-jobs per firm, plus a per-firm concurrency cap. S2 measures the other
firm's query latency during a load.

**How is the cache safe across tenants?**
The firm and workspace are inside the hashed key. Lookup happens after the access check. The generation
number makes stale entries unreachable.

**What did you verify, and what didn't you?**
Verified:
* pytest: 30 passed;
* live evaluation: 18/18, both locally and through the production deployment stack (Caddy HTTPS +
  container; persistence, header-spoofing and crash-restart also checked).

Not verified:
* the public deployment, which needs the owner's Oracle Cloud account;
* the native ARM64 build and the Let's Encrypt certificate, which only happen on the real VM.

## 10. Honest limitations to volunteer

* Cursive handwriting is best-effort; it is always flagged.
* Retrieval is lexical.
* Conflict detection covers durations and precedence wording only.
* Storage is single-node.
* There is no email delivery for invites.
* OCR models are English only.
* The free deployment is a single small VM (no redundancy; Oracle can reclaim an idle Always Free VM).

Full list: `docs/IMPLEMENTATION_NOTES.md#limitations`.

## 11. Deployment choice (if asked)

**Why Oracle Cloud rather than a PaaS?** I measured the app before choosing a host:

| | Peak memory |
|---|---|
| Both OCR engines, 1 worker | 1,040 MB |
| Tesseract only | 474 MB |

Every free container PaaS checked (Render, Koyeb, Railway) caps out at 512 MB. Fitting in that would mean
switching off the second OCR engine, which is what flags ambiguous readings. Those tiers also sleep or
lose their disk, which breaks the always-on worker and the SQLite data. Hugging Face Docker Spaces now
need a paid plan.

An Oracle Always Free Arm VM gives at least 12 GB of RAM, a persistent disk and no sleep, with Caddy in
front for automatic HTTPS. While moving behind a proxy I also found and fixed a real issue: the server
trusted `X-Forwarded-For` from anyone, which would have let a client bypass the per-IP login rate limit.
It now trusts only the proxy's address. Details and the evidence: `docs/DEPLOYMENT.md`.
