"""Evidence-backed answers, honest not-found, clause retrieval, cache reuse + invalidation, isolation."""
from conftest import Api, drain, unique_email
from docgen import invoice_pdf, make_invoice_spec, policy_pdf


def test_answer_is_cited_to_the_right_page_and_region(owner):
    ws = owner.new_workspace("QA Co")
    spec = make_invoice_spec(501)
    did = owner.upload(ws, [("inv.pdf", invoice_pdf(spec), "application/pdf")])[0]["document_id"]
    drain()
    r = owner.ask(ws, "Who is the seller on this invoice?")
    assert r["status"] == "answered" and spec["vendor"] in r["answer"]
    c = r["citations"][0]
    assert c["document_id"] == did and c["page"] == 1 and c["bbox"] and spec["vendor"] in c["quote"]
    assert c["link"].startswith(f"/documents/{did}?page=1&hl=")


def test_clause_level_retrieval_in_long_document_and_not_found(owner):
    ws = owner.new_workspace("Policy Co")
    clause = "Refunds for damaged pallets are processed within 9 business days after the inspection report."
    owner.upload(ws, [("policy.pdf", policy_pdf(7, sections=60, secret_clause=clause, at=47), "application/pdf")])
    drain()
    r = owner.ask(ws, "How quickly are refunds for damaged pallets processed?")
    assert r["status"] in ("answered", "partial")
    top = r["citations"][0]
    assert "9 business days" in top["quote"] and top["page"] > 1
    nf = owner.ask(ws, "What is the penalty interest rate on overdue royalties?")
    assert nf["status"] == "not_found" and nf["citations"] == []


def test_repeat_query_cache_hit_and_invalidation(owner):
    ws = owner.new_workspace("Cache Co")
    owner.upload(ws, [("a.pdf", invoice_pdf(make_invoice_spec(601)), "application/pdf")])
    drain()
    q = "What are the payment terms?"
    first = owner.ask(ws, q)
    second = owner.ask(ws, "  what are the PAYMENT terms ? ")  # normalised to the same key
    assert first["cache"]["status"] == "miss" and second["cache"]["status"] == "hit"
    assert second["answer"] == first["answer"] and second["citations"] == first["citations"]
    assert owner.ask(ws, q, no_cache=True)["cache"]["status"] == "bypass"
    # A new document makes the old answer stale: the index generation changes -> miss.
    owner.upload(ws, [("b.pdf", invoice_pdf(make_invoice_spec(602)), "application/pdf")])
    drain()
    third = owner.ask(ws, q)
    assert third["cache"]["status"] == "miss" and third["cache"]["generation"] > first["cache"]["generation"]
    # Deleting a document invalidates too.
    did = owner.get(f"/api/workspaces/{ws}/documents").json()[0]["id"]
    owner.delete(f"/api/documents/{did}")
    assert owner.ask(ws, q)["cache"]["status"] == "miss"


def test_cache_and_answers_never_cross_tenants(owner):
    other = Api()
    other.signup(unique_email("tenant"), firm_name="Tenant Two")
    wa, wb = owner.new_workspace("Tenant A Client"), other.new_workspace("Tenant B Client")
    sa, sb = make_invoice_spec(701), make_invoice_spec(702)
    while sb["vendor"] == sa["vendor"]:
        sb = make_invoice_spec(sb["terms_days"] + 703)
    owner.upload(wa, [("a.pdf", invoice_pdf(sa), "application/pdf")])
    other.upload(wb, [("b.pdf", invoice_pdf(sb), "application/pdf")])
    drain()
    q = "Who is the seller?"
    ra = owner.ask(wa, q)
    rb = other.ask(wb, q)
    assert rb["cache"]["status"] == "miss"  # same question, other tenant: never served from A's cache
    assert sa["vendor"] in ra["answer"] and sa["vendor"] not in rb["answer"] and sb["vendor"] in rb["answer"]


def test_ready_documents_stay_searchable_while_new_ones_process(owner):
    ws = owner.new_workspace("Concurrent Co")
    spec = make_invoice_spec(801)
    owner.upload(ws, [("ready.pdf", invoice_pdf(spec), "application/pdf")])
    drain()
    owner.upload(ws, [("pending.pdf", invoice_pdf(make_invoice_spec(802)), "application/pdf")])  # queued, not drained
    r = owner.ask(ws, "Who is the seller?")
    assert spec["vendor"] in r["answer"]
    assert r["index"]["documents_still_processing"] == 1 and r["index"]["note"]
    drain()


def test_export_json_contains_only_this_workspace(owner):
    ws = owner.new_workspace("Export Co")
    ws2 = owner.new_workspace("Export Other")
    owner.upload(ws, [("e.pdf", invoice_pdf(make_invoice_spec(901)), "application/pdf")])
    owner.upload(ws2, [("f.pdf", invoice_pdf(make_invoice_spec(902)), "application/pdf")])
    drain()
    body = owner.get(f"/api/workspaces/{ws}/export.json").json()
    docs = body["documents"]
    assert len(docs) == 1 and docs[0]["invoice"]["line_items"] and docs[0]["filename"] == "e.pdf"
    assert body["workspace"] == "Export Co"
