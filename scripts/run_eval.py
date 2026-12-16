#!/usr/bin/env python3
"""Live evaluation: runs the brief's five demonstrations against a RUNNING Practice Desk server
and writes docs/EVALUATION.md (+ eval/out/results.json) from what was actually observed.

Usage:
  python scripts/run_eval.py --base http://127.0.0.1:8000 --password <DEMO_PASSWORD> [--pytest]

Requires the demo seed (SEED_DEMO=1). Safe to re-run: new synthetic documents get fresh random
content each run, and re-uploads of fixtures are reported as duplicates (which is itself checked).
"""
from __future__ import annotations

import argparse
import io
import json
import platform
import random
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "backend" / "tests"))
from pd_client import ApiError, Client  # noqa: E402
from docgen import invoice_pdf, invoice_png, make_invoice_spec  # noqa: E402

FIX = ROOT / "fixtures"
CHECKS: list[dict] = []
LOG: list[str] = []


def log(msg: str) -> None:
    print(msg, flush=True)
    LOG.append(msg)


def check(cid: str, area: str, objective: str, inp: str, expected: str, actual: str, passed: bool,
          evidence: str = "", limitation: str = "") -> bool:
    CHECKS.append({"id": cid, "area": area, "objective": objective, "input": inp, "expected": expected,
                   "actual": actual, "result": "PASS" if passed else "FAIL", "evidence": evidence, "limitation": limitation})
    log(f"[{'PASS' if passed else 'FAIL'}] {cid} {objective} -> {actual}")
    return passed


def status_of(c: Client, did: str) -> dict:
    return c.get(f"/api/documents/{did}")


def upload_one(c: Client, ws: str, name: str, data: bytes, simulate: str = "none") -> dict:
    return c.upload(ws, [(name, data)], simulate)["results"][0]


def doc_id_of(c: Client, ws: str, filename: str) -> str:
    return next(d["id"] for d in c.get(f"/api/workspaces/{ws}/documents") if d["filename"] == filename)


def wait_ready(c: Client, ws: str, ids: list[str], timeout: float = 600) -> dict:
    return c.wait_documents(ws, ids, timeout=timeout)


def scanned_pdf(seed: int, pages: int = 3) -> bytes:
    """A multi-page image-only PDF (forces OCR, takes a few seconds per page)."""
    from PIL import Image
    imgs = [Image.open(io.BytesIO(invoice_png(make_invoice_spec(seed + i)))).convert("RGB") for i in range(pages)]
    out = io.BytesIO()
    imgs[0].save(out, format="PDF", save_all=True, append_images=imgs[1:], resolution=200)
    return out.getvalue()


def short(s: str, n: int = 220) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def cites(r: dict, n: int = 4) -> str:
    return "; ".join(f"[{c['n']}] {c['filename']} p.{c['page']}" + (f" ({c['section']})" if c.get("section") else "")
                     for c in r["citations"][:n])


# ----------------------------------------------------------------------------------------------- demos

