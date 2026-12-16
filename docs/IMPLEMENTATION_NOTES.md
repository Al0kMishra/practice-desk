# Implementation notes

Why the system is built the way it is: extraction, search and failure-handling decisions, the
alternatives considered, and the known limitations. Contracts and diagrams are in `LLD/`; scale
reasoning is in `HLD/`.

## 1. Extraction decisions

**Route per page, not per file.** A page with a usable text layer (≥ 25 characters) is read from the
PDF text layer (exact characters and positions, no OCR error). A page without one is rendered at 200 DPI
and OCR'd. A *mixed* page (text layer plus a large image, e.g. a digital cover with a scanned handwritten
register pasted in) gets OCR only outside the text-layer boxes. The mixed receiving-log fixture needs this.

**Consensus OCR is how "never guess" works.** One OCR engine gives one answer with a confidence that is
often wrong on exactly the hard cases (handwritten 4 vs 9, O vs 0 in identifiers). Two engines with
different models (Tesseract LSTM + RapidOCR/PaddleOCR) give a cheap disagreement signal:

* both agree → `ok`;
* they disagree → `uncertain`, shown as `[unclear: tesseract-reading | alt: other-reading]`, both kept;
* no usable reading or very low confidence → `illegible`.

Tokens containing digits must match **exactly** (with word boundaries) to count as agreement; fuzzy
matching was tried first and accepted `4?` vs `47` and a wrong GSTIN. Letters tolerate only the classic
O/0 and l/1/I confusions. RapidOCR drops spaces, so agreement is checked against its line text with
non-word characters allowed between characters.

*Alternatives considered:* a single engine with a confidence threshold (simpler, but confidences were
badly calibrated on the handwritten fixtures); a cloud OCR/vision LLM (better handwriting, but adds a
paid dependency, sends client documents to a third party, and still needs a disagreement signal to avoid
confident wrong values). The consensus design keeps the option to add a stronger engine as a third vote.

**Rotation:** Tesseract OSD, and if OSD is not confident, a fallback that OCRs a small version of the
image in all 4 orientations and keeps the one with the highest mean word confidence. All anchors refer
to the upright render, so citations line up regardless of the original orientation.

**Handwriting detection** is deliberately simple and explainable: words whose ink is coloured (HSV
saturation and blue/red hue, measured on the dark pixels) are handwritten, except on dark backgrounds
(navy header bars) and except multi-word all-caps lines (printed labels in coloured fonts). In text-layer
PDFs, glyph runs whose baseline is skewed are treated as annotations. Handwritten and printed words never
share a line, so a note written next to a table row does not corrupt the row's values.

**Layout reconstruction:**
* `build_lines` follows the rightmost word of each line, so tilted scans do not interleave two lines.
* Lines are split into column segments on gaps wider than 0.9 × text height.
* Tables are detected from a header-like line with ≥ 3 segments; column boundaries come from header
  midpoints. Wrapped cells are merged, and stray OCR fragments are absorbed into the overlapping row.
  A table stops at a non-numeric band once numeric rows have started, unless that band aligns with most
  columns.
* Tables with the same header on consecutive pages merge into one logical table (24-row timber invoice
  over 2 pages, 173-row register over 7 pages).
* Reading order is an XY-cut that keeps table regions intact and keeps label/amount lists row-wise.

**Fields only from labels, never from position guesses.**
* Parties come from labelled fields inside role regions ("SUPPLIER / BILLED FROM", "BUYER / BILL TO",
  "CONSIGNEE / SHIP TO", "Registrant") or inline role labels ("Seller: …", "Bill to: …"), and
  `Manufacturer:` keys.
* A GSTIN that is format-valid and clean is used. Otherwise, if exactly one OCR reading is format-valid,
  it is used with `resolved_by: format_check`, all candidates are kept and the value is flagged.
  Otherwise it is left empty.
* Line items map columns by header vocabulary (SKU / HSN / Qty / UOM / Rate / GST / Amount /
  Description), so new layouts with different column orders work.
* A missing cell is `null` + `missing: true`. An ambiguous cell is `null` + `needs_review` + `candidates`.
* Summary rows inside the item grid (Subtotal, GST 12%, Freight, Total) are recognised and excluded.

**Reconciliation never corrects.** It checks row arithmetic, page subtotals, subtotal vs the sum of rows,
and total vs subtotal + taxes + charges. The printed values are kept as printed. A mismatch produces a
`TOTAL_MISMATCH` warning with both numbers and the difference: the timber fixture's 75.00 discrepancy and
the scanned invoice's 3,240 vs 3,250.

**Evidence of generality.** The test suite generates invoices with random vendors, items, quantities,
prices, missing cells, planted total mismatches, and raster/rotated variants (`tests/docgen.py`). Running
it exposed real gaps that were then fixed: inline role labels, tax and charge rows inside item grids, and
subtotal classification. No fixture-specific strings exist in the pipeline. The only fixture knowledge
is the demo *seed*, which decides which file goes to which workspace.

## 2. Search and answer decisions

**Evidence units instead of fixed-size chunks.** Clauses (with heading path), table rows rendered as
"Header: value" pairs, handwritten annotations, and derived facts. A clause buried on page 13 of the
agreement is its own unit with its own section path, so it can outrank an early general clause that
uses the same words. Only the matched unit plus a little context is used; the whole agreement is never
the context.

