"""Word sources: the PDF text layer and OCR.

Each page becomes a list of word dicts in the coordinate space of the *upright*
page (PDF points for text-layer pages, pixels for OCR pages):

    {"text", "x0", "y0", "x1", "y1", "conf" (0..1), "status" (ok|uncertain|illegible),
     "kind" (printed|handwritten), "src" (text|ocr|ocr2), "bold", "alt"}

Routing per page (see IMPLEMENTATION_NOTES):
  * text layer present, little image area  -> text layer only (fast, exact)
  * no usable text layer                   -> render + consensus OCR
  * text layer + large embedded image      -> text layer + OCR of words not already
                                              covered by the text layer (mixed page)
"""
from __future__ import annotations

import io
import math
import re
import shutil
import os
import subprocess
import tempfile
import threading
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from ..config import get_settings


class ExtractionError(Exception):
    """Raised for failures in the extraction stage. `transient` decides retry."""

    def __init__(self, code: str, message: str, transient: bool = False):
        super().__init__(message)
        self.code = code
        self.message = message
        self.transient = transient


# --------------------------------------------------------------------------- text layer

def _char_angle(c: dict) -> float:
    a, b = c["matrix"][0], c["matrix"][1]
    return math.degrees(math.atan2(b, a))


def text_layer_words(page) -> tuple[list[dict], int]:
    """Words from a pdfplumber page. Skewed glyph runs (stamps, pen-style annotations
    added as text) are returned separately as `handwritten` kind lines."""
    chars = page.chars
    skewed = [c for c in chars if abs(_char_angle(c)) > 2.0]
    straight_page = page.filter(lambda o: o.get("object_type") != "char" or abs(_char_angle(o)) <= 2.0)
    words = []
    for w in straight_page.extract_words(x_tolerance=1.5, y_tolerance=2.5, keep_blank_chars=False,
                                         extra_attrs=["fontname", "size"]):
        txt = w["text"].strip()
        if not txt:
            continue
        words.append({
            "text": txt, "x0": w["x0"], "y0": w["top"], "x1": w["x1"], "y1": w["bottom"],
            "conf": 1.0, "status": "ok", "kind": "printed", "src": "text",
            "bold": "bold" in (w.get("fontname") or "").lower(), "size": w.get("size"),
        })
    words.extend(_skewed_runs(skewed))
    return words, len(chars)


def _skewed_runs(chars: list[dict]) -> list[dict]:
    """Group rotated glyphs into words along their own baseline."""
    if not chars:
        return []
    chars = sorted(chars, key=lambda c: (round(_char_angle(c)), c["x0"]))
    out: list[dict] = []
    cur: list[dict] = []

    def flush():
        if not cur:
            return
        txt = "".join(c["text"] for c in cur).strip()
        if txt:
            out.append({
                "text": txt, "x0": min(c["x0"] for c in cur), "y0": min(c["top"] for c in cur),
                "x1": max(c["x1"] for c in cur), "y1": max(c["bottom"] for c in cur),
                "conf": 1.0, "status": "ok", "kind": "handwritten", "src": "text", "bold": False,
                "size": cur[0].get("size"),
            })
        cur.clear()

    for c in chars:
        if cur:
            prev = cur[-1]
            gap = c["x0"] - prev["x1"]
            if c["text"].isspace() or gap > 0.25 * (c.get("size") or 10) or abs(_char_angle(c) - _char_angle(prev)) > 3:
                flush()
                if c["text"].isspace():
                    continue
        if not c["text"].isspace():
            cur.append(c)
    flush()
    return out


def image_coverage(page) -> float:
    area = float(page.width * page.height) or 1.0
    cov = 0.0
    for im in page.images:
        x0, x1 = max(0, im["x0"]), min(page.width, im["x1"])
        y0, y1 = max(0, im["top"]), min(page.height, im["bottom"])
        if x1 > x0 and y1 > y0:
            cov += (x1 - x0) * (y1 - y0)
    return min(1.0, cov / area)


