"""Semantic extraction on top of page layout: document type, key/values, party roles,
invoice header fields, line items, totals and reconciliation.

Nothing here is tied to a specific vendor or layout. Roles come from labelled
regions ("Supplier", "Bill to", "Ship to", "Manufacturer:", "Registrant" ...) and
values keep a pointer (document, 1-based page, normalised bbox, line/row id) to
where they were read. Values read from text that needs review are returned as
null with candidates, never guessed.
"""
from __future__ import annotations

import re
from collections import Counter
from decimal import Decimal

from .values import (GSTIN_RE, dec_to_json, find_currency, parse_amount, parse_date, parse_percent,
                     parse_quantity)

ROLE_PATTERNS = [
    ("buyer", re.compile(r"\b(bill(ed)?\s*to|buyer|customer|invoice\s*to|sold\s*to|recipient)\b", re.I)),
    ("consignee", re.compile(r"\b(ship(ped)?\s*to|consignee|deliver(y|ed)?\s*to)\b", re.I)),
    ("seller", re.compile(r"\b(supplier|seller|vendor|billed\s*from|bill\s*from|sold\s*by|issued\s*by)\b", re.I)),
    ("registrant", re.compile(r"\b(registrant|registered\s*person|taxpayer\s*profile)\b", re.I)),
    ("reference", re.compile(r"\b(reference|dispatch|delivery\s*details|order\s*details|packet\s*details|incident\s*intake)\b", re.I)),
]
NAME_KEYS = re.compile(r"^(legal\s*name|name|company|business\s*name|trade\s*name|registered\s*name)$", re.I)
GSTIN_KEYS = re.compile(r"\b(gstin|gst\s*(no|number|reg(istration)?\s*(no|number)?|id))\b", re.I)
KV_RE = re.compile(r"^\s*(?P<key>[A-Za-z][A-Za-z0-9 ./#&()'\-]{0,40}?)\s*:\s*(?P<value>\S.*)$")

DOC_TYPE_RULES = [
    ("credit_note", [r"\bcredit\s+note\b", r"\bgoods\s+return\b"]),
    ("invoice", [r"\btax\s+invoice\b", r"\binvoice\b", r"\bamount\s+due\b", r"\bbill\s+to\b", r"\bunit\s+price\b"]),
    ("registration", [r"\bregistration\s+(record|certificate)\b", r"\bregistrant\b", r"\beffective\s+from\b"]),
    ("register", [r"\bregister\b", r"\brecords?\s+\d+\s+to\s+\d+\b", r"\bsection[- ]wise\b"]),
    ("agreement", [r"\bagreement\b", r"\bparties\s+agree\b", r"\bschedule\b", r"\bprecedence\b"]),
    ("notice", [r"\bnotice\b", r"\bincident\b"]),
    ("receiving_log", [r"\breceiving\b", r"\bmanual\s+record\b", r"\breceipt\b"]),
]

HEADER_FIELDS = [
    ("sku", re.compile(r"\b(sku|item\s*code|code|part\s*(no|number)|article)\b", re.I)),
    ("hsn", re.compile(r"\b(hsn|sac)\b", re.I)),
    ("quantity", re.compile(r"\b(qty|quantity|units|nos)\b", re.I)),
    ("unit_price", re.compile(r"\b(rate|unit\s*price|price|unit\s*cost|mrp)\b", re.I)),
    ("tax_rate", re.compile(r"\b(gst|igst|vat|tax\s*%|tax\s*rate)\b", re.I)),
    ("amount", re.compile(r"\b(amount|taxable|line\s*total|total|value|net)\b", re.I)),
    ("description", re.compile(r"\b(description|particulars|item|goods|services?|details|product)\b", re.I)),
    ("uom", re.compile(r"^\s*(uom|unit)\s*$", re.I)),
]

