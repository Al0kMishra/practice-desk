import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Navigate, Route, Routes, useLocation } from "react-router-dom";
import { AuthProvider, useAuth } from "./auth";
import { InvitePage, LoginPage, SignupPage } from "./pages/Auth";
import { FirmHome, OpsPage, TeamPage } from "./pages/Firm";
import { AskPage, DocumentsPage } from "./pages/Workspace";
import { DocumentView } from "./pages/DocumentView";
import "./styles.css";

function Protected({ children }: { children: React.ReactElement }) {
  const { me, loading } = useAuth();
  const loc = useLocation();
  if (loading) return <div className="loading">Loading…</div>;
  if (!me) return <Navigate to="/login" replace state={{ from: loc.pathname }} />;
  return children;
}

function Home() {
  const { me } = useAuth();
  if (!me) return <Navigate to="/login" replace />;
  const stored = sessionStorage.getItem("pd.firm");
  const firm = me.firms.find((f) => f.id === stored) ?? me.firms[0];
  if (!firm) return <div className="loading">Your account is not a member of any firm.</div>;
  if (firm.role === "client" && firm.workspaces.length === 1) return <Navigate to={`/w/${firm.workspaces[0].id}/documents`} replace />;
  return <Navigate to={`/f/${firm.id}`} replace />;
}

function GuestOnly({ children }: { children: React.ReactElement }) {
  const { me, loading } = useAuth();
  if (loading) return <div className="loading">Loading…</div>;
  return me ? <Navigate to="/" replace /> : children;
}

function App() {
  return (
    <Routes>
      <Route path="/login" element={<GuestOnly><LoginPage /></GuestOnly>} />
      <Route path="/signup" element={<GuestOnly><SignupPage /></GuestOnly>} />
      <Route path="/invite/:token" element={<InvitePage />} />
      <Route path="/" element={<Protected><Home /></Protected>} />
      <Route path="/f/:firmId" element={<Protected><FirmHome /></Protected>} />
      <Route path="/f/:firmId/team" element={<Protected><TeamPage /></Protected>} />
      <Route path="/f/:firmId/ops" element={<Protected><OpsPage /></Protected>} />
      <Route path="/w/:wsId/documents" element={<Protected><DocumentsPage /></Protected>} />
      <Route path="/w/:wsId/ask" element={<Protected><AskPage /></Protected>} />
      <Route path="/documents/:docId" element={<Protected><DocumentView /></Protected>} />
      <Route path="*" element={<Navigate to="/" replace />} />
    </Routes>
  );
}

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <AuthProvider>
        <App />
      </AuthProvider>
    </BrowserRouter>
  </React.StrictMode>,
);
