"""Workspace-scoped lexical retrieval over evidence units.

1. Candidate generation: SQLite FTS5 (BM25, porter stemming) restricted in SQL to
   the caller's firm_id + workspace_id and to documents whose status is 'ready'
   (optionally one document). Staged chunks of processing documents are never
   visible.
2. Re-ranking in Python: IDF-weighted query coverage (with a small domain synonym
   table), phrase adjacency, heading match, and a penalty for boilerplate that
   repeats across a long document (so the specific clause beats the generic one).
3. Sentence selection: the best-matching sentence of each unit becomes the quote,
   the unit + its section path is the surrounding context.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field

from .. import db

STOP = set("""a an the of for to in on at by with from and or but if then than this that these those is are was were be been
being do does did done have has had having it its it's our ours we us you your their they them he she his her what which who whom
whose when where why how any all each other some such no nor not only own same so too very can will just should could would may
might must shall there here about above below into over under again further once also please tell show me give list find state
stated listed says say said whether does doing between per vs versus via""".split())

# Small, generic accounting/contract synonym table (query expansion, not answers).
SYNONYMS = {
    "deadline": ["within", "days", "due", "period", "interval", "limit"],
    "claim": ["remedy", "request", "dispute"],
    "supplier": ["seller", "vendor", "billed", "supplied"],
    "supplied": ["supplier", "seller", "vendor", "billed"],
    "manufacturer": ["manufactured", "manufacture", "maker"],
    "manufactured": ["manufacturer", "manufacture"],
    "gstin": ["gst", "registration"],
    "total": ["amount", "due"],
    "delayed": ["delay"],
    "delay": ["delayed"],
    "invoice": ["bill"],
    "bill": ["invoice"],
    "agreement": ["contract"],
    "contract": ["agreement"],
    "cancel": ["termination", "terminate"],
    "notice": ["notification"],
}


def stem(t: str) -> str:
    t = t.lower()
    for suf, rep in (("ies", "y"), ("ied", "y"), ("ing", ""), ("ed", ""), ("es", ""), ("s", "")):
        if t.endswith(suf) and len(t) - len(suf) >= 3:
            return t[: len(t) - len(suf)] + rep
    return t


def tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+(?:[.'][a-z0-9]+)*", text.lower())


def content_terms(question: str) -> list[str]:
    out = []
    for t in tokens(question):
        if t in STOP or len(t) < 2:
            continue
        if t not in out:
            out.append(t)
    return out


@dataclass
class Evidence:
    chunk_id: str
    document_id: str
    filename: str
    doc_type: str | None
    page: int
    kind: str
    section: str | None
    text: str
    context: str | None
    bbox: list | None
    meta: dict
    ordinal: int
    bm25: float
    score: float = 0.0
    coverage: float = 0.0
    matched: list[str] = field(default_factory=list)
    quote: str = ""
    quote_boxes: list = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "chunk_id": self.chunk_id, "document_id": self.document_id, "filename": self.filename,
            "doc_type": self.doc_type, "page": self.page, "kind": self.kind, "section": self.section,
            "text": self.text, "context": self.context, "bbox": self.bbox, "quote": self.quote,
            "quote_boxes": self.quote_boxes, "score": round(self.score, 4), "coverage": round(self.coverage, 3),
            "matched_terms": self.matched, "uncertain": bool(self.meta.get("uncertain")),
            "handwritten": bool(self.meta.get("handwritten")),
        }


def _fts_query(terms: list[str]) -> str:
    q = []
    for t in terms:
        clean = re.sub(r"[^a-z0-9]", "", t)
        if clean:
            q.append(f'"{clean}"')
    return " OR ".join(q)


def _scope_sql(workspace_id: str, firm_id: str, document_ids: list[str] | None) -> tuple[str, list]:
    sql = " AND c.workspace_id = ? AND c.firm_id = ? AND d.status = 'ready' AND d.workspace_id = c.workspace_id AND d.firm_id = c.firm_id"
    params: list = [workspace_id, firm_id]
    if document_ids:
        sql += " AND c.document_id IN (%s)" % ",".join("?" * len(document_ids))
        params += list(document_ids)
    return sql, params


def idf_table(terms: list[str], workspace_id: str, firm_id: str, document_ids: list[str] | None = None) -> dict[str, float]:
    scope, params = _scope_sql(workspace_id, firm_id, document_ids)
    total = db.q1("SELECT COUNT(*) FROM chunks c JOIN documents d ON d.id = c.document_id WHERE 1=1" + scope, tuple(params))[0] or 1
    out = {}
    for t in terms:
        clean = re.sub(r"[^a-z0-9]", "", t)
        if not clean:
            continue
        df = db.q1("SELECT COUNT(*) FROM chunks_fts f JOIN chunks c ON c.rowid = f.rowid JOIN documents d ON d.id = c.document_id "
                   "WHERE chunks_fts MATCH ?" + scope, (f'"{clean}"', *params))[0]
        out[t] = math.log(1 + (total - df + 0.5) / (df + 0.5))
    return out


def _split_sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.;])\s+(?=[A-Z0-9(\"'])", text)
    return [p.strip() for p in parts if p.strip()]


def _term_hits(stems: set[str], text_stems: set[str], term: str) -> float:
    if stem(term) in text_stems:
        return 1.0
    for syn in SYNONYMS.get(term, []):
        if stem(syn) in text_stems:
            return 0.7
    return 0.0


def score_text(text: str, terms: list[str], idf: dict[str, float]) -> tuple[float, list[str]]:
    ts = [stem(t) for t in tokens(text)]
    tset = set(ts)
    total = sum(idf.get(t, 0.5) for t in terms) or 1.0
    got, matched = 0.0, []
    for t in terms:
        h = _term_hits(set(), tset, t)
        if h:
            got += h * idf.get(t, 0.5)
            matched.append(t)
    cov = got / total
    # phrase adjacency bonus: consecutive query terms adjacent in the text
    bonus = 0.0
    seq = [stem(t) for t in terms]
    joined = " " + " ".join(ts) + " "
    for a, b in zip(seq, seq[1:]):
        if f" {a} {b} " in joined:
            bonus += 0.06
    return min(1.0, cov) + min(bonus, 0.18), matched


def search(question: str, workspace_id: str, firm_id: str, document_ids: list[str] | None = None,
           limit: int = 8, kinds: tuple[str, ...] | None = None, extra_terms: list[str] | None = None) -> tuple[list[Evidence], dict]:
    terms = content_terms(question) + [t for t in (extra_terms or []) if t not in content_terms(question)]
    if not terms:
        return [], {"terms": [], "idf": {}}
    expanded = list(terms)
    for t in terms:
        for s in SYNONYMS.get(t, []):
            if s not in expanded:
                expanded.append(s)
    scope, params = _scope_sql(workspace_id, firm_id, document_ids)
    kind_sql = ""
    if kinds:
        kind_sql = " AND c.kind IN (%s)" % ",".join("?" * len(kinds))
        params = params + list(kinds)
    rows = db.q(
        "SELECT c.id, c.document_id, c.page_no, c.kind, c.section, c.text, c.context, c.bbox, c.meta, c.ordinal, "
        "d.filename, d.doc_type, bm25(chunks_fts, 1.0, 0.35) AS bm FROM chunks_fts f "
        "JOIN chunks c ON c.rowid = f.rowid JOIN documents d ON d.id = c.document_id "
        "WHERE chunks_fts MATCH ?" + scope + kind_sql + " ORDER BY bm LIMIT ?",
        (_fts_query(expanded), *params, max(80, limit)),
    )
    idf = idf_table(terms, workspace_id, firm_id, document_ids)
    if not rows:
        return [], {"terms": terms, "idf": idf}
    best_bm = min(r["bm"] for r in rows) or -1.0
    out: list[Evidence] = []
    for r in rows:
        meta = json.loads(r["meta"] or "{}")
        ev = Evidence(chunk_id=r["id"], document_id=r["document_id"], filename=r["filename"], doc_type=r["doc_type"],
                      page=r["page_no"], kind=r["kind"], section=r["section"], text=r["text"], context=r["context"],
                      bbox=json.loads(r["bbox"] or "null"), meta=meta, ordinal=r["ordinal"], bm25=r["bm"])
        cov, matched = score_text(r["text"], terms, idf)
        sec_cov, _ = score_text(r["section"] or "", terms, idf)
        bm_norm = (r["bm"] / best_bm) if best_bm < 0 else 0.0
        score = 0.5 * cov + 0.3 * bm_norm + 0.15 * min(1.0, sec_cov)
        if meta.get("boilerplate"):
            score *= 0.5
        # best sentence (table rows and facts are quoted whole)
        best_s, best_sc = r["text"], -1.0
        sents = _split_sentences(r["text"]) if r["kind"] in ("clause", "annotation") else []
        windows = [(x, 1.0) for x in sents] + [(a + " " + b, 0.93) for a, b in zip(sents, sents[1:])]
        for sent, factor in windows:
            sc, _ = score_text(sent, terms, idf)
            sc *= factor
            if sc > best_sc + 1e-9:
                best_s, best_sc = sent, sc
        ev.score, ev.coverage, ev.matched = score, min(1.0, cov), matched
        ev.quote = best_s
        ev.quote_boxes = _boxes_for(best_s, meta)
        out.append(ev)
    out.sort(key=lambda e: e.score, reverse=True)
    return out[:limit], {"terms": terms, "expanded": expanded, "idf": {k: round(v, 3) for k, v in idf.items()}}


def _boxes_for(sentence: str, meta: dict) -> list[dict]:
    """Line boxes (page-normalised) covering the quoted sentence."""
    lines = meta.get("lines") or []
    sw = set(tokens(sentence))
    out = []
    for l in lines:
        lw = set(tokens(l.get("text") or ""))
        if lw and len(lw & sw) / len(lw) >= 0.5 and l.get("bbox"):
            out.append({"bbox": l["bbox"], "page": l.get("page"), "ref": l.get("id")})
    if not out and lines:
        out = [{"bbox": l["bbox"], "page": l.get("page"), "ref": l.get("id")} for l in lines if l.get("bbox")][:3]
    return out


def neighbours(chunk: Evidence, before: int = 1, after: int = 1) -> list[dict]:
    rows = db.q("SELECT kind, section, text, page_no, ordinal FROM chunks WHERE document_id=? AND ordinal BETWEEN ? AND ? "
                "AND ordinal != ? ORDER BY ordinal", (chunk.document_id, chunk.ordinal - before, chunk.ordinal + after, chunk.ordinal))
    return [dict(r) for r in rows]
