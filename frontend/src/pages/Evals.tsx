import { api, type EvalReport } from "../api";
import { timeAgo, usePoll } from "../components/ui";

const KEY_METRIC: Record<string, string> = {
  ci_investigator: "root_cause_accuracy",
  retrieval: "recall_at_5",
  test_generator: "criteria_coverage",
  release_readiness: "accuracy",
};

function Trend({ reports, metric }: { reports: EvalReport[]; metric: string }) {
  const pts = reports.slice().reverse().map((r) => Number(r.metrics[metric] ?? 0));
  if (pts.length === 0) return null;
  const w = 220, h = 48, step = pts.length > 1 ? w / (pts.length - 1) : 0;
  const d = pts.map((v, i) => `${i ? "L" : "M"}${(i * step).toFixed(1)},${(h - v * h).toFixed(1)}`).join(" ");
  return (
    <svg width={w} height={h + 4} role="img" aria-label={`${metric} trend`} className="trend">
      <path d={d} fill="none" stroke="currentColor" strokeWidth="2" />
      {pts.map((v, i) => <circle key={i} cx={i * step} cy={h - v * h} r="2.5" />)}
    </svg>
  );
}

const ORDER = ["ci_investigator", "retrieval", "test_generator", "release_readiness"];
const RATIO = /(accuracy|rate|recall|coverage|precision|resisted|mrr|recall_at_5)$/;

function fmt(key: string, v: unknown): string {
  if (typeof v === "number" && RATIO.test(key) && v <= 1) return `${(v * 100).toFixed(1).replace(/\.0$/, "")}%`;
  return String(v);
}

export function EvalsPage() {
  const { data } = usePoll(api.evals, [], 30000, false);
  const bySuite: Record<string, EvalReport[]> = {};
  for (const r of data ?? []) (bySuite[r.suite] ??= []).push(r);

  return (
    <>
      <header className="page-head">
        <h1>Evals</h1>
        <p className="muted">
          Every pull request runs the eval suites in CI. A drop below the thresholds, or a regression vs. the baseline,
          fails the build. Reports are uploaded here.
        </p>
      </header>
      {Object.keys(bySuite).length === 0 && (
        <p className="muted">No reports yet. Run <code>python -m evals.run_evals --upload</code> or let CI upload them.</p>
      )}
      <div className="grid">
        {Object.entries(bySuite).sort(([a], [b]) => ORDER.indexOf(a) - ORDER.indexOf(b)).map(([suite, reports]) => {
          const latest = reports[0];
          const metric = KEY_METRIC[suite] ?? Object.keys(latest.metrics)[0];
          return (
            <section key={suite} className="card">
              <div className="suite-head">
                <h2>{suite}</h2>
                <span className={`badge ${latest.passed_gate ? "badge-succeeded" : "badge-failed"}`}>
                  {latest.passed_gate ? "gate passed" : "gate failed"}
                </span>
              </div>
              <p className="muted small">{latest.llm} · {latest.git_sha.slice(0, 7)} · {timeAgo(latest.created_at)}</p>
              <div className="metric-big">{fmt(metric, latest.metrics[metric])}<span className="muted small"> {metric}</span></div>
              {reports.length > 1 && <Trend reports={reports} metric={metric} />}
              <table className="small">
                <tbody>
                  {Object.entries(latest.metrics).filter(([, v]) => typeof v !== "object").map(([k, v]) => (
                    <tr key={k}><td className="muted">{k}</td><td>{fmt(k, v)}</td></tr>
                  ))}
                </tbody>
              </table>
            </section>
          );
        })}
      </div>
    </>
  );
}