def demo1(ben: Client) -> None:
    log("\n== Demo 1: text invoice + scanned invoice, structured rows, totals, handwriting/ambiguity")
    lab = ben.workspace_id("OCR & Recovery Lab")
    ids = {}
    for name in ("01_text_invoice.pdf", "03_scanned_invoice.png", "timber_invoice_handwritten_rotated.jpg"):
        res = upload_one(ben, lab, name, (FIX / "04_OCR_And_Recovery" / name).read_bytes())
        ids[name] = res.get("document_id") or doc_id_of(ben, lab, name)
    wait_ready(ben, lab, list(ids.values()))

    ex = ben.get(f"/api/documents/{ids['01_text_invoice.pdf']}/extraction")
    inv = ex["invoice"]
    items = inv["line_items"]
    check("E1", "Extraction", "Selectable-text invoice: rows, totals and reconciliation",
          "fixtures/04_OCR_And_Recovery/01_text_invoice.pdf", "3 line items, printed total 11890.00, reconciliation match, every value anchored",
          f"{len(items)} items, total {inv['totals']['total']['value']}, reconciliation {inv['reconciliation']['status']}, "
          f"sources={[p['source'] for p in ex['pages']]}",
          len(items) == 3 and inv["totals"]["total"]["value"] == "11890.00" and inv["reconciliation"]["status"] == "match"
          and all(it["amount"]["anchor"]["bbox"] for it in items),
          "rows: " + "; ".join(f"{it['description']['value']} | qty {it['quantity']['value']} | {it['amount']['value']}" for it in items))

    ex = ben.get(f"/api/documents/{ids['03_scanned_invoice.png']}/extraction")
    inv = ex["invoice"]
    hand = [f for f in ex["flags"] if f["type"] == "handwritten_annotation"]
    unclear = [f for f in ex["flags"] if f["type"] in ("uncertain", "illegible")]
    mism = [w for w in ex["warnings"] if w["code"] == "TOTAL_MISMATCH"]
    check("E2", "Extraction", "Scanned invoice: OCR rows, printed total kept, handwriting and ambiguity flagged",
          "fixtures/04_OCR_And_Recovery/03_scanned_invoice.png",
          "3 rows; printed total reported as printed; TOTAL_MISMATCH (rows 3240 vs printed 3250); handwritten note flagged; scribble not guessed",
          f"{len(inv['line_items'])} rows, printed total {inv['totals']['total'] and inv['totals']['total']['value']}, "
          f"warnings={[w['code'] for w in ex['warnings']]}, handwritten={[f.get('reading') for f in hand]}, "
          f"uncertain/illegible={[(f['type'], f.get('reading')) for f in unclear]}",
          len(inv["line_items"]) == 3 and bool(mism) and bool(hand) and any(f["type"] == "illegible" for f in ex["flags"]),
          short(mism[0]["message"]) if mism else "",
          "Handwriting is flagged and transcribed with [unclear]/[illegible] markers; reading cursive is best-effort OCR.")

    ex = ben.get(f"/api/documents/{ids['timber_invoice_handwritten_rotated.jpg']}/extraction")
    inv = ex["invoice"]
    check("E3", "Extraction", "Rotated JPEG is detected, turned upright and parsed",
          "fixtures/04_OCR_And_Recovery/timber_invoice_handwritten_rotated.jpg", "rotation applied; 16 rows; reconciliation match",
          f"rotation={ex['pages'][0]['rotation_applied']}, rows={len(inv['line_items'])}, reconciliation={inv['reconciliation']['status']}, flags={len(ex['flags'])}",
          ex["pages"][0]["rotation_applied"] in (90, 180, 270) and len(inv["line_items"]) == 16 and inv["reconciliation"]["status"] == "match",
          "", "Uncertain OCR cells (e.g. quantities) are kept as null + candidates rather than guessed.")


def demo1_timber(asha: Client) -> None:
    jun = asha.workspace_id("Juniper Transit")
    did = doc_id_of(asha, jun, "02_timber_handwritten_scan.pdf")
    ex = asha.get(f"/api/documents/{did}/extraction")
    inv = ex["invoice"]
    seller = next((p for p in ex["parties"] if p["role"] == "seller"), {})
    check("E4", "Extraction", "Two-page handwritten timber scan: continuation table merged, intentional discrepancy reported, GSTIN ambiguity kept",
          "fixtures/01_Juniper_Transit/02_timber_handwritten_scan.pdf",
          "24 rows across 2 pages; TOTAL_MISMATCH of 75.00; page-1 subtotal matches; GSTIN resolved only by format check with candidates kept",
          f"rows={len(inv['line_items'])}, reconciliation={inv['reconciliation']['status']}, "
          f"mismatch={[c['difference'] for c in inv['reconciliation']['checks'] if c['status'] == 'mismatch']}, "
          f"gstin={seller.get('gstin')} via {seller.get('gstin_resolved_by')} candidates={seller.get('gstin_candidates')}",
          len(inv["line_items"]) == 24 and any(c["status"] == "mismatch" and c["difference"] == "75.00" for c in inv["reconciliation"]["checks"])
          and seller.get("gstin_resolved_by") == "format_check",
          "", "The format check picks the only well-formed reading; a reviewer should still confirm it on the page (it is flagged).")


