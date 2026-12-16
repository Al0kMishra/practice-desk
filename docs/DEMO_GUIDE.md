# Reviewer demo guide

A 15-minute walkthrough of the five demonstrations the brief asks for, in the live UI. Every step was
also run automatically by `scripts/run_eval.py` (results in `docs/EVALUATION.md`).

Sign in with the demo accounts from the README; all of them use the demo password given in the
submission form. The top bar always shows **Firm › Client** for the page you are on.

> **Tip:** use two browser profiles (or a normal and a private window) to hold two sessions at once,
> e.g. Ravi (Northstar) and Ben (Harbor).

## 1. Text invoice and scanned invoice

1. Sign in as **ben@harbor.demo** and open **OCR & Recovery Lab** → *Documents*. `01_text_invoice.pdf` and
   `03_scanned_invoice.png` are already seeded.
2. Drop `fixtures/04_OCR_And_Recovery/timber_invoice_handwritten_rotated.jpg` onto the upload area. It is
   acknowledged at once (status *Queued*), then moves through *Processing · extracting / indexing* to *Ready*.
3. Open `01_text_invoice.pdf`. On *Summary* you see the vendor, invoice number, date and bill-to, each with
   a `p.1` source button; *Totals as printed*; and *Reconciliation: match* (11,590 + handling 300 = 11,890).
   *Line items* shows the structured rows. Click any row to highlight it on the page.
4. Open `03_scanned_invoice.png`.
   * *Reconciliation* is **mismatch**: the rows sum to 3,240 but the printed total is 3,250. It is
     reported, not corrected.
   * *Flags* lists the handwritten note "Recheck freight" (blue dashed box on the page) and the
     scribble as **illegible**.
   * *Transcription* shows `✎` for handwriting and `[illegible]` where nothing reliable could be read.
5. Open the rotated JPEG. It was turned upright (*rotated 90°* on the Transcription tab). It has 16 rows,
   and uncertain cells are highlighted in amber in *Tables*.
6. (Juniper, as asha or ravi) open `02_timber_handwritten_scan.pdf`.
   * The 24 rows span 2 pages and are merged into one table.
   * The intentional discrepancy is reported as a 75.00 mismatch.
   * The seller GSTIN shows *format check*, with the OCR candidates listed under *Parties*.

## 2. Long agreement: buried clause and an unanswerable question

1. Sign in as **asha@northstar.demo** → **Cedar Fulfilment** → *Ask*.
2. Ask: *What is the claim deadline for a delayed temperature-controlled shipment? Does the service notice
   state a different deadline, or does the agreement supply it?*
   * The answer quotes the **14 calendar days** clause on **page 13**.
   * It also shows the general 30-day rule from §1.2 and the precedence sentence, and the badge reads
     *Conflicting sources*.
   * The service notice is cited saying it does not change or state the filing deadline.
3. Click citation **1** to open page 13 of the agreement with the exact sentence highlighted.
4. Ask: *What is the interest rate for late payment of invoices?* → **Not found in the indexed documents**,
   with no citations.

## 3. Upload while querying, new document searchable, duplicate, bad file

1. As **ravi@northstar.demo** in **Juniper Transit** → *Ask*, ask *Who supplied our steel stock?* (answered,
   cites `01_steel_tax_invoice.pdf`).
2. In *Documents*, upload a new invoice: any invoice PDF/scan of your own, or one generated with
   `backend/tests/docgen.py` (e.g. `invoice_pdf(make_invoice_spec(123))`).
   While it shows *Queued/Processing*, go back to *Ask* and ask the steel question again. It is answered
   immediately, and the note says "1 document(s) are still processing and are not searched yet".
3. When it is *Ready*, ask about the new invoice (e.g. its seller). It is now found, and the cache badge
   shows **miss**, because the index generation changed.
4. Upload the **same file again** (any name). The result is **duplicate**, pointing to the existing document.
   The list does not grow and search returns one hit.
5. Upload `fixtures/04_OCR_And_Recovery/corrupted_invoice_expected_failure.pdf` together with another
   valid file. The damaged file is **Failed · in extraction** (`unreadable_pdf`, 1 attempt, not retried),
   and the other file still becomes Ready.
6. Recovery path: open *Recovery demo: simulate a failure for the next upload*.
   * Choose **Indexing fails after a partial write (auto-retry)** and upload a file. It shows *Retrying ·
     attempt 1/3*, then *Ready*. The document's *Activity* tab shows `retry_scheduled` and nothing is
     indexed twice.
   * Choose **Indexing always fails**. It ends *Failed · in indexing* after 3 attempts. Press **Retry**:
     it resumes at indexing (no new `extracted` event) and becomes Ready.
7. Repeat-query reuse: ask the same question twice. The second answer shows **cache hit** (with its age)
   and returns in well under a millisecond of server time. Tick *Bypass cache* to force a fresh computation.

## 4. Evaluation

`docs/EVALUATION.md` lists 18 live checks across extraction, retrieval, recovery, cache and access
control. Each check has its input, expected result, observed result and notes. It also records the
result of the 28 automated tests. Re-run it with the command at the bottom of that file.

## 5. Two firms, separate sessions, denials, cross-firm processing

1. Session A: **ravi@northstar.demo** → Juniper → ask *Who supplied our steel stock, timber and safety
   shoes? What GSTIN is listed for the timber supplier?* The answer is Northforge Steelworks (steel),
   Cedarline Timber Company (timber), Dockstep Industrial Footwear (shoes), plus the timber GSTIN with its
   format-check caveat.
2. Session B: **asha@northstar.demo** → Meridian → ask *Who supplied our steel, who manufactured it, and
   what GSTIN belongs to the manufacturer? Cite the supplier's bill and the manufacturer's registration
   separately.*
   * The supplier is **Rivetlane Metals Distribution** (invoice + credit note).
   * The manufacturer is **Arcbeam Rolling Works**, and its GSTIN is cited from the **registration**.
   * The answers differ because each workspace searches only its own client's documents, and Meridian
     bought through a distributor.
3. Copy a Juniper document URL (e.g. click a citation). Open it as **meena@northstar.demo** (same firm,
   assigned only to Cedar) and as **ben@harbor.demo** (other firm). Both get *You do not have access*.
   The API returns 403 for the workspace, document, page image and extraction.
4. As asha, upload a scanned multi-page PDF to Cedar. While it is processing, ask a question as ben in
   the OCR & Recovery Lab. Ben gets an immediate answer: firms are scheduled fairly and the worker runs
   in its own process.

## Also worth a look

* *Team & access* (owner): the assignment matrix, and invites that are single-use and email-bound.
* *Processing & health* (owner): backlog by state, oldest job age and query latency p50/p95.
* *Export JSON* on any workspace, and *Download JSON* on any document.
