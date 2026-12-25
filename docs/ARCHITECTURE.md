# Architecture

## Components

| Component | Responsibility | Scales by |
|---|---|---|
| API (FastAPI) | Auth, REST, webhook verification, enqueueing jobs | Stateless; ECS autoscaling on CPU |
| Worker | Ingestion (chunk + embed) and agent runs | More tasks; Redis distributes jobs |
| MCP servers | Tools over GitHub / CI / tickets / context | In-process per run; stdio for external clients |
| Postgres + pgvector | Users, runs, traces, approvals, chunks, embeddings | Vertical, then read replicas; HNSW index |
| Redis | Job queue (at-least-once via BLMOVE + processing list + leases, 3 attempts, dead-letter list) | Single node is plenty at this scale |

## Flow 1: ingestion

1. `POST /api/repos/{id}/ingest`, or a GitHub `push` webhook (HMAC-verified), enqueues `ingest_repo`.
2. The worker pulls files through the integration backend. A push only re-indexes the changed paths.
3. `chunk_file` splits by structure: Python AST (one function or class per chunk, decorators kept), TS declarations, Markdown sections, and windows around error lines in CI logs. Long chunks are split with overlap.
4. Chunks are embedded (`HashingEmbedder` offline, OpenAI in prod) and upserted into pgvector. A generated `tsvector` column feeds keyword search.

## Flow 2: an agent run

```
POST /api/runs ─► AgentRun(queued) ─► queue ─► worker: AgentRunner.start()
   loop:
     budget check (steps, $)                          ─► fail run if exceeded
     LLM.complete(system, messages, allowed tools)    ─► RunStep(llm)
     for each tool call:
       submit_result?  validate vs output schema       ─► done (or send the error back to the model)
       guardrail: allow-list + JSON-schema args        ─► blocked → error returned to the model
       write tool (MCP readOnlyHint=false)?            ─► save state, Approval(pending), status awaiting_approval, return
       call tool via MCP client                        ─► redact secrets, flag injection ─► RunStep(tool)
POST /api/approvals/{id}/approve ─► queue ─► worker: AgentRunner.resume() ─► executes the call, continues the loop
```

The whole conversation, plus any queued tool calls, is stored in `AgentRun.state`, so resuming doesn't depend on process memory.

## Flow 3: retrieval

`search(team_id, query)` → vector top-20 + keyword top-20 → reciprocal rank fusion (k = 60) → rerank: query-term coverage, exact phrase match (error messages), file named in the query (stack traces), symbol match → top-k. Team isolation is a `WHERE team_id = …` on both legs, and the eval asserts zero cross-team results.

## Data model

`teams` 1-n `users` (role) · `teams` 1-n `repositories` 1-n `chunks` (+ `chunk_embeddings` in pgvector) · `agent_runs` 1-n `run_steps` (the trace) · `agent_runs` 1-n `approvals` · `audit_events` (who did what) · `eval_reports`.

## Security model

- JWT (HS256) with role claims, re-checked against the DB on every request. Roles: viewer < engineer < admin.
- Every query filters by the caller's team. Other teams' objects return 404 so their existence isn't revealed.
- GitHub webhooks need a valid `X-Hub-Signature-256` (constant-time compare).
- Agents: least-privilege tool lists. Writes need a human. Tool output is treated as untrusted data (redaction and injection flags), and file reads are confined to the repo root (path traversal is tested).
- Prod refuses to start with default secrets. Secrets come from AWS Secrets Manager, the RDS password is managed and rotated by RDS, and deploys use GitHub OIDC.

## Observability

- **Product-level:** every run's trace (LLM turns, tool calls with latency, guardrail decisions, approvals), tokens and cost, all visible in the UI.
- **System-level:** OpenTelemetry spans `agent.run > llm.complete / tool.call` plus FastAPI request spans, exported over OTLP (Jaeger locally, any OTLP backend in AWS). `/healthz` for liveness, `/readyz` checks the DB and index.
- **Quality-level:** eval reports per commit on the Evals page.
