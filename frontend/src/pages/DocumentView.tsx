import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { api, fmtTime, type Doc } from "../api";
import { Layout } from "../components/Layout";
import { PageViewer, type Overlay } from "../components/PageViewer";
import { Badge, ErrorNote, StatusPill } from "../components/bits";

interface Anchor { page: number; bbox: number[] | null; ref?: string; text?: string }
interface DocMeta extends Doc { firm_name: string; workspace_name: string; workspace_id: string; pages: { page_no: number }[] }
interface Val { value: string | null; missing?: boolean; needs_review?: boolean; candidates?: string[]; anchor?: Anchor; raw?: string; label?: string; method?: string; resolved_by?: string }
type Extraction = any;

const TABS = ["Summary", "Line items", "Tables", "Transcription", "Flags", "Activity"] as const;

export function DocumentView() {
  const { docId = "" } = useParams();
  const [sp, setSp] = useSearchParams();
  const page = Math.max(1, Number(sp.get("page") || 1));
  const hl = (sp.get("hl") || "").split(",").map(Number).filter((n) => !Number.isNaN(n));
  const [meta, setMeta] = useState<DocMeta | null>(null);
  const [ex, setEx] = useState<Extraction | null>(null);
  const [events, setEvents] = useState<{ at: number; event: string; detail: string | null }[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [tab, setTab] = useState<(typeof TABS)[number]>("Summary");
  const [showFlags, setShowFlags] = useState(true);

  const load = useCallback(async () => {
    try {
      const m = await api.get<DocMeta>(`/api/documents/${docId}`);
      setMeta(m);
      api.get<typeof events>(`/api/documents/${docId}/events`).then(setEvents).catch(() => {});
      if (m.page_count) api.get<Extraction>(`/api/documents/${docId}/extraction`).then(setEx).catch(() => setEx(null));
    } catch (x) {
      setErr((x as Error).message);
    }
  }, [docId]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    if (!meta || !["queued", "processing", "retrying"].includes(meta.status)) return;
    const t = setInterval(load, 2000);
    return () => clearInterval(t);
  }, [meta, load]);

  const goto = useCallback((a: Anchor | undefined | null) => {
    if (!a) return;
    const next: Record<string, string> = { page: String(a.page) };
    if (a.bbox) next.hl = a.bbox.map((n) => n.toFixed(4)).join(",");
    setSp(next);
    document.querySelector(".viewer")?.scrollIntoView({ behavior: "smooth", block: "nearest" });
  }, [setSp]);

  const overlays = useMemo<Overlay[]>(() => {
    const out: Overlay[] = [];
    if (ex && showFlags) {
      for (const f of ex.flags ?? []) {
        if (f.page !== page || !f.bbox) continue;
        out.push({ bbox: f.bbox, tone: f.type === "handwritten_annotation" ? "hand" : "flag",
          label: `${f.type}: ${f.reading ?? ""}${f.alternatives?.length ? ` (alt: ${f.alternatives.join(", ")})` : ""}` });
      }
    }
    if (hl.length === 4) out.push({ bbox: hl, tone: "hl", label: "Cited region" });
    return out;
  }, [ex, page, hl.join(","), showFlags]); // eslint-disable-line react-hooks/exhaustive-deps

  if (err) return <Layout><ErrorNote error={err} /></Layout>;
  if (!meta) return <Layout><div className="loading">Loading…</div></Layout>;
  const pageCount = meta.page_count ?? 0;
  return (
    <Layout context={{ firm: meta.firm_name, client: meta.workspace_name, doc: meta.filename }}>
      <div className="page-head">
        <div>
          <div className="eyebrow"><Link to={`/w/${meta.workspace_id}/documents`}>← {meta.workspace_name} documents</Link></div>
          <h1 className="doc-title">{meta.filename}</h1>
          <div className="row-gap">
            <StatusPill doc={meta} />
            {meta.doc_type && <Badge tone="neutral">{meta.doc_type.replace("_", " ")}</Badge>}
            {pageCount > 0 && <span className="muted small">{pageCount} page(s)</span>}
            {ex?.processing && <span className="muted small">extracted in {ex.processing.seconds ?? "?"}s · pipeline {ex.pipeline_version}</span>}
          </div>
        </div>
        <div className="row-gap">
          {ex && <a className="btn" href={`/api/documents/${docId}/extraction?download=1`}>Download JSON</a>}
          <a className="btn ghost" href={`/api/documents/${docId}/original`}>Original file</a>
        </div>
      </div>
      {meta.status === "failed" && <div className="alert error">Failed during {meta.failed_stage ?? "processing"}: {meta.error_code} — {meta.error_message}</div>}
      <div className="doc-layout">
        <section className="doc-left">
          {pageCount > 0 ? (
            <>
              <div className="pager">
                <button className="btn ghost small" disabled={page <= 1} onClick={() => setSp({ page: String(page - 1) })}>‹ Prev</button>
                <span>Page {page} of {pageCount}</span>
                <button className="btn ghost small" disabled={page >= pageCount} onClick={() => setSp({ page: String(page + 1) })}>Next ›</button>
                <label className="check small"><input type="checkbox" checked={showFlags} onChange={(e) => setShowFlags(e.target.checked)} /> Show review flags</label>
              </div>
              <PageViewer key={`${docId}-${page}`} src={`/api/documents/${docId}/pages/${page}/image`} overlays={overlays} alt={`${meta.filename} page ${page}`} />
              <div className="legend small muted">
                <span><i className="sw sw-hl" /> cited region</span><span><i className="sw sw-flag" /> uncertain / illegible</span><span><i className="sw sw-hand" /> handwritten annotation</span>
              </div>
            </>
          ) : <div className="card muted">Page images appear once extraction finishes.</div>}
        </section>
        <section className="doc-right">
          <div className="tabs">
            {TABS.map((t) => <button key={t} className={"tab" + (tab === t ? " active" : "")} onClick={() => setTab(t)}>{t}
              {t === "Flags" && ex ? ` (${ex.flags?.length ?? 0})` : ""}</button>)}
          </div>
          <div className="tab-body">
            {tab === "Activity" ? <Activity events={events} /> : !ex ? <div className="muted">Extraction is not available yet.</div> : (
              <>
                {tab === "Summary" && <Summary ex={ex} goto={goto} />}
                {tab === "Line items" && <LineItems ex={ex} goto={goto} />}
                {tab === "Tables" && <Tables ex={ex} goto={goto} />}
                {tab === "Transcription" && <Transcription ex={ex} page={page} />}
                {tab === "Flags" && <Flags ex={ex} goto={goto} />}
              </>
            )}
          </div>
        </section>
      </div>
    </Layout>
  );
}

