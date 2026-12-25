export type RunStatus = "queued" | "running" | "awaiting_approval" | "succeeded" | "failed" | "rejected";

export interface Me { id: string; email: string; role: "admin" | "engineer" | "viewer"; team_id: string; team_name: string }
export interface Agent {
  name: string; title: string; description: string; tools: string[];
  input_schema: { properties: Record<string, { type?: string }>; required?: string[] };
  output_schema: Record<string, unknown>;
}
export interface Run {
  id: string; agent: string; status: RunStatus; input: Record<string, unknown>;
  output: Record<string, unknown> | null; error: string | null; trigger: string; started_by: string;
  input_tokens: number; output_tokens: number; cost_usd: number; created_at: string; finished_at: string | null;
}
export interface Step {
  index: number; kind: "llm" | "tool" | "guardrail" | "approval" | "final"; name: string;
  input: unknown; output: unknown; latency_ms: number; ok: boolean; created_at: string;
}
export interface RunDetail extends Run { steps: Step[] }
export interface Approval {
  id: string; run_id: string; tool: string; arguments: Record<string, unknown>; reason: string;
  status: "pending" | "approved" | "rejected"; decided_by: string | null; created_at: string;
}
export interface SearchHit {
  chunk_id: string; path: string; symbol: string | null; kind: string; start_line: number; end_line: number;
  score: number; content: string;
}
export interface Repo { id: string; name: string }
export interface RepoGraph { files: string[]; edges: number; cycles: string[][] }
export interface Impact { affected: { path: string; distance: number; via: string }[]; tests: string[] }
export interface EvalReport {
  id: number; suite: string; git_sha: string; llm: string; metrics: Record<string, unknown>;
  passed_gate: boolean; created_at: string;
}
export interface Metrics {
  total_runs: number; status_counts: Record<string, number>; pending_approvals: number; total_cost_usd: number;
  agents: Record<string, { runs: number; succeeded: number; cost_usd: number; success_rate: number | null;
    p50_seconds: number | null; p95_seconds: number | null }>;
}

const TOKEN_KEY = "shippilot.token";

export const auth = {
  get token() { return localStorage.getItem(TOKEN_KEY); },
  set(token: string) { localStorage.setItem(TOKEN_KEY, token); },
  clear() { localStorage.removeItem(TOKEN_KEY); },
};

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers: Record<string, string> = { "Content-Type": "application/json" };
  if (auth.token) headers.Authorization = `Bearer ${auth.token}`;
  const res = await fetch(`/api${path}`, { ...init, headers: { ...headers, ...(init.headers as object) } });
  if (res.status === 401) {
    auth.clear();
    if (!location.pathname.startsWith("/login")) location.assign("/login");
  }
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, body.detail ?? res.statusText);
  }
  return res.json() as Promise<T>;
}

const post = <T>(path: string, body: unknown = {}) => request<T>(path, { method: "POST", body: JSON.stringify(body) });

export const api = {
  login: (email: string, password: string) =>
    post<{ access_token: string; role: string }>("/auth/login", { email, password }),
  me: () => request<Me>("/me"),
  agents: () => request<Agent[]>("/agents"),
  runs: (status?: string) => request<Run[]>(`/runs${status ? `?status=${status}` : ""}`),
  run: (id: string) => request<RunDetail>(`/runs/${id}`),
  startRun: (agent: string, input: Record<string, unknown>) => post<Run>("/runs", { agent, input }),
  approvals: (status = "pending") => request<Approval[]>(`/approvals?status=${status}`),
  approve: (id: string) => post<Approval>(`/approvals/${id}/approve`),
  reject: (id: string, reason: string) => post<Approval>(`/approvals/${id}/reject`, { reason }),
  search: (q: string) => request<SearchHit[]>(`/search?q=${encodeURIComponent(q)}&k=8`),
  repos: () => request<Repo[]>("/repos"),
  graph: (repo: string) => request<RepoGraph>(`/repos/${repo}/graph`),
  impact: (repo: string, path: string) =>
    request<Impact>(`/repos/${repo}/impact?path=${encodeURIComponent(path)}`),
  metrics: () => request<Metrics>("/metrics/summary"),
  evals: () => request<EvalReport[]>("/evals?limit=50"),
};
