import { useEffect, useState } from "react";
import type { RunStatus } from "../api";

const STATUS_LABEL: Record<RunStatus, string> = {
  queued: "Queued", running: "Running", awaiting_approval: "Needs approval", succeeded: "Succeeded",
  failed: "Failed", rejected: "Rejected",
};

export function StatusBadge({ status }: { status: RunStatus }) {
  return <span className={`badge badge-${status}`}>{STATUS_LABEL[status] ?? status}</span>;
}

export function Json({ value, collapsed = false }: { value: unknown; collapsed?: boolean }) {
  const [open, setOpen] = useState(!collapsed);
  const text = JSON.stringify(value, null, 2);
  if (value === null || value === undefined) return <span className="muted">-</span>;
  if (!open) {
    return <button className="link" onClick={() => setOpen(true)}>Show {text.length > 80 ? `${text.length} chars` : "details"}</button>;
  }
  return <pre className="json">{text}</pre>;
}

export function Stat({ label, value, hint }: { label: string; value: string | number; hint?: string }) {
  return (
    <div className="stat">
      <div className="stat-value">{value}</div>
      <div className="stat-label">{label}</div>
      {hint && <div className="stat-hint">{hint}</div>}
    </div>
  );
}

export function timeAgo(iso: string): string {
  const s = (Date.now() - new Date(iso.endsWith("Z") || iso.includes("+") ? iso : `${iso}Z`).getTime()) / 1000;
  if (s < 60) return `${Math.max(0, Math.round(s))}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

/** Fetch on mount and every `intervalMs` while `active` is true. */
export function usePoll<T>(load: () => Promise<T>, deps: unknown[], intervalMs = 2000, active = true) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    let alive = true;
    load().then((d) => alive && (setData(d), setError(null))).catch((e) => alive && setError(String(e.message ?? e)));
    return () => { alive = false; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [...deps, tick]);
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setTick((t) => t + 1), intervalMs);
    return () => clearInterval(id);
  }, [active, intervalMs]);
  return { data, error, reload: () => setTick((t) => t + 1) };
}
