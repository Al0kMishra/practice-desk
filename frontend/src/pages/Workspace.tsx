import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError, fmtBytes, fmtTime, type AskResponse, type Citation, type Doc } from "../api";
import { Layout } from "../components/Layout";
import { Answer, Badge, Empty, ErrorNote, StatusPill } from "../components/bits";

export interface WsInfo {
  id: string; name: string; firm_id: string; firm_name: string; role: string; index_generation: number;
  documents: Record<string, number>; demo_faults: boolean; llm_enabled: boolean;
  limits: { max_pdfs: number; pdfs_used: number; max_images: number; images_used: number; max_file_mb: number; max_files_per_batch: number; max_pdf_pages: number };
  cache: { entries: number; hits: number };
}

export function useWorkspace(wsId: string) {
  const [info, setInfo] = useState<WsInfo | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const reload = useCallback(() => api.get<WsInfo>(`/api/workspaces/${wsId}`).then(setInfo).catch((x) => setErr(x.message)), [wsId]);
  useEffect(() => { setInfo(null); reload(); }, [reload]);
  return { info, err, reload };
}

function WsHeader({ info, tab }: { info: WsInfo; tab: "documents" | "ask" }) {
  return (
    <div className="page-head">
      <div>
        <div className="eyebrow">Client workspace</div>
        <h1>{info.name}</h1>
        <p className="muted small">Firm: {info.firm_name} · your role: {info.role} · index generation {info.index_generation}</p>
      </div>
      <div className="tabs">
        <Link className={"tab" + (tab === "documents" ? " active" : "")} to={`/w/${info.id}/documents`}>Documents</Link>
        <Link className={"tab" + (tab === "ask" ? " active" : "")} to={`/w/${info.id}/ask`}>Ask</Link>
      </div>
    </div>
  );
}

interface UploadResult { filename: string; status: "accepted" | "duplicate" | "rejected"; reason?: string; document_id?: string }

const FAULT_LABELS: Record<string, string> = {
  none: "No fault (normal processing)",
  extraction_transient: "Transient extraction failure (auto-retry)",
  indexing_transient: "Transient indexing failure (auto-retry)",
  indexing_partial_transient: "Indexing fails after a partial write (auto-retry)",
  indexing_always: "Indexing always fails (manual retry demo)",
};

