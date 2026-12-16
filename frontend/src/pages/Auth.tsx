import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, ApiError, type Me } from "../api";
import { useAuth } from "../auth";
import { ErrorNote } from "../components/bits";

function AuthCard({ title, subtitle, children }: { title: string; subtitle?: string; children: React.ReactNode }) {
  return (
    <div className="auth-wrap">
      <div className="auth-card">
        <div className="brand big"><span className="logo">P</span> Practice Desk</div>
        <h1>{title}</h1>
        {subtitle && <p className="muted">{subtitle}</p>}
        {children}
      </div>
      <p className="auth-foot muted small">Document intelligence for accounting practices. Every answer cites its source.</p>
    </div>
  );
}

export function LoginPage() {
  const { setMe } = useAuth();
  const nav = useNavigate();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const m = await api.post<Me>("/api/auth/login", { email, password });
      setMe(m);
      nav("/");
    } catch (x) {
      setErr(x instanceof ApiError ? x.message : "Sign-in failed.");
    } finally {
      setBusy(false);
    }
  };
  return (
    <AuthCard title="Sign in" subtitle="Use your firm account.">
      <form onSubmit={submit} className="form">
        <label>Email<input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        <ErrorNote error={err} />
        <button className="btn primary wide" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
      </form>
      <p className="muted small">New practice? <Link to="/signup">Create a firm account</Link></p>
    </AuthCard>
  );
}

export function SignupPage({ inviteToken }: { inviteToken?: string }) {
  const { setMe } = useAuth();
  const nav = useNavigate();
  const [f, setF] = useState({ name: "", email: "", password: "", firm_name: "" });
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setErr(null);
    try {
      const m = await api.post<Me>("/api/auth/signup", { ...f, firm_name: f.firm_name || null, invite_token: inviteToken ?? null });
      setMe(m);
      nav("/");
    } catch (x) {
      setErr(x instanceof ApiError ? x.message : "Sign-up failed.");
    } finally {
      setBusy(false);
    }
  };
  const form = (
    <form onSubmit={submit} className="form">
      <label>Your name<input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} required maxLength={120} /></label>
      <label>Work email<input type="email" value={f.email} onChange={(e) => setF({ ...f, email: e.target.value })} required /></label>
      <label>Password <span className="muted small">(at least 10 characters)</span>
        <input type="password" autoComplete="new-password" minLength={10} value={f.password} onChange={(e) => setF({ ...f, password: e.target.value })} required />
      </label>
      {!inviteToken && (
        <label>Firm name <span className="muted small">(leave blank for a solo practice)</span>
          <input value={f.firm_name} onChange={(e) => setF({ ...f, firm_name: e.target.value })} maxLength={120} />
        </label>
      )}
      <ErrorNote error={err} />
      <button className="btn primary wide" disabled={busy}>{busy ? "Creating…" : inviteToken ? "Create account and join" : "Create firm account"}</button>
    </form>
  );
  if (inviteToken) return form;
  return (
    <AuthCard title="Create your firm" subtitle="Signing up creates a new, private firm that you own. To join an existing firm, ask its owner for an invite link.">
      {form}
      <p className="muted small">Already have an account? <Link to="/login">Sign in</Link></p>
    </AuthCard>
  );
}

export function InvitePage() {
  const { token = "" } = useParams();
  const { me, setMe } = useAuth();
  const nav = useNavigate();
  const [info, setInfo] = useState<{ email: string; role: string; firm_name: string; workspace_name: string | null } | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.get<typeof info>(`/api/invites/${encodeURIComponent(token)}`).then(setInfo).catch((x) => setErr(x.message));
  }, [token]);
  const accept = async () => {
    try {
      const m = await api.post<Omit<Me, "csrf_token">>("/api/invites/accept", { token });
      setMe({ ...m, csrf_token: me!.csrf_token });
      nav("/");
    } catch (x) {
      setErr(x instanceof ApiError ? x.message : "Could not accept invite.");
    }
  };
  return (
    <AuthCard title="Join a firm">
      {err && <ErrorNote error={err} />}
      {info && (
        <>
          <p>
            You were invited to <strong>{info.firm_name}</strong> as <strong>{info.role}</strong>
            {info.workspace_name && <> for client <strong>{info.workspace_name}</strong></>}. The invite is for <strong>{info.email}</strong>.
          </p>
          {me ? (
            me.user.email === info.email ? (
              <button className="btn primary wide" onClick={accept}>Accept invite</button>
            ) : (
              <p className="alert warn">You are signed in as {me.user.email}. Sign out and use the invited email.</p>
            )
          ) : (
            <>
              <SignupPage inviteToken={token} />
              <p className="muted small">Already have an account with this email? <Link to={`/login`}>Sign in</Link>, then open this link again.</p>
            </>
          )}
        </>
      )}
    </AuthCard>
  );
}