SUMMARY_LABELS = [
    ("page_subtotal", re.compile(r"\bpage\s+sub\s*-?total\b", re.I)),
    ("total", re.compile(r"\b(amount\s+due|grand\s+total|total\s+due|invoice\s+total|total\s+amount|balance\s+due|amount\s+payable|printed\s+total|total\s+payable)\b|^\s*total\b", re.I)),
    ("subtotal", re.compile(r"\b(sub\s*-?\s*total|net\s+taxable(\s+value)?|taxable\s+value|net\s+amount)\b", re.I)),
    ("tax", re.compile(r"\b(igst|cgst|sgst|utgst|gst|vat|tax)\b", re.I)),
    ("charge", re.compile(r"\b(handling|freight|shipping|carriage|delivery\s+charge|packing|round(ing)?\s*off)\b", re.I)),
]
LABEL_AMOUNT_RE = re.compile(
    r"(?P<label>[A-Za-z][A-Za-z ()/&.\-]{1,60}?)\s*[:\-]?\s*(?:INR|Rs\.?|₹|USD|US\$|\$|EUR|€|GBP|£)?\s*(?P<amt>\(?-?\d{1,3}(?:,\d{2,3})*(?:\.\d{1,2})|\(?-?\d+\.\d{1,2})\)?(?![\d,])"
)
TOL = Decimal("0.01")


def anchor(doc_id: str, page: int, bbox, ref: str | None, text: str | None = None) -> dict:
    return {"document_id": doc_id, "page": page, "bbox": bbox, "ref": ref, "text": text}


def classify(pages: list[dict]) -> str:
    text = "\n".join(l["plain"] for p in pages[:3] for l in p["lines"]).lower()
    text += "\n" + "\n".join(" ".join(t["header"]) for p in pages[:3] for t in p["tables"]).lower()
    first = "\n".join(l["plain"] for l in pages[0]["lines"][:6]).lower() if pages else ""
    best, best_score = "other", 0.0
    for dtype, pats in DOC_TYPE_RULES:
        score = 0.0
        for p in pats:
            if re.search(p, first):
                score += 3
            if re.search(p, text):
                score += 1
        if score > best_score:
            best, best_score = dtype, score
    return best if best_score >= 2 else "other"


def _title(pages: list[dict]) -> str | None:
    for p in pages[:1]:
        for l in p["lines"][:5]:
            if l["status"] == "ok" and len(l["plain"]) >= 4 and l["kind"] == "printed":
                return l["plain"][:140]
    return None


# --------------------------------------------------------------------------- key/values + parties

def _role_of_header(text: str) -> str | None:
    t = text.strip()
    if not t or ":" in t or len(t.split()) > 6 or len(t) > 48:
        return None
    # Document titles such as "Vendor Service Agreement" name a document type, not a party box.
    if re.search(r"\b(agreement|contract|schedule|terms|policy|notice|register|report|statement)\b", t, re.I):
        return None
    for role, pat in ROLE_PATTERNS:
        if pat.search(t):
            return role
    return None


def extract_key_values(pages: list[dict], doc_id: str) -> tuple[list[dict], list[dict]]:
    """Returns (key_values, role_headers). Each kv carries the role region it sits in."""
    kvs: list[dict] = []
    headers: list[dict] = []
    for p in pages:
        page_headers = []
        for l in p["lines"]:
            if len(l["segments"]) == 1:
                role = _role_of_header(l["plain"])
                if role:
                    page_headers.append({"role": role, "line": l, "page": p["page"], "label": l["plain"]})
        headers.extend(page_headers)

        def region_role(l: dict) -> tuple[str | None, dict | None]:
            x0, y0 = l["bbox"][0], l["bbox"][1]
            best, best_d = None, 9.0
            for h in page_headers:
                hb = h["line"]["bbox"]
                if hb[1] > y0 + 0.002 or h["line"] is l:
                    continue
                right_limit = min([o["line"]["bbox"][0] for o in page_headers
                                   if o["line"]["bbox"][0] > hb[0] + 0.05 and abs(o["line"]["bbox"][1] - hb[1]) < 0.03] or [1.0])
                if not (hb[0] - 0.03 <= x0 < right_limit - 0.01):
                    continue
                d = y0 - hb[3]
                if 0 <= d < 0.16 and d < best_d:
                    best, best_d = h, d
            return (best["role"], best) if best else (None, None)

        for l in p["lines"]:
            if any(h["line"] is l for h in page_headers):
                continue
            role, hdr = region_role(l)
            for seg in (l["segments"] if len(l["segments"]) > 1 else [l["plain"]]):
                m = KV_RE.match(seg)
                if m:
                    disp_seg = l["text"]
                    kvs.append({"key": m.group("key").strip(), "value": m.group("value").strip(), "role": role,
                                "status": l["status"], "display": disp_seg,
                                "anchor": anchor(doc_id, p["page"], l["bbox"], l["id"], l["plain"])})
                elif role and l["kind"] == "printed":
                    kvs.append({"key": None, "value": seg.strip(), "role": role, "status": l["status"],
                                "anchor": anchor(doc_id, p["page"], l["bbox"], l["id"], l["plain"])})
    return kvs, headers


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", s.lower()).strip()