# --------------------------------------------------------------------------- OCR

def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def _run_tesseract(img: Image.Image, args: list[str], timeout: int) -> str:
    if not tesseract_available():
        raise ExtractionError("ocr_unavailable", "OCR engine (tesseract) is not installed.", transient=False)
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "page.png"
        img.save(p)
        try:
            # One OpenMP thread per call: parallelism comes from the worker pool. Without this,
            # concurrent Tesseract processes oversubscribe the CPUs and slow down by 10x+.
            env = {**os.environ, "OMP_THREAD_LIMIT": "1"}
            r = subprocess.run(["tesseract", str(p), "stdout", *args], capture_output=True, timeout=timeout, env=env)
        except subprocess.TimeoutExpired as e:
            raise ExtractionError("ocr_timeout", f"OCR timed out after {timeout}s.", transient=True) from e
        if r.returncode != 0:
            raise ExtractionError("ocr_failed", r.stderr.decode(errors="replace")[-300:], transient=True)
        return r.stdout.decode(errors="replace")


def _tesseract_words(img: Image.Image, timeout: int, psm: int = 3) -> list[dict]:
    tsv = _run_tesseract(img, ["--psm", str(psm), "-c", "preserve_interword_spaces=1", "tsv"], timeout)
    words = []
    for line in tsv.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) < 12 or parts[0] != "5":
            continue
        txt = parts[11].strip()
        if not txt:
            continue
        x, y, w, h, conf = int(parts[6]), int(parts[7]), int(parts[8]), int(parts[9]), float(parts[10])
        words.append({"text": txt, "x0": x, "y0": y, "x1": x + w, "y1": y + h, "tconf": max(conf, 0) / 100.0})
    return words


def _orientation_score(img: Image.Image, timeout: int) -> float:
    small = img.copy()
    small.thumbnail((900, 900))
    ws = _tesseract_words(small, timeout, psm=3)
    return sum(w["tconf"] for w in ws if len(re.sub(r"\W", "", w["text"])) >= 3)


def detect_rotation(img: Image.Image, timeout: int) -> int:
    """Clockwise degrees to rotate so text is upright. Tesseract OSD first; if it is
    unsure, compare OCR confidence across the four orientations."""
    try:
        osd = _run_tesseract(img, ["--psm", "0"], timeout)
        rot = re.search(r"Rotate:\s*(\d+)", osd)
        conf = re.search(r"Orientation confidence:\s*([\d.]+)", osd)
        if rot and conf and float(conf.group(1)) >= 5.0:
            return int(rot.group(1)) % 360
    except ExtractionError as e:
        if e.code == "ocr_unavailable":
            raise
    best, best_score = 0, -1.0
    for deg in (0, 90, 180, 270):
        score = _orientation_score(img.rotate(-deg, expand=True), timeout)
        if score > best_score:
            best, best_score = deg, score
    return best


_rapid = None
_rapid_lock = threading.Lock()  # the secondary engine is shared and not re-entrant


def _rapid_engine():
    global _rapid
    if _rapid is None:
        try:
            from rapidocr_onnxruntime import RapidOCR  # optional second engine
            _rapid = RapidOCR()
        except Exception:
            _rapid = False
    return _rapid or None


