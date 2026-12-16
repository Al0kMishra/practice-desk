"""Turn an extraction result into searchable evidence units ("chunks").

Units are small on purpose so retrieval matches at clause / row level, and each
carries enough to cite and explain itself:
  clause      paragraph under its heading path (e.g. "13. Schedule C ... > 13.2 Operative requirement")
  table_row   one row rendered as "Header: value; ..." with the table header as context
  annotation  a handwritten / annotation line, labelled as such
  fact        a party-role fact (seller, buyer, consignee, manufacturer, registrant) with GSTIN
Each unit stores page, bbox, and per-line boxes so a citation can highlight the
exact lines of the quoted sentence.
"""
from __future__ import annotations

import re
from collections import Counter

ROLE_LABEL = {
    "seller": "Seller / supplier (billed from)",
    "buyer": "Buyer / bill-to party",
    "consignee": "Consignee / ship-to party",
    "manufacturer": "Manufacturer",
    "registrant": "GST registrant (registration holder)",
}
MAX_CHARS = 1100


def _union(boxes: list[list[float]]) -> list[float] | None:
    boxes = [b for b in boxes if b]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _boiler_key(text: str) -> str:
    return re.sub(r"[\d\W]+", " ", text.lower()).strip()


def build_chunks(result: dict) -> list[dict]:
    doc_title = result.get("title") or result.get("filename")
    chunks: list[dict] = []
    h1 = h2 = None

    def section_path() -> str:
        return " > ".join(x for x in (h1, h2) if x) or (doc_title or "")

    for page in result["pages"]:
        lines = {l["id"]: l for l in page["lines"]}
        tables = {t["id"]: t for t in page["tables"]}
        for block in page["blocks"]:
            if block["type"] == "table":
                t = tables[block["table_id"]]
                header = [re.sub(r"\[unclear: ([^|\]]+).*?\]", r"\1", h) for h in t["header"]]
                for r in t["rows"]:
                    parts = []
                    for hi, c in enumerate(r["cells"]):
                        if c and c["plain"].strip():
                            hname = header[hi] if hi < len(header) else f"col{hi + 1}"
                            parts.append(f"{hname}: {c['plain']}")
                    if not parts:
                        continue
                    uncertain = any(c and c["status"] != "ok" for c in r["cells"])
                    chunks.append({
                        "kind": "table_row", "page": page["page"],
                        "section": f"{h1 or doc_title} > table ({', '.join(header[:3])}…)",
                        "text": "; ".join(parts),
                        "context": "Table columns: " + " | ".join(header),
                        "bbox": r["bbox"],
                        "meta": {"row_id": r["id"], "table_id": t["id"], "uncertain": uncertain,
                                 "handwritten": r.get("kind") == "handwritten",
                                 "lines": [{"id": r["id"], "text": "; ".join(parts), "bbox": r["bbox"]}]},
                    })
                continue
            para: list[dict] = []

            def flush():
                if not para:
                    return
                txt = " ".join(l["plain"] for l in para if l["plain"]).strip()
                if not txt:
                    para.clear()
                    return
                # split very long paragraphs on sentence boundaries
                groups, cur, size = [], [], 0
                for l in para:
                    cur.append(l)
                    size += len(l["plain"]) + 1
                    if size > MAX_CHARS and l["plain"].rstrip().endswith((".", ";")):
                        groups.append(cur)
                        cur, size = [], 0
                if cur:
                    groups.append(cur)
                for g in groups:
                    gt = " ".join(l["plain"] for l in g if l["plain"]).strip()
                    if not gt:
                        continue
                    chunks.append({
                        "kind": "clause", "page": page["page"], "section": section_path(),
                        "text": gt, "context": section_path(),
                        "bbox": _union([l["bbox"] for l in g]),
                        "meta": {"lines": [{"id": l["id"], "text": l["plain"], "bbox": l["bbox"]} for l in g],
                                 "uncertain": any(l["status"] != "ok" for l in g)},
                    })
                para.clear()

            prev = None
            for lid in block["line_ids"]:
                l = lines[lid]
                if l["kind"] == "handwritten":
                    flush()
                    if l["plain"]:
                        chunks.append({
                            "kind": "annotation", "page": page["page"], "section": section_path(),
                            "text": f"Handwritten annotation: {l['plain']}",
                            "context": "Handwritten/annotation text (status: " + l["status"] + ")",
                            "bbox": l["bbox"],
                            "meta": {"lines": [{"id": l["id"], "text": l["plain"], "bbox": l["bbox"]}],
                                     "uncertain": l["status"] != "ok", "handwritten": True},
                        })
                    prev = None
                    continue
                if l.get("heading") is not None:
                    flush()
                    lvl = l["heading"]
                    if lvl <= 1:
                        h1, h2 = l["plain"], None
                    else:
                        h2 = l["plain"]
                    prev = l
                    continue
                if prev is not None and para:
                    h = max(1e-4, l["bbox"][3] - l["bbox"][1])
                    if l["bbox"][1] - prev["bbox"][3] > 0.9 * h:
                        flush()
                para.append(l)
                prev = l
            flush()

    # Party facts and the invoice summary: compact, role-labelled units.
    for p in result.get("parties", []):
        label = ROLE_LABEL.get(p["role"], p["role"])
        txt = f"{label}: {p['name']}"
        if p.get("aliases"):
            txt += f" (also: {', '.join(p['aliases'])})"
        if p.get("gstin"):
            txt += f"; GSTIN {p['gstin']}"
        for k, v in (p.get("attributes") or {}).items():
            if k in ("main activity", "constitution", "effective from"):
                txt += f"; {k}: {v}"
        ev = p["evidence"]
        first = ev[0] if ev else None
        chunks.append({
            "kind": "fact", "page": first["page"] if first else 1, "section": f"Party: {label}",
            "text": txt, "context": "Extracted from labelled fields on the document",
            "bbox": first["bbox"] if first else None,
            "meta": {"party": p, "lines": [{"id": e["ref"], "text": e["text"], "bbox": e["bbox"], "page": e["page"]} for e in ev]},
        })
    inv = result.get("invoice")
    if inv:
        bits = []
        if inv.get("invoice_number"):
            bits.append(f"document number {inv['invoice_number']['value']}")
        if inv.get("vendor"):
            bits.append(f"vendor {inv['vendor']['value']}")
        if inv.get("date"):
            bits.append(f"dated {inv['date']['value']}")
        tot = inv["totals"]["total"]
        cur = (inv.get("currency") or {}).get("value") or ""
        if tot.get("value") is not None:
            bits.append(f"total ({tot.get('label')}) {cur} {tot['value']}")
        rec = inv.get("reconciliation") or {}
        if rec.get("status") == "mismatch":
            bits.append("reconciliation mismatch: " + "; ".join(
                f"{c['check']} displayed {c['displayed']} vs computed {c['computed']}" for c in rec["checks"] if c["status"] == "mismatch"))
        anchor = (tot.get("anchor") or (inv.get("invoice_number") or {}).get("anchor") or {})
        chunks.append({
            "kind": "fact", "page": anchor.get("page") or 1, "section": "Invoice summary",
            "text": f"{result['doc_type'].replace('_', ' ').title()} summary: " + ", ".join(bits),
            "context": "Extracted invoice header and totals", "bbox": anchor.get("bbox"),
            "meta": {"invoice_summary": True, "lines": [{"id": anchor.get("ref"), "text": anchor.get("text"), "bbox": anchor.get("bbox"), "page": anchor.get("page")}]},
        })

    counts = Counter(_boiler_key(c["text"]) for c in chunks if c["kind"] == "clause")
    for i, c in enumerate(chunks):
        c["ordinal"] = i
        c["meta"]["boilerplate"] = c["kind"] == "clause" and counts[_boiler_key(c["text"])] >= 3
    return chunks
