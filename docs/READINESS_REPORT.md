# Readiness report

Final audit of the submission against the brief, as of 2026-12-16. Each line is marked by what was
verified in this environment and what still needs the repository owner's accounts.

## 1. Verdict

**The application is feature-complete against the brief and verified locally and in a container.**
Results on the final code:

* `pytest`: 30 passed;
* the live evaluation: 18/18 checks passed, run against a fresh server with `scripts/run_eval.py --pytest`
  (report: `docs/EVALUATION.md`);
* the production deployment stack (`deploy/oracle/docker-compose.yml`: the image built from the real
  `Dockerfile`, behind Caddy over HTTPS): 18/18, plus security, persistence and crash-restart checks
  (`docs/DEPLOYMENT.md` §7).

**Live deployment:** https://practicedesk-assignment.duckdns.org, on Oracle Cloud behind Caddy with a
Let's Encrypt certificate. `scripts/run_eval.py` passed **18/18 against the public URL** on 2026-12-17.
The VM runs on the Oracle account's 30-day trial credits, because Always Free Arm capacity was
unavailable; see `docs/DEPLOYMENT.md` (Status) for the move to Always Free.

**Remaining for the owner:** put the commit SHA, the URL and the demo password in the private submission
form.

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
| Public repository | Complete | https://github.com/Al0kMishra/practice-desk |
| Free public deployment | Complete: https://practicedesk-assignment.duckdns.org, 18/18 live checks | `docs/DEPLOYMENT.md` |

## 3. Test results (actual, not projected)

| Suite | Result | When and where |
|---|---|---|
| `backend/tests` (pytest) | **30 passed**, about 10 s | Final code; Python 3.13; also earlier on 3.12 |
| `scripts/check_endpoints.py`: all 31 API operations, web pages, security responses | **50/50 passed, 31/31 operations** | Final code, fresh local server (2026-12-17) |
| `scripts/run_eval.py` live checks E1–E4, R1–R3, P1–P5, C1–C2, Q1–Q2, S1–S2 | **18/18 passed** | Final code, fresh local server with seeded data |
| The same checks through the deployment stack (Caddy HTTPS + app container from the real `Dockerfile`) | **18/18 passed** | 2026-12-16 build in the build environment; `docs/DEPLOYMENT.md` §7 |
| The same checks against the **live site** https://practicedesk-assignment.duckdns.org | **18/18 passed** | 2026-12-17, run from the VM (commit `bab7785`) |
| `scripts/check_endpoints.py` against the **live site** | **50/50 passed, 31/31 operations** | 2026-12-17, run from the VM (commit `c5670cf`) |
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

1. ~~Create the public GitHub repository and push.~~ **Done:**
   https://github.com/Al0kMishra/practice-desk (public; `main` pushed and checked with `git ls-remote`).
2. **Record the commit SHA** for the submission form (`git rev-parse HEAD`). Optionally tag it:
   `git tag submission && git push origin submission`.
3. ~~Deploy and verify.~~ **Done:** https://practicedesk-assignment.duckdns.org, 18/18 live checks passed.
4. **Reset the demo** after any evaluation run, with a fresh password (command in `docs/DEPLOYMENT.md` §7),
   and put the URL and password in the private submission form. Never commit the password.
5. **Before the Oracle trial ends** (30 days after sign-up): move to the Always Free Arm VM when
   `deploy/oracle/launch-retry.sh` gets capacity, and point the DuckDNS name at its IP. Otherwise upgrade
   the account so the trial VM is kept.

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
* The free deployment is a single small VM (no redundancy; Oracle can reclaim an idle Always Free VM).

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
- [x] Dockerfile built end to end; free deployment stack (`deploy/oracle/`) tested locally
- [x] Public GitHub repository pushed: https://github.com/Al0kMishra/practice-desk
- [x] Live demo URL verified (18/18) and recorded: https://practicedesk-assignment.duckdns.org
- [ ] Commit SHA and demo password in the private submission form (owner)