def _rapid_lines(img: Image.Image) -> list[dict]:
    with _rapid_lock:
        eng = _rapid_engine()
        if eng is None:
            return []
        res, _ = eng(np.asarray(img.convert("RGB")))
    out = []
    for box, txt, score in res or []:
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        out.append({"text": str(txt), "x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys), "rconf": float(score)})
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", s.lower())


def _slice_for(word: dict, line: dict) -> str:
    """Approximate the part of a secondary-engine line under a word's x-range."""
    txt = line["text"]
    width = max(1.0, line["x1"] - line["x0"])
    a = int(max(0.0, (word["x0"] - line["x0"]) / width) * len(txt))
    b = int(math.ceil(min(1.0, (word["x1"] - line["x0"]) / width) * len(txt)))
    while a > 0 and txt[a - 1] != " ":
        a -= 1
    while b < len(txt) and txt[b] != " ":
        b += 1
    return txt[a:b].strip()


def _confusable(s: str) -> str:
    return s.replace("0", "o").replace("1", "l").replace("i", "l")


def _digit_token_in(wn: str, text: str) -> bool:
    """True if the alphanumeric token occurs in `text` (punctuation/spaces between
    characters allowed) and is not part of a longer number: '10' matches '10EA'
    but '4' does not match '47'."""
    if not wn:
        return True
    pat = r"\W*".join(re.escape(c) for c in wn)
    if wn[0].isdigit():
        pat = r"(?<!\d)" + pat
    if wn[-1].isdigit():
        pat = pat + r"(?![\d])"
    return re.search(pat, text.lower()) is not None


def _agrees(wn: str, ln: str) -> bool:
    """Exact agreement for anything containing digits (identifiers, amounts); for
    alphabetic words of 4+ letters, tolerate O/0 and l/1/I confusions and a small
    edit distance."""
    if not wn:
        return True
    if wn in ln:
        return True
    if re.search(r"\d", wn) and sum(c.isdigit() for c in wn) >= len(wn) / 3:
        return False
    if len(wn) >= 4:
        a, b = _confusable(wn), _confusable(ln)
        if a in b:
            return True
        sm = SequenceMatcher(None, a, b)
        m = sm.find_longest_match(0, len(a), 0, len(b))
        return m.size / len(a) >= 0.85 and not re.search(r"\d", wn)
    return False


def _ink_mask(img: Image.Image) -> tuple[np.ndarray, np.ndarray]:
    """Coloured-ink pixels (blue/red pen) vs all dark pixels. Used to tag handwriting."""
    hsv = np.asarray(img.convert("HSV")).astype(np.float32) / 255.0
    h, s, v = hsv[..., 0] * 360, hsv[..., 1], hsv[..., 2]
    dark = v < 0.75
    blue = (h > 195) & (h < 260)
    red = (h < 20) | (h > 330)
    ink = dark & (s > 0.18) & (v > 0.35) & (blue | red)
    return ink, dark, v


def consensus_ocr(img: Image.Image, use_secondary: bool, timeout: int) -> list[dict]:
    """Primary engine: Tesseract (word boxes + confidence). Secondary: RapidOCR
    (line boxes). A word is `ok` when both engines read it the same way (or the
    primary is highly confident and the secondary saw nothing there); otherwise it is
    `uncertain` (with the other reading in `alt`) or `illegible`. Nothing is silently
    corrected."""
    twords = _tesseract_words(img, timeout, psm=3)
    rlines = _rapid_lines(img) if use_secondary else []
    ink, dark, val = _ink_mask(img)
    out: list[dict] = []

    def covering_line(w: dict) -> dict | None:
        """Secondary-engine line under the word; prefer one that agrees with it
        (tilted scans make axis-aligned line boxes overlap)."""
        cx, cy = (w["x0"] + w["x1"]) / 2, (w["y0"] + w["y1"]) / 2
        cands = []
        for ln in rlines:
            pad = 0.25 * (ln["y1"] - ln["y0"])
            if ln["x0"] - pad <= cx <= ln["x1"] + pad and ln["y0"] - pad <= cy <= ln["y1"] + pad:
                cands.append(ln)
        if not cands:
            return None
        wn = _norm(w["text"])
        agreeing = [ln for ln in cands if _agrees(wn, _norm(ln["text"]))]
        pool = agreeing or cands
        return min(pool, key=lambda ln: abs((ln["y0"] + ln["y1"]) / 2 - cy) + 0.001 * (ln["x1"] - ln["x0"]))

    used_lines: set[int] = set()
    for w in twords:
        wn = _norm(w["text"])
        tconf = w["tconf"]
        ln = covering_line(w) if rlines else None
        status, conf, alt = "ok", tconf, None
        if ln is not None:
            used_lines.add(id(ln))
            has_digit = bool(re.search(r"\d", w["text"]))
            if has_digit:
                ok_match = "?" not in w["text"] and _digit_token_in(wn, ln["text"])
            else:
                ok_match = _agrees(wn, _norm(ln["text"]))
            if ok_match:
                conf = max(tconf, ln["rconf"])
                status = "ok" if (tconf >= 0.3 or ln["rconf"] >= 0.8) else "uncertain"
            else:
                alt = _slice_for(w, ln) or ln["text"]
                status = "uncertain" if max(tconf, ln["rconf"]) >= 0.3 else "illegible"
                conf = min(tconf, ln["rconf"])
        else:
            if not wn:
                status = "ok" if tconf >= 0.6 else "illegible"
            elif tconf >= (0.85 if rlines else 0.75):
                status = "ok"
            elif tconf >= 0.4:
                status = "uncertain"
            else:
                status = "illegible"
        out.append({**{k: w[k] for k in ("text", "x0", "y0", "x1", "y1")},
                    "conf": round(conf, 3), "status": status, "src": "ocr", "alt": alt, "bold": False})

    # Text the secondary engine found where the primary found nothing.
    for ln in rlines:
        if id(ln) in used_lines:
            continue
        overlap = any(not (w["x1"] < ln["x0"] or w["x0"] > ln["x1"] or w["y1"] < ln["y0"] or w["y0"] > ln["y1"]) for w in out)
        if overlap:
            continue
        toks = ln["text"].split()
        if not toks:
            continue
        total = sum(len(t) for t in toks) + len(toks) - 1
        x, width = ln["x0"], ln["x1"] - ln["x0"]
        for t in toks:
            tw = width * len(t) / max(1, total)
            status = "ok" if ln["rconf"] >= 0.85 else "uncertain" if ln["rconf"] >= 0.6 else "illegible"
            out.append({"text": t, "x0": x, "y0": ln["y0"], "x1": x + tw, "y1": ln["y1"],
                        "conf": round(ln["rconf"], 3), "status": status, "src": "ocr2", "alt": None, "bold": False})
            x += tw + width / max(1, total)

    # Tag handwriting by coloured-ink ratio inside each word box.
    for w in out:
        x0, y0, x1, y1 = (int(max(0, w["x0"])), int(max(0, w["y0"])), int(w["x1"]), int(w["y1"]))
        d = dark[y0:y1, x0:x1]
        n_dark = int(d.sum())
        n_ink = int(ink[y0:y1, x0:x1].sum())
        region = val[y0:y1, x0:x1]
        on_dark_background = region.size > 0 and float(np.median(region)) < 0.5  # inverted header bars
        w["kind"] = "handwritten" if (not on_dark_background and n_dark > 8 and n_ink / n_dark > 0.45) else "printed"
    return out


def load_image(data: bytes) -> Image.Image:
    s = get_settings()
    Image.MAX_IMAGE_PIXELS = s.max_image_pixels
    try:
        im = Image.open(io.BytesIO(data))
        im.load()
    except Image.DecompressionBombError as e:
        raise ExtractionError("image_too_large", "Image exceeds the pixel limit.") from e
    except Exception as e:
        raise ExtractionError("unreadable_image", f"Image could not be decoded: {e.__class__.__name__}.") from e
    im = ImageOps.exif_transpose(im)
    if im.mode not in ("RGB", "L"):
        bg = Image.new("RGB", im.size, "white")
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
    return im.convert("RGB")


def prepare_ocr_image(img: Image.Image, min_long_side: int = 1600, max_long_side: int = 3400) -> Image.Image:
    long_side = max(img.size)
    if long_side < min_long_side:
        f = min_long_side / long_side
        img = img.resize((int(img.width * f), int(img.height * f)), Image.LANCZOS)
    elif long_side > max_long_side:
        f = max_long_side / long_side
        img = img.resize((int(img.width * f), int(img.height * f)), Image.LANCZOS)
    return img
