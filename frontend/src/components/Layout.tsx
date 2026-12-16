import { useEffect, useRef, useState, type ReactNode } from "react";
import { Link, NavLink, useLocation, useNavigate, useParams } from "react-router-dom";
import { findWorkspace, useAuth } from "../auth";
import type { FirmRef } from "../api";

const ROLE_LABEL: Record<string, string> = { owner: "Owner", admin: "Admin", accountant: "Accountant", client: "Client user" };

export function useActiveFirm(): FirmRef | null {
  const { me } = useAuth();
  const { firmId, wsId } = useParams();
  const loc = useLocation();
  if (!me) return null;
  if (firmId) return me.firms.find((f) => f.id === firmId) ?? null;
  if (wsId) return findWorkspace(me, wsId)?.firm ?? null;
  const stored = sessionStorage.getItem("pd.firm");
  const byStore = me.firms.find((f) => f.id === stored);
  void loc;
  return byStore ?? me.firms[0] ?? null;
}

export function Layout({ children, context }: { children: ReactNode; context?: { firm?: string; client?: string; doc?: string } }) {
  const { me, logout } = useAuth();
  const firm = useActiveFirm();
  const nav = useNavigate();
  const [menu, setMenu] = useState(false);
  const menuRef = useRef<HTMLDivElement>(null);
  const { wsId } = useParams();

  useEffect(() => {
    if (firm) sessionStorage.setItem("pd.firm", firm.id);
  }, [firm]);
  useEffect(() => {
    const h = (e: MouseEvent) => {
      if (menuRef.current && !menuRef.current.contains(e.target as Node)) setMenu(false);
    };
    document.addEventListener("click", h);
    return () => document.removeEventListener("click", h);
  }, []);

  const isManager = firm && (firm.role === "owner" || firm.role === "admin");
  return (
    <div className="shell">
      <header className="topbar">
        <Link to="/" className="brand" aria-label="Practice Desk home">
          <span className="logo">P</span> Practice Desk
        </Link>
        <div className="context-bar" aria-label="Active firm and client">
          <span className="ctx-chip firm" title="Active firm (tenant)">
            <span className="ctx-label">Firm</span> {context?.firm ?? firm?.name ?? "—"}
          </span>
          {context?.client && (
            <>
              <span className="ctx-sep">›</span>
              <span className="ctx-chip client" title="Active client workspace">
                <span className="ctx-label">Client</span> {context.client}
              </span>
            </>
          )}
          {context?.doc && (
            <>
              <span className="ctx-sep">›</span>
              <span className="ctx-chip doc">{context.doc}</span>
            </>
          )}
        </div>
        <div className="user-menu" ref={menuRef}>
          <button className="btn ghost" onClick={() => setMenu((m) => !m)} aria-expanded={menu}>
            {me?.user.name} <span className="muted">({firm ? ROLE_LABEL[firm.role] : ""})</span> ▾
          </button>
          {menu && (
            <div className="dropdown">
              <div className="dropdown-head">{me?.user.email}</div>
              {me && me.firms.length > 1 && <div className="dropdown-sub">Switch firm</div>}
              {me && me.firms.length > 1 &&
                me.firms.map((f) => (
                  <button key={f.id} className="dropdown-item" onClick={() => { setMenu(false); nav(`/f/${f.id}`); }}>
                    {f.name} <span className="muted">· {ROLE_LABEL[f.role]}</span>
                  </button>
                ))}
              <button className="dropdown-item danger" onClick={async () => { await logout(); nav("/login"); }}>Sign out</button>
            </div>
          )}
        </div>
      </header>
      <div className="body">
        <aside className="sidebar" aria-label="Navigation">
          {firm && (
            <>
              <div className="side-section">Practice</div>
              <NavLink end to={`/f/${firm.id}`} className="side-link">Client workspaces</NavLink>
              {isManager && <NavLink to={`/f/${firm.id}/team`} className="side-link">Team &amp; access</NavLink>}
              {isManager && <NavLink to={`/f/${firm.id}/ops`} className="side-link">Processing &amp; health</NavLink>}
              <div className="side-section">Clients</div>
              {firm.workspaces.length === 0 && <div className="side-empty">No client workspaces assigned to you.</div>}
              {firm.workspaces.map((w) => (
                <div key={w.id} className={"side-ws" + (w.id === wsId ? " active" : "")}>
                  <NavLink to={`/w/${w.id}/documents`} className="side-link ws-name">{w.name}</NavLink>
                  {w.id === wsId && (
                    <div className="side-sub">
                      <NavLink to={`/w/${w.id}/documents`} className="side-link small">Documents</NavLink>
                      <NavLink to={`/w/${w.id}/ask`} className="side-link small">Ask</NavLink>
                    </div>
                  )}
                </div>
              ))}
            </>
          )}
        </aside>
        <main className="main">{children}</main>
      </div>
    </div>
  );
}
