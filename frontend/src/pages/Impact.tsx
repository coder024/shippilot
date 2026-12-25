import { useEffect, useState } from "react";
import { api, type Impact, type Repo, type RepoGraph } from "../api";

const isTest = (path: string) => /(^|\/)test_|\.(test|spec)\./.test(path);

export function ImpactPage() {
  const [repo, setRepo] = useState<Repo | null>(null);
  const [graph, setGraph] = useState<RepoGraph | null>(null);
  const [file, setFile] = useState("");
  const [impact, setImpact] = useState<Impact | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    (async () => {
      const [first] = await api.repos();
      if (!first) return setError("No repository is connected yet.");
      const g = await api.graph(first.id);
      setRepo(first);
      setGraph(g);
      setFile(g.files.find((f) => f.endsWith("currency.py") && !isTest(f)) ?? g.files[0] ?? "");
    })().catch((e) => setError(e.message));
  }, []);

  useEffect(() => {
    if (!repo || !file) return;
    let current = true; // a slow answer for the previous file must not overwrite this one
    api.impact(repo.id, file).then((i) => current && setImpact(i)).catch((e) => current && setError(e.message));
    return () => { current = false; };
  }, [repo, file]);

  const levels = new Map<number, Impact["affected"]>();
  for (const a of impact?.affected ?? []) levels.set(a.distance, [...(levels.get(a.distance) ?? []), a]);

  return (
    <>
      <header className="page-head">
        <h1>Change impact</h1>
        <p className="muted">Pick a file to see what depends on it and which tests to run. Follows static imports only.</p>
      </header>
      {error && <p role="alert" className="error">{error}</p>}
      {graph && (
        <>
          <label className="impact-pick">Changed file
            <select value={file} onChange={(e) => setFile(e.target.value)}>
              {graph.files.map((f) => <option key={f}>{f}</option>)}
            </select>
          </label>
          <p className="muted small">
            {repo?.name}: {graph.files.length} files, {graph.edges} imports,{" "}
            {graph.cycles.length ? `${graph.cycles.length} import cycle(s)` : "no import cycles"}
          </p>
        </>
      )}
      {impact && (
        <section className="impact" aria-label="Affected files">
          <div className="card"><h2>Changed</h2><code>{file}</code></div>
          {[...levels].map(([distance, files]) => (
            <div key={distance} className="card">
              <h2>{distance === 1 ? "Imports it directly" : `${distance} steps away`}</h2>
              <ul>
                {files.map((a) => (
                  <li key={a.path}>
                    <code>{a.path}</code> {isTest(a.path) && <span className="tag">test</span>}
                    {distance > 1 && <div className="muted small">through {a.via}</div>}
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </section>
      )}
      {impact && (
        <section className="card" aria-label="Tests to run">
          <h2>Tests to run</h2>
          {impact.tests.length ? <pre className="code">{impact.tests.join("\n")}</pre>
            : <p className="muted">No test imports this file, directly or indirectly.</p>}
        </section>
      )}
    </>
  );
}
