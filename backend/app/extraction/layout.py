"""Layout analysis shared by text-layer and OCR pages.

words -> lines -> segments (column-separated runs) -> tables -> reading-order blocks.

* Tables are found first (a header-like line with >= 3 segments followed by rows whose
  segments fall into the header's column intervals). Wrapped cell text is merged into
  the row above. Tables are emitted row-wise so header/row/total relationships survive.
* Everything else is ordered with a table-aware recursive XY-cut: split into bands at
  large vertical gaps, then split a band into columns at an interior whitespace gap,
  unless the band is a label/amount list (kept row-wise so labels stay with values).
"""
from __future__ import annotations

import re
import statistics
from typing import Iterable

from .values import is_numeric_cell, parse_amount

STATUS_RANK = {"ok": 0, "uncertain": 1, "illegible": 2}
HEADING_NUM_RE = re.compile(r"^(?P<num>\d{1,2}(?:\.\d{1,2}){0,2})\.?\s+(?P<title>[A-Z][^.]{1,90})$")


def _h(w: dict) -> float:
    return max(1e-6, w["y1"] - w["y0"])


def bbox_of(items: Iterable[dict]) -> list[float]:
    items = list(items)
    return [min(i["x0"] for i in items), min(i["y0"] for i in items),
            max(i["x1"] for i in items), max(i["y1"] for i in items)]


# --------------------------------------------------------------------------- lines & segments

def build_lines(words: list[dict]) -> list[list[dict]]:
    """Group words into visual lines. Words are scanned left-to-right and attached to
    the line whose *rightmost* word overlaps them vertically, which follows slightly
    tilted baselines on scans instead of merging adjacent lines. Handwritten and
    printed words never share a line."""
    lines: list[dict] = []
    for w in sorted(words, key=lambda w: (w["x0"], w["y0"])):
        best, best_score = None, 0.0
        for ln in lines:
            last = ln["words"][-1]
            if last.get("kind") != w.get("kind"):
                continue
            if last["x1"] > w["x0"] + 0.5 * _h(w):
                continue
            ov = min(last["y1"], w["y1"]) - max(last["y0"], w["y0"])
            ratio = ov / min(_h(w), _h(last))
            if ratio < 0.5:
                continue
            score = ratio - 0.001 * (w["x0"] - last["x1"]) / _h(w)
            if score > best_score:
                best, best_score = ln, score
        if best is None:
            lines.append({"words": [w]})
        else:
            best["words"].append(w)
    # Merge line fragments that sit on the same row (e.g. separate table columns).
    rows: list[list[dict]] = []
    for ln in sorted(lines, key=lambda l: statistics.median([(w["y0"] + w["y1"]) / 2 for w in l["words"]])):
        ws = ln["words"]
        y0 = statistics.median([w["y0"] for w in ws])
        y1 = statistics.median([w["y1"] for w in ws])
        placed = False
        for r in rows[-6:]:
            if r[0].get("kind") != ws[0].get("kind"):
                continue
            ry0 = statistics.median([w["y0"] for w in r])
            ry1 = statistics.median([w["y1"] for w in r])
            ov = min(ry1, y1) - max(ry0, y0)
            if ov / max(1e-6, min(y1 - y0, ry1 - ry0)) >= 0.6:
                xs_r = [(w["x0"], w["x1"]) for w in r]
                if not any(a < w["x1"] and w["x0"] < b for a, b in xs_r for w in ws):
                    r.extend(ws)
                    placed = True
                    break
        if not placed:
            rows.append(list(ws))
    rows.sort(key=lambda r: statistics.median([(w["y0"] + w["y1"]) / 2 for w in r]))
    return [sorted(r, key=lambda w: w["x0"]) for r in rows]


def split_segments(line_words: list[dict]) -> list[dict]:
    hs = [_h(w) for w in line_words]
    h = statistics.median(hs) if hs else 10
    segs: list[list[dict]] = []
    for w in line_words:
        if segs and w["x0"] - segs[-1][-1]["x1"] <= 0.9 * h:
            segs[-1].append(w)
        else:
            segs.append([w])
    out = []
    for s in segs:
        x0, y0, x1, y1 = bbox_of(s)
        out.append({"words": s, "x0": x0, "y0": y0, "x1": x1, "y1": y1,
                    "text": " ".join(w["text"] for w in s), "h": h})
    return out