def _resolve_gstin(p: dict) -> None:
    """Pick the GSTIN from all readings of the labelled field. A clean reading that
    matches the 15-character GSTIN format wins; if OCR engines disagreed, the single
    format-valid candidate is used and marked `resolved_by: format_check`; if nothing
    is format-valid the printed text is kept with format_valid=false (never invented)."""
    rs = p.get("gstin_readings") or []
    if not rs:
        return
    clean_valid = [r["readings"][0] for r in rs if r["status"] == "ok" and GSTIN_RE.fullmatch(r["readings"][0])]
    all_valid = [c for r in rs for c in r["readings"] if GSTIN_RE.fullmatch(c)]
    p["gstin_needs_review"] = False
    p.pop("gstin_resolved_by", None)
    if clean_valid:
        p["gstin"] = Counter(clean_valid).most_common(1)[0][0]
        p["gstin_format_valid"] = True
    elif len(set(all_valid)) == 1:
        p["gstin"] = all_valid[0]
        p["gstin_format_valid"] = True
        p["gstin_resolved_by"] = "format_check"
        p["gstin_needs_review"] = True
    else:
        first = rs[0]
        p["gstin"] = first["readings"][0] if first["status"] == "ok" else None
        p["gstin_format_valid"] = bool(p["gstin"] and GSTIN_RE.fullmatch(p["gstin"]))
        p["gstin_needs_review"] = first["status"] != "ok"
    distinct = {c for r in rs for c in r["readings"]}
    p["gstin_candidates"] = sorted(distinct) if len(distinct) > 1 else []
    for r in rs:
        if not any(e["field"] == "gstin" and e["ref"] == r["anchor"]["ref"] for e in p["evidence"]):
            p["evidence"].append({**r["anchor"], "field": "gstin"})


def _inline_role(key: str | None) -> str | None:
    if not key or len(key) > 24:
        return None
    for role, pat in ROLE_PATTERNS:
        if role in ("reference", "registrant"):
            continue
        m = pat.search(key)
        if m and m.group(0).strip().lower() == key.strip().lower():
            return role
    return None


def extract_parties(kvs: list[dict], doc_id: str, doc_type: str) -> list[dict]:
    parties: dict[tuple[str, int], dict] = {}

    def get(role: str, page: int) -> dict:
        key = (role, page)
        if key not in parties:
            parties[key] = {"role": role, "name": None, "aliases": [], "gstin": None, "gstin_format_valid": None,
                            "attributes": {}, "evidence": [], "page": page}
        return parties[key]

    for kv in kvs:
        role, key, val, a = kv["role"], kv["key"], kv["value"], kv["anchor"]
        if kv["status"] == "illegible":
            continue
        if key and re.fullmatch(r"(manufacturer|manufactured\s*by|made\s*by|producer)", key, re.I):
            p = get("manufacturer", a["page"])
            if not p["name"]:
                p["name"] = val
                p["evidence"].append({**a, "field": "name"})
            continue
        inline_role = _inline_role(key)
        if inline_role:
            # "Seller: X" / "Bill to: Y" style labels name the party directly.
            p = get(inline_role, a["page"])
            if not p["name"] and not GSTIN_RE.search(val) and len(val) <= 80:
                p["name"] = val
                p["evidence"].append({**a, "field": "name"})
            continue
        if role in (None, "reference"):
            continue
        p = get(role, a["page"])
        if key and NAME_KEYS.match(key):
            if re.match(r"trade", key, re.I) and p["name"]:
                p["aliases"].append(val)
                p["evidence"].append({**a, "field": "alias"})
            elif not p["name"]:
                p["name"] = val
                p["evidence"].append({**a, "field": "name"})
        elif key and GSTIN_KEYS.search(key):
            primary = val.split()[0]
            alts = GSTIN_RE.findall(re.sub(r"[^0-9A-Z]", " ", (kv.get("display") or "").upper()).replace(" ", "")) \
                if kv["status"] != "ok" else []
            alts += [m for m in re.findall(r"[0-9A-Z]{15}", (kv.get("display") or "").replace(" ", "")) if GSTIN_RE.fullmatch(m)] \
                if kv["status"] != "ok" else []
            p.setdefault("gstin_readings", []).append({
                "readings": list(dict.fromkeys([primary] + alts)), "status": kv["status"], "anchor": a})
        elif key:
            p["attributes"][key.lower()] = val
        elif (not p["name"] and not GSTIN_RE.search(val) and len(val) <= 80 and "|" not in val
              and doc_type in ("invoice", "credit_note", "registration", "receiving_log")):
            # An unlabelled line under a party heading is the party name only on transactional documents.
            p["name"] = val
            p["evidence"].append({**a, "field": "name"})
        else:
            m = GSTIN_RE.search(val)
            if m and not p["gstin"]:
                p["gstin"] = m.group(0)
                p["gstin_format_valid"] = True
                p["evidence"].append({**a, "field": "gstin"})

    for p in parties.values():
        _resolve_gstin(p)
    # Collapse repeats of the same party across pages (continuation pages repeat headers).
    merged: dict[tuple[str, str], dict] = {}
    for p in parties.values():
        if not p["name"]:
            continue
        k = (p["role"], _norm_name(p["name"]))
        if k in merged:
            m = merged[k]
            m["pages"].append(p["page"])
            m["gstin_readings"] = m.get("gstin_readings", []) + p.get("gstin_readings", [])
            m["evidence"].extend(e for e in p["evidence"] if e["field"] == "gstin")
            _resolve_gstin(m)
            continue
        merged[k] = {**p, "pages": [p["page"]]}
    out = []
    for p in merged.values():
        p.pop("page", None)
        if p["role"] == "registrant" and "main activity" in p["attributes"]:
            p["attributes"]["activity_note"] = p["attributes"]["main activity"]
        out.append(p)
    return out


