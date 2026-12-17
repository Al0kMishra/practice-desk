# Practice Desk — document intelligence for accounting firms

Multi-tenant web app where accounting firms upload client documents (invoices, credit notes, GST
registrations, registers, notices, long agreements, scans with handwriting), get **structured, anchored
extractions** that never guess, and ask plain-language questions answered **only from cited evidence**.

| | |
|---|---|
| Live demo | **https://practicedesk-assignment.duckdns.org** (Oracle Cloud; live: 18/18 demo checks, 50/50 endpoint checks covering all 31 API operations). Demo credentials are in the private submission form. Details: [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) |
| Evaluation | [`docs/EVALUATION.md`](docs/EVALUATION.md) — 18 live checks + 28 automated tests, generated from real runs |
| Design | [`HLD/HLD.md`](HLD/HLD.md) · [`LLD/LLD.md`](LLD/LLD.md) (diagrams in `HLD/diagrams`, `LLD/diagrams`) |
| Notes | [`docs/IMPLEMENTATION_NOTES.md`](docs/IMPLEMENTATION_NOTES.md) · [`docs/DEMO_GUIDE.md`](docs/DEMO_GUIDE.md) · [`docs/READINESS_REPORT.md`](docs/READINESS_REPORT.md) · [`docs/INTERVIEW_PREP.md`](docs/INTERVIEW_PREP.md) · [`docs/REQUIREMENTS_TRACEABILITY.md`](docs/REQUIREMENTS_TRACEABILITY.md) |

## What it does

* **Firms, clients, roles.** Self-service signup creates a new firm (owner). Owners/admins invite
  accountants and client users with single-use, email-bound links and assign them to client workspaces.
  Firm and client isolation is enforced on the server for every request; the UI always shows the active
  **Firm › Client**.
* **Batch uploads** of PDF / PNG / JPEG (limits documented below), acknowledged immediately with a
  document id and job id; processed in the background with visible status
  (Queued → Processing (extraction | indexing) → Ready, or Retrying / Failed with the failing stage).
* **Extraction that preserves structure:** text layer when present, otherwise **consensus OCR**
  (Tesseract + RapidOCR), rotation detection, handwriting detection, table reconstruction across pages,
  line items with SKU/HSN/qty/UOM/rate/tax/amount, totals and reconciliation (mismatches reported, never
  corrected), parties by role (seller / bill-to / consignee / manufacturer / registrant) with GSTIN
  validation. Ambiguous text is shown as `[unclear: A | alt: B]`, unreadable text as `[illegible]`, and
  every value carries a page + bounding-box anchor.
* **Reliability:** dedupe by content per workspace, leased jobs with heartbeats, bounded retries with
  backoff, idempotent stage outputs, atomic index publish, manual retry resuming at the failed stage,
  fair scheduling across firms, fault injection for the recovery demo.
* **Evidence-backed Q&A:** clause/row-level retrieval (SQLite FTS5 BM25 + re-ranking) over Ready
  documents in the selected workspace (all documents or one), extractive answers with numbered
  citations that open the page with the source region highlighted, honest **"Not found in the indexed
  documents"**, conflicts shown side by side, repeat-query cache scoped to firm + workspace and
  invalidated by index changes.
* **Export:** per-document extraction JSON and per-workspace `export.json`.

## Quick start (local)

Requirements: Python 3.12+ (tested on 3.12 and 3.13), Node 18+, Tesseract 5 with `eng` + `osd` data
(`apt install tesseract-ocr tesseract-ocr-eng tesseract-ocr-osd`, macOS: `brew install tesseract`).

```bash
python -m venv .venv && . .venv/bin/activate
```

```bash
pip install -r backend/requirements.txt -r backend/requirements-dev.txt
```

```bash
(cd frontend && npm ci && npm run build)
```

```bash
DATA_DIR=./data SEED_DEMO=1 DEMO_PASSWORD=choose-a-password scripts/start.sh
```

Open http://127.0.0.1:8000. `scripts/start.sh` runs the background worker as a separate process and the
API/web server (FastAPI serves the built SPA). The seed creates two firms, four client workspaces and
uploads the fixtures; they are Ready after about a minute.

Or with Docker (same image as the deployment):

```bash
docker build -t practice-desk . && docker run -p 7860:7860 -e DEMO_PASSWORD=choose-a-password -e COOKIE_SECURE=0 practice-desk
```

Open http://127.0.0.1:7860 (`COOKIE_SECURE=0` only because localhost is plain HTTP).

Frontend dev server with hot reload: `cd frontend && npm run dev` (proxies `/api` to :8000).

### Demo accounts (seeded)

All seeded users share `DEMO_PASSWORD`.

| User | Firm | Role | Access |
|---|---|---|---|
| asha@northstar.demo | Northstar Accounting LLP | owner | all Northstar clients, team, ops |
| ravi@northstar.demo | Northstar Accounting LLP | accountant | Juniper Transit, Meridian Venue Works |
| meena@northstar.demo | Northstar Accounting LLP | accountant | Cedar Fulfilment only |
| accounts@juniper.demo | Northstar Accounting LLP | client user | Juniper Transit only |
| ben@harbor.demo | Harbor Ledger Partners | owner | OCR & Recovery Lab |

