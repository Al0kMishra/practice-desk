# Requirements traceability

Every requirement in the brief, mapped to where it is implemented and how it is verified.
Status: ✅ done and verified · 🟡 partial (see note) · ⏳ needs the owner's action.
Verification IDs: `E*/R*/P*/C*/Q*/S*` = live checks in `docs/EVALUATION.md`; `test_*` = pytest in `backend/tests`.

## 1. Firms, clients and access

| # | Requirement | Implementation | Verification | Status |
|---|---|---|---|---|
| 1.1 | Self-service signup, auth | `api/auth.py` (scrypt, hashed session tokens, CSRF, rate limit) | `test_signup_creates_private_firm…`, `test_csrf_and_session_required`, `test_login_rate_limit…` | ✅ |
| 1.2 | Signing up must not grant access to someone else's firm | signup always creates a new firm; joining only via a hashed, single-use, email-bound invite | `test_signup_creates_private_firm_and_grants_nothing_else`, `test_invites_are_single_use_and_bound_to_email` | ✅ |
| 1.3 | Firms, client workspaces, roles, assignments | `api/firms.py`, `authz.py` (owner/admin/accountant/client), Team & access page | `test_accountant_sees_only_assigned_clients…` | ✅ |
| 1.4 | Cross-firm and client-level isolation, server-side | `require_firm/require_workspace/require_document` on every route + `firm_id`/`workspace_id` filters in every query, search, cache, export, blobs | `test_cross_firm_access_is_denied_everywhere` (11 endpoints + ask/retry/delete/upload), S1, `test_cache_and_answers_never_cross_tenants` | ✅ |
| 1.5 | UI always makes the active firm and client clear | top bar **Firm › Client › Document** chips, scope banner in Ask | screenshots in `docs/screenshots/` | ✅ |
| 1.6 | Two firms, ≥ 2 client workspaces in one firm (demo) | `seed.py`: Northstar (3 clients), Harbor (1) | Q1, Q2, S1, S2 | ✅ |

## 2. Upload and extraction

| # | Requirement | Implementation | Verification | Status |
|---|---|---|---|---|
| 2.1 | Accept PDF, PNG, JPEG; batch uploads; 50 PDFs per workspace; documented limits; reject others | `ingest()` magic-byte sniffing, limits in `config.py`, README + LLD §12 | `test_untrusted_upload_handling`, P1 | ✅ |
| 2.2 | Support the demo files incl. 24-page agreement; don't assume demo layout | page routing + generic layout/table/field logic; no fixture-specific rules | all fixtures processed (E1–E4, R1); `test_extraction.py` on random generated invoices | ✅ |
| 2.3 | Preserve structure: tables, line items, totals | `layout.py` tables (multi-page merge), `fields.py` line items/totals | E1, E3, E4, `test_text_invoice_fields_items_and_reconciliation` | ✅ |
| 2.4 | OCR scans, rotation | consensus OCR (Tesseract + RapidOCR), OSD + fallback | E2, E3, `test_scanned_rotated_image_is_ocrd_upright` | ✅ |
| 2.5 | Handwriting / ambiguous regions flagged, never guessed | ink-colour + skew handwriting detection; `uncertain`/`illegible` flags with alternatives; `null`+`needs_review` cells | E2, E4, `test_handwriting_and_ambiguity_fixture_flags`, `test_missing_cell_is_left_empty_not_inferred` | ✅ (reading cursive is best-effort, documented) |
| 2.6 | Reported totals as printed; discrepancies reported | reconciliation checks, `TOTAL_MISMATCH` | E2 (3240 vs 3250), E4 (75.00), `test_total_mismatch_is_reported_not_corrected` | ✅ |
| 2.7 | Source anchors on every value | `Anchor{page,bbox,ref}` on every field/item/total/party/flag | `test_text_invoice…` asserts anchors; citations in UI | ✅ |
| 2.8 | Inspect extraction; JSON export | Document view tabs; `/extraction?download=1`; `/export.json` | `test_export_json_contains_only_this_workspace` | ✅ |
| 2.9 | Separate bill-to, seller, manufacturer, GST registrant | role regions + labelled fields; registrant from registration docs | Q1, Q2 | ✅ |

## 3. Background processing and reliability

| # | Requirement | Implementation | Verification | Status |
|---|---|---|---|---|
| 3.1 | Ack with stable job/document id without waiting | 202 with `document_id`, `job_id` after one transaction | P1 (3 ms ack), `test_status_flow…` | ✅ |
| 3.2 | Statuses Queued/Processing/Ready/Failed (or documented equivalents) | + `retrying` (documented), stage shown | `test_status_flow…`, R3 transitions | ✅ |
| 3.3 | Tell whether failure was in extraction or indexing | `failed_stage`, `error_code`, events | P3 (extraction), P5 (indexing), `test_indexing_failure_is_distinguished…` | ✅ |
| 3.4 | Indexed docs searchable while new file processes; new doc searchable when ready; no incomplete index | per-row index, `status='ready'` filter, atomic publish | R3, `test_ready_documents_stay_searchable…`, `test_partial_index_write…` (nothing published mid-way) | ✅ |
| 3.5 | Same bytes → no duplicate searchable records; same filename ≠ same document | `UNIQUE(workspace_id, sha256)` | P2, `test_duplicate_upload_is_detected…` | ✅ |
| 3.6 | Retry safe even if some work was written | delete-then-write stages, staged chunks, atomic publish | P4, `test_partial_index_write_then_retry_is_idempotent` (equal chunk counts) | ✅ |
| 3.7 | Broken file / failed step doesn't block other jobs | permanent error, independent jobs | P3 | ✅ |
| 3.8 | Demonstrate a safe recovery path | fault injection + auto retry; manual retry resumes at indexing | P4, P5, `test_transient_extraction_failure…` | ✅ |
| 3.9 | Document persistence, retry limits, what survives restart; no infinite retry | max 3 attempts + backoff; leases; HLD §10, implementation notes §3 | `test_expired_lease_is_reclaimed`, P5, container restart check (DEPLOYMENT.md) | ✅ |

