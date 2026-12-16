"""Run the extraction pipeline on local files and write JSON results (debug/eval helper).

usage: python scripts/extract_file.py OUT_DIR FILE [FILE...]
"""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.extraction.pipeline import extract_document  # noqa: E402
from app.extraction.sources import ExtractionError  # noqa: E402

out = Path(sys.argv[1])
out.mkdir(parents=True, exist_ok=True)
for f in sys.argv[2:]:
    p = Path(f)
    kind = "pdf" if p.suffix.lower() == ".pdf" else "image"
    t = time.time()
    try:
        res, imgs = extract_document(p.read_bytes(), kind, "doc_local", p.name)
        (out / (p.stem + ".json")).write_text(json.dumps(res, indent=1))
        inv = res.get("invoice") or {}
        print(f"{p.name}: {res['doc_type']} pages={res['page_count']} items={len(inv.get('line_items', []))} "
              f"rec={(inv.get('reconciliation') or {}).get('status')} flags={len(res['flags'])} "
              f"tables={[(t['header'][:3], t['row_count']) for t in res['tables']][:3]} {time.time()-t:.1f}s")
    except ExtractionError as e:
        print(f"{p.name}: FAILED {e.code}: {e.message}")
