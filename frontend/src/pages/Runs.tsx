import { useEffect, useState, type FormEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import { api, type Agent, type Me } from "../api";
import { StatusBadge, timeAgo, usePoll } from "../components/ui";

const EXAMPLES: Record<string, Record<string, string>> = {
  ci_investigator: { run_id: "9000" },
  test_generator: { issue_id: "PAY-101" },
  release_readiness: { branch: "main" },
};

function NewRun({ agents }: { agents: Agent[] }) {
  const [agent, setAgent] = useState(agents[0]?.name ?? "");
  const [values, setValues] = useState<Record<string, string>>({});
  const [error, setError] = useState<string | null>(null);
  const navigate = useNavigate();
  const spec = agents.find((a) => a.name === agent);

  useEffect(() => setValues(EXAMPLES[agent] ?? {}), [agent]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    try {
      const run = await api.startRun(agent, values);
      navigate(`/runs/${run.id}`);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }

  return (
    <form className="card new-run" onSubmit={submit} aria-label="Start a run">
      <h2>Start a run</h2>
      <label>Agent
        <select value={agent} onChange={(e) => setAgent(e.target.value)}>
          {agents.map((a) => <option key={a.name} value={a.name}>{a.title}</option>)}
        </select>
      </label>
      {spec && <p className="muted small">{spec.description}</p>}
      {spec && Object.keys(spec.input_schema.properties).map((field) => (
        <label key={field}>{field}
          <input value={values[field] ?? ""} onChange={(e) => setValues({ ...values, [field]: e.target.value })}
            required={spec.input_schema.required?.includes(field)} />
        </label>
      ))}
      {spec && <p className="muted small">Tools: {spec.tools.join(", ")}</p>}
      {error && <p role="alert" className="error">{error}</p>}
      <button className="primary">Run agent</button>
    </form>
  );
}

export function RunsPage({ me }: { me: Me }) {
  const runs = usePoll(() => api.runs(), [], 3000);
  const agents = usePoll(api.agents, [], 60000, false);

  return (
    <>
      <header className="page-head">
        <h1>Agent runs</h1>
        <p className="muted">Every run is fully traced: each model turn, tool call, guardrail decision and approval.</p>
      </header>
      <div className="split">
        <section className="card grow">
          <table>
            <thead><tr><th>Agent</th><th>Status</th><th>Input</th><th>Trigger</th><th>Cost</th><th>Started</th></tr></thead>
            <tbody>
              {(runs.data ?? []).map((r) => (
                <tr key={r.id}>
                  <td><Link to={`/runs/${r.id}`}>{r.agent}</Link></td>
                  <td><StatusBadge status={r.status} /></td>
                  <td><code className="small">{JSON.stringify(r.input)}</code></td>
                  <td className="muted">{r.trigger}</td>
                  <td>${r.cost_usd.toFixed(4)}</td>
                  <td className="muted">{timeAgo(r.created_at)}</td>
                </tr>
              ))}
              {runs.data?.length === 0 && <tr><td colSpan={6} className="muted">No runs yet.</td></tr>}
            </tbody>
          </table>
        </section>
        {me.role !== "viewer" && agents.data && <NewRun agents={agents.data} />}
      </div>
    </>
  );
}