def absorb_fragments(lines_segs: list[list[dict]]) -> list[list[dict]]:
    """Merge a lone OCR fragment into the neighbouring row it vertically overlaps
    (broken recognition of one cell otherwise splits a table row in two)."""
    out: list[list[dict]] = []
    i = 0
    while i < len(lines_segs):
        ls = lines_segs[i]
        if len(ls) == 1 and ls[0]["words"][0].get("src") != "text":
            f = ls[0]
            fh = max(1e-6, f["y1"] - f["y0"])
            for nb in ([lines_segs[i + 1]] if i + 1 < len(lines_segs) else []) + ([out[-1]] if out else []):
                if len(nb) < 3:
                    continue
                ny0 = statistics.median([s["y0"] for s in nb])
                ny1 = statistics.median([s["y1"] for s in nb])
                if (min(ny1, f["y1"]) - max(ny0, f["y0"])) / min(fh, ny1 - ny0) >= 0.5:
                    nb.append(f)
                    nb.sort(key=lambda s: s["x0"])
                    break
            else:
                out.append(ls)
            i += 1
            continue
        out.append(ls)
        i += 1
    return out


def render_words(words: list[dict]) -> tuple[str, str]:
    """(display text with review markers, plain searchable text)."""
    parts, plain = [], []
    i = 0
    while i < len(words):
        w = words[i]
        if w["status"] == "ok":
            parts.append(w["text"])
            plain.append(w["text"])
            i += 1
            continue
        j = i
        run = []
        while j < len(words) and words[j]["status"] != "ok":
            run.append(words[j])
            j += 1
        if all(x["status"] == "illegible" for x in run):
            parts.append("[illegible]")
        else:
            reading = " ".join(x["text"] for x in run if x["status"] != "illegible")
            alts = []
            for x in run:
                if x.get("alt") and x["alt"] not in alts and x["alt"] != x["text"]:
                    alts.append(x["alt"])
            alt = " ".join(alts)
            parts.append(f"[unclear: {reading}" + (f" | alt: {alt}" if alt and alt != reading else "") + "]")
            plain.append(reading)
        i = j
    return " ".join(parts), " ".join(plain)


def seg_display(seg: dict) -> str:
    return render_words(seg["words"])[0]


def seg_plain(seg: dict) -> str:
    return render_words(seg["words"])[1]


def seg_status(seg: dict) -> str:
    return max((w["status"] for w in seg["words"]), key=lambda s: STATUS_RANK[s])


# --------------------------------------------------------------------------- tables

def _is_header_like(segs: list[dict]) -> bool:
    if len(segs) < 3:
        return False
    numeric = sum(1 for s in segs if is_numeric_cell(s["text"]) or re.fullmatch(r"[\d,./%\-]+", s["text"]))
    alpha = sum(1 for s in segs if re.search(r"[A-Za-z#]", s["text"]))
    long_cells = sum(1 for s in segs if len(s["text"]) > 40)
    return numeric <= 1 and alpha >= len(segs) - 1 and long_cells == 0


def _assign(segs: list[dict], bounds: list[float]) -> dict[int, list[dict]]:
    cols: dict[int, list[dict]] = {}
    for s in segs:
        c = (s["x0"] + s["x1"]) / 2
        idx = 0
        while idx < len(bounds) and c > bounds[idx]:
            idx += 1
        cols.setdefault(idx, []).append(s)
    return cols


def detect_tables(lines_segs: list[list[dict]]) -> list[dict]:
    """Return tables as {"header_idx", "row_line_idx": [[line idx...]], "columns", "rows"}."""
    tables = []
    used: set[int] = set()
    i = 0
    n = len(lines_segs)
    while i < n:
        segs = lines_segs[i]
        if i in used or not _is_header_like(segs):
            i += 1
            continue
        header = segs
        bounds = [(header[k]["x1"] + header[k + 1]["x0"]) / 2 for k in range(len(header) - 1)]
        ncols = len(header)
        rows: list[dict] = []
        line_h = statistics.median(s["h"] for s in header)
        last_y1 = max(s["y1"] for s in header)
        pitches: list[float] = []
        j = i + 1
        while j < n:
            ls = lines_segs[j]
            y0 = min(s["y0"] for s in ls)
            gap = y0 - last_y1
            max_gap = (2.2 * statistics.median(pitches)) if len(pitches) >= 2 else 4.0 * line_h
            if gap > max(max_gap, 1.5 * line_h):
                break
            cols = _assign(ls, bounds)
            numeric_cells = sum(1 for s in ls if is_numeric_cell(s["text"]))
            numeric_rows = sum(1 for r in rows if r["numeric"])
            if rows and numeric_cells == 0 and len(ls) >= 2 and numeric_rows >= 0.8 * len(rows) \
                    and len(cols) < 0.6 * ncols:
                break  # a new non-numeric band (e.g. a summary header) ends a numeric table
            if len(cols) >= max(2, round(0.4 * ncols)) and len(ls) >= 2:
                cells = [None] * ncols
                for ci, ss in cols.items():
                    cells[ci] = ss
                if rows:
                    pitches.append(y0 - rows[-1]["y0"])
                rows.append({"cells": cells, "line_idx": [j], "y0": y0, "y1": max(s["y1"] for s in ls),
                             "numeric": numeric_cells > 0})
                last_y1 = rows[-1]["y1"]
                j += 1
                # a lone fragment just below that fills exactly an empty column of this row
                if j < n and len(lines_segs[j]) == 1:
                    frag = lines_segs[j][0]
                    fc = next(iter(_assign([frag], bounds)))
                    if cells[fc] is None and frag["y0"] - rows[-1]["y1"] < 0.8 * line_h:
                        cells[fc] = [frag]
                        rows[-1]["line_idx"].append(j)
                        rows[-1]["y1"] = max(rows[-1]["y1"], frag["y1"])
                        last_y1 = rows[-1]["y1"]
                        j += 1
                continue
            # wrapped text continuing a cell of the previous row
            if rows and len(ls) == 1 and numeric_cells == 0 and gap < 0.9 * line_h:
                ci = next(iter(cols))
                prev = rows[-1]
                if prev["cells"][ci] is not None and not is_numeric_cell(prev["cells"][ci][0]["text"]):
                    prev["cells"][ci] = prev["cells"][ci] + ls
                    prev["line_idx"].append(j)
                    prev["y1"] = max(prev["y1"], ls[0]["y1"])
                    last_y1 = prev["y1"]
                    j += 1
                    continue
            break
        if len(rows) >= 2:
            tables.append({"header_idx": i, "header": header, "rows": rows, "bounds": bounds})
            used.add(i)
            for r in rows:
                used.update(r["line_idx"])
            i = j
        else:
            i += 1
    return tables


