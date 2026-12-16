import { Fragment, type ReactNode } from "react";
import type { Doc } from "../api";

const STATUS_TEXT: Record<string, string> = {
  queued: "Queued", processing: "Processing", retrying: "Retrying", ready: "Ready", failed: "Failed",
};

export function StatusPill({ doc }: { doc: Doc }) {
  let detail = "";
  if (doc.status === "processing" && doc.stage) detail = doc.stage === "extraction" ? "extracting" : "indexing";
  if (doc.status === "retrying" && doc.job) detail = `attempt ${doc.job.attempts}/${doc.job.max_attempts}` + (doc.job.next_retry_in_s ? `, next in ${Math.ceil(doc.job.next_retry_in_s)}s` : "");
  if (doc.status === "failed" && doc.failed_stage) detail = `in ${doc.failed_stage}`;
  return (
    <span className={`pill pill-${doc.status}`} title={doc.error_message ?? undefined}>
      {(doc.status === "processing" || doc.status === "queued" || doc.status === "retrying") && <span className="spinner" aria-hidden />}
      {STATUS_TEXT[doc.status] ?? doc.status}
      {detail && <span className="pill-detail"> · {detail}</span>}
    </span>
  );
}

export function Badge({ tone, children, title }: { tone: string; children: ReactNode; title?: string }) {
  return <span className={`badge badge-${tone}`} title={title}>{children}</span>;
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="empty">
      <div className="empty-title">{title}</div>
      {children && <div className="empty-body">{children}</div>}
    </div>
  );
}

export function ErrorNote({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="alert error" role="alert">{error}</div>;
}

// Minimal, safe Markdown for answers: no HTML is ever injected (document text is untrusted).
// Supports paragraphs, "> " quotes, "- " / "  - " lists, **bold**, _italic_ and [n] citation markers.
export function Answer({ text, onCite }: { text: string; onCite?: (n: number) => void }) {
  const lines = text.split("\n");
  const out: ReactNode[] = [];
  let list: { indent: boolean; node: ReactNode }[] = [];
  const flush = () => {
    if (!list.length) return;
    out.push(
      <ul key={`ul${out.length}`} className="ans-list">
        {list.map((l, i) => <li key={i} className={l.indent ? "indent" : ""}>{l.node}</li>)}
      </ul>,
    );
    list = [];
  };
  lines.forEach((raw, i) => {
    const line = raw.replace(/\s+$/, "");
    const m = line.match(/^(\s*)- (.*)$/);
    if (m) {
      list.push({ indent: m[1].length >= 2, node: inline(m[2], onCite) });
      return;
    }
    flush();
    if (!line.trim()) return;
    if (line.startsWith("> ")) out.push(<blockquote key={i} className="ans-quote">{inline(line.slice(2), onCite)}</blockquote>);
    else out.push(<p key={i}>{inline(line, onCite)}</p>);
  });
  flush();
  return <div className="answer-body">{out}</div>;
}

function inline(s: string, onCite?: (n: number) => void): ReactNode {
  // Italic only for _word_ delimited by non-word chars, so file names like a_b_c.pdf stay intact.
  const parts = s.split(/(\*\*[^*]+\*\*|(?<![\w.])_[^_\s][^_]*_(?![\w.])|\[\d+\])/g);
  return parts.map((p, i) => {
    if (/^\*\*[^*]+\*\*$/.test(p)) return <strong key={i}>{p.slice(2, -2)}</strong>;
    if (/^_[^_\s][^_]*_$/.test(p)) return <em key={i}>{p.slice(1, -1)}</em>;
    const c = p.match(/^\[(\d+)\]$/);
    if (c) {
      const n = Number(c[1]);
      return (
        <button key={i} className="cite-ref" onClick={() => onCite?.(n)} aria-label={`Citation ${n}`}>{n}</button>
      );
    }
    return <Fragment key={i}>{p}</Fragment>;
  });
}
