import { Link } from "react-router-dom";
import { api } from "../api";
import { Stat, StatusBadge, timeAgo, usePoll } from "../components/ui";

export function OverviewPage() {
  const metrics = usePoll(api.metrics, [], 5000);
  const runs = usePoll(() => api.runs(), [], 5000);
  const evals = usePoll(api.evals, [], 30000);
  const m = metrics.data;
  const latestGate = evals.data?.[0];
  const ok = m?.status_counts.succeeded ?? 0;
  const finished = ok + (m?.status_counts.failed ?? 0);

  return (
    <>
      <header className="page-head">
        <h1>Overview</h1>
        <p className="muted">What your agents did, what's waiting on you, and whether quality is holding.</p>
      </header>
      <section className="stats">
        <Stat label="Agent runs" value={m?.total_runs ?? "-"} />
        <Stat label="Success rate" value={finished ? `${Math.round((ok / finished) * 100)}%` : "-"}
          hint="succeeded / finished" />
        <Stat label="Waiting for approval" value={m?.pending_approvals ?? "-"} />
        <Stat label="LLM spend" value={m ? `$${m.total_cost_usd.toFixed(2)}` : "-"} />
        <Stat label="Eval gate" value={latestGate ? (latestGate.passed_gate ? "Passing" : "Failing") : "No runs"}
          hint={latestGate ? `${latestGate.llm} · ${timeAgo(latestGate.created_at)}` : "upload from CI"} />
      </section>

      <section className="card">
        <h2>Agents</h2>
        <table>
          <thead><tr><th>Agent</th><th>Runs</th><th>Success (finished)</th><th>p50</th><th>p95</th><th>Cost</th></tr></thead>
          <tbody>
            {Object.entries(m?.agents ?? {}).map(([name, a]) => (
              <tr key={name}>
                <td>{name}</td><td>{a.runs}</td>
                <td>{a.success_rate === null ? "-" : `${Math.round(a.success_rate * 100)}%`}</td>
                <td>{a.p50_seconds == null ? "-" : `${a.p50_seconds.toFixed(1)}s`}</td>
                <td>{a.p95_seconds == null ? "-" : `${a.p95_seconds.toFixed(1)}s`}</td>
                <td>${a.cost_usd.toFixed(3)}</td>
              </tr>
            ))}
            {m && Object.keys(m.agents).length === 0 && (
              <tr><td colSpan={6} className="muted">No runs yet. Start one from Agent runs.</td></tr>
            )}
          </tbody>
        </table>
      </section>

      <section className="card">
        <h2>Recent runs</h2>
        <table>
          <tbody>
            {(runs.data ?? []).slice(0, 8).map((r) => (
              <tr key={r.id}>
                <td><Link to={`/runs/${r.id}`}>{r.agent}</Link></td>
                <td><StatusBadge status={r.status} /></td>
                <td className="muted">{r.trigger}</td>
                <td className="muted">{timeAgo(r.created_at)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}
