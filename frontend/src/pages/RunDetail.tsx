import { Link, useParams } from "react-router-dom";
import { api, type Step } from "../api";
import { Json, StatusBadge, usePoll } from "../components/ui";

const KIND_LABEL: Record<Step["kind"], string> = {
  llm: "Model", tool: "Tool call", guardrail: "Guardrail", approval: "Approval", final: "Result",
};

function Output({ output }: { output: Record<string, unknown> }) {
  const code = typeof output.test_code === "string" ? output.test_code : null;
  const rest = Object.fromEntries(Object.entries(output).filter(([k]) => k !== "test_code"));
  return (
    <>
      <dl className="kv">
        {Object.entries(rest).map(([k, v]) => (
          <div key={k}><dt>{k}</dt><dd>{Array.isArray(v) ? (
            <ul>{v.map((x, i) => <li key={i}>{String(x)}</li>)}</ul>
          ) : typeof v === "object" && v !== null ? <Json value={v} /> : String(v)}</dd></div>
        ))}
      </dl>
      {code && <pre className="code">{code}</pre>}
    </>
  );
}

export function RunDetailPage() {
  const { id = "" } = useParams();
  const { data: run, error } = usePoll(() => api.run(id), [id], 1500);
  if (error) return <p className="error">{error}</p>;
  if (!run) return <p className="muted">Loading…</p>;
  const totalMs = run.steps.reduce((s, x) => s + x.latency_ms, 0);

  return (
    <>
      <header className="page-head">
        <Link to="/runs" className="muted small">← All runs</Link>
        <h1>{run.agent} <StatusBadge status={run.status} /></h1>
        <p className="muted">
          Input <code>{JSON.stringify(run.input)}</code> · started by {run.started_by} via {run.trigger} ·{" "}
          {run.input_tokens + run.output_tokens} tokens · ${run.cost_usd.toFixed(4)} · {Math.round(totalMs)} ms in steps
        </p>
      </header>

      {run.status === "awaiting_approval" && (
        <div className="callout">This run is paused until someone approves its write action.{" "}
          <Link to="/approvals">Open approvals</Link></div>
      )}
      {run.error && <pre className="callout error">{run.error}</pre>}

      {run.output && (
        <section className="card" aria-label="Result">
          <h2>Result</h2>
          <Output output={run.output} />
        </section>
      )}

      <section className="card">
        <h2>Trace</h2>
        <ol className="trace">
          {run.steps.map((s) => (
            <li key={s.index} className={`step step-${s.kind} ${s.ok ? "" : "step-bad"}`}>
              <div className="step-head">
                <span className="step-kind">{KIND_LABEL[s.kind]}</span>
                <strong>{s.name.replace("__", " · ")}</strong>
                <span className="muted small">{s.latency_ms ? `${s.latency_ms} ms` : ""}</span>
              </div>
              {s.input != null && <div className="step-io"><span className="muted small">in</span><Json value={s.input} collapsed /></div>}
              {s.output != null && <div className="step-io"><span className="muted small">out</span><Json value={s.output} collapsed={s.kind !== "guardrail" && s.kind !== "approval"} /></div>}
            </li>
          ))}
        </ol>
      </section>
    </>
  );
}
