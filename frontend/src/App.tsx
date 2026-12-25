import { useEffect, useState } from "react";
import { Navigate, NavLink, Route, Routes, useNavigate } from "react-router-dom";
import { api, auth, type Me } from "./api";
import { ApprovalsPage } from "./pages/Approvals";
import { EvalsPage } from "./pages/Evals";
import { ImpactPage } from "./pages/Impact";
import { LoginPage } from "./pages/Login";
import { OverviewPage } from "./pages/Overview";
import { RunDetailPage } from "./pages/RunDetail";
import { RunsPage } from "./pages/Runs";
import { SearchPage } from "./pages/Search";

export function App() {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(Boolean(auth.token));
  const navigate = useNavigate();

  useEffect(() => {
    if (!auth.token) return;
    api.me().then(setMe).catch(() => auth.clear()).finally(() => setLoading(false));
  }, []);

  if (loading) return <div className="center muted">Loading…</div>;
  if (!me) {
    return (
      <Routes>
        <Route path="*" element={<LoginPage onLogin={(u) => { setMe(u); navigate("/"); }} />} />
      </Routes>
    );
  }

  const logout = () => { auth.clear(); setMe(null); navigate("/login"); };
  return (
    <div className="shell">
      <aside className="sidebar">
        <div className="brand"><span className="brand-mark">▲</span> ShipPilot</div>
        <nav>
          <NavLink to="/" end>Overview</NavLink>
          <NavLink to="/runs">Agent runs</NavLink>
          <NavLink to="/approvals">Approvals</NavLink>
          <NavLink to="/search">Code search</NavLink>
          <NavLink to="/impact">Change impact</NavLink>
          <NavLink to="/evals">Evals</NavLink>
        </nav>
        <div className="whoami">
          <div>{me.email}</div>
          <div className="muted">{me.team_name} · {me.role}</div>
          <button className="link" onClick={logout}>Sign out</button>
        </div>
      </aside>
      <main className="content">
        <Routes>
          <Route path="/" element={<OverviewPage />} />
          <Route path="/runs" element={<RunsPage me={me} />} />
          <Route path="/runs/:id" element={<RunDetailPage />} />
          <Route path="/approvals" element={<ApprovalsPage me={me} />} />
          <Route path="/search" element={<SearchPage />} />
          <Route path="/impact" element={<ImpactPage />} />
          <Route path="/evals" element={<EvalsPage />} />
          <Route path="*" element={<Navigate to="/" />} />
        </Routes>
      </main>
    </div>
  );
}
