import { useState } from "react";
import { Link } from "react-router-dom";
import { api, type Approval, type Me } from "../api";
import { Json, timeAgo, usePoll } from "../components/ui";

function ApprovalCard({ a, canDecide, onDone }: { a: Approval; canDecide: boolean; onDone: () => void }) {
  const [busy, setBusy] = useState(false);
  const [reason, setReason] = useState("");
  const decide = async (approve: boolean) => {
    setBusy(true);
    try {
      await (approve ? api.approve(a.id) : api.reject(a.id, reason));
    } finally {
      setBusy(false);
      onDone();
    }
  };
  return (
    <article className="card approval" aria-label={`Approval for ${a.tool}`}>
      <div className="approval-head">
        <strong>{a.tool.replace("__", " → ")}</strong>
        <span className="muted small">{timeAgo(a.created_at)} · run <Link to={`/runs/${a.run_id}`}>{a.run_id.slice(0, 8)}</Link></span>
      </div>
      <Json value={a.arguments} />
      {a.status === "pending" ? (
        canDecide && (
          <div className="approval-actions">
            <input placeholder="Reason (optional, for rejections)" value={reason} onChange={(e) => setReason(e.target.value)} />
            <button className="danger" disabled={busy} onClick={() => decide(false)}>Reject</button>
            <button className="primary" disabled={busy} onClick={() => decide(true)}>Approve</button>
          </div>
        )
      ) : (
        <p className="muted small">{a.status} by {a.decided_by}</p>
      )}
    </article>
  );
}

export function ApprovalsPage({ me }: { me: Me }) {
  const [tab, setTab] = useState<"pending" | "approved" | "rejected">("pending");
  const { data, reload } = usePoll(() => api.approvals(tab), [tab], 3000);
  return (
    <>
      <header className="page-head">
        <h1>Approvals</h1>
        <p className="muted">Agents never write to GitHub or the tracker on their own. Every write waits here.</p>
      </header>
      <div className="tabs" role="tablist">
        {(["pending", "approved", "rejected"] as const).map((t) => (
          <button key={t} role="tab" aria-selected={tab === t} className={tab === t ? "active" : ""} onClick={() => setTab(t)}>{t}</button>
        ))}
      </div>
      {(data ?? []).map((a) => <ApprovalCard key={a.id} a={a} canDecide={me.role !== "viewer"} onDone={reload} />)}
      {data?.length === 0 && <p className="muted">Nothing {tab}.</p>}
    </>
  );
}