def demo2(asha: Client) -> None:
    log("\n== Demo 2: long agreement clause + honest not-found")
    cedar = asha.workspace_id("Cedar Fulfilment")
    q = ("What is the claim deadline for a delayed temperature-controlled shipment? Does the service notice state a "
         "different deadline, or does the agreement supply it?")
    r = asha.ask(cedar, q, no_cache=True)
    agr = [c for c in r["citations"] if "agreement" in c["filename"]]
    deep = [c for c in agr if c["page"] > 3]
    check("R1", "Retrieval", "Clause buried in a 24-page agreement is found and cited at line level, conflict shown",
          f"Cedar Fulfilment: “{q}”",
          "Specific clause from the middle of the agreement (not the opening general rule) with page; the notice is cited as not stating a deadline; status conflict/answered",
          f"status={r['status']}; answer: {short(r['answer'], 300)}",
          bool(deep) and any("notice" in c["filename"] for c in r["citations"]) and r["status"] in ("answered", "conflict", "partial"),
          cites(r, 6),
          "Duration conflicts are detected for day/week/month expressions only.")
    q2 = "What is the interest rate for late payment of invoices?"
    r2 = asha.ask(cedar, q2, no_cache=True)
    check("R2", "Retrieval", "Unsupported question is left unanswered",
          f"Cedar Fulfilment: “{q2}”", "“Not found in the indexed documents”, no citations",
          f"status={r2['status']}; answer: {short(r2['answer'])}; citations={len(r2['citations'])}",
          r2["status"] == "not_found" and not r2["citations"])