The lab workspace is seeded with the text and scanned invoices; the rotated JPEG, the timber PNG and the
damaged PDF are kept for live uploads. See [`docs/DEMO_GUIDE.md`](docs/DEMO_GUIDE.md) for a
step-by-step reviewer walkthrough of all five required demonstrations.

## Tests and evaluation

```bash
cd backend && python -m pytest -q
```

30 tests, no server needed (~10 s). They use documents **generated at random** (`tests/docgen.py`:
unfamiliar vendors, items, amounts and layouts) plus a few fixtures, and cover isolation, dedupe,
status transitions, permanent vs transient failures, partial-write retry idempotency, lease recovery,
fair scheduling, extraction accuracy, clause retrieval, not-found, and cache hit/miss/invalidation.

Live evaluation of the brief's demos against a running server (writes `docs/EVALUATION.md`):

```bash
python scripts/run_eval.py --base http://127.0.0.1:8000 --password choose-a-password --pytest
```

Endpoint check of **all 31 API operations** plus the web pages and the security responses: sign-up,
uploads, processing, extraction, page images, originals, search, ask, cache, chat, export, invites,
assignments, retry, delete, logout, cross-firm 403s and CSRF. It uses only the Python standard
library, works in a new test firm it creates, and needs no password:

```bash
python3 scripts/check_endpoints.py --base http://127.0.0.1:8000
```

Extract a file locally without the server: `python scripts/extract_file.py OUT_DIR file.pdf ...`.

## Configuration

See [`.env.example`](.env.example) for every setting. Key ones: `DATA_DIR`, `DEMO_PASSWORD` (secret),
`SEED_DEMO`, `DEMO_FAULTS`, `COOKIE_SECURE`, `WORKER_CONCURRENCY`, `PER_FIRM_CONCURRENCY`, limits, and the
optional `LLM_*` settings. Secrets are read from the environment only; nothing secret is committed.

**Input limits:** PDF/PNG/JPEG detected by content (magic bytes), ≤ 25 MB per file, ≤ 20 files per
request, ≤ 50 PDFs and 100 images per workspace, ≤ 60 pages per PDF, ≤ 40 megapixels per image, 90 s OCR
per page. Encrypted or damaged PDFs fail with a clear, permanent error.

## Repository layout

```
backend/app/        FastAPI app: auth, tenancy/authz, uploads, extraction pipeline, job queue + worker,
                    retrieval, answer composer, cache, optional LLM
backend/tests/      pytest suite + synthetic document generator
frontend/src/       React + TypeScript SPA
scripts/            start.sh (worker + server), run_eval.py, extract_file.py, pd_client.py
fixtures/           the supplied fictional demo fixtures (used by the seed and tests)
HLD/  LLD/          design documents and rendered diagrams
docs/               evaluation, implementation notes, demo guide, deployment, readiness, interview prep
deploy/oracle/      free VM deployment: docker-compose (app + Caddy HTTPS), VM setup script, .env template
deploy/tunnel/      no-card option: app + Cloudflare Quick Tunnel on your own computer
```

## Tools, libraries and APIs used (disclosure)

| Purpose | Dependency | Licence |
|---|---|---|
| Web API | FastAPI, Uvicorn, python-multipart, Pydantic | MIT / BSD |
| PDF text layer + words | pdfplumber (pdfminer.six) | MIT |
| PDF rendering | pypdfium2 (PDFium) | Apache-2.0 / BSD |
| Images | Pillow, NumPy | MIT-CMU / BSD |
| OCR (primary, orientation) | Tesseract 5 (system binary, `eng` + `osd`) | Apache-2.0 |
| OCR (secondary, consensus) | RapidOCR (`rapidocr_onnxruntime`, bundled PaddleOCR ONNX models) + ONNX Runtime, OpenCV | Apache-2.0 / MIT |
| Search | SQLite FTS5 (Python stdlib `sqlite3`) | public domain |
| Frontend | React, React Router, Vite, TypeScript | MIT |
| Tests | pytest, httpx, ReportLab (synthetic PDFs) | MIT / BSD |
| Optional | Anthropic or any OpenAI-compatible API to *reword* extractive answers — **disabled by default and not used in the demo or evaluation** | – |

No external API is called at runtime in the default configuration; all OCR and retrieval runs locally on
CPU. This project was built with the help of an AI coding assistant (Claude Code); all code was executed
and verified as described in `docs/EVALUATION.md`.

## Security notes

Uploads are untrusted data (type sniffing, size/page/pixel limits, sanitised names, originals served as
sandboxed attachments, text never executed); secrets stay server-side; passwords use scrypt; sessions are
HttpOnly cookies stored hashed; CSRF tokens on writes; uniform 403 for foreign/unknown ids; login rate
limiting; audit log of denials. Details: `HLD/HLD.md` §12 and `LLD/LLD.md` §4.

## Limitations (summary)

Handwriting reading is best-effort (always flagged, never guessed); answers are extractive by default
(an LLM can reword them, off by default); single-node SQLite storage in the prototype; the free deployment is a single
small VM with no redundancy. Full list and future work:
[`docs/IMPLEMENTATION_NOTES.md`](docs/IMPLEMENTATION_NOTES.md#limitations).

## License

[MIT](LICENSE) © 2026 Alok Mishra. The sample documents in `fixtures/` were supplied with the assignment
brief, and third-party libraries keep their own licenses.
