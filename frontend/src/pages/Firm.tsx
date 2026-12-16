import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError, fmtTime } from "../api";
import { useAuth } from "../auth";
import { Layout } from "../components/Layout";
import { Badge, Empty, ErrorNote } from "../components/bits";

interface WsRow { id: string; name: string; documents: Record<string, number>; assignees: { id: string; name: string; email: string; role: string }[] }

export function FirmHome() {
  const { firmId = "" } = useParams();
  const { me, refresh } = useAuth();
  const firm = me?.firms.find((f) => f.id === firmId);
  const [rows, setRows] = useState<WsRow[] | null>(null);
  const [name, setName] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const load = useCallback(() => api.get<WsRow[]>(`/api/firms/${firmId}/workspaces`).then(setRows).catch((x) => setErr(x.message)), [firmId]);
  useEffect(() => { load(); }, [load]);
  if (!firm) return <Layout><ErrorNote error="You do not have access to this firm." /></Layout>;
  const manager = firm.role === "owner" || firm.role === "admin";
  const create = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    try {
      await api.post(`/api/firms/${firmId}/workspaces`, { name });
      setName("");
      await Promise.all([load(), refresh()]);
    } catch (x) { setErr(x instanceof ApiError ? x.message : "Failed"); }
  };
  return (
    <Layout>
      <div className="page-head">
        <div>
          <h1>Client workspaces</h1>
          <p className="muted">
            {manager ? "Every client's documents are isolated in its own workspace. Assign accountants under Team & access." :
              "Workspaces you have been assigned to. Ask a firm owner if a client is missing."}
          </p>
        </div>
      </div>
      <ErrorNote error={err} />
      {manager && (
        <form className="inline-form card" onSubmit={create}>
          <input placeholder="New client name, e.g. Juniper Transit" value={name} onChange={(e) => setName(e.target.value)} required maxLength={120} />
          <button className="btn primary">Add client workspace</button>
        </form>
      )}
      {rows && rows.length === 0 && <Empty title="No client workspaces yet">{manager ? "Create one above to start uploading documents." : "You have not been assigned to any client yet."}</Empty>}
      <div className="grid">
        {rows?.map((w) => {
          const total = Object.values(w.documents).reduce((a, b) => a + b, 0);
          return (
            <Link key={w.id} to={`/w/${w.id}/documents`} className="card ws-card">
              <div className="ws-card-name">{w.name}</div>
              <div className="ws-card-stats">
                <span>{total} document{total === 1 ? "" : "s"}</span>
                {w.documents.ready ? <Badge tone="ok">{w.documents.ready} ready</Badge> : null}
                {(w.documents.queued || 0) + (w.documents.processing || 0) + (w.documents.retrying || 0) > 0 && (
                  <Badge tone="info">{(w.documents.queued || 0) + (w.documents.processing || 0) + (w.documents.retrying || 0)} in progress</Badge>
                )}
                {w.documents.failed ? <Badge tone="bad">{w.documents.failed} failed</Badge> : null}
              </div>
              {manager && (
                <div className="muted small">
                  Assigned: {w.assignees.length ? w.assignees.map((a) => a.name).join(", ") : "owners/admins only"}
                </div>
              )}
            </Link>
          );
        })}
      </div>
    </Layout>
  );
}

interface Member { id: string; name: string; email: string; role: string; workspaces: { id: string; name: string }[] }
interface Invite { id: string; email: string; role: string; workspace_name: string | null; created_at: number; expires_at: number; accepted_at: number | null }