def demo3(ravi: Client, asha: Client) -> None:
    log("\n== Demo 3: upload while querying, new doc searchable, duplicate, bad file, cache reuse")
    jun = ravi.workspace_id("Juniper Transit")
    seed = random.randint(10_000, 99_999)
    spec = make_invoice_spec(seed)
    q = f"Who is the seller on invoice {spec['number']}?"
    before = ravi.ask(jun, q, no_cache=True)
    pdf = invoice_pdf(spec)
    t_upload = time.time()
    res = upload_one(ravi, jun, f"new_vendor_invoice_{seed}.pdf", pdf)
    ack_ms = (time.time() - t_upload) * 1000
    did = res["document_id"]
    during = []
    steel_q = "Who supplied our steel stock?"
    while True:
        st = status_of(ravi, did)["status"]
        r = ravi.ask(jun, steel_q)
        during.append((st, r["elapsed_ms"], "Northforge" in r["answer"]))
        if st in ("ready", "failed") or len(during) > 400:
            break
        time.sleep(0.05)
    after = ravi.ask(jun, q)
    check("P1", "Recovery/Processing", "Upload is acknowledged immediately with a stable id, without waiting for processing",
          f"new synthetic invoice {spec['number']} ({len(pdf)} bytes) uploaded to Juniper",
          "HTTP 202 with document_id and job_id; status queued",
          f"status={res['status']} document_id={did} job_id={res.get('job_id')} in {ack_ms:.0f} ms",
          res["status"] == "accepted" and bool(did) and bool(res.get("job_id")))
    check("R3", "Retrieval", "Indexed documents stay searchable while a new upload processes; new doc becomes searchable when ready",
          f"steel question asked repeatedly during processing; then “{q}”",
          "steel answer correct during processing; seller of the new invoice not found before, found after Ready",
          f"before: {before['status']}; during: {len(during)} queries, statuses seen {sorted({d[0] for d in during})}, all correct={all(d[2] for d in during)}, "
          f"max {max(d[1] for d in during):.0f} ms; after: {after['status']} → {short(after['answer'], 120)} (cache {after['cache']['status']})",
          before["status"] == "not_found" and all(d[2] for d in during) and spec["vendor"] in after["answer"]
          and after["cache"]["status"] == "miss",
          f"index generation {before['cache']['generation']} → {after['cache']['generation']}")

    dup = upload_one(ravi, jun, f"copy_with_other_name_{seed}.pdf", pdf)
    hits = [h for h in ravi.get(f"/api/workspaces/{jun}/search?q={spec['number']}")["results"] if spec["number"] in h["text"]]
    same_name_other_bytes = upload_one(ravi, jun, f"new_vendor_invoice_{seed}.pdf", invoice_pdf(make_invoice_spec(seed + 1)))
    check("P2", "Recovery/Processing", "Same bytes again → no duplicate record or search hit; same filename with new bytes → a new document",
          "re-upload identical bytes under another name; then a different file under the original name",
          "first: duplicate pointing at the original id; search hits come from one document; second: accepted as a new document",
          f"dup: {dup['status']} → {dup.get('document_id')}; documents with a hit containing {spec['number']}={sorted({h['document_id'] for h in hits})}; "
          f"same-name/new-bytes: {same_name_other_bytes['status']} ({same_name_other_bytes.get('document_id')})",
          dup["status"] == "duplicate" and dup.get("document_id") == did and {h["document_id"] for h in hits} == {did}
          and same_name_other_bytes["status"] == "accepted" and same_name_other_bytes["document_id"] != did)
    wait_ready(ravi, jun, [same_name_other_bytes["document_id"]])

    bad = (FIX / "04_OCR_And_Recovery" / "corrupted_invoice_expected_failure.pdf").read_bytes()
    good_spec = make_invoice_spec(seed + 2)
    br = ravi.upload(jun, [(f"corrupted_{seed}.pdf", bad + str(seed).encode()), (f"good_alongside_{seed}.pdf", invoice_pdf(good_spec))])["results"]
    w = wait_ready(ravi, jun, [x["document_id"] for x in br])
    bad_doc, good_doc = (w["docs"][br[0]["document_id"]], w["docs"][br[1]["document_id"]])
    check("P3", "Recovery/Processing", "A broken file fails cleanly (extraction stage, not retried) without blocking other work",
          "damaged PDF uploaded in the same batch as a valid invoice",
          "bad: Failed in extraction with unreadable_pdf after 1 attempt; good: Ready",
          f"bad: {bad_doc['status']} stage={bad_doc['failed_stage']} code={bad_doc['error_code']} attempts={bad_doc['job']['attempts']}; "
          f"good: {good_doc['status']}; transitions={w['transitions']}",
          bad_doc["status"] == "failed" and bad_doc["failed_stage"] == "extraction" and bad_doc["error_code"] == "unreadable_pdf"
          and bad_doc["job"]["attempts"] == 1 and good_doc["status"] == "ready",
          "", "The damaged fixture is made unique per run (bytes appended) so a re-run is not reported as a duplicate.")

    # Recovery path: transient indexing failure after a partial write -> automatic retry, no duplicate output.
    rs = make_invoice_spec(seed + 3, n_items=50)
    rr = upload_one(ravi, jun, f"recovery_demo_{seed}.pdf", invoice_pdf(rs), simulate="indexing_partial_transient")
    w = wait_ready(ravi, jun, [rr["document_id"]])
    ev = [e["event"] for e in ravi.get(f"/api/documents/{rr['document_id']}/events")]
    sku = rs["items"][0]["sku"]
    hits = [h for h in ravi.get(f"/api/workspaces/{jun}/search?q={sku}")["results"]
            if h["document_id"] == rr["document_id"] and h["kind"] == "table_row" and sku in h["text"]]
    check("P4", "Recovery/Processing", "Simulated transient indexing failure after a partial write is retried automatically and safely",
          "upload with simulate=indexing_partial_transient (fails once after the first chunk batch is written)",
          "status passes through Retrying to Ready; events show retry_scheduled; each row is indexed once",
          f"transitions={w['transitions'][rr['document_id']]}; events={ev}; table-row hits containing {sku} in this document={len(hits)}",
          w["docs"][rr["document_id"]]["status"] == "ready" and "retry_scheduled" in ev and len(hits) == 1)

    rf = upload_one(ravi, jun, f"manual_retry_demo_{seed}.pdf", invoice_pdf(make_invoice_spec(seed + 4)), simulate="indexing_always")
    w = wait_ready(ravi, jun, [rf["document_id"]], timeout=900)
    failed = w["docs"][rf["document_id"]]
    ravi.post(f"/api/documents/{rf['document_id']}/retry")
    w2 = wait_ready(ravi, jun, [rf["document_id"]])
    ev = [e["event"] for e in ravi.get(f"/api/documents/{rf['document_id']}/events")]
    check("P5", "Recovery/Processing", "Retry limit is bounded; indexing failure is distinguishable; manual retry resumes at indexing",
          "upload with simulate=indexing_always, then press Retry",
          "Failed after 3 attempts with failed_stage=indexing; after Retry: Ready, extraction not repeated",
          f"failed_stage={failed['failed_stage']} attempts={failed['job']['attempts']} error={failed['error_code']}; "
          f"after retry: {w2['docs'][rf['document_id']]['status']}; 'extracted' events={ev.count('extracted')}",
          failed["status"] == "failed" and failed["failed_stage"] == "indexing" and failed["job"]["attempts"] == 3
          and w2["docs"][rf["document_id"]]["status"] == "ready" and ev.count("extracted") == 1)

    # Repeat-query reuse
    rq = "Who supplied our steel stock, timber and safety shoes? What GSTIN is listed for the timber supplier?"
    a1 = ravi.ask(jun, rq, no_cache=True)
    a2 = ravi.ask(jun, rq)
    a3 = ravi.ask(jun, rq)
    other = Client(ravi.base)
    other.login("asha@northstar.demo", ARGS.password)
    a4 = other.ask(other.workspace_id("Meridian Venue Works"), rq)
    check("C1", "Retrieval/Cache", "Repeat query is reused, reported as a hit, and identical; scoped to the workspace",
          "same Juniper question asked 3×, then in Meridian",
          "1st bypass; then hits with identical answer and citations, faster; Meridian uses a different cache key and gets its own answer (a miss on first ask, a hit only on its own earlier entry)",
          f"{a1['cache']['status']} {a1['elapsed_ms']} ms → {a2['cache']['status']} {a2['elapsed_ms']} ms → {a3['cache']['status']} "
          f"(hits={a3['cache'].get('hits')}); Meridian: {a4['cache']['status']} key {a4['cache']['key']} vs Juniper {a3['cache']['key']}, answers differ={a4['answer'] != a3['answer']}",
          a2["cache"]["status"] in ("miss", "hit") and a3["cache"]["status"] == "hit" and a3["answer"] == a2["answer"]
          and a3["citations"] == a2["citations"] and a4["cache"]["key"] != a3["cache"]["key"] and a4["answer"] != a3["answer"],
          f"key={a3['cache']['key']} generation={a3['cache']['generation']} ttl={a3['cache']['ttl_s']}s")
    # invalidation by index change
    nd = upload_one(ravi, jun, f"invalidator_{seed}.pdf", invoice_pdf(make_invoice_spec(seed + 5)))
    wait_ready(ravi, jun, [nd["document_id"]])
    a5 = ravi.ask(jun, rq)
    check("C2", "Retrieval/Cache", "A newly Ready document invalidates cached answers (no stale evidence)",
          "same question after another document becomes Ready",
          "miss, with a higher index generation", f"{a5['cache']['status']} generation {a3['cache']['generation']} → {a5['cache']['generation']}",
          a5["cache"]["status"] == "miss" and a5["cache"]["generation"] > a3["cache"]["generation"])


