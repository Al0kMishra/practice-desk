# Readiness report

Final audit of the submission against the brief, as of 2026-12-16. Each line is marked by what was
verified in this environment and what still needs the repository owner's accounts.

## 1. Verdict

**The application is feature-complete against the brief and verified locally and in a container.**
Results on the final code:

* `pytest`: 28 passed;
* the live evaluation: 18/18 checks passed, run against a fresh server with `scripts/run_eval.py --pytest`
  (report: `docs/EVALUATION.md`);
* the Docker runtime container: 18/18, on an earlier build of the same code.

**Not done, because it needs the owner's accounts:**

* the public GitHub repository and push;
* the free public deployment;
* the commit SHA in the submission form.

No deployment is claimed.

## 2. Coverage of the brief

Requirement-by-requirement detail with evidence IDs: `docs/REQUIREMENTS_TRACEABILITY.md`.

| Area | Status | Evidence |
|---|---|---|
| Signup, login, roles (owner, admin, accountant, client), firms, client workspaces, assignments, invites | Complete | pytest `test_auth_isolation.py`; screenshots 01–03 |
| Server-side isolation between firms and between clients; uniform 403 | Complete | S1 (12/12 denials), pytest |
| Batch upload of PDF/PNG/JPEG, limit of 50 PDFs per workspace, type sniffing, size/page/pixel limits | Complete | P1–P3, pytest |
| Structure-preserving transcription: tables, line items, totals, multi-page tables | Complete | E1–E4 |
| OCR, rotation, handwriting flagged and never guessed; missing cells left empty | Complete (reading cursive is best-effort, always flagged) | E2–E4, screenshots 09–11 |
| Source anchors (page + box) on every value; navigable citations | Complete | R1, screenshot 06 |
| Background jobs; statuses that separate extraction from indexing failures; retry, backoff, recovery | Complete | P3–P5, pytest `test_jobs.py` |
| Dedupe (same bytes) and a new version for the same name with new bytes | Complete | P2 |
| Ready documents stay searchable during processing; new documents searchable when Ready | Complete | R3, S2 |
| Clause-level Q&A with citations, honest "Not found", visible conflicts | Complete (conflicts: durations and precedence wording) | R1, R2, Q1, Q2 |
| Repeat-query cache with isolation and invalidation | Complete | C1, C2 |
| JSON export | Complete | pytest; "Download JSON" in the UI |
| UI always shows the active firm and client | Complete | screenshots (breadcrumb chips) |
| HLD and LLD with diagrams | Complete | `HLD/`, `LLD/` (7 Mermaid diagrams, all validated, SVGs committed) |
| README, `.env.example`, dependencies and disclosure, test instructions | Complete | `README.md` |
| Evaluation report (objective, input, expected, actual, pass/fail, evidence, limitations) | Complete, generated from real runs | `docs/EVALUATION.md` |
| Implementation notes, limitations, future work, demo guide | Complete | `docs/IMPLEMENTATION_NOTES.md`, `docs/DEMO_GUIDE.md` |
| Interview preparation | Complete | `docs/INTERVIEW_PREP.md` |
| Public repository | **Owner action** | §5 |
| Free public deployment | **Owner action**; the image runtime is verified | `docs/DEPLOYMENT.md` |

## 3. Test results (actual, not projected)

| Suite | Result | When and where |
|---|---|---|
| `backend/tests` (pytest) | **28 passed**, about 9 s | Final code; Python 3.13; also earlier on 3.12 |
| `scripts/run_eval.py` live checks E1–E4, R1–R3, P1–P5, C1–C2, Q1–Q2, S1–S2 | **18/18 passed** | Final code, fresh local server with seeded data |
| The same checks against the Docker runtime container | **18/18 passed** | Before the last party-detection fix, which changed `fields.py` only; the container was not rebuilt afterwards |
| Fixture regression (`scripts/extract_file.py` over all 15 fixtures) | Item counts and reconciliation unchanged by the last fix; parties correct | Final code |

The corrupted fixture fails cleanly as `unreadable_pdf` at the extraction stage, after one attempt, by
design.

## 4. Final fixes made during the audit

* **Bogus parties on non-transactional documents.** The agreement's running header "Vendor Service
  Agreement" matched the seller role, and unlabelled lines became party names.
  * Fix: document titles are excluded from party headers, and unlabelled values become party names only
    on invoices, credit notes, registrations and receiving logs.
  * Result: the agreement, notice, register and receiving log now show no parties, and every invoice keeps
    its correct seller, buyer and manufacturer.
* **CSRF comparison** switched to `hmac.compare_digest`.
* **Export** now includes key-values, tables, sections, page count and pipeline version.
* **Filename underscores** no longer render as italics in answers.
* **The Retry button** is hidden from client-role users (the API already denied them).

## 5. Remaining actions for the owner

1. **Create the public GitHub repository**, using the repository prompt offered at the end of this
   session, and push:

   ```bash
   git remote add origin https://github.com/<you>/practice-desk.git
   ```

   ```bash
   git push -u origin main
   ```

2. **Record the commit SHA** for the submission form (`git rev-parse HEAD`). Optionally tag it:
   `git tag submission && git push origin submission`.
3. **Deploy to Hugging Face Spaces** (free) by following `docs/DEPLOYMENT.md` Option A:
   * set `REPO_URL` in `deploy/huggingface/Dockerfile` to the new repository;
   * add the Space secret `DEMO_PASSWORD`.

   Render (`render.yaml`) is documented as Option B.
4. **Verify the live URL:**
   * `/api/health` returns `ok: true` with both OCR engines;
   * optionally, run
     `python scripts/run_eval.py --base <url> --password '<DEMO_PASSWORD>' --no-report`.
5. **Update the docs:** put the URL in `docs/DEPLOYMENT.md` (Status table) and in the private submission
   form, together with the demo password. Never commit the password.

## 6. Security and hygiene checks before submission

* No credentials in tracked files. `.env` is git-ignored and `.env.example` holds placeholders only. The
  local demo password used for testing does not appear in any tracked file (checked with `git grep` before
  the final commit).
* The fixtures are the synthetic files supplied with the brief; there is no personal data.
* Disclosure of tools, libraries and APIs: `README.md` § "Tools, libraries and APIs used".
* No external API is called by default. The optional LLM rewording is off unless a key is configured.

## 7. Known limitations (summary)

* Cursive handwriting is best-effort and flagged.
* Retrieval is lexical; paraphrases can return "Not found".
* Conflict detection is limited to durations and precedence wording.
* Storage is single-node SQLite plus a local disk.
* No invite emails.
* English OCR only.
* The free hosting disk is ephemeral, so the demo re-seeds on restart.

Details and next steps: `docs/IMPLEMENTATION_NOTES.md`.

## 8. Submission checklist

- [x] Source code, tests, evaluation script
- [x] `HLD/` and `LLD/` with diagrams
- [x] README with quick start, configuration, tests, disclosure
- [x] `.env.example`
- [x] Evaluation report from real runs
- [x] Implementation notes, limitations, future work
- [x] Demo guide with screenshots
- [x] Interview preparation
- [x] Dockerfile with the runtime verified; HF Spaces and Render configs
- [ ] Public GitHub repository pushed (owner)
- [ ] Live demo URL verified and recorded (owner)
- [ ] Commit SHA and demo password in the private submission form (owner)
