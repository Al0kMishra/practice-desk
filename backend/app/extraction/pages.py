"""Assemble one page: words -> lines, tables, reading-order blocks, transcription, flags."""
from __future__ import annotations

import statistics

from .layout import (STATUS_RANK, absorb_fragments, bbox_of, build_lines, detect_tables, group_rows, heading_level,
                     render_words, seg_display, seg_plain, seg_status, split_segments, xy_cut)


def _norm_bbox(b: list[float], W: float, H: float) -> list[float]:
    return [round(max(0.0, b[0] / W), 4), round(max(0.0, b[1] / H), 4),
            round(min(1.0, b[2] / W), 4), round(min(1.0, b[3] / H), 4)]


def _caps_label(text: str) -> bool:
    """Multi-word all-caps lines are printed labels/footers, not handwriting."""
    letters = [c for c in text if c.isalpha()]
    return len(text.split()) >= 3 and len(letters) >= 8 and sum(c.isupper() for c in letters) / len(letters) > 0.9


def _worst(words: list[dict]) -> str:
    return max((w["status"] for w in words), key=lambda s: STATUS_RANK[s]) if words else "ok"


def assemble_page(page_no: int, words: list[dict], W: float, H: float, source: str,
                  rotation: int = 0) -> dict:
    lines_words = build_lines(words)
    lines_segs = absorb_fragments([split_segments(lw) for lw in lines_words])
    tables = detect_tables(lines_segs)
    table_lines = set()
    for t in tables:
        table_lines.add(t["header_idx"])
        for r in t["rows"]:
            table_lines.update(r["line_idx"])

    elements = []
    for ti, t in enumerate(tables):
        segs = list(t["header"]) + [s for r in t["rows"] for c in r["cells"] if c for s in c]
        x0, y0, x1, y1 = bbox_of(segs)
        elements.append({"table": ti, "x0": x0, "y0": y0, "x1": x1, "y1": y1})
    for li, segs in enumerate(lines_segs):
        if li in table_lines:
            continue
        for s in segs:
            elements.append({"seg": s, "x0": s["x0"], "y0": s["y0"], "x1": s["x1"], "y1": s["y1"]})

    hs = [s["h"] for segs in lines_segs for s in segs]
    line_h = statistics.median(hs) if hs else 10.0
    sizes = [w.get("size") for w in words if w.get("size")]
    body_size = statistics.median(sizes) if sizes else None

    out_lines: list[dict] = []
    out_tables: list[dict] = []
    blocks: list[dict] = []
    flags: list[dict] = []
    transcription_parts: list[str] = []

    def add_flags(words_: list[dict], where: str, ref: str):
        run: list[dict] = []
        for w in words_ + [None]:
            if w is not None and w["status"] != "ok":
                run.append(w)
                continue
            if run:
                st = _worst(run)
                reading = " ".join(x["text"] for x in run)
                alts = [x["alt"] for x in run if x.get("alt")]
                flags.append({
                    "id": f"p{page_no}-f{len(flags) + 1}",
                    "page": page_no,
                    "type": st,  # uncertain | illegible
                    "bbox": _norm_bbox(bbox_of(run), W, H),
                    "reading": None if st == "illegible" else reading,
                    "alternatives": alts,
                    "handwritten": any(x.get("kind") == "handwritten" for x in run),
                    "location": where,
                    "ref": ref,
                    "reason": ("Text could not be read reliably; excluded from search and structured values."
                               if st == "illegible" else
                               "OCR engines disagree or confidence is low; value needs human review."),
                })
                run = []

    parts: list[list[dict]] = []
    for leaf in xy_cut(elements, line_h):
        cur: list[dict] = []
        for e in sorted(leaf, key=lambda e: e["y0"]):
            if "table" in e:
                if cur:
                    parts.append(cur)
                    cur = []
                parts.append([e])
            else:
                cur.append(e)
        if cur:
            parts.append(cur)

    for leaf in parts:
        if len(leaf) == 1 and "table" in leaf[0]:
            t = tables[leaf[0]["table"]]
            tid = f"p{page_no}-t{len(out_tables) + 1}"
            header = [seg_display(s) for s in t["header"]]
            rows_out = []
            for ri, r in enumerate(t["rows"]):
                rid = f"{tid}-r{ri + 1}"
                cells = []
                row_words = []
                for c in r["cells"]:
                    if not c:
                        cells.append(None)
                        continue
                    ws = [w for s in c for w in s["words"]]
                    row_words.extend(ws)
                    disp, plain = render_words(ws)
                    cells.append({"text": disp, "plain": plain, "status": _worst(ws),
                                  "bbox": _norm_bbox(bbox_of(ws), W, H)})
                    add_flags(ws, f"table {tid} row {ri + 1}", rid)
                rows_out.append({"id": rid, "cells": cells,
                                 "bbox": _norm_bbox(bbox_of(row_words), W, H) if row_words else None,
                                 "kind": "handwritten" if sum(w.get("kind") == "handwritten" for w in row_words) > len(row_words) / 2 else "printed"})
            tb = bbox_of(list(t["header"]) + [s for r in t["rows"] for c in r["cells"] if c for s in c])
            out_tables.append({"id": tid, "page": page_no, "header": header, "rows": rows_out,
                               "bbox": _norm_bbox(tb, W, H)})
            blocks.append({"type": "table", "table_id": tid})
            lines_txt = [" | ".join(header)] + [" | ".join((c["text"] if c else "") for c in r["cells"]) for r in rows_out]
            transcription_parts.append("\n".join(lines_txt))
            continue
        block_line_ids = []
        block_txt = []
        for row in group_rows([e for e in leaf if "seg" in e]):
            segs = [e["seg"] for e in row]
            ws = [w for s in segs for w in s["words"]]
            disp = " | ".join(seg_display(s) for s in segs)
            plain = " ".join(seg_plain(s) for s in segs)
            lid = f"p{page_no}-l{len(out_lines) + 1}"
            hw = sum(1 for w in ws if w.get("kind") == "handwritten")
            line = {
                "id": lid,
                "text": disp,
                "plain": plain,
                "segments": [seg_plain(s) for s in segs],
                "bbox": _norm_bbox(bbox_of(ws), W, H),
                "status": _worst(ws),
                "conf": round(min(w["conf"] for w in ws), 3),
                "kind": "handwritten" if hw > len(ws) / 2 and not _caps_label(plain) else "printed",
                "heading": heading_level(plain, ws, body_size) if len(segs) == 1 and _worst(ws) == "ok" else None,
                "word_boxes": [[*_norm_bbox([w["x0"], w["y0"], w["x1"], w["y1"]], W, H)] for w in ws],
            }
            add_flags(ws, f"line {lid}", lid)
            out_lines.append(line)
            block_line_ids.append(lid)
            block_txt.append(("✎ " if line["kind"] == "handwritten" else "") + disp)
        if block_line_ids:
            blocks.append({"type": "text", "line_ids": block_line_ids})
            transcription_parts.append("\n".join(block_txt))

    for ln in out_lines:
        if ln["kind"] == "handwritten":
            flags.append({
                "id": f"p{page_no}-f{len(flags) + 1}", "page": page_no, "type": "handwritten_annotation",
                "bbox": ln["bbox"], "reading": ln["plain"] or None,
                "alternatives": [], "handwritten": True, "location": f"line {ln['id']}", "ref": ln["id"],
                "reason": f"Handwritten/annotation text (reading status: {ln['status']}). Shown verbatim; not merged into printed fields.",
            })
    return {
        "page": page_no,
        "width": W,
        "height": H,
        "source": source,
        "rotation_applied": rotation,
        "lines": out_lines,
        "tables": out_tables,
        "blocks": blocks,
        "flags": flags,
        "transcription": "\n\n".join(transcription_parts),
        "stats": {
            "words": len(words),
            "uncertain_words": sum(1 for w in words if w["status"] == "uncertain"),
            "illegible_words": sum(1 for w in words if w["status"] == "illegible"),
        },
    }
