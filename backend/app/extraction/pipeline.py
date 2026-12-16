"""Document-level extraction orchestration.

extract_document(bytes, kind) -> (result dict, [rendered page images])

Per-page routing (logged in each page's `source` field so it is inspectable):
  text      : the PDF text layer is used directly (clean text, dense tables).
  ocr       : no usable text layer -> render at OCR_DPI, auto-rotate, consensus OCR.
  mixed     : text layer + large embedded image -> OCR words outside text-layer boxes.
The expensive OCR step is only invoked for `ocr`/`mixed` pages and is bounded by a
per-page timeout; OCR failures raise transient ExtractionErrors the job retries.
"""
from __future__ import annotations

import io
import logging
import time

from PIL import Image

from ..config import get_settings
from .fields import analyse_document
from .pages import assemble_page
from .sources import (ExtractionError, consensus_ocr, detect_rotation, image_coverage, load_image,
                      prepare_ocr_image, text_layer_words)

log = logging.getLogger(__name__)
PIPELINE_VERSION = "2026.12-1"
MIN_TEXT_CHARS = 25


def _ocr_page(img: Image.Image, page_no: int) -> tuple[list[dict], int, Image.Image]:
    s = get_settings()
    img = prepare_ocr_image(img)
    rot = detect_rotation(img, s.ocr_page_timeout_s)
    if rot:
        img = img.rotate(-rot, expand=True, fillcolor="white")
    words = consensus_ocr(img, s.secondary_ocr, s.ocr_page_timeout_s)
    return words, rot, img


def _open_pdf(data: bytes):
    import pdfplumber
    import pypdfium2 as pdfium
    try:
        pdoc = pdfium.PdfDocument(data)
        n = len(pdoc)
    except Exception as e:
        raise ExtractionError("unreadable_pdf", f"PDF could not be parsed ({e.__class__.__name__}: {str(e)[:120]}).") from e
    if n == 0:
        raise ExtractionError("empty_pdf", "PDF has no pages.")
    try:
        plumb = pdfplumber.open(io.BytesIO(data))
        _ = len(plumb.pages)
    except Exception as e:
        raise ExtractionError("unreadable_pdf", f"PDF text layer could not be read ({e.__class__.__name__}).") from e
    return pdoc, plumb, n


def extract_document(data: bytes, kind: str, document_id: str, filename: str) -> tuple[dict, list[Image.Image]]:
    s = get_settings()
    started = time.time()
    pages: list[dict] = []
    images: list[Image.Image] = []
    timings: list[dict] = []
    if kind == "pdf":
        pdoc, plumb, n = _open_pdf(data)
        if n > s.max_pdf_pages:
            raise ExtractionError("too_many_pages", f"PDF has {n} pages; the limit is {s.max_pdf_pages}.")
        for i in range(n):
            t0 = time.time()
            ppage = plumb.pages[i]
            W, H = float(ppage.width), float(ppage.height)
            try:
                words, nchars = text_layer_words(ppage)
            except Exception as e:  # damaged content stream on one page
                log.warning("text layer failed on page %s: %s", i + 1, e)
                words, nchars = [], 0
            try:
                render = pdoc[i].render(scale=s.render_dpi / 72.0).to_pil().convert("RGB")
            except Exception as e:
                raise ExtractionError("render_failed", f"Page {i + 1} could not be rendered.") from e
            cov = image_coverage(ppage)
            if nchars < MIN_TEXT_CHARS:
                ocr_src = pdoc[i].render(scale=s.ocr_dpi / 72.0).to_pil().convert("RGB")
                owords, rot, upright = _ocr_page(ocr_src, i + 1)
                page = assemble_page(i + 1, owords, float(upright.width), float(upright.height), "ocr", rot)
                if rot:
                    render = render.rotate(-rot, expand=True, fillcolor="white")
            elif cov > 0.25:
                ocr_src = pdoc[i].render(scale=s.ocr_dpi / 72.0).to_pil().convert("RGB")
                owords, rot, upright = _ocr_page(ocr_src, i + 1)
                sx, sy = W / upright.width, H / upright.height
                merged = list(words)
                for w in owords if rot == 0 else []:
                    sw = {**w, "x0": w["x0"] * sx, "x1": w["x1"] * sx, "y0": w["y0"] * sy, "y1": w["y1"] * sy}
                    cx, cy = (sw["x0"] + sw["x1"]) / 2, (sw["y0"] + sw["y1"]) / 2
                    if not any(t["x0"] - 1 <= cx <= t["x1"] + 1 and t["y0"] - 1 <= cy <= t["y1"] + 1 for t in words):
                        merged.append(sw)
                page = assemble_page(i + 1, merged, W, H, "mixed", 0)
            else:
                page = assemble_page(i + 1, words, W, H, "text", 0)
            page["image_coverage"] = round(cov, 3)
            pages.append(page)
            images.append(render)
            timings.append({"page": i + 1, "source": page["source"], "seconds": round(time.time() - t0, 2)})
    else:
        img = load_image(data)
        t0 = time.time()
        words, rot, upright = _ocr_page(img, 1)
        page = assemble_page(1, words, float(upright.width), float(upright.height), "ocr", rot)
        page["image_coverage"] = 1.0
        pages.append(page)
        view = upright.copy()
        view.thumbnail((1700, 2200))
        images.append(view)
        timings.append({"page": 1, "source": "ocr", "seconds": round(time.time() - t0, 2)})

    if not any(p["lines"] or p["tables"] for p in pages):
        raise ExtractionError("no_text", "No readable text was found in the document.")

    result = analyse_document(pages, document_id=document_id, filename=filename)
    result["pipeline_version"] = PIPELINE_VERSION
    result["processing"] = {"seconds": round(time.time() - started, 2), "pages": timings,
                            "secondary_ocr": s.secondary_ocr}
    return result, images
