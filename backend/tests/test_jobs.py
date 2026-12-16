"""Job lifecycle: statuses, dedupe, permanent vs transient failures, idempotent retries, fairness."""
from conftest import Api, drain, unique_email
from app import db
from app.jobs import queue
from docgen import invoice_pdf, make_invoice_spec


def _doc(owner: Api, doc_id: str) -> dict:
    return owner.get(f"/api/documents/{doc_id}").json()


def _events(owner: Api, doc_id: str) -> list[str]:
    return [e["event"] for e in owner.get(f"/api/documents/{doc_id}/events").json()]


def _chunks(doc_id: str) -> int:
    return db.q1("SELECT COUNT(*) FROM chunks WHERE document_id=?", (doc_id,))[0]


def test_status_flow_queued_processing_ready(owner):
    ws = owner.new_workspace("Flow Co")
    did = owner.upload(ws, [("a.pdf", invoice_pdf(make_invoice_spec(201)), "application/pdf")])[0]["document_id"]
    assert _doc(owner, did)["status"] == "queued"
    drain()
    d = _doc(owner, did)
    assert d["status"] == "ready" and d["page_count"] == 1 and d["doc_type"] == "invoice"
    ev = _events(owner, did)
    assert ev[:2] == ["queued", "started"] and "extracted" in ev and "stage:indexing" in ev and ev[-1] == "ready"


def test_duplicate_upload_is_detected_and_not_double_indexed(owner):
    ws = owner.new_workspace("Dedupe Co")
    pdf = invoice_pdf(make_invoice_spec(202))
    first = owner.upload(ws, [("one.pdf", pdf, "application/pdf")])[0]
    drain()
    second = owner.upload(ws, [("renamed-copy.pdf", pdf, "application/pdf")])[0]
    assert second["status"] == "duplicate" and second["document_id"] == first["document_id"]
    assert len(owner.get(f"/api/workspaces/{ws}/documents").json()) == 1
    hits = owner.get(f"/api/workspaces/{ws}/search?q=invoice seller").json()["results"]
    assert {h["document_id"] for h in hits} == {first["document_id"]}
    # The same bytes in ANOTHER workspace are a separate document (dedupe never crosses tenants).
    ws2 = owner.new_workspace("Dedupe Co 2")
    assert owner.upload(ws2, [("one.pdf", pdf, "application/pdf")])[0]["status"] == "accepted"


def test_corrupted_pdf_fails_permanently_in_extraction(owner, fixtures_dir):
    ws = owner.new_workspace("Corrupt Co")
    bad = next(fixtures_dir.rglob("corrupted_invoice_expected_failure.pdf")).read_bytes()
    did = owner.upload(ws, [("corrupted.pdf", bad, "application/pdf")])[0]["document_id"]
    drain()
    d = _doc(owner, did)
    assert d["status"] == "failed" and d["failed_stage"] == "extraction" and d["error_code"] == "unreadable_pdf"
    assert d["job"]["attempts"] == 1  # permanent errors are not retried


def test_transient_extraction_failure_is_retried_automatically(owner):
    ws = owner.new_workspace("Retry Extract Co")
    did = owner.upload(ws, [("r.pdf", invoice_pdf(make_invoice_spec(203)), "application/pdf")], simulate="extraction_transient")[0]["document_id"]
    outcomes = drain()
    assert outcomes[0] == "retry_wait" and outcomes[-1] == "succeeded"
    assert _doc(owner, did)["status"] == "ready"
    assert "retry_scheduled" in _events(owner, did)


def test_partial_index_write_then_retry_is_idempotent(owner):
    ws = owner.new_workspace("Partial Co")
    spec = make_invoice_spec(204, n_items=60)  # enough evidence units for several write batches
    clean = owner.upload(ws, [("clean.pdf", invoice_pdf(spec), "application/pdf")])[0]["document_id"]
    drain()
    expected = _chunks(clean)
    ws2 = owner.new_workspace("Partial Co 2")
    did = owner.upload(ws2, [("faulty.pdf", invoice_pdf(spec), "application/pdf")], simulate="indexing_partial_transient")[0]["document_id"]
    job = queue.claim("t")
    assert queue_process(job) == "retry_wait"
    staged = _chunks(did)
    assert 0 < staged < expected  # a partial write happened...
    assert _doc(owner, did)["status"] == "retrying"
    assert owner.get(f"/api/workspaces/{ws2}/search?q=invoice").json()["results"] == []  # ...but nothing was published
    drain()
    assert _doc(owner, did)["status"] == "ready" and _chunks(did) == expected  # no duplicates after retry


def queue_process(job):
    from app.jobs.worker import process
    return process(job, "t")


def test_indexing_failure_is_distinguished_and_manual_retry_resumes_at_indexing(owner):
    ws = owner.new_workspace("Index Fail Co")
    did = owner.upload(ws, [("x.pdf", invoice_pdf(make_invoice_spec(205)), "application/pdf")], simulate="indexing_always")[0]["document_id"]
    drain()
    d = _doc(owner, did)
    assert d["status"] == "failed" and d["failed_stage"] == "indexing" and d["job"]["attempts"] == 3
    assert owner.get(f"/api/documents/{did}/extraction").status_code == 200  # extraction checkpoint kept
    n_extracted = _events(owner, did).count("extracted")
    assert owner.post(f"/api/documents/{did}/retry").status_code == 200
    drain()
    assert _doc(owner, did)["status"] == "ready"
    assert _events(owner, did).count("extracted") == n_extracted  # extraction was NOT repeated


def test_expired_lease_is_reclaimed(owner):
    ws = owner.new_workspace("Lease Co")
    did = owner.upload(ws, [("l.pdf", invoice_pdf(make_invoice_spec(206)), "application/pdf")])[0]["document_id"]
    job = queue.claim("crashed-worker")
    assert job is not None
    db.conn().execute("UPDATE jobs SET lease_expires_at=? WHERE id=?", (db.now() - 1, job["id"]))
    assert queue.reap_expired_leases() == 1
    assert _doc(owner, did)["status"] == "retrying"
    drain()
    assert _doc(owner, did)["status"] == "ready"


def test_fair_claiming_across_firms():
    a, b = Api(), Api()
    a.signup(unique_email("busy"), firm_name="Busy Firm")
    b.signup(unique_email("quiet"), firm_name="Quiet Firm")
    wa, wb = a.new_workspace("Big Client"), b.new_workspace("Small Client")
    drain()  # empty any leftovers
    for i in range(4):
        a.upload(wa, [(f"a{i}.pdf", invoice_pdf(make_invoice_spec(300 + i)), "application/pdf")])
    b.upload(wb, [("b.pdf", invoice_pdf(make_invoice_spec(399)), "application/pdf")])
    j1 = queue.claim("w1")
    j2 = queue.claim("w2")
    assert {j1["firm_id"], j2["firm_id"]} == {a.firm_id, b.firm_id}  # the quiet firm is not stuck behind 4 jobs
    assert queue.claim("w3") is None  # per-firm concurrency (1) is respected for both firms
    queue_process(j1)
    queue_process(j2)
    drain()
