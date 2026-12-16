"""Extraction on documents generated at random (not the supplied fixtures)."""
from decimal import Decimal

import pytest

from app.extraction.pipeline import extract_document
from docgen import invoice_pdf, invoice_png, make_invoice_spec


@pytest.mark.parametrize("seed", [11, 23, 37])
def test_text_invoice_fields_items_and_reconciliation(seed):
    spec = make_invoice_spec(seed, n_items=5 + seed % 4)
    r, images = extract_document(invoice_pdf(spec), "pdf", "doc_t", "t.pdf")
    inv = r["invoice"]
    assert r["doc_type"] == "invoice" and len(images) == 1
    assert inv["vendor"]["value"] == spec["vendor"] and inv["bill_to"]["value"] == spec["buyer"]
    assert inv["invoice_number"]["value"] == spec["number"]
    assert len(inv["line_items"]) == len(spec["items"])
    for got, want in zip(inv["line_items"], spec["items"]):
        assert Decimal(got["amount"]["value"]) == want["amount"]
        assert Decimal(got["quantity"]["value"]) == want["qty"]
        a = got["amount"]["anchor"]
        assert a["page"] == 1 and all(0 <= v <= 1 for v in a["bbox"])  # every value is anchored
    assert Decimal(inv["totals"]["total"]["value"]) == spec["total"]
    assert inv["reconciliation"]["status"] == "match"


def test_total_mismatch_is_reported_not_corrected():
    spec = make_invoice_spec(41, total_delta=Decimal("75.00"))
    r, _ = extract_document(invoice_pdf(spec), "pdf", "doc_m", "m.pdf")
    inv = r["invoice"]
    assert Decimal(inv["totals"]["total"]["value"]) == spec["total"]  # printed value kept as printed
    assert inv["reconciliation"]["status"] == "mismatch"
    assert any(w["code"] == "TOTAL_MISMATCH" and "75.00" in w["message"] for w in r["warnings"])


def test_missing_cell_is_left_empty_not_inferred():
    spec = make_invoice_spec(43, missing_qty_row=1)
    r, _ = extract_document(invoice_pdf(spec), "pdf", "doc_q", "q.pdf")
    q = r["invoice"]["line_items"][1]["quantity"]
    assert q["value"] is None and q.get("missing") is True


def test_scanned_rotated_image_is_ocrd_upright():
    spec = make_invoice_spec(53)
    r, _ = extract_document(invoice_png(spec, rotate=90), "image", "doc_o", "o.png")
    page = r["pages"][0]
    assert page["source"] == "ocr" and page["rotation_applied"] in (90, 270)
    inv = r["invoice"]
    assert inv["vendor"]["value"] == spec["vendor"]
    amounts = [Decimal(it["amount"]["value"]) for it in inv["line_items"] if it["amount"]["value"]]
    assert amounts == [it["amount"] for it in spec["items"]]


def test_handwriting_and_ambiguity_fixture_flags(fixtures_dir):
    data = next(fixtures_dir.rglob("03_scanned_invoice.png")).read_bytes()
    r, _ = extract_document(data, "image", "doc_h", "s.png")
    kinds = {f["type"] for f in r["flags"]}
    assert "handwritten_annotation" in kinds or any(l["kind"] == "handwritten" for p in r["pages"] for l in p["lines"])
    assert r["invoice"]["reconciliation"]["status"] == "mismatch"  # rows 3,240 vs printed 3,250
    assert any("[illegible]" in p["transcription"] or "[unclear:" in p["transcription"] for p in r["pages"])