# --------------------------------------------------------------------------- reading order

def _is_amount_list(groups_left: list[dict], groups_right: list[dict]) -> bool:
    if not groups_right:
        return False
    amounts = sum(1 for s in groups_right if "seg" in s and parse_amount(s["seg"]["text"]) is not None)
    return amounts >= max(1, 0.6 * len(groups_right))


def _bands(elems: list[dict], gap: float) -> list[list[dict]]:
    elems = sorted(elems, key=lambda e: e["y0"])
    bands, cur, cur_y1 = [], [], None
    for e in elems:
        if cur and e["y0"] - cur_y1 > gap:
            bands.append(cur)
            cur, cur_y1 = [], None
        cur.append(e)
        cur_y1 = e["y1"] if cur_y1 is None else max(cur_y1, e["y1"])
    if cur:
        bands.append(cur)
    return bands


def _columns(elems: list[dict], gap: float) -> list[list[dict]]:
    elems = sorted(elems, key=lambda e: e["x0"])
    cols, cur, cur_x1 = [], [], None
    for e in elems:
        if cur and e["x0"] - cur_x1 > gap:
            cols.append(cur)
            cur, cur_x1 = [], None
        cur.append(e)
        cur_x1 = e["x1"] if cur_x1 is None else max(cur_x1, e["x1"])
    if cur:
        cols.append(cur)
    return cols


def xy_cut(elems: list[dict], line_h: float, depth: int = 0) -> list[list[dict]]:
    """Return leaf groups of elements in reading order."""
    if len(elems) <= 1 or depth > 30:
        return [elems] if elems else []
    bands = _bands(elems, 1.2 * line_h)
    if len(bands) > 1:
        out = []
        for b in bands:
            out.extend(xy_cut(b, line_h, depth + 1))
        return out
    if any(e.get("table") for e in elems):
        return [elems]
    cols = _columns(elems, 1.5 * line_h)
    if len(cols) > 1:
        if len(cols) == 2 and _is_amount_list(cols[0], cols[1]):
            return [elems]
        out = []
        for c in cols:
            out.extend(xy_cut(c, line_h, depth + 1))
        return out
    return [elems]


def group_rows(elems: list[dict]) -> list[list[dict]]:
    """Group elements of a leaf into visual rows (left-to-right)."""
    rows: list[list[dict]] = []
    for e in sorted(elems, key=lambda e: ((e["y0"] + e["y1"]) / 2, e["x0"])):
        cy = (e["y0"] + e["y1"]) / 2
        if rows:
            r = rows[-1]
            ry0 = min(x["y0"] for x in r)
            ry1 = max(x["y1"] for x in r)
            if ry0 <= cy <= ry1:
                r.append(e)
                continue
        rows.append([e])
    return [sorted(r, key=lambda e: e["x0"]) for r in rows]


def heading_level(text: str, words: list[dict], body_size: float | None) -> int | None:
    t = text.strip()
    if len(t) > 100 or len(t) < 2:
        return None
    m = HEADING_NUM_RE.match(t)
    if m and not t.endswith((".", ",", ";")):
        return 1 + m.group("num").count(".")
    bold = all(w.get("bold") for w in words)
    size = statistics.median([w.get("size") or 0 for w in words]) if words else 0
    if body_size and size and size >= 1.35 * body_size and len(t.split()) <= 12:
        return 0
    if bold and len(t.split()) <= 10 and not t.endswith("."):
        return 2
    return None