**Lexical retrieval first.** Accountants ask about exact tokens: GSTINs, invoice numbers, SKUs, clause
numbers, "14 calendar days". BM25 with porter stemming is exact on those. It is fast, needs no model
download (Hugging Face is not reachable from the build environment, and no paid API is required), and is
explainable. A re-rank adds:
* IDF-weighted term coverage with accounting synonyms (supplier/seller/vendor, deadline/within),
* section-heading match,
* a boilerplate penalty for text repeated on many pages.

*Alternative considered:* dense embeddings or hybrid search. Embeddings help paraphrased questions but
blur exact identifiers and need a model or API. In production they would be added as a second retriever
fused with BM25, not as a replacement.

**Extractive composer with explicit roles.** Party questions are answered from labelled facts with the
role named ("supplier/seller", "manufacturer"). The subject of the question ("steel", "timber", "safety
shoes") picks the documents whose table rows mostly mention it. A GSTIN is attributed only to the same
legal entity; otherwise the answer says the relationship is not established and states what *is* printed.
This is why the Juniper and Meridian steel answers differ correctly: Juniper bought directly from the
manufacturer, while Meridian bought through a distributor and the manufacturer's GSTIN comes from a
separate registration document.

**Honest no-answer.** A question is answerable only if at least half of its content terms are covered
(framing words such as "different", "state" and "supply" are excluded) and one of its two rarest terms
matches. Otherwise the answer is "Not found in the indexed documents" and names the closest passages.
This threshold was tuned on the fixtures' questions and verified on generated documents (unrelated
questions return not_found).

**Conflicts are shown, not resolved.** When the top passages state different durations (days, weeks or
months), all are cited side by side together with precedence language ("this specific rule overrides…").
The Cedar question shows the 14-day specific clause, the 30-day general rule and the notice saying it
does not change the deadline.

**Optional LLM.** It only rewords the extractive answer from the cited evidence. Citations are
validated, and any failure, timeout or invalid citation falls back to the extractive answer. It is off
by default, so all results in `docs/EVALUATION.md` are from the extractive path.

## 3. Failure-handling decisions

| Decision | Reason |
|---|---|
| DB-backed queue with leases instead of an external broker | One fewer dependency on free hosting. Jobs survive restarts. The claim is atomic (`BEGIN IMMEDIATE`). Leases plus heartbeats recover crashed workers. |
| Two stages with a checkpoint | The extraction vs indexing failure is visible, and a retry after an indexing failure does not re-run OCR. |
| Delete-then-write per stage, publish in one transaction | Retries are idempotent even after a partial write (tested by injecting a failure after the first chunk batch: the final chunk count equals a clean run). An incomplete index is never searchable. |
| Permanent vs transient errors | A damaged PDF fails once with `unreadable_pdf`. Timeouts and crashes retry with backoff (3 s, 6 s), at most 3 attempts, and are never retried forever. |
| Fair claim by firm | One firm's 500-scan batch cannot starve another firm. |
| Separate worker process | OCR is CPU-heavy and Python threads share the GIL. Inside the API process, query latency rose to seconds during OCR. As a separate process, Firm B's p50 stayed at about 10 ms while Firm A's 4-page scan was being processed (evaluation S2). |
| `OMP_THREAD_LIMIT=1` for Tesseract | Concurrent Tesseract processes each spawned 4 OpenMP threads and slowed down by more than 10×. Pinning each call to one thread fixed it; parallelism comes from the worker pool. |
| Dedupe on (workspace, sha256) | Same bytes produce no duplicate record or search hits. A different file with the same name is a new document. Dedupe never crosses workspaces or firms, which would leak existence. |

**What survives a restart:** everything committed to SQLite and the blob store, including documents,
jobs with attempt counts, checkpoints, the published index and the cache. In-flight jobs are recovered
when their lease expires (300 s) and the attempt is counted. The free deployment (Oracle Cloud VM,
`deploy/oracle/`) keeps `/data` on a named Docker volume, so all of this also survives container restarts
and redeploys. A host with an ephemeral disk would lose it; the seed then rebuilds the demo data.

## Limitations

1. **Handwriting** is read by general-purpose OCR. It is always flagged and never guessed, but cursive
   notes are often only partly legible. *Next:* add a handwriting-specific recogniser (TrOCR-class) as a
   rate-limited third vote for regions already classified as handwritten.
2. **Answers are extractive by default.** Multi-hop questions get a structured answer per sub-question
   rather than prose synthesis. The optional LLM rewording exists but is not evaluated here.
3. **Retrieval is lexical.** Paraphrases with no shared terms or synonyms can return not_found (the
   honest failure mode). *Next:* hybrid BM25 + embeddings.
4. **Conflict detection** covers durations (days, weeks and months) and precedence wording, not every
   kind of contradiction such as amounts or parties.
5. **Single-node storage.** SQLite and the local disk mean one writer and no horizontal scale. The
   production path (Postgres with RLS, object storage, a search cluster) is in the HLD.
6. **Free hosting** is a single small VM: OCR on the free Arm cores is slower than on a laptop, there is
   no redundancy, and an idle Always Free VM can be reclaimed by Oracle (see `docs/DEPLOYMENT.md` §3).
7. **No email delivery** for invites. The owner copies the single-use link, shown once.
8. **Table detection needs a header row.** Headerless grids are kept as text lines (still searchable and
   anchored) rather than forced into a table.
9. **Languages:** English OCR models only.

## Future work

Page-level OCR jobs for very large PDFs; per-firm token buckets in pages per minute; Postgres + RLS and
S3; hybrid retrieval; a reviewer workflow to confirm or correct flagged values (with an audit trail);
SSO/MFA; signed URLs for page images; and an OpenTelemetry metrics/tracing exporter for the backlog and
latency signals that `/ops` shows today.