## 4. Architecture for thousands of accountants (HLD)

| # | Requirement | Where | Status |
|---|---|---|---|
| 4.1 | Assumptions: active users, document inflow, query traffic | HLD §6 | ✅ |
| 4.2 | What scales separately | HLD §7 | ✅ |
| 4.3 | Detect growing backlog / slower queries | HLD §9; implemented signals in `/api/health`, `/api/firms/{id}/ops`, Ops page | ✅ |
| 4.4 | Bound OCR so one busy firm can't starve others | fair claim + per-firm concurrency (implemented, `test_fair_claiming_across_firms`, S2); WFQ/token buckets for production (HLD §8) | ✅ |
| 4.5 | OCR / model dependency slow or unavailable | HLD §10; timeouts, transient retry, secondary-engine degradation, LLM fallback | ✅ |
| 4.6 | Storage, indexing, cost trade-offs; capacity plan | HLD §11, §13 | ✅ |
| 4.7 | System diagram with firm and client boundaries | HLD §2–3 (+ `HLD/diagrams/*.svg`) | ✅ |

## 5. Search and evidence

| # | Requirement | Implementation | Verification | Status |
|---|---|---|---|---|
| 5.1 | Chat interface; evidence only from Ready docs in selected workspace within the authorised firm | Ask page; SQL filters firm/workspace/ready | R3, S1, `test_cache_and_answers_never_cross_tenants` | ✅ |
| 5.2 | Answer with supporting passage, parent section/context, navigable doc+page citation | citations with quote, section, context, link → page viewer highlight | R1, Q1, Q2, `test_answer_is_cited_to_the_right_page_and_region`; UI screenshot | ✅ |
| 5.3 | Ask one document or all ready documents | scope selector → `document_id` | API + UI | ✅ |
| 5.4 | Don't infer relationships/GSTIN not established | same-entity check; "not established" wording | Q2 (manufacturer GSTIN from registration), Q1 (format-check caveat) | ✅ |
| 5.5 | Find a clause buried in a long agreement despite similar early terms; clause-level match + context; not whole doc | evidence units with heading paths; rerank | R1 (p.13 of 24), `test_clause_level_retrieval_in_long_document…` (section 47 of 60) | ✅ |
| 5.6 | "Not found in the indexed documents" when unsupported | answerability threshold | R2, `test_clause_level…` not-found part | ✅ |
| 5.7 | Conflicts/amendments shown with citations and why it matters | duration conflict + precedence language | R1 (status `conflict`) | ✅ (durations/precedence only — documented) |
| 5.8 | Reuse a repeatable piece of work; show reuse vs fresh; scope; key; size/lifetime; invalidation; no stale evidence | answer cache (LLD §10) with `cache.status` in every response and UI badge | C1, C2, `test_repeat_query_cache_hit_and_invalidation`, `test_cache_and_answers_never_cross_tenants` | ✅ |
| 5.9 | Simple way to open original evidence | citation → page view with highlight; "Original file" download | UI | ✅ |

## 6. Demonstrations (brief: "What to demonstrate")

| Demo | Covered by | Status |
|---|---|---|
| 1. Text + scanned invoice: rows, total, handwriting/ambiguity | E1, E2, E3, E4; DEMO_GUIDE §1 | ✅ |
| 2. Long-agreement evidence question beyond opening pages + one unanswered | R1, R2; DEMO_GUIDE §2 | ✅ |
| 3. Upload while querying; new doc searchable; duplicate → no duplicate hit; bad file fails without disruption | P1, R3, P2, P3 (+ P4, P5 recovery); DEMO_GUIDE §3 | ✅ |
| 4. ≥ 6 repeatable checks incl. repeat-query reuse; input/expected/observed/notes; one limitation | `docs/EVALUATION.md` (18 live checks + 28 tests) | ✅ |
| 5. Two firms; separate sessions steel question in Juniper vs Meridian; denials (unassigned same-firm + other firm); one firm queries while another processes | Q1, Q2, S1, S2; DEMO_GUIDE §5 | ✅ |

## 7. Submission items

| Item | Where | Status |
|---|---|---|
| Live demo link usable without install | `docs/DEPLOYMENT.md` (Oracle Cloud Always Free steps; deployment stack tested) | ⏳ needs the owner's Oracle Cloud account |
| Public GitHub repo: source, dependency setup, config example without secrets, README, API/output contract, test instructions, local commands | repo root, `.env.example`, `LLD/LLD.md` §3 & §7 | ✅ https://github.com/Al0kMishra/practice-desk |
| Exact commit SHA or tag | `git rev-parse HEAD` after the final push | ⏳ owner records it in the form |
| `HLD/` folder with diagrams and required topics | `HLD/` | ✅ |
| `LLD/` folder: API contracts, data model, access checks, job states, retry/dedupe, citation mapping, upload-to-search sequence | `LLD/` | ✅ |
| Evidence and evaluation + implementation note | `docs/EVALUATION.md`, `docs/IMPLEMENTATION_NOTES.md` | ✅ |
| No credentials/personal data committed; disclose tools/APIs | `.gitignore`, secrets via env only, README disclosure table | ✅ |
