"""Evidence-backed answering.

The answer is assembled only from evidence retrieved inside the caller's firm +
client workspace. Two strategies, chosen per sub-question:

* Party-role questions ("who supplied X", "who manufactured it", "GSTIN of the X
  supplier/manufacturer"): resolved from role-labelled party facts extracted from
  each document (seller / buyer / consignee / manufacturer / registrant). The
  relationship must be printed in a labelled field; a manufacturer's GSTIN is only
  reported if a document registers that same legal entity. Otherwise we say the
  documents do not establish it.
* Everything else: ranked clause/row retrieval, quote the best sentence, attach
  its section and neighbouring context, surface differing values (e.g. 14 vs 30
  days) together with any precedence language, and answer "Not found in the
  indexed documents" when the evidence does not cover the question.

An optional LLM (see llm.py) may rephrase the final answer from the same cited
evidence; it is never given the whole document and its citations are validated.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .. import db
from .search import Evidence, SYNONYMS, content_terms, idf_table, neighbours, score_text, search, stem, tokens

NOT_FOUND = "Not found in the indexed documents."
ANSWERER_VERSION = "extractive-2026.12-1"

WH_SPLIT = re.compile(r"(?:[?.!;]+\s*|,\s*(?:and\s+)?(?=(?:who|what|which|when|where|how|does|do|is|are|did|was)\b)|\s+and\s+(?=(?:who|what|which|when|where|how|does|do|is|are|did)\b))", re.I)
IMPERATIVE = re.compile(r"^\s*(cite|show|list|include|provide|give|return|explain)\b", re.I)
ROLE_WORDS = {
    "seller": r"\b(suppl(y|ied|ies|ier|iers)|seller|sold|sells|vendor|billed\s+from)\b",
    "manufacturer": r"\b(manufactur\w*|maker|made|produced)\b",
    "buyer": r"\b(bill(ed)?[\s-]+to|buyer|purchaser|billed\s+party)\b",
    "consignee": r"\b(ship(ped)?[\s-]+to|consignee)\b",
    "registrant": r"\b(registrant|registered\s+(holder|entity|person))\b",
}
ROLE_NOUN = {"seller": "supplier/seller", "manufacturer": "manufacturer", "buyer": "bill-to party",
             "consignee": "consignee", "registrant": "GST registrant"}
DOC_TYPE_WORDS = {
    "notice": ["notice"], "agreement": ["agreement", "contract"], "invoice": ["invoice", "bill"],
    "credit_note": ["credit"], "register": ["register"], "registration": ["registration", "certificate"],
    "receiving_log": ["receiving", "log", "packet"],
}
DURATION_RE = re.compile(r"\b(\d{1,3}|one|two|three|five|seven|ten|fourteen|fifteen|thirty|sixty|ninety)[\s-]*(calendar|business|working)?[\s-]*(day|week|month)s?\b", re.I)
# Question-framing words: used for retrieval but not required for answerability.
FRAMING = {"different", "differ", "differs", "state", "states", "supply", "supplies", "provide", "provides", "mention",
           "mentions", "specify", "specifies", "contain", "contains", "include", "includes", "apply", "applies", "exist",
           "establish", "listed", "set", "say", "says", "document", "documents"}
PRECEDENCE_RE = re.compile(r"\b(overrides?|takes?\s+precedence|supersed\w+|prevails?|applies\s+to\s+[\w\s-]+\s+only|does\s+not\s+(change|state|amend)|do\s+not\s+amend|is\s+not\s+itself|not\s+amendments?|expressly\s+approved)\b", re.I)
GENERIC_SUBJECT = set("our the a an stock goods items material materials product products supply supplies it".split())
NAME_NOISE = set("co company ltd limited pvt private llp inc corp corporation the and".split())


@dataclass
class Citation:
    n: int
    document_id: str
    filename: str
    page: int
    bbox: list | None
    quote: str
    section: str | None
    context: str | None = None
    kind: str = "clause"
    boxes: list = field(default_factory=list)
    label: str | None = None
    uncertain: bool = False

    def to_dict(self) -> dict:
        return {"n": self.n, "document_id": self.document_id, "filename": self.filename, "page": self.page,
                "bbox": self.bbox, "quote": self.quote, "section": self.section, "context": self.context,
                "kind": self.kind, "highlight_boxes": self.boxes, "label": self.label, "uncertain": self.uncertain,
                "link": f"/documents/{self.document_id}?page={self.page}" + (
                    "&hl=" + ",".join(str(x) for x in self.bbox) if self.bbox else "")}


class Composer:
    def __init__(self, workspace_id: str, firm_id: str, scope_doc: str | None):
        self.ws, self.firm, self.scope = workspace_id, firm_id, scope_doc
        self.citations: list[Citation] = []
        self.evidence: list[dict] = []
        self._docs = None
        self._facts = None

    # ------------------------------------------------------------------ data access (scoped)
    def docs(self) -> dict[str, dict]:
        if self._docs is None:
            sql = ("SELECT id, filename, doc_type, title FROM documents WHERE workspace_id=? AND firm_id=? AND status='ready'")
            params: list = [self.ws, self.firm]
            if self.scope:
                sql += " AND id=?"
                params.append(self.scope)
            self._docs = {r["id"]: dict(r) for r in db.q(sql, tuple(params))}
        return self._docs

    def facts(self) -> list[dict]:
        if self._facts is None:
            ids = list(self.docs())
            if not ids:
                self._facts = []
            else:
                rows = db.q("SELECT c.document_id, c.page_no, c.meta FROM chunks c WHERE c.kind='fact' AND c.workspace_id=? AND c.firm_id=? "
                            "AND c.document_id IN (%s)" % ",".join("?" * len(ids)), (self.ws, self.firm, *ids))
                out = []
                for r in rows:
                    m = json.loads(r["meta"])
                    if "party" in m:
                        out.append({"document_id": r["document_id"], **m["party"]})
                self._facts = out
        return self._facts

    def cite(self, document_id: str, page: int, bbox, quote: str, section: str | None = None, context: str | None = None,
             kind: str = "field", boxes: list | None = None, label: str | None = None, uncertain: bool = False) -> int:
        for c in self.citations:
            if c.document_id == document_id and c.page == page and c.quote == quote:
                return c.n
        d = self.docs().get(document_id) or {}
        c = Citation(len(self.citations) + 1, document_id, d.get("filename", "?"), page, bbox, quote, section, context, kind,
                     boxes or ([{"bbox": bbox, "page": page}] if bbox else []), label, uncertain)
        self.citations.append(c)
        return c.n

    def cite_evidence(self, ev: Evidence, label: str | None = None) -> int:
        n = self.cite(ev.document_id, ev.page, ev.bbox, ev.quote or ev.text, ev.section, ev.text, ev.kind, ev.quote_boxes, label,
                      bool(ev.meta.get("uncertain")))
        self.evidence.append({**ev.to_dict(), "citation": n,
                              "neighbours": [x["text"][:300] for x in neighbours(ev)] if ev.kind == "clause" else []})
        return n

    # ------------------------------------------------------------------ party questions
    def subject_docs(self, subject: str) -> list[tuple[str, Evidence]]:
        """Documents whose line items / text are about the subject, best first.
        A document qualifies by the share of its table rows that mention every subject
        term, relative to the best document, so an invoice of steel stock outranks an
        invoice that merely lists "steel-toe boots"."""
        terms = [stem(t) for t in content_terms(subject)]
        if not terms:
            return []
        evs, _ = search(subject, self.ws, self.firm, [self.scope] if self.scope else None, limit=400,
                        kinds=("table_row", "clause"))
        per: dict[str, dict] = {}
        for e in evs:
            ts = {stem(t) for t in tokens(e.text)}
            if not all(t in ts for t in terms):
                continue
            d = per.setdefault(e.document_id, {"rows": 0, "clauses": 0, "best": e})
            if e.kind == "table_row":
                d["rows"] += 1
                if d["best"].kind != "table_row":
                    d["best"] = e
            else:
                d["clauses"] += 1
        if not per:
            return []
        for doc_id, d in per.items():
            total = db.q1("SELECT COUNT(*) FROM chunks WHERE document_id=? AND kind='table_row'", (doc_id,))[0]
            d["share"] = d["rows"] / total if total and d["rows"] else min(0.3, 0.1 * d["clauses"])
        best = max(d["share"] for d in per.values())
        keep = [(k, d) for k, d in per.items() if d["share"] >= 0.5 * best]
        keep.sort(key=lambda kv: -kv[1]["share"])
        return [(k, d["best"]) for k, d in keep]

    def party_on(self, doc_id: str, role: str) -> dict | None:
        return next((f for f in self.facts() if f["document_id"] == doc_id and f["role"] == role), None)

    @staticmethod
    def same_entity(a: str, b: str) -> bool:
        ta = {t for t in tokens(a) if t not in NAME_NOISE}
        tb = {t for t in tokens(b) if t not in NAME_NOISE}
        if not ta or not tb:
            return False
        return len(ta & tb) / len(ta | tb) >= 0.75 or ta == tb

    def cite_party(self, f: dict, field_name: str) -> int | None:
        ev = next((e for e in f["evidence"] if e["field"] == field_name), None)
        if not ev:
            return None
        return self.cite(f["document_id"], ev["page"], ev["bbox"], ev["text"], f"Party: {ROLE_NOUN.get(f['role'], f['role'])}",
                         kind="field", label=f"{ROLE_NOUN.get(f['role'], f['role'])} {field_name}",
                         uncertain=bool(f.get("gstin_needs_review")) and field_name == "gstin")

    def answer_role(self, role: str, subjects: list[str]) -> tuple[str, bool]:
        lines, ok_all = [], True
        for subj in subjects:
            hits = self.subject_docs(subj)
            found = []
            for doc_id, ev in hits:
                f = self.party_on(doc_id, role)
                if f:
                    found.append((f, ev))
            if not found:
                ok_all = False
                if hits:
                    n = self.cite_evidence(hits[0][1], label=f"mentions {subj}")
                    lines.append(f"- **{subj}**: the documents that mention {subj} do not name a {ROLE_NOUN[role]} in a labelled field, so it is not established [{n}].")
                else:
                    lines.append(f"- **{subj}**: {NOT_FOUND} No ready document in this workspace lists {subj}.")
                continue
            names: dict[str, list[str]] = {}
            for f, ev in found:
                c1 = self.cite_party(f, "name")
                c2 = self.cite_evidence(ev, label=f"line mentioning {subj}")
                key = next((k for k in names if self.same_entity(k, f["name"])), f["name"])
                doc = self.docs()[f["document_id"]]
                refs = [x for x in (c1, c2) if x]
                names.setdefault(key, []).append(f"{doc['doc_type'] or 'document'} {doc['filename']} " + "".join(f"[{x}]" for x in refs))
            parts = [f"**{n}** ({'; '.join(v)})" for n, v in names.items()]
            lines.append(f"- **{subj}**: {ROLE_NOUN[role]} " + " and ".join(parts) + ".")
            # Corroborate a manufacturer with a registration that names the same entity.
            if role == "manufacturer":
                for n in names:
                    for reg in self.facts():
                        if reg["role"] == "registrant" and (self.same_entity(reg["name"], n) or any(self.same_entity(a, n) for a in reg.get("aliases", []))):
                            act = (reg.get("attributes") or {}).get("main activity")
                            c = self.cite_party(reg, "name")
                            lines.append(f"  - The registration record for {reg['name']} [{c}]" + (f" lists its main activity as “{act}”." if act else " names the same legal entity."))
        return "\n".join(lines), ok_all

    def answer_gstin(self, role: str | None, subjects: list[str], entity: str | None) -> tuple[str, bool]:
        targets: list[dict] = []
        if entity:
            targets = [f for f in self.facts() if self.same_entity(f["name"], entity) or any(self.same_entity(a, entity) for a in f.get("aliases", []))]
            label = entity
        else:
            role = role or "seller"
            for subj in subjects or [""]:
                if subj:
                    for doc_id, _ev in self.subject_docs(subj):
                        f = self.party_on(doc_id, role)
                        if f:
                            targets.append(f)
                else:
                    targets += [f for f in self.facts() if f["role"] == role]
            label = f"the {(' '.join(subjects) + ' ') if subjects else ''}{ROLE_NOUN[role]}"
        if not targets:
            return f"- GSTIN of {label}: {NOT_FOUND} No ready document identifies {label}.", False
        lines, ok = [], True
        seen: set[str] = set()
        for t in targets:
            name = t["name"]
            if any(self.same_entity(name, s) for s in seen):
                continue
            seen.add(name)
            c_name = self.cite_party(t, "name")
            # Look for the GSTIN of this same legal entity: own field first, then any document registering it.
            holders = [f for f in self.facts() if f.get("gstin") and (self.same_entity(f["name"], name) or any(self.same_entity(a, name) for a in f.get("aliases", [])))]
            holders.sort(key=lambda f: (f["role"] != "registrant", f["document_id"] != t["document_id"]))
            role_txt = ROLE_NOUN.get(t["role"], t["role"])
            if holders:
                h = holders[0]
                c = self.cite_party(h, "gstin")
                src = self.docs()[h["document_id"]]
                note = ""
                if h.get("gstin_resolved_by") == "format_check":
                    note = f" (OCR readings differed: {', '.join(h.get('gstin_candidates', []))}; the reading matching the GSTIN format was used and the field is flagged for review)"
                elif h.get("gstin_needs_review"):
                    note = " (flagged for review: OCR reading uncertain)"
                elif h.get("gstin_format_valid") is False:
                    note = " (note: printed value does not match the 15-character GSTIN format)"
                lines.append(f"- {role_txt} **{name}** [{c_name}]: GSTIN **{h['gstin']}**, printed as the {ROLE_NOUN.get(h['role'], h['role'])}'s GSTIN on {src['filename']} [{c}]{note}.")
            else:
                ok = False
                others = [f for f in self.facts() if f.get("gstin") and f["document_id"] == t["document_id"] and not self.same_entity(f["name"], name)]
                extra = ""
                if others:
                    o = others[0]
                    co = self.cite_party(o, "gstin")
                    extra = (f" The GSTIN printed on that document ({o['gstin']}) [{co}] belongs to the {ROLE_NOUN.get(o['role'], o['role'])} "
                             f"{o['name']}, not to {name}, so it is not used.")
                lines.append(f"- {role_txt} **{name}** [{c_name}]: the indexed documents do not establish a GSTIN for this entity.{extra}")
        return "\n".join(lines), ok

    # ------------------------------------------------------------------ generic retrieval
    def target_docs(self, q: str) -> list[str] | None:
        ql = q.lower()
        wanted = [dt for dt, words in DOC_TYPE_WORDS.items() if any(re.search(rf"\b{w}\b", ql) for w in words)]
        if not wanted or self.scope:
            return None
        ids = [d for d, v in self.docs().items() if v["doc_type"] in wanted]
        return ids or None

    def answer_generic(self, q: str) -> tuple[str, bool, bool]:
        scope = [self.scope] if self.scope else None
        targets = self.target_docs(q)
        evs, info = search(q, self.ws, self.firm, targets or scope, limit=8)
        if targets:
            # also look across the whole workspace so a better source is not hidden
            more, _ = search(q, self.ws, self.firm, scope, limit=8)
            seen = {e.chunk_id for e in evs}
            evs = sorted(evs + [e for e in more if e.chunk_id not in seen], key=lambda e: -e.score)[:10]
        terms = info.get("terms", [])
        if not evs:
            return f"{NOT_FOUND}", False, False
        best = evs[0]
        idf = info.get("idf", {})
        # Answerability: the best quote must cover most of the question's weighted terms,
        # including its most specific (highest-IDF) term or a synonym of it.
        check_terms = [t for t in terms if t not in FRAMING] or terms
        _qcov, matched = score_text(best.text, check_terms, idf)
        rare = sorted(check_terms, key=lambda t: -idf.get(t, 0))[:2]
        rare_hit = any(t in matched for t in rare)
        cov_check, _ = score_text(best.text, check_terms, idf)
        if min(1.0, cov_check) < 0.5 or not rare_hit:
            near = ", ".join(f"{e.filename} p.{e.page}" for e in evs[:2])
            return (f"{NOT_FOUND} The closest passages ({near}) do not address this question "
                    f"(matched terms: {', '.join(matched) or 'none'}; missing: {', '.join(t for t in check_terms if t not in matched)})."), False, False
        lines = []
        n = self.cite_evidence(best)
        sec = f" — {best.section}" if best.section else ""
        lines.append(f"> “{best.quote}” [{n}]")
        lines.append(f"Source: {best.filename}, page {best.page}{sec}.")
        if best.meta.get("uncertain"):
            lines.append("_Part of this passage was read with low OCR confidence; check the highlighted source._")
        # Related / conflicting evidence
        related = [e for e in evs[1:] if e.coverage >= 0.45 and e.chunk_id != best.chunk_id and not e.meta.get("boilerplate")]
        durations = {}
        for e in [best] + related:
            for m in DURATION_RE.finditer(e.quote if e is not best else best.quote):
                durations.setdefault(m.group(0).lower(), []).append(e)
        conflict = len(durations) > 1
        prec = [e for e in [best] + related[:5] if PRECEDENCE_RE.search(e.text)]
        shown = 0
        if conflict:
            lines.append("")
            lines.append("**Different values appear in the evidence — the distinction matters:**")
            for val, es in durations.items():
                e = es[0]
                k = self.cite_evidence(e)
                lines.append(f"- {val}: “{e.quote}” ({e.filename} p.{e.page}{' — ' + e.section if e.section else ''}) [{k}]")
                shown += 1
        precedence_lines = []
        for e in prec:
            for sent in re.split(r"(?<=[.;])\s+", e.text):
                if PRECEDENCE_RE.search(sent):
                    k = self.cite_evidence(e)
                    precedence_lines.append(f"- “{sent.strip()}” ({e.filename} p.{e.page}) [{k}]")
                    break
        if precedence_lines:
            lines.append("")
            lines.append("**Precedence / scope language in the sources:**")
            lines.extend(dict.fromkeys(precedence_lines))
        others = [e for e in related if e.document_id != best.document_id or e.page != best.page][:3 - min(shown, 2)]
        others = [e for e in others if not any(c.quote == e.quote for c in self.citations)]
        if others:
            lines.append("")
            lines.append("**Other relevant passages:**")
            for e in others[:2]:
                k = self.cite_evidence(e)
                lines.append(f"- “{e.quote[:300]}” ({e.filename} p.{e.page}) [{k}]")
        return "\n".join(lines), True, conflict


# ---------------------------------------------------------------------- question parsing

def split_questions(question: str) -> list[str]:
    parts = [p.strip(" ,;") for p in WH_SPLIT.split(question) if p and p.strip(" ,;")]
    parts = [re.sub(r"^(and|or|also|then)\s+", "", p, flags=re.I) for p in parts]
    return [p for p in parts if p and not IMPERATIVE.match(p)] or [question]


def detect_role(q: str) -> str | None:
    ql = q.lower()
    for role in ("manufacturer", "seller", "buyer", "consignee", "registrant"):
        if re.search(ROLE_WORDS[role], ql):
            return role
    return None


def extract_subjects(q: str, role: str | None) -> list[str]:
    s = q.lower()
    s = re.sub(r"\b(who|what|which|whose|is|are|was|were|the|our|did|does|do|listed|for|of|belongs?|to|gstin|gst|number|"
               r"registration|company|vendor|name|names|it|them|this|that)\b", " ", s)
    for pat in ROLE_WORDS.values():
        s = re.sub(pat, " ", s)
    s = re.sub(r"[^a-z0-9,\s-]", " ", s)
    chunks = re.split(r",|\band\b|&|/", s)
    out = []
    for c in chunks:
        words = [w for w in c.split() if w not in GENERIC_SUBJECT and len(w) > 1]
        if words:
            out.append(" ".join(words))
    return out


def is_party_question(q: str) -> bool:
    ql = q.lower()
    return bool(re.search(r"\bgstin\b|\bgst\s*(no|number|registration)\b", ql)) or (
        bool(re.search(r"^\s*(who|which|whose|name)\b", ql)) and detect_role(ql) is not None)


def answer_question(question: str, workspace_id: str, firm_id: str, scope_doc: str | None = None) -> dict:
    comp = Composer(workspace_id, firm_id, scope_doc)
    if not comp.docs():
        return {"answer": NOT_FOUND + " There are no ready documents in this workspace" + (" for the selected document." if scope_doc else "."),
                "status": "not_found", "citations": [], "evidence": [], "sub_answers": [], "mode": "extractive",
                "answerer": ANSWERER_VERSION}
    subs = split_questions(question)
    sections, statuses, conflict_any = [], [], False
    last_subjects: list[str] = []
    last_role_entity: dict[str, str] = {}
    for sq in subs:
        role = detect_role(sq)
        if is_party_question(sq):
            subjects = extract_subjects(sq, role)
            if re.search(r"\bgstin\b|\bgst\s*(no|number|registration)\b", sq, re.I):
                if not subjects:
                    subjects = last_subjects
                body, ok = comp.answer_gstin(role, subjects, None)
                head = f"**{sq.strip()}?**"
            else:
                if not subjects or re.search(r"\b(it|them|those|these)\b", sq, re.I):
                    subjects = subjects or last_subjects
                if not subjects:
                    body, ok, _c = comp.answer_generic(sq)
                else:
                    body, ok = comp.answer_role(role or "seller", subjects)
                    last_subjects = subjects
                head = f"**{sq.strip()}?**"
            sections.append(f"{head}\n{body}")
            statuses.append(ok)
        else:
            body, ok, conflict = comp.answer_generic(sq)
            conflict_any = conflict_any or conflict
            sections.append(f"**{sq.strip()}?**\n{body}" if len(subs) > 1 else body)
            statuses.append(ok)
    if all(statuses):
        status = "conflict" if conflict_any else "answered"
    elif any(statuses):
        status = "partial"
    else:
        status = "not_found"
    return {
        "answer": "\n\n".join(sections),
        "status": status,
        "citations": [c.to_dict() for c in comp.citations],
        "evidence": comp.evidence,
        "sub_questions": subs,
        "mode": "extractive",
        "answerer": ANSWERER_VERSION,
    }