# --------------------------------------------------------------------------- line items

def map_header(header: list[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for idx, h in enumerate(header):
        hl = re.sub(r"\[.*?\]", "", h).strip()
        for field, pat in HEADER_FIELDS:
            if field in mapping:
                continue
            if pat.search(hl):
                if field == "amount" and re.search(r"\btax\s+(inr|amount)\b", hl, re.I):
                    continue
                mapping[field] = idx
                break
    return mapping


def _cell(row: dict, idx: int | None) -> dict | None:
    if idx is None or idx >= len(row["cells"]):
        return None
    return row["cells"][idx]


def _value(cell: dict | None, parser, doc_id: str, page: int, row_id: str) -> dict:
    """Structured value with provenance. Missing -> value None, missing True.
    Needs-review text -> value None with candidates (never guessed)."""
    if cell is None or not cell["plain"].strip():
        return {"value": None, "missing": True}
    a = anchor(doc_id, page, cell["bbox"], row_id, cell["plain"])
    if cell["status"] != "ok":
        cands = re.findall(r"(?:unclear: |alt: )([^|\]]+)", cell["text"])
        return {"value": None, "missing": False, "needs_review": True, "raw": cell["text"],
                "candidates": [c.strip() for c in cands], "anchor": a}
    v = parser(cell["plain"])
    if v is None:
        return {"value": None, "missing": False, "unparsed": True, "raw": cell["plain"], "anchor": a}
    return {"value": v, "anchor": a}


def extract_line_items(pages: list[dict], doc_id: str) -> tuple[list[dict], list[dict]]:
    items: list[dict] = []
    in_table_summaries: list[dict] = []
    for p in pages:
        for t in p["tables"]:
            mp = map_header(t["header"])
            if "description" not in mp or not ({"amount", "unit_price"} & set(mp)):
                continue
            for r in t["rows"]:
                desc_cell = _cell(r, mp.get("description"))
                desc = desc_cell["plain"].strip() if desc_cell else ""
                label_text = " ".join(c["plain"] for c in r["cells"] if c and parse_amount(c["plain"]) is None)
                if re.search(r"\b(sub\s*-?total|total|amount\s+due|balance\s+due)\b", label_text, re.I) and not (
                        _cell(r, mp.get("quantity")) and parse_quantity(_cell(r, mp.get("quantity"))["plain"])[0] is not None):
                    amt_cell = _cell(r, mp.get("amount")) or next((c for c in reversed(r["cells"]) if c and parse_amount(c["plain"]) is not None), None)
                    if amt_cell:
                        in_table_summaries.append({"label": label_text.strip(" :"), "amount_text": amt_cell["plain"], "page": p["page"],
                                                   "bbox": r["bbox"], "ref": r["id"], "status": amt_cell["status"]})
                    continue
                sku_text = ((_cell(r, mp.get("sku")) or {}).get("plain") or "").strip()
                if not desc and not sku_text and label_text and len(label_text) < 70 and any(
                        pat.search(label_text) for _, pat in SUMMARY_LABELS):
                    continue  # tax / charge rows (e.g. "GST 12%", "Freight") laid out inside the item grid
                qcell = _cell(r, mp.get("quantity"))
                qty = _value(qcell, lambda s: parse_quantity(s)[0], doc_id, p["page"], r["id"])
                uom = parse_quantity(qcell["plain"])[1] if qcell and qcell["status"] == "ok" else None
                if mp.get("uom") is not None and _cell(r, mp["uom"]):
                    uom = _cell(r, mp["uom"])["plain"]
                item = {
                    "id": r["id"],
                    "page": p["page"],
                    "bbox": r["bbox"],
                    "description": {"value": desc or None, "missing": not desc,
                                    **({"needs_review": True, "raw": desc_cell["text"]} if desc_cell and desc_cell["status"] != "ok" else {}),
                                    "anchor": anchor(doc_id, p["page"], desc_cell["bbox"], r["id"], desc) if desc_cell else None},
                    "sku": (_cell(r, mp.get("sku")) or {}).get("plain"),
                    "hsn": (_cell(r, mp.get("hsn")) or {}).get("plain"),
                    "quantity": qty,
                    "uom": uom,
                    "unit_price": _value(_cell(r, mp.get("unit_price")), parse_amount, doc_id, p["page"], r["id"]),
                    "tax_rate": _value(_cell(r, mp.get("tax_rate")), parse_percent, doc_id, p["page"], r["id"]),
                    "amount": _value(_cell(r, mp.get("amount")), parse_amount, doc_id, p["page"], r["id"]),
                    "handwritten": r.get("kind") == "handwritten",
                }
                has_number = any(item[k].get("value") is not None or item[k].get("needs_review")
                                 for k in ("quantity", "unit_price", "amount"))
                if not has_number:
                    continue  # header bands / captions inside the table area are not line items
                items.append(item)
    return items, in_table_summaries


# --------------------------------------------------------------------------- totals

def extract_summary_amounts(pages: list[dict], doc_id: str, extra: list[dict]) -> list[dict]:
    found: list[dict] = []
    for p in pages:
        for l in p["lines"]:
            if l["kind"] == "handwritten":
                continue
            segs = l["segments"]
            candidates = []
            if len(segs) == 2 and parse_amount(segs[1]) is not None:
                candidates.append((segs[0], segs[1]))
            else:
                for m in LABEL_AMOUNT_RE.finditer(l["plain"]):
                    candidates.append((m.group("label"), m.group("amt")))
            for label, amt_text in candidates:
                cls = None
                for c, pat in SUMMARY_LABELS:
                    if pat.search(label):
                        cls = c
                        break
                amt = parse_amount(amt_text.strip().rstrip("."))
                if cls is None or amt is None:
                    continue
                found.append({"kind": cls, "label": label.strip(), "value": amt, "status": l["status"],
                              "anchor": anchor(doc_id, p["page"], l["bbox"], l["id"], l["plain"])})
    for p in pages:
        for t in p["tables"]:
            for r in t["rows"]:
                cells = [c for c in r["cells"] if c]
                amts = [c for c in cells if parse_amount(c["plain"]) is not None]
                label = " ".join(c["plain"] for c in cells if parse_amount(c["plain"]) is None)
                if len(amts) != 1 or not label or any(e["ref"] == r["id"] for e in extra):
                    continue
                cls = next((c for c, pat in SUMMARY_LABELS if pat.search(label)), None)
                if cls and len(label) < 70:
                    found.append({"kind": cls, "label": label.strip(" :"), "value": parse_amount(amts[0]["plain"]),
                                  "status": amts[0]["status"],
                                  "anchor": anchor(doc_id, p["page"], r["bbox"], r["id"], label + " " + amts[0]["plain"])})
    for e in extra:
        amt = parse_amount(e["amount_text"])
        if amt is not None:
            kind = next((c for c, pat in SUMMARY_LABELS if pat.search(e["label"])), None) or (
                "total" if re.search(r"total|due", e["label"], re.I) else "subtotal")
            found.append({"kind": kind,
                          "label": e["label"], "value": amt, "status": e["status"],
                          "anchor": anchor(doc_id, e["page"], e["bbox"], e["ref"], e["label"])})
    return found


def _check(name: str, displayed: Decimal | None, computed: Decimal | None, incomplete: bool, note: str,
           anchors: list[dict]) -> dict:
    if displayed is None or computed is None:
        status = "not_applicable"
        diff = None
    elif incomplete:
        status = "incomplete"
        diff = displayed - computed
    else:
        diff = displayed - computed
        status = "match" if abs(diff) <= TOL else "mismatch"
    return {"check": name, "displayed": dec_to_json(displayed), "computed": dec_to_json(computed),
            "difference": dec_to_json(diff), "status": status, "note": note, "anchors": anchors}


def reconcile(items: list[dict], summaries: list[dict]) -> tuple[dict, list[dict]]:
    warnings: list[dict] = []
    checks: list[dict] = []
    amounts = [i["amount"].get("value") for i in items]
    unresolved = [i for i in items if i["amount"].get("value") is None]
    rows_sum = sum((a for a in amounts if a is not None), Decimal("0")) if items else None

    for i in items:
        q, u, a = i["quantity"].get("value"), i["unit_price"].get("value"), i["amount"].get("value")
        if q is not None and u is not None and a is not None and abs(q * u - a) > Decimal("0.5"):
            warnings.append({"code": "ROW_ARITHMETIC_MISMATCH", "page": i["page"], "ref": i["id"], "bbox": i["bbox"],
                             "message": f"Row {i['id']}: quantity × unit price = {dec_to_json(q * u)} but the printed amount is {dec_to_json(a)}. Printed value kept."})

    def last(kind: str) -> dict | None:
        c = [s for s in summaries if s["kind"] == kind and s["status"] == "ok"]
        return c[-1] if c else None

    total, subtotal = last("total"), last("subtotal")
    taxes = [s for s in summaries if s["kind"] == "tax" and s["status"] == "ok"]
    charges = [s for s in summaries if s["kind"] == "charge" and s["status"] == "ok"]
    # Only the summary block nearest the total counts (avoid page-level repeats).
    if total:
        tp = total["anchor"]["page"]
        taxes = [t for t in taxes if t["anchor"]["page"] == tp]
        charges = [c for c in charges if c["anchor"]["page"] == tp]

    for ps in [s for s in summaries if s["kind"] == "page_subtotal"]:
        pg = ps["anchor"]["page"]
        page_items = [i for i in items if i["page"] == pg]
        if page_items:
            s_ = sum((i["amount"]["value"] for i in page_items if i["amount"].get("value") is not None), Decimal("0"))
            checks.append(_check(f"page {pg} subtotal vs rows on page {pg}", ps["value"], s_,
                                 any(i["amount"].get("value") is None for i in page_items),
                                 "Sum of extracted row amounts on this page.", [ps["anchor"]]))

    if items:
        if subtotal:
            checks.append(_check("subtotal vs sum of rows", subtotal["value"], rows_sum, bool(unresolved),
                                 "Sum of all extracted row amounts.", [subtotal["anchor"]]))
        elif total and not taxes and not charges:
            checks.append(_check("total vs sum of rows", total["value"], rows_sum, bool(unresolved),
                                 "Sum of all extracted row amounts (no tax or charges printed).", [total["anchor"]]))
    if total and (subtotal or (items and (taxes or charges))):
        base = subtotal["value"] if subtotal else rows_sum
        comp = base + sum((t["value"] for t in taxes), Decimal("0")) + sum((c["value"] for c in charges), Decimal("0"))
        checks.append(_check("total vs subtotal + tax + charges", total["value"], comp,
                             bool(unresolved) and not subtotal,
                             "Printed subtotal plus printed tax and charge lines.",
                             [total["anchor"]] + [t["anchor"] for t in taxes + charges]))

    for c in checks:
        if c["status"] == "mismatch":
            warnings.append({"code": "TOTAL_MISMATCH", "page": c["anchors"][0]["page"], "bbox": c["anchors"][0]["bbox"],
                             "ref": c["anchors"][0]["ref"],
                             "message": f"{c['check']}: displayed {c['displayed']} but extracted rows give {c['computed']} (difference {c['difference']}). The displayed value is reported as printed, not corrected."})
        elif c["status"] == "incomplete":
            warnings.append({"code": "RECONCILIATION_INCOMPLETE", "page": c["anchors"][0]["page"], "bbox": c["anchors"][0]["bbox"],
                             "ref": c["anchors"][0]["ref"],
                             "message": f"{c['check']}: {len(unresolved)} row amount(s) need review, so the comparison is incomplete (partial sum {c['computed']})."})
    status = "not_applicable"
    if checks:
        sts = {c["status"] for c in checks}
        status = "mismatch" if "mismatch" in sts else "incomplete" if "incomplete" in sts else "match" if "match" in sts else "not_applicable"
    rec = {"status": status, "rows_sum": dec_to_json(rows_sum), "rows_with_unresolved_amount": len(unresolved),
           "checks": checks}
    return rec, warnings


# --------------------------------------------------------------------------- header fields

def _kv_lookup(kvs: list[dict], key_re: str, exclude_re: str | None = None) -> dict | None:
    for kv in kvs:
        k = kv["key"]
        if not k or kv["status"] != "ok":
            continue
        if re.search(key_re, k, re.I) and not (exclude_re and re.search(exclude_re, k, re.I)):
            return kv
    return None


def header_fields(pages: list[dict], kvs: list[dict], parties: list[dict], doc_id: str, doc_type: str) -> dict:
    fields: dict = {}
    kv = _kv_lookup(kvs, r"^(invoice|inv|bill|document|doc|credit\s*note|note)\s*(no|number|num|#)\.?$|^invoice\s*#?$")
    if kv:
        fields["invoice_number"] = {"value": kv["value"].split()[0], "anchor": kv["anchor"], "method": "label"}
    else:
        for l in pages[0]["lines"][:8]:
            m = re.search(r"\b(?:invoice|bill|credit\s*note)\s*(?:no\.?|number|#)?\s*[:\-]?\s*([A-Z0-9][A-Z0-9][A-Z0-9\-/]{1,24})\b", l["plain"], re.I)
            if m and re.search(r"\d", m.group(1)) and l["status"] == "ok":
                fields["invoice_number"] = {"value": m.group(1), "anchor": anchor(doc_id, 1, l["bbox"], l["id"], l["plain"]), "method": "title"}
                break
    kv = _kv_lookup(kvs, r"^(invoice\s*|doc(ument)?\s*|bill\s*|issue\s*)?date$")
    dt = parse_date(kv["value"]) if kv else None
    if dt:
        fields["date"] = {"value": dt[0], "raw": dt[1], "anchor": kv["anchor"], "method": "label"}
    else:
        for l in pages[0]["lines"][:10]:
            dt = parse_date(l["plain"])
            if dt and l["status"] == "ok":
                fields["date"] = {"value": dt[0], "raw": dt[1], "anchor": anchor(doc_id, 1, l["bbox"], l["id"], l["plain"]), "method": "first_date"}
                break
    top = "\n".join(l["plain"] for l in pages[0]["lines"][:12])
    cur = find_currency(top)
    if cur:
        line = next((l for l in pages[0]["lines"][:12] if find_currency(l["plain"]) == cur), None)
        fields["currency"] = {"value": cur, "anchor": anchor(doc_id, 1, line["bbox"], line["id"], line["plain"]) if line else None}
    seller = next((p for p in parties if p["role"] == "seller"), None)
    if seller:
        ev = next((e for e in seller["evidence"] if e["field"] == "name"), None)
        fields["vendor"] = {"value": seller["name"], "anchor": ev}
        if seller["gstin"]:
            fields["vendor_gstin"] = {"value": seller["gstin"], "format_valid": seller["gstin_format_valid"],
                                      "anchor": next((e for e in seller["evidence"] if e["field"] == "gstin"), None)}
    buyer = next((p for p in parties if p["role"] == "buyer"), None)
    if buyer:
        fields["bill_to"] = {"value": buyer["name"], "anchor": next((e for e in buyer["evidence"] if e["field"] == "name"), None)}
    ref = _kv_lookup(kvs, r"(original\s*invoice|against\s*invoice|reference\s*invoice|ref\.?\s*invoice)")
    if ref:
        fields["referenced_document"] = {"value": ref["value"], "label": ref["key"], "anchor": ref["anchor"]}
    return fields


# --------------------------------------------------------------------------- logical tables

def logical_tables(pages: list[dict]) -> list[dict]:
    out: list[dict] = []
    for p in pages:
        for t in p["tables"]:
            key = tuple(h.lower() for h in t["header"])
            if out and out[-1]["_key"] == key and out[-1]["pages"][-1] == p["page"] - 1:
                out[-1]["pages"].append(p["page"])
                out[-1]["parts"].append(t["id"])
                out[-1]["row_count"] += len(t["rows"])
                continue
            out.append({"_key": key, "id": f"T{len(out) + 1}", "header": t["header"], "pages": [p["page"]],
                        "parts": [t["id"]], "row_count": len(t["rows"]), "columns": map_header(t["header"])})
    for t in out:
        t.pop("_key")
        t["continued_across_pages"] = len(t["pages"]) > 1
    return out


def sections(pages: list[dict]) -> list[dict]:
    out = []
    for p in pages:
        for l in p["lines"]:
            if l.get("heading") is not None and l["heading"] >= 1:
                out.append({"level": l["heading"], "title": l["plain"], "page": p["page"], "line_id": l["id"], "bbox": l["bbox"]})
    return out


def _jsonify(obj):
    if isinstance(obj, Decimal):
        return dec_to_json(obj)
    if isinstance(obj, dict):
        return {k: _jsonify(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_jsonify(v) for v in obj]
    return obj


def analyse_document(pages: list[dict], document_id: str, filename: str) -> dict:
    doc_type = classify(pages)
    kvs, _headers = extract_key_values(pages, document_id)
    parties = extract_parties(kvs, document_id, doc_type)
    items, in_table = extract_line_items(pages, document_id)
    summaries = extract_summary_amounts(pages, document_id, in_table)
    warnings: list[dict] = []
    invoice = None
    if doc_type in ("invoice", "credit_note") or (items and summaries):
        fields = header_fields(pages, kvs, parties, document_id, doc_type)
        rec, rec_warnings = reconcile(items, summaries)
        warnings.extend(rec_warnings)
        total = next((s for s in reversed(summaries) if s["kind"] == "total"), None)
        subtotal = next((s for s in reversed(summaries) if s["kind"] == "subtotal"), None)
        tp = total["anchor"]["page"] if total else None
        invoice = {
            "vendor": fields.get("vendor"),
            "invoice_number": fields.get("invoice_number"),
            "date": fields.get("date"),
            "currency": fields.get("currency"),
            "bill_to": fields.get("bill_to"),
            "vendor_gstin": fields.get("vendor_gstin"),
            "referenced_document": fields.get("referenced_document"),
            "line_items": items,
            "totals": {
                "total": ({"value": total["value"], "label": total["label"], "anchor": total["anchor"],
                           **({"needs_review": True} if total["status"] != "ok" else {})} if total else {"value": None, "missing": True}),
                "subtotal": ({"value": subtotal["value"], "label": subtotal["label"], "anchor": subtotal["anchor"]} if subtotal else {"value": None, "missing": True}),
                "taxes": [{"label": s["label"], "value": s["value"], "anchor": s["anchor"]} for s in summaries if s["kind"] == "tax" and s["anchor"]["page"] == tp],
                "charges": [{"label": s["label"], "value": s["value"], "anchor": s["anchor"]} for s in summaries if s["kind"] == "charge" and s["anchor"]["page"] == tp],
                "page_subtotals": [{"label": s["label"], "value": s["value"], "anchor": s["anchor"]} for s in summaries if s["kind"] == "page_subtotal"],
            },
            "reconciliation": rec,
        }
        for f in ("vendor", "invoice_number", "date", "currency", "total"):
            v = invoice["totals"]["total"] if f == "total" else invoice.get(f)
            if not v or v.get("value") is None:
                warnings.append({"code": "FIELD_MISSING", "field": f, "page": None, "bbox": None,
                                 "message": f"Invoice field '{f}' was not found in the document; left empty (not inferred)."})
    flags = [f for p in pages for f in p["flags"]]
    for p in pages:
        st = p["stats"]
        if st["illegible_words"] or st["uncertain_words"]:
            warnings.append({"code": "REVIEW_REGIONS", "page": p["page"], "bbox": None,
                             "message": f"Page {p['page']}: {st['uncertain_words']} uncertain and {st['illegible_words']} illegible word(s) flagged for review."})
    if any(f["type"] == "handwritten_annotation" for f in flags):
        warnings.append({"code": "HANDWRITING_PRESENT", "page": None, "bbox": None,
                         "message": "Handwritten annotations were found; they are transcribed separately and never merged into printed fields."})
    result = {
        "document_id": document_id,
        "filename": filename,
        "doc_type": doc_type,
        "title": _title(pages),
        "page_count": len(pages),
        "parties": parties,
        "key_values": [kv for kv in kvs if kv["key"]],
        "invoice": invoice,
        "tables": logical_tables(pages),
        "sections": sections(pages),
        "warnings": warnings,
        "flags": flags,
        "pages": pages,
    }
    return _jsonify(result)
