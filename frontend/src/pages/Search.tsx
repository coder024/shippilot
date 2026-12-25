import { useState, type FormEvent } from "react";
import { api, type SearchHit } from "../api";

export function SearchPage() {
  const [q, setQ] = useState("outside refund window");
  const [hits, setHits] = useState<SearchHit[] | null>(null);
  const [ms, setMs] = useState<number | null>(null);

  async function submit(e: FormEvent) {
    e.preventDefault();
    const t0 = performance.now();
    setHits(await api.search(q));
    setMs(Math.round(performance.now() - t0));
  }

  return (
    <>
      <header className="page-head">
        <h1>Code search</h1>
        <p className="muted">The same hybrid retrieval agents use: vector + keyword search, fused and reranked.</p>
      </header>
      <form className="searchbar" onSubmit={submit} role="search">
        <input aria-label="Search query" value={q} onChange={(e) => setQ(e.target.value)}
          placeholder="An error message, identifier or question" />
        <button className="primary">Search</button>
      </form>
      {ms !== null && <p className="muted small">{hits?.length} results in {ms} ms</p>}
      {(hits ?? []).map((h) => (
        <article key={h.chunk_id} className="card hit">
          <div className="hit-head">
            <code>{h.path}:{h.start_line}-{h.end_line}</code>
            {h.symbol && <span className="tag">{h.symbol}</span>}
            <span className="tag">{h.kind}</span>
            <span className="muted small">score {h.score.toFixed(3)}</span>
          </div>
          <pre className="code">{h.content}</pre>
        </article>
      ))}
    </>
  );
}