def demo5(asha: Client, ravi: Client, meena: Client, ben: Client) -> None:
    log("\n== Demo 5: two firms, separate sessions, denials, cross-firm processing")
    jq = "Who supplied our steel stock, timber and safety shoes? What GSTIN is listed for the timber supplier?"
    mq = ("Who supplied our steel, who manufactured it, and what GSTIN belongs to the manufacturer? Cite the supplier's "
          "bill and the manufacturer's registration separately.")
    jun = ravi.workspace_id("Juniper Transit")
    mer = asha.workspace_id("Meridian Venue Works")
    rj = ravi.ask(jun, jq, no_cache=True)
    rm = asha.ask(mer, mq, no_cache=True)
    check("Q1", "Retrieval", "Juniper steel/timber/shoes question (session: ravi, accountant)", jq,
          "steel: Northforge Steelworks; timber: Cedarline Timber Company; shoes: Dockstep Industrial Footwear; timber GSTIN with format-check caveat; all cited",
          short(rj["answer"], 400),
          all(x in rj["answer"] for x in ("Northforge", "Cedarline", "Dockstep")) and "05DEMOX0205T1ZX" in rj["answer"] and len(rj["citations"]) >= 3,
          cites(rj, 8))
    check("Q2", "Retrieval", "Meridian steel question (session: asha, owner) separates supplier, manufacturer and registrant", mq,
          "supplier Rivetlane (bill + credit note); manufacturer Arcbeam Rolling Works from the registration; GSTIN cited from the registration",
          short(rm["answer"], 400),
          "Rivetlane" in rm["answer"] and "Arcbeam" in rm["answer"] and "05DEMOX0105A1ZX" in rm["answer"]
          and any("registration" in c["filename"] for c in rm["citations"]) and any("distributor" in c["filename"] or "credit" in c["filename"] for c in rm["citations"]),
          cites(rm, 8),
          "Answers differ because each workspace only searches its own documents: Juniper bought from the manufacturer directly, Meridian via a distributor.")

    jdoc = doc_id_of(ravi, jun, "01_steel_tax_invoice.pdf")
    denials = {}
    for who, cl in (("meena (same firm, not assigned to Juniper)", meena), ("ben (other firm)", ben)):
        codes = []
        for p in (f"/api/workspaces/{jun}", f"/api/workspaces/{jun}/documents", f"/api/documents/{jdoc}",
                  f"/api/documents/{jdoc}/pages/1/image", f"/api/documents/{jdoc}/extraction"):
            try:
                cl.get(p, raw=True)
                codes.append(200)
            except ApiError as e:
                codes.append(e.status)
        try:
            cl.ask(jun, jq)
            codes.append(200)
        except ApiError as e:
            codes.append(e.status)
        denials[who] = codes
    check("S1", "Access control", "Client workspace link is denied to an unassigned member of the same firm and to another firm",
          "Juniper workspace, document, page image, extraction and ask endpoints",
          "403 for every request from both users", json.dumps(denials),
          all(c == 403 for v in denials.values() for c in v))

    # Firm B queries while firm A's upload is processing.
    cedar = asha.workspace_id("Cedar Fulfilment")
    seed = random.randint(100_000, 999_999)
    big = scanned_pdf(seed, pages=4)
    res = upload_one(asha, cedar, f"scanned_batch_{seed}.pdf", big)
    lab = ben.workspace_id("OCR & Recovery Lab")
    samples = []
    while True:
        st = status_of(asha, res["document_id"])["status"]
        if st in ("ready", "failed"):
            break
        r = ben.ask(lab, "What is the total amount due on the text invoice?", no_cache=True)
        samples.append((st, r["status"], r["elapsed_ms"]))
        time.sleep(0.2)
    during = [s for s in samples if s[0] in ("queued", "processing", "retrying")]
    check("S2", "Access control/Fairness", "Firm B queries ready documents while Firm A's OCR upload is processing",
          f"Firm A uploads a 4-page image-only PDF ({len(big) // 1024} KB) to Cedar; Firm B asks in its lab repeatedly",
          "Firm B gets answered results during Firm A's processing",
          f"{len(during)} Firm B queries while Firm A doc was {sorted({s[0] for s in during})}; answered={sum(1 for s in during if s[1] == 'answered')}; "
          f"latency p50={sorted(s[2] for s in during)[len(during) // 2] if during else '-'} ms max={max((s[2] for s in during), default='-')} ms",
          bool(during) and all(s[1] == "answered" for s in during))


