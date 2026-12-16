"""Generates UNFAMILIAR test documents (names, numbers and layouts not in the fixtures).

Used to show the pipeline is not tuned to the supplied fixtures: every value the
tests assert on is produced here, at random, from a seed.
"""
from __future__ import annotations

import io
import random
from decimal import Decimal

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

VENDORS = ["Quillbrook Fasteners", "Ostrava Polymer Works", "Bellmont Cable House", "Tarnwick Glassware Co",
           "Halvard Pumps and Valves", "Mirefield Paper Mills"]
BUYERS = ["Lindqvist Catering", "Pemberton Clinics", "Arroway Logistics", "Sundial Print Studio"]
GOODS = ["Hex bolt M8 zinc", "Nylon washer 12mm", "PVC conduit 25mm", "Copper lug 16sqmm", "Borosilicate beaker 250ml",
         "Gate valve 2 inch", "Kraft paper roll 90gsm", "Cable tie 300mm", "Silicone gasket 40mm", "Drill bit HSS 6mm"]


def make_invoice_spec(seed: int, n_items: int = 6, total_delta: Decimal = Decimal("0"), missing_qty_row: int | None = None) -> dict:
    rnd = random.Random(seed)
    vendor = rnd.choice(VENDORS)
    buyer = rnd.choice(BUYERS)
    items = []
    for i in range(n_items):
        qty = rnd.randint(2, 60)
        rate = Decimal(rnd.randint(150, 9_000)) / 100
        items.append({"sku": f"Q{seed % 97:02d}-{i + 1:03d}", "desc": rnd.choice(GOODS), "qty": qty,
                      "rate": rate, "amount": (rate * qty).quantize(Decimal("0.01"))})
    subtotal = sum((it["amount"] for it in items), Decimal("0"))
    tax = (subtotal * Decimal("0.12")).quantize(Decimal("0.01"))
    freight = Decimal(rnd.randint(50, 400))
    total = subtotal + tax + freight + total_delta
    return {"vendor": vendor, "buyer": buyer, "number": f"INV-{seed:05d}", "date": f"{rnd.randint(10, 28)} MAR 2026",
            "items": items, "subtotal": subtotal, "tax": tax, "freight": freight, "total": total,
            "missing_qty_row": missing_qty_row, "terms_days": rnd.choice([15, 21, 45, 60])}


def invoice_pdf(spec: dict) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    c.setFont("Helvetica-Bold", 16)
    c.drawString(40, h - 50, "TAX INVOICE")
    c.setFont("Helvetica", 10)
    y = h - 80
    for line in [f"Seller: {spec['vendor']}", f"Invoice no.: {spec['number']}", f"Invoice date: {spec['date']}",
                 f"Bill to: {spec['buyer']}", f"Payment terms: payment is due within {spec['terms_days']} days of the invoice date."]:
        c.drawString(40, y, line)
        y -= 16
    y -= 14
    cols = [40, 120, 300, 370, 450]
    c.setFont("Helvetica-Bold", 10)
    for x, t in zip(cols, ["Item code", "Description", "Qty", "Unit price", "Amount"]):
        c.drawString(x, y, t)
    c.setFont("Helvetica", 10)
    y -= 18
    for i, it in enumerate(spec["items"]):
        qty = "" if spec["missing_qty_row"] == i else str(it["qty"])
        for x, t in zip(cols, [it["sku"], it["desc"], qty, f"{it['rate']:.2f}", f"{it['amount']:,.2f}"]):
            c.drawString(x, y, t)
        y -= 16
    y -= 16
    for label, val in [("Subtotal", spec["subtotal"]), ("GST 12%", spec["tax"]), ("Freight", spec["freight"]), ("Total due", spec["total"])]:
        c.drawString(330, y, label)
        c.drawRightString(520, y, f"{val:,.2f}")
        y -= 16
    c.showPage()
    c.save()
    return buf.getvalue()


def policy_pdf(seed: int, sections: int = 30, secret_clause: str | None = None, at: int | None = None) -> bytes:
    """A long multi-page policy with numbered clauses; one specific clause can be planted at section `at`."""
    rnd = random.Random(seed)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    w, h = A4
    y = h - 50
    filler = ["The parties shall keep records of all deliveries for audit purposes.",
              "Notices must be sent in writing to the registered office of the receiving party.",
              "Each party bears its own costs unless this agreement says otherwise.",
              "Service levels are reviewed at the quarterly business review."]
    for n in range(1, sections + 1):
        if y < 120:
            c.showPage()
            y = h - 50
        c.setFont("Helvetica-Bold", 11)
        c.drawString(40, y, f"{n}. Section {n}")
        y -= 16
        c.setFont("Helvetica", 10)
        text = secret_clause if (at == n and secret_clause) else rnd.choice(filler)
        c.drawString(40, y, text)
        y -= 26
    c.showPage()
    c.save()
    return buf.getvalue()


def invoice_png(spec: dict, rotate: int = 0) -> bytes:
    """Renders the invoice as a raster image (no text layer) to exercise OCR."""
    img = Image.new("RGB", (1700, 2200), "white")
    d = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("DejaVuSans.ttf", 30)
        bold = ImageFont.truetype("DejaVuSans-Bold.ttf", 40)
    except OSError:
        font = bold = ImageFont.load_default()
    d.text((80, 80), "TAX INVOICE", fill="black", font=bold)
    y = 170
    for line in [f"Seller: {spec['vendor']}", f"Invoice no.: {spec['number']}", f"Bill to: {spec['buyer']}"]:
        d.text((80, y), line, fill="black", font=font)
        y += 48
    y += 40
    cols = [80, 330, 900, 1100, 1400]
    for x, t in zip(cols, ["Item code", "Description", "Qty", "Unit price", "Amount"]):
        d.text((x, y), t, fill="black", font=font)
    y += 56
    for it in spec["items"]:
        for x, t in zip(cols, [it["sku"], it["desc"], str(it["qty"]), f"{it['rate']:.2f}", f"{it['amount']:,.2f}"]):
            d.text((x, y), t, fill="black", font=font)
        y += 50
    y += 40
    d.text((1000, y), "Total due", fill="black", font=font)
    d.text((1400, y), f"{spec['total']:,.2f}", fill="black", font=font)
    if rotate:
        img = img.rotate(rotate, expand=True, fillcolor="white")
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()