function Src({ a, goto }: { a?: Anchor | null; goto: (a: Anchor) => void }) {
  if (!a) return null;
  return <button className="src-link" onClick={() => goto(a)} title={a.text}>p.{a.page}</button>;
}

function V({ v, goto }: { v?: Val | null; goto: (a: Anchor) => void }) {
  if (!v) return <span className="muted">—</span>;
  if (v.value === null || v.value === undefined) {
    return <span>{v.needs_review ? <Badge tone="warn" title={(v.candidates ?? []).join(" / ")}>needs review{v.candidates?.length ? `: ${v.candidates.join(" / ")}` : ""}</Badge> : <span className="muted">missing</span>} <Src a={v.anchor} goto={goto} /></span>;
  }
  return (
    <span>
      {v.value}
      {v.resolved_by && <Badge tone="warn" title="Chosen as the only format-valid OCR reading; please verify">{v.resolved_by.replace("_", " ")}</Badge>}
      {v.needs_review && <Badge tone="warn">needs review</Badge>} <Src a={v.anchor} goto={goto} />
    </span>
  );
}

function Summary({ ex, goto }: { ex: Extraction; goto: (a: Anchor) => void }) {
  const inv = ex.invoice;
  return (
    <div className="stack">
      {ex.warnings?.length > 0 && (
        <div className="stack">
          {ex.warnings.map((w: any, i: number) => (
            <div key={i} className={"alert " + (w.code === "TOTAL_MISMATCH" ? "error" : "warn")}>
              <strong>{w.code.replace(/_/g, " ").toLowerCase()}</strong>: {w.message} {w.bbox && <Src a={w} goto={goto} />}
            </div>
          ))}
        </div>
      )}
      <div className="kv-grid">
        <div>Type</div><div>{ex.doc_type}</div>
        {ex.title && (<><div>Title</div><div>{ex.title}</div></>)}
        {inv && (
          <>
            <div>Vendor</div><div><V v={inv.vendor} goto={goto} /></div>
            <div>Vendor GSTIN</div><div><V v={inv.vendor_gstin} goto={goto} /></div>
            <div>Document no.</div><div><V v={inv.invoice_number} goto={goto} /></div>
            <div>Date</div><div><V v={inv.date} goto={goto} /></div>
            <div>Currency</div><div><V v={inv.currency} goto={goto} /></div>
            <div>Bill to</div><div><V v={inv.bill_to} goto={goto} /></div>
            {inv.referenced_document && (<><div>{inv.referenced_document.label ?? "Reference"}</div><div><V v={inv.referenced_document} goto={goto} /></div></>)}
          </>
        )}
      </div>
      {inv?.totals && (
        <div>
          <h3>Totals as printed</h3>
          <table className="table compact">
            <tbody>
              {inv.totals.page_subtotals?.map((t: any, i: number) => <tr key={`ps${i}`}><td>{t.label}</td><td className="num">{t.value}</td><td><Src a={t.anchor} goto={goto} /></td></tr>)}
              {inv.totals.subtotal && <tr><td>{inv.totals.subtotal.label ?? "Subtotal"}</td><td className="num">{inv.totals.subtotal.value}</td><td><Src a={inv.totals.subtotal.anchor} goto={goto} /></td></tr>}
              {inv.totals.taxes?.map((t: any, i: number) => <tr key={`t${i}`}><td>{t.label}</td><td className="num">{t.value}</td><td><Src a={t.anchor} goto={goto} /></td></tr>)}
              {inv.totals.charges?.map((t: any, i: number) => <tr key={`c${i}`}><td>{t.label}</td><td className="num">{t.value}</td><td><Src a={t.anchor} goto={goto} /></td></tr>)}
              {inv.totals.total && <tr className="strong"><td>{inv.totals.total.label ?? "Total"}</td><td className="num">{inv.totals.total.value}</td><td><Src a={inv.totals.total.anchor} goto={goto} /></td></tr>}
            </tbody>
          </table>
        </div>
      )}
      {inv?.reconciliation && (
        <div>
          <h3>Reconciliation <Badge tone={inv.reconciliation.status === "match" ? "ok" : inv.reconciliation.status === "mismatch" ? "bad" : "warn"}>{inv.reconciliation.status}</Badge></h3>
          <p className="muted small">Arithmetic is checked, never corrected: mismatches are reported with the printed and computed values.</p>
          <table className="table compact">
            <thead><tr><th>Check</th><th className="num">Printed</th><th className="num">Computed</th><th className="num">Diff</th><th /></tr></thead>
            <tbody>
              {inv.reconciliation.checks?.map((c: any, i: number) => (
                <tr key={i} className={c.status === "mismatch" ? "row-bad" : ""}>
                  <td>{c.check}</td><td className="num">{c.displayed}</td><td className="num">{c.computed}</td><td className="num">{c.difference}</td>
                  <td><Badge tone={c.status === "match" ? "ok" : "bad"}>{c.status}</Badge> <Src a={c.anchors?.[0]} goto={goto} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {ex.parties?.length > 0 && (
        <div>
          <h3>Parties</h3>
          {ex.parties.map((p: any, i: number) => (
            <div key={i} className="party">
              <div><Badge tone="info">{p.role}</Badge> <strong>{p.name}</strong> <Src a={p.evidence?.[0]} goto={goto} /></div>
              {p.aliases?.length > 0 && <div className="muted small">Also: {p.aliases.join(", ")}</div>}
              {p.gstin && <div className="small">GSTIN {p.gstin}{p.gstin_resolved_by && <Badge tone="warn">{p.gstin_resolved_by.replace("_", " ")}</Badge>}{p.gstin_candidates?.length > 1 && <span className="muted"> (readings: {p.gstin_candidates.join(", ")})</span>}</div>}
            </div>
          ))}
        </div>
      )}
      {ex.key_values?.length > 0 && (
        <details>
          <summary>All labelled fields ({ex.key_values.length})</summary>
          <table className="table compact">
            <tbody>{ex.key_values.map((k: any, i: number) => (
              <tr key={i}><td>{k.key}</td><td>{k.value}{k.status !== "ok" && <Badge tone="warn">{k.status}</Badge>}</td><td className="muted small">{k.role ?? ""}</td><td><Src a={k.anchor} goto={goto} /></td></tr>
            ))}</tbody>
          </table>
        </details>
      )}
      {ex.sections?.length > 0 && (
        <details>
          <summary>Sections ({ex.sections.length})</summary>
          <ul className="sections">{ex.sections.map((s: any, i: number) => (
            <li key={i} style={{ paddingLeft: (s.level - 1) * 14 }}><button className="link" onClick={() => goto(s)}>{s.title}</button> <span className="muted small">p.{s.page}</span></li>
          ))}</ul>
        </details>
      )}
    </div>
  );
}

const COLS = ["sku", "description", "hsn", "quantity", "uom", "unit_price", "tax_rate", "amount"] as const;

function LineItems({ ex, goto }: { ex: Extraction; goto: (a: Anchor) => void }) {
  const items = ex.invoice?.line_items ?? [];
  if (!items.length) return <div className="muted">No line items detected for this document type.</div>;
  const used = COLS.filter((c) => items.some((it: any) => it[c] && (typeof it[c] === "string" || it[c].value !== null || it[c].needs_review)));
  return (
    <div className="table-wrap">
      <p className="muted small">{items.length} item(s). Empty cells are left empty — values are never inferred. Click a row to see it on the page.</p>
      <table className="table compact items">
        <thead><tr><th>#</th>{used.map((c) => <th key={c} className={["quantity", "unit_price", "amount", "tax_rate"].includes(c) ? "num" : ""}>{c.replace("_", " ")}</th>)}</tr></thead>
        <tbody>
          {items.map((it: any, i: number) => (
            <tr key={it.id ?? i} className="clickable" onClick={() => goto({ page: it.page, bbox: it.bbox })}>
              <td className="muted">{i + 1}{it.handwritten && <span title="handwritten"> ✎</span>}</td>
              {used.map((c) => {
                const v = it[c];
                const num = ["quantity", "unit_price", "amount", "tax_rate"].includes(c);
                if (typeof v === "string" || v === null || v === undefined) return <td key={c} className={num ? "num" : ""}>{v ?? ""}</td>;
                return (
                  <td key={c} className={num ? "num" : ""}>
                    {v.value ?? (v.needs_review ? <Badge tone="warn" title="OCR readings disagree">{(v.candidates ?? []).join(" / ") || "?"}</Badge> : v.missing ? <span className="muted">—</span> : "")}
                  </td>
                );
              })}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Tables({ ex, goto }: { ex: Extraction; goto: (a: Anchor) => void }) {
  const tables: any[] = [];
  for (const p of ex.pages ?? []) for (const t of p.tables ?? []) tables.push({ ...t, page: p.page });
  if (!tables.length) return <div className="muted">No tables detected.</div>;
  return (
    <div className="stack">
      {tables.map((t) => (
        <div key={t.id} className="table-wrap">
          <div className="small muted">{t.id} · page {t.page} · {t.rows.length} rows</div>
          <table className="table compact">
            <thead><tr>{t.header.map((h: string, i: number) => <th key={i}>{h}</th>)}</tr></thead>
            <tbody>
              {t.rows.map((r: any) => (
                <tr key={r.id} className="clickable" onClick={() => { const b = rowBox(r.cells); if (b) goto({ page: t.page, bbox: b }); }}>
                  {r.cells.map((c: any, i: number) => <td key={i} className={c.status !== "ok" ? `cell-${c.status}` : ""} title={c.status !== "ok" ? c.status : undefined}>{c.text}</td>)}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
    </div>
  );
}

function rowBox(cells: any[]): number[] | null {
  const bs = cells.map((c) => c.bbox).filter(Boolean);
  if (!bs.length) return null;
  return [Math.min(...bs.map((b) => b[0])), Math.min(...bs.map((b) => b[1])), Math.max(...bs.map((b) => b[2])), Math.max(...bs.map((b) => b[3]))];
}

function Transcription({ ex, page }: { ex: Extraction; page: number }) {
  const p = (ex.pages ?? []).find((x: any) => x.page === page);
  if (!p) return null;
  return (
    <div>
      <p className="muted small">Page {page} · source: {p.source}{p.rotation_applied ? ` · rotated ${p.rotation_applied}°` : ""} · ✎ marks handwriting · [unclear: …] and [illegible] mark regions that were not guessed.</p>
      <pre className="transcription">{p.transcription}</pre>
    </div>
  );
}

function Flags({ ex, goto }: { ex: Extraction; goto: (a: Anchor) => void }) {
  const flags = ex.flags ?? [];
  if (!flags.length) return <div className="muted">No regions were flagged for review.</div>;
  return (
    <table className="table compact">
      <thead><tr><th>Page</th><th>Type</th><th>Reading</th><th>Alternatives</th><th>Where</th></tr></thead>
      <tbody>
        {flags.map((f: any) => (
          <tr key={f.id} className="clickable" onClick={() => goto(f)}>
            <td>{f.page}</td>
            <td><Badge tone={f.type === "illegible" ? "bad" : f.type === "uncertain" ? "warn" : "info"}>{f.type.replace("_", " ")}</Badge></td>
            <td>{f.reading ?? <span className="muted">—</span>}</td>
            <td>{f.alternatives?.join(", ")}</td>
            <td className="small muted">{f.location}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function Activity({ events }: { events: { at: number; event: string; detail: string | null }[] }) {
  if (!events.length) return <div className="muted">No events yet.</div>;
  return (
    <ol className="timeline">
      {events.map((e, i) => (
        <li key={i}><span className="muted small">{fmtTime(e.at)}</span> <strong>{e.event}</strong>{e.detail && <span className="muted"> — {e.detail}</span>}</li>
      ))}
    </ol>
  );
}