export function DocumentsPage() {
  const { wsId = "" } = useParams();
  const { info, err: infoErr, reload } = useWorkspace(wsId);
  const [docs, setDocs] = useState<Doc[] | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [results, setResults] = useState<UploadResult[]>([]);
  const [busy, setBusy] = useState(false);
  const [drag, setDrag] = useState(false);
  const [simulate, setSimulate] = useState("none");
  const [filter, setFilter] = useState("");
  const input = useRef<HTMLInputElement>(null);

  const load = useCallback(() => api.get<Doc[]>(`/api/workspaces/${wsId}/documents`).then(setDocs).catch((x) => setErr(x.message)), [wsId]);
  useEffect(() => { setDocs(null); load(); }, [load]);
  const active = docs?.some((d) => ["queued", "processing", "retrying"].includes(d.status));
  useEffect(() => {
    if (!active) return;
    const t = setInterval(() => { load(); reload(); }, 1500);
    return () => clearInterval(t);
  }, [active, load, reload]);

  const upload = async (files: FileList | File[]) => {
    const list = Array.from(files);
    if (!list.length) return;
    setBusy(true);
    setErr(null);
    const out: UploadResult[] = [];
    const per = info?.limits.max_files_per_batch ?? 20;
    // Each request also stays under ~90 MB, so uploads pass proxies and tunnels with a 100 MB body cap
    // (Cloudflare). The server still enforces its own per-file and per-batch limits.
    const MAX_REQUEST_BYTES = 90 * 1024 * 1024;
    const batches: File[][] = [];
    let cur: File[] = [];
    let curBytes = 0;
    for (const f of list) {
      if (cur.length && (cur.length >= per || curBytes + f.size > MAX_REQUEST_BYTES)) {
        batches.push(cur);
        cur = [];
        curBytes = 0;
      }
      cur.push(f);
      curBytes += f.size;
    }
    if (cur.length) batches.push(cur);
    try {
      for (const batch of batches) {
        const fd = new FormData();
        batch.forEach((f) => fd.append("files", f, f.name));
        fd.append("simulate", simulate);
        const r = await api.upload<{ results: UploadResult[] }>(`/api/workspaces/${wsId}/documents`, fd);
        out.push(...r.results);
      }
    } catch (x) {
      setErr(x instanceof ApiError ? x.message : "Upload failed");
    } finally {
      setResults(out);
      setBusy(false);
      load();
      reload();
    }
  };
  const retry = async (d: Doc) => {
    try { await api.post(`/api/documents/${d.id}/retry`); load(); } catch (x) { setErr((x as Error).message); }
  };
  const remove = async (d: Doc) => {
    if (!confirm(`Delete ${d.filename}? Its extraction and index entries are removed too.`)) return;
    try { await api.del(`/api/documents/${d.id}`); load(); reload(); } catch (x) { setErr((x as Error).message); }
  };

  if (infoErr) return <Layout><ErrorNote error={infoErr} /></Layout>;
  if (!info) return <Layout><div className="loading">Loading…</div></Layout>;
  const shown = docs?.filter((d) => !filter || d.filename.toLowerCase().includes(filter.toLowerCase()) || (d.doc_type ?? "").includes(filter.toLowerCase()));
  return (
    <Layout context={{ firm: info.firm_name, client: info.name }}>
      <WsHeader info={info} tab="documents" />
      <ErrorNote error={err} />
      {(
        <div
          className={"dropzone" + (drag ? " drag" : "")}
          onDragOver={(e) => { e.preventDefault(); setDrag(true); }}
          onDragLeave={() => setDrag(false)}
          onDrop={(e) => { e.preventDefault(); setDrag(false); upload(e.dataTransfer.files); }}
          onClick={() => input.current?.click()}
          role="button"
          tabIndex={0}
          onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") input.current?.click(); }}
        >
          <input ref={input} type="file" multiple accept="application/pdf,image/png,image/jpeg" hidden
            onChange={(e) => { if (e.target.files) upload(e.target.files); e.target.value = ""; }} />
          <div className="dz-title">{busy ? "Uploading…" : `Drop PDFs or images here to add them to ${info.name}`}</div>
          <div className="muted small">
            PDF, PNG or JPEG · up to {info.limits.max_file_mb} MB each · {info.limits.pdfs_used}/{info.limits.max_pdfs} PDFs used in this workspace.
            Existing documents stay searchable while new ones process. Duplicates are detected by content.
          </div>
        </div>
      )}
      {info.demo_faults && (
        <details className="fault-box">
          <summary>Recovery demo: simulate a failure for the next upload</summary>
          <select value={simulate} onChange={(e) => setSimulate(e.target.value)}>
            {Object.entries(FAULT_LABELS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
          <span className="muted small"> Applies to files uploaded while selected. Disabled in production by DEMO_FAULTS=0.</span>
        </details>
      )}
      {results.length > 0 && (
        <div className="card upload-results">
          <div className="row-between"><strong>Last upload</strong><button className="btn ghost small" onClick={() => setResults([])}>Dismiss</button></div>
          <ul>
            {results.map((r, i) => (
              <li key={i}>
                <Badge tone={r.status === "accepted" ? "ok" : r.status === "duplicate" ? "warn" : "bad"}>{r.status}</Badge> {r.filename}
                {r.reason && <span className="muted"> — {r.reason}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      <div className="card">
        <div className="row-between">
          <h2>Documents <span className="muted small">({docs?.length ?? 0})</span></h2>
          <div className="row-gap">
            <input className="search-input" placeholder="Filter by name or type" value={filter} onChange={(e) => setFilter(e.target.value)} />
            <a className="btn ghost small" href={`/api/workspaces/${wsId}/export.json`}>Export JSON</a>
          </div>
        </div>
        {docs && docs.length === 0 && <Empty title="No documents yet">Upload invoices, agreements, notices or scans to start.</Empty>}
        {shown && shown.length > 0 && (
          <div className="table-wrap">
            <table className="table docs">
              <thead><tr><th>Document</th><th>Type</th><th>Pages</th><th>Status</th><th>Uploaded</th><th /></tr></thead>
              <tbody>
                {shown.map((d) => (
                  <tr key={d.id}>
                    <td>
                      {d.status === "ready" || d.page_count ? <Link to={`/documents/${d.id}`} className="doc-link">{d.filename}</Link> : <span>{d.filename}</span>}
                      <div className="muted small">{d.title ?? ""} {fmtBytes(d.size_bytes)}</div>
                    </td>
                    <td>{d.doc_type ? <Badge tone="neutral">{d.doc_type.replace("_", " ")}</Badge> : "—"}</td>
                    <td>{d.page_count ?? "—"}</td>
                    <td>
                      <StatusPill doc={d} />
                      {d.status === "failed" && d.error_message && <div className="err-detail">{d.error_code}: {d.error_message}</div>}
                    </td>
                    <td className="small">{fmtTime(d.created_at)}</td>
                    <td className="actions">
                      {d.status === "failed" && info.role !== "client" && <button className="btn small" onClick={() => retry(d)}>Retry</button>}
                      {info.role !== "client" && <button className="btn ghost small danger" onClick={() => remove(d)}>Delete</button>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </Layout>
  );
}

interface ChatItem { role: "user" | "assistant"; content: string; payload: AskResponse | { document_id: string | null } | null; created_at: number }

export function AskPage() {
  const { wsId = "" } = useParams();
  const nav = useNavigate();
  const { info, err: infoErr } = useWorkspace(wsId);
  const [docs, setDocs] = useState<Doc[]>([]);
  const [chat, setChat] = useState<ChatItem[]>([]);
  const [q, setQ] = useState("");
  const [scope, setScope] = useState("");
  const [noCache, setNoCache] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    setChat([]);
    api.get<Doc[]>(`/api/workspaces/${wsId}/documents`).then(setDocs).catch(() => {});
    api.get<ChatItem[]>(`/api/workspaces/${wsId}/chat`).then(setChat).catch(() => {});
  }, [wsId]);
  useEffect(() => { endRef.current?.scrollIntoView({ behavior: "smooth" }); }, [chat.length, busy]);

  const ask = async (e?: FormEvent, text?: string) => {
    e?.preventDefault();
    const question = (text ?? q).trim();
    if (!question) return;
    setBusy(true);
    setErr(null);
    setChat((c) => [...c, { role: "user", content: question, payload: null, created_at: Date.now() / 1000 }]);
    setQ("");
    try {
      const r = await api.post<AskResponse>(`/api/workspaces/${wsId}/ask`, { question, document_id: scope || null, no_cache: noCache });
      setChat((c) => [...c, { role: "assistant", content: r.answer, payload: r, created_at: Date.now() / 1000 }]);
    } catch (x) {
      setErr(x instanceof ApiError ? x.message : "Question failed");
    } finally {
      setBusy(false);
    }
  };
  const clear = async () => { await api.del(`/api/workspaces/${wsId}/chat`); setChat([]); };

  if (infoErr) return <Layout><ErrorNote error={infoErr} /></Layout>;
  if (!info) return <Layout><div className="loading">Loading…</div></Layout>;
  const ready = docs.filter((d) => d.status === "ready");
  const pending = docs.filter((d) => ["queued", "processing", "retrying"].includes(d.status)).length;
  return (
    <Layout context={{ firm: info.firm_name, client: info.name }}>
      <WsHeader info={info} tab="ask" />
      <div className="ask-layout">
        <div className="chat card">
          <div className="scope-banner">
            Answers use only <strong>{info.name}</strong> documents in <strong>{info.firm_name}</strong>
            {scope ? <> · limited to <strong>{docs.find((d) => d.id === scope)?.filename}</strong></> : <> · {ready.length} ready document(s)</>}
            {pending > 0 && <span className="muted"> · {pending} still processing (not searched yet)</span>}
          </div>
          <div className="chat-scroll">
            {chat.length === 0 && (
              <Empty title="Ask about this client's documents">
                Answers are extractive and every claim links to the page and region it came from. If the documents do not say, you get "Not found".
              </Empty>
            )}
            {chat.map((m, i) => m.role === "user" ? (
              <div key={i} className="msg user"><div className="bubble">{m.content}</div></div>
            ) : (
              <AssistantMessage key={i} r={(m.payload as AskResponse) ?? null} fallback={m.content} onOpen={(c) => nav(c.link)} />
            ))}
            {busy && <div className="msg assistant"><div className="bubble muted">Searching {info.name}…</div></div>}
            <div ref={endRef} />
          </div>
          <ErrorNote error={err} />
          <form className="ask-form" onSubmit={ask}>
            <textarea value={q} onChange={(e) => setQ(e.target.value)} placeholder={`Ask about ${info.name}'s documents…`} rows={2}
              onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); ask(); } }} maxLength={2000} />
            <div className="ask-controls">
              <select value={scope} onChange={(e) => setScope(e.target.value)} aria-label="Scope">
                <option value="">All ready documents</option>
                {ready.map((d) => <option key={d.id} value={d.id}>{d.filename}</option>)}
              </select>
              <label className="check small"><input type="checkbox" checked={noCache} onChange={(e) => setNoCache(e.target.checked)} /> Bypass cache</label>
              {chat.length > 0 && <button type="button" className="btn ghost small" onClick={clear}>Clear history</button>}
              <button className="btn primary" disabled={busy || !q.trim()}>Ask</button>
            </div>
          </form>
        </div>
      </div>
    </Layout>
  );
}

const STATUS_TONE: Record<string, string> = { answered: "ok", partial: "warn", not_found: "neutral", conflict: "bad" };
const STATUS_LABEL: Record<string, string> = { answered: "Answered", partial: "Partly answered", not_found: "Not found", conflict: "Conflicting sources" };

function AssistantMessage({ r, fallback, onOpen }: { r: AskResponse | null; fallback: string; onOpen: (c: Citation) => void }) {
  const [showEv, setShowEv] = useState(false);
  if (!r || !("answer" in r)) return <div className="msg assistant"><div className="bubble"><Answer text={fallback} /></div></div>;
  const byN = new Map(r.citations.map((c) => [c.n, c]));
  return (
    <div className="msg assistant">
      <div className="bubble">
        <div className="answer-meta">
          <Badge tone={STATUS_TONE[r.status]}>{STATUS_LABEL[r.status] ?? r.status}</Badge>
          <Badge tone={r.cache.status === "hit" ? "info" : "neutral"} title={`key ${r.cache.key} · generation ${r.cache.generation}`}>
            cache {r.cache.status}{r.cache.status === "hit" && r.cache.age_s !== undefined ? ` (${Math.round(r.cache.age_s)}s old)` : ""}
          </Badge>
          <span className="muted small">{r.elapsed_ms} ms · {r.mode === "llm" ? "LLM-worded from cited evidence" : "extractive"}</span>
        </div>
        <Answer text={r.answer} onCite={(n) => { const c = byN.get(n); if (c) onOpen(c); }} />
        {r.index?.note && <div className="muted small note">{r.index.note}</div>}
        {r.citations.length > 0 && (
          <div className="citations">
            {r.citations.map((c) => (
              <button key={c.n} className="citation" onClick={() => onOpen(c)} title="Open the source page with the region highlighted">
                <span className="cite-n">{c.n}</span>
                <span className="cite-body">
                  <span className="cite-src">{c.filename} · p.{c.page}{c.section ? ` · ${c.section}` : ""}</span>
                  <span className="cite-quote">“{c.quote}”</span>
                  {c.uncertain && <span className="badge badge-warn">contains flagged reading</span>}
                </span>
              </button>
            ))}
          </div>
        )}
        {r.evidence?.length > 0 && (
          <div className="evidence-toggle">
            <button className="btn ghost small" onClick={() => setShowEv((s) => !s)}>{showEv ? "Hide" : "Show"} retrieved evidence ({r.evidence.length})</button>
            {showEv && (
              <ol className="evidence">
                {r.evidence.map((e: any, i: number) => (
                  <li key={i}><span className="muted small">{e.filename} p.{e.page} · {e.kind} · score {Number(e.score).toFixed(2)}</span><div>{e.text?.slice(0, 300)}</div></li>
                ))}
              </ol>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