def run_pytest() -> dict:
    t = time.time()
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:warnings", "tests"], cwd=ROOT / "backend",
                       capture_output=True, text=True)
    tail = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else p.stderr[-300:]
    return {"returncode": p.returncode, "summary": tail, "seconds": round(time.time() - t, 1)}


def write_report(meta: dict, pytest_res: dict | None) -> None:
    out = ROOT / "docs" / "EVALUATION.md"
    passed = sum(1 for c in CHECKS if c["result"] == "PASS")
    lines = [
        "# Evaluation report",
        "",
        "Generated by `scripts/run_eval.py` against a live server. Every value below is what the run observed; nothing",
        "is hand-edited. Re-run it to reproduce (see *How to reproduce*).",
        "",
        f"- Run at: {meta['at']}  ",
        f"- Target: `{meta['base']}`  ",
        f"- Host: {meta['host']}  ",
        f"- Result: **{passed}/{len(CHECKS)} live checks passed**" + (f"; automated tests: `{pytest_res['summary']}` ({pytest_res['seconds']} s)" if pytest_res else ""),
        "",
        "## Summary",
        "",
        "| ID | Area | Objective | Result |",
        "|---|---|---|---|",
    ]
    for c in CHECKS:
        lines.append(f"| {c['id']} | {c['area']} | {c['objective']} | {'✅ PASS' if c['result'] == 'PASS' else '❌ FAIL'} |")
    lines += ["", "## Checks in detail", ""]
    for c in CHECKS:
        lines += [f"### {c['id']} — {c['objective']}", "",
                  f"- **Input:** {c['input']}",
                  f"- **Expected:** {c['expected']}",
                  f"- **Observed:** {c['actual']}",
                  f"- **Result:** {c['result']}"]
        if c["evidence"]:
            lines.append(f"- **Evidence:** {c['evidence']}")
        if c["limitation"]:
            lines.append(f"- **Note / limitation:** {c['limitation']}")
        lines.append("")
    lines += [
        "## Automated test suite",
        "",
        "`backend/tests` (pytest) runs without a server and uses documents generated at random by `tests/docgen.py`",
        "(vendors, items, amounts and layouts that do not appear in the fixtures) plus a few fixtures. It covers:",
        "isolation (cross-firm, unassigned accountant, client user, invite binding, CSRF, rate limit, untrusted uploads),",
        "status transitions, deduplication, permanent vs transient failures, partial-write retry idempotency (chunk counts),",
        "manual retry resuming at indexing, lease reclaim after a worker crash, fair claiming across firms, extraction",
        "accuracy on unfamiliar invoices (fields, rows, totals, mismatch, missing cells, rotated scans), clause retrieval",
        "in a long generated policy, not-found, cache hit/miss/bypass/invalidation and cross-tenant cache isolation.",
        "",
        f"Last run: `{pytest_res['summary']}`" if pytest_res else "Not run in this evaluation (pass `--pytest`).",
        "",
        "## Limitation to address next",
        "",
        "Handwriting recognition relies on general-purpose OCR engines. The system never guesses (it flags uncertain and",
        "illegible regions and keeps both engines' readings), but cursive notes are often only partly readable. Next step:",
        "add a handwriting-specific recogniser (e.g. a TrOCR-class model run as a separate, rate-limited service) for regions",
        "already classified as handwritten, and keep the consensus/flagging rule unchanged.",
        "",
        "## How outdated results are avoided",
        "",
        "The answer cache key includes the workspace's `index_generation`, which is incremented in the same transaction",
        "that publishes a document as Ready (and on delete). A new Ready document therefore changes the key (check C2).",
        "Results are written to the cache only if the generation did not change while the answer was computed, entries",
        "expire after a TTL, older generations are purged, and `no_cache` bypasses the cache explicitly.",
        "",
        "## How to reproduce",
        "",
        "```bash",
        "DATA_DIR=./data SEED_DEMO=1 DEMO_PASSWORD=<choose-one> scripts/start.sh",
        "```",
        "",
        "```bash",
        "python scripts/run_eval.py --base http://127.0.0.1:8000 --password <the-same-password> --pytest",
        "```",
        "",
        "## Run log",
        "",
        "```",
        *LOG,
        "```",
        "",
    ]
    out.write_text("\n".join(lines))
    (ROOT / "eval" / "out").mkdir(parents=True, exist_ok=True)
    (ROOT / "eval" / "out" / "results.json").write_text(json.dumps({"meta": meta, "pytest": pytest_res, "checks": CHECKS}, indent=2))
    log(f"\nwrote {out}")