export function TeamPage() {
  const { firmId = "" } = useParams();
  const { me, refresh } = useAuth();
  const firm = me?.firms.find((f) => f.id === firmId);
  const [data, setData] = useState<{ members: Member[]; invites: Invite[] } | null>(null);
  const [allWs, setAllWs] = useState<WsRow[]>([]);
  const [err, setErr] = useState<string | null>(null);
  const [inv, setInv] = useState({ email: "", role: "accountant", workspace_id: "" });
  const [link, setLink] = useState<string | null>(null);
  const load = useCallback(async () => {
    try {
      const [m, w] = await Promise.all([api.get<{ members: Member[]; invites: Invite[] }>(`/api/firms/${firmId}/members`), api.get<WsRow[]>(`/api/firms/${firmId}/workspaces`)]);
      setData(m);
      setAllWs(w);
    } catch (x) { setErr((x as Error).message); }
  }, [firmId]);
  useEffect(() => { load(); }, [load]);
  if (!firm) return <Layout><ErrorNote error="You do not have access to this firm." /></Layout>;

  const invite = async (e: FormEvent) => {
    e.preventDefault();
    setErr(null);
    try {
      const r = await api.post<{ link: string }>(`/api/firms/${firmId}/invites`, { ...inv, workspace_id: inv.workspace_id || null });
      setLink(window.location.origin + r.link);
      setInv({ ...inv, email: "" });
      load();
    } catch (x) { setErr(x instanceof ApiError ? x.message : "Failed"); }
  };
  const toggle = async (m: Member, wsId: string, on: boolean) => {
    setErr(null);
    try {
      if (on) await api.post(`/api/firms/${firmId}/assignments`, { workspace_id: wsId, user_id: m.id });
      else await api.del(`/api/firms/${firmId}/assignments/${wsId}/${m.id}`);
      await Promise.all([load(), refresh()]);
    } catch (x) { setErr(x instanceof ApiError ? x.message : "Failed"); }
  };
  return (
    <Layout>
      <div className="page-head"><div><h1>Team &amp; access</h1>
        <p className="muted">Owners and admins see every client. Accountants and client users only see the workspaces ticked below; this is enforced on the server for every request.</p></div></div>
      <ErrorNote error={err} />
      <div className="card">
        <h2>Workspace assignments</h2>
        <div className="table-wrap">
          <table className="table">
            <thead><tr><th>Member</th><th>Role</th>{allWs.map((w) => <th key={w.id}>{w.name}</th>)}</tr></thead>
            <tbody>
              {data?.members.map((m) => {
                const mgr = m.role === "owner" || m.role === "admin";
                return (
                  <tr key={m.id}>
                    <td><div>{m.name}</div><div className="muted small">{m.email}</div></td>
                    <td><Badge tone={mgr ? "info" : m.role === "client" ? "warn" : "neutral"}>{m.role}</Badge></td>
                    {allWs.map((w) => (
                      <td key={w.id} className="center">
                        {mgr ? <span className="muted small">all</span> : (
                          <input type="checkbox" aria-label={`Assign ${m.name} to ${w.name}`} checked={m.workspaces.some((x) => x.id === w.id)}
                            onChange={(e) => toggle(m, w.id, e.target.checked)} />
                        )}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </div>
      <div className="card">
        <h2>Invite a teammate or client user</h2>
        <form className="inline-form" onSubmit={invite}>
          <input type="email" placeholder="email@example.com" value={inv.email} onChange={(e) => setInv({ ...inv, email: e.target.value })} required />
          <select value={inv.role} onChange={(e) => setInv({ ...inv, role: e.target.value })}>
            <option value="accountant">Accountant</option>
            <option value="client">Client user (one workspace)</option>
            {firm.role === "owner" && <option value="admin">Admin</option>}
          </select>
          <select value={inv.workspace_id} onChange={(e) => setInv({ ...inv, workspace_id: e.target.value })} required={inv.role === "client"}>
            <option value="">{inv.role === "client" ? "Choose client workspace…" : "No workspace yet"}</option>
            {allWs.map((w) => <option key={w.id} value={w.id}>{w.name}</option>)}
          </select>
          <button className="btn primary">Create invite link</button>
        </form>
        {link && (
          <div className="alert ok">
            Invite link (shown once, valid 7 days, only for that email): <code className="break">{link}</code>
            <button className="btn ghost small" onClick={() => navigator.clipboard?.writeText(link)}>Copy</button>
          </div>
        )}
        {data && data.invites.length > 0 && (
          <table className="table compact">
            <thead><tr><th>Email</th><th>Role</th><th>Workspace</th><th>Created</th><th>Status</th></tr></thead>
            <tbody>
              {data.invites.map((i) => (
                <tr key={i.id}><td>{i.email}</td><td>{i.role}</td><td>{i.workspace_name ?? "—"}</td><td>{fmtTime(i.created_at)}</td>
                  <td>{i.accepted_at ? <Badge tone="ok">accepted</Badge> : i.expires_at * 1000 < Date.now() ? <Badge tone="bad">expired</Badge> : <Badge tone="info">pending</Badge>}</td></tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </Layout>
  );
}

interface Ops {
  firm_jobs: Record<string, { count: number; oldest_age_s: number }>; global_backlog: number; global_running: number;
  worker_concurrency: number; per_firm_concurrency: number; query_latency: { count: number; p50_ms?: number; p95_ms?: number; max_ms?: number };
}

export function OpsPage() {
  const { firmId = "" } = useParams();
  const [ops, setOps] = useState<Ops | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    const load = () => api.get<Ops>(`/api/firms/${firmId}/ops`).then(setOps).catch((x) => setErr(x.message));
    load();
    const t = setInterval(load, 4000);
    return () => clearInterval(t);
  }, [firmId]);
  return (
    <Layout>
      <div className="page-head"><div><h1>Processing &amp; health</h1>
        <p className="muted">Backlog and query signals. Workers are shared fairly: each firm may run at most {ops?.per_firm_concurrency ?? "—"} job(s) at a time, so one busy firm cannot starve others.</p></div></div>
      <ErrorNote error={err} />
      {ops && (
        <div className="grid">
          <div className="card stat"><div className="stat-label">Your firm: queued</div><div className="stat-value">{ops.firm_jobs.queued?.count ?? 0}</div>
            <div className="muted small">oldest {ops.firm_jobs.queued ? `${Math.round(ops.firm_jobs.queued.oldest_age_s)}s` : "—"}</div></div>
          <div className="card stat"><div className="stat-label">Your firm: running</div><div className="stat-value">{ops.firm_jobs.running?.count ?? 0}</div></div>
          <div className="card stat"><div className="stat-label">Your firm: waiting to retry</div><div className="stat-value">{ops.firm_jobs.retry_wait?.count ?? 0}</div></div>
          <div className="card stat"><div className="stat-label">Your firm: failed / done</div><div className="stat-value">{ops.firm_jobs.failed?.count ?? 0} / {ops.firm_jobs.done?.count ?? 0}</div></div>
          <div className="card stat"><div className="stat-label">All firms: backlog</div><div className="stat-value">{ops.global_backlog}</div>
            <div className="muted small">{ops.global_running} running on {ops.worker_concurrency} worker slot(s)</div></div>
          <div className="card stat"><div className="stat-label">Q&amp;A latency (recent)</div>
            <div className="stat-value">{ops.query_latency.p50_ms ?? "—"} <span className="small">ms p50</span></div>
            <div className="muted small">p95 {ops.query_latency.p95_ms ?? "—"} ms · {ops.query_latency.count} queries</div></div>
        </div>
      )}
    </Layout>
  );
}