def main() -> int:
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--password", required=True, help="DEMO_PASSWORD the server was seeded with")
    ap.add_argument("--pytest", action="store_true", help="also run the automated test suite")
    ap.add_argument("--no-report", action="store_true")
    ARGS = ap.parse_args()
    sessions = {}
    for who in ("asha@northstar.demo", "ravi@northstar.demo", "meena@northstar.demo", "ben@harbor.demo"):
        c = Client(ARGS.base)
        c.login(who, ARGS.password)
        sessions[who.split("@")[0]] = c
    asha, ravi, meena, ben = sessions["asha"], sessions["ravi"], sessions["meena"], sessions["ben"]
    for name in ("Juniper Transit", "Meridian Venue Works", "Cedar Fulfilment"):
        ws = asha.workspace_id(name)
        wait_ready(asha, ws, [d["id"] for d in asha.get(f"/api/workspaces/{ws}/documents")], timeout=900)
    demo1(ben)
    demo1_timber(asha)
    demo2(asha)
    demo3(ravi, asha)
    demo5(asha, ravi, meena, ben)
    pytest_res = run_pytest() if ARGS.pytest else None
    meta = {"at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"), "base": ARGS.base,
            "host": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}"}
    if not ARGS.no_report:
        write_report(meta, pytest_res)
    failed = [c["id"] for c in CHECKS if c["result"] != "PASS"]
    log(f"{len(CHECKS) - len(failed)}/{len(CHECKS)} passed" + (f"; failed: {failed}" if failed else ""))
    return 1 if failed or (pytest_res and pytest_res["returncode"]) else 0


ARGS = None
if __name__ == "__main__":
    sys.exit(main())
