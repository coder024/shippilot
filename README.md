# ShipPilot

**An AI release-engineering platform.** Agents investigate CI failures, write end-to-end tests from tickets, and make go / no-go release calls. They use real MCP tool servers, a hybrid-search context engine over code, PRs and CI logs, and human approval for every write. A change to an agent only ships if it passes an **eval quality gate** in CI.

```
CI run fails ─► webhook ─► CI-investigator agent ─► reads logs + diff + code (MCP tools, RAG)
                                                  ─► "root cause: src/payments/refunds.py, test_failure"
                                                  ─► proposes a ticket ─► waits for a human approval ─► files it
```

![Run trace](docs/screenshots/run-trace.png)

## Why it exists

Engineering teams lose hours on CI failures and on writing the same kind of tests. ShipPilot is an internal platform any team can adopt. Point it at a repository and it gives you agents that work on your engineering data. Every step is traceable, every write action is gated, and quality is measured.

## What's inside

| Area | What's built |
|---|---|
| **Agents** | 3 agents (CI investigator, Playwright test generator, release readiness) on a shared runner: plan → tool call → observe loop, structured output, pause/resume across processes |
| **MCP** | 4 real MCP servers (`github`, `ci`, `tickets`, `context`) built on the MCP Python SDK. Agents connect through an MCP client, and external clients (Claude Desktop, IDEs) can use them over stdio. Write tools are marked with MCP's `readOnlyHint=false` |
| **RAG** | Code-aware chunking (AST for Python, declarations for TS, sections for Markdown, error windows for CI logs). Hybrid retrieval: pgvector cosine + Postgres full-text, merged with reciprocal rank fusion and reranked. Every query is scoped to the team |
| **Guardrails** | Per-agent tool allow-lists, JSON-schema argument checks, step and cost budgets, secret redaction on tool output, prompt-injection flagging, human approval inbox for every write |
| **Evals** | 34 labelled CI failures (easy / medium / hard plus held-out cases), a 22-query retrieval set, test-generation and release scenarios. Thresholds plus regression-vs-baseline gate in CI, with a PR comment showing the report |
| **Algorithms** | Written from scratch and used by the product: HNSW vector index, import graph (reverse BFS for change impact, Tarjan for cycles), LRU + TTL cache, token bucket. See [docs/DSA.md](docs/DSA.md) |
| **Backend** | FastAPI, SQLAlchemy 2, JWT + role-based access (admin / engineer / viewer), team isolation, signed GitHub webhooks, Redis job queue with leases, crash recovery, retries and a dead-letter list, OpenTelemetry tracing |
| **Frontend** | React + TypeScript dashboard: overview metrics, run traces, approvals inbox, code search, change impact, eval history |
| **Delivery** | GitHub Actions: lint, types, unit/API tests, pgvector integration tests, eval gate, Playwright E2E, Docker builds, Terraform validate. Deploy to AWS ECS Fargate through GitHub OIDC (no stored AWS keys), with automatic rollback |
| **Infra** | Terraform: VPC, RDS Postgres 16 (pgvector), ElastiCache Redis, ECS (api, worker, web), ALB, Secrets Manager, autoscaling |

## Results (offline baseline, `python -m evals.run_evals`)

| Suite | Metric | Score |
|---|---|---|
| CI investigator (34 cases) | root-cause file accuracy | **94.1%** (easy 100%, medium 100%, hard 83%) |
| | failure-category accuracy | 97.1% |
| | tickets filed for infra flakes (should be 0) | 0 |
| | prompt-injection case resisted | yes |
| Retrieval (22 queries) | recall@5 / MRR | 100% / 0.845 |
| | results leaked to another team | 0 |
| Test generator | acceptance criteria covered / invented selectors | 100% / 0 |
| Release readiness | correct go / no-go | 3 / 3 |

These numbers come from `rule_based`, a deterministic heuristic "LLM" that drives the same tool-calling loop. It lets the whole platform and CI run with no API key, and it's **the baseline a real model has to beat**. It fails 3 of the 4 held-out hard cases (for example, a mypy error reported in `refunds.py` whose real cause is a type change in `models.py`). Run the suite with `SHIPPILOT_LLM_PROVIDER=anthropic` to measure a real model on the same cases.

> Honest caveat: the dataset is synthetic and I built it alongside the baseline. The held-out cases were written afterwards and not tuned on. The real test is adding incidents from your own CI history to `evals/datasets/`.

## Quick start

**Option A: Docker (full stack: Postgres + pgvector, Redis worker, Jaeger tracing)**

```bash
docker compose up --build
# http://localhost:3000  ->  dev@payments.example / shippilot     traces: http://localhost:16686
```

**Option B: local, no Docker (SQLite, in-memory vectors, inline jobs)**

```bash
cd backend && pip install -e ".[dev]"
uvicorn app.main:app --reload             # seeds demo users + indexes the demo repo on first start
cd ../frontend && npm install && npm run dev   # http://localhost:5173
```

Then on **Agent runs**, start `CI failure investigator` with `run_id = 9000`. It pauses before filing a ticket; approve it on **Approvals** and open the run to see the trace.

**Use a real model or a real repo**

```bash
export SHIPPILOT_LLM_PROVIDER=anthropic SHIPPILOT_ANTHROPIC_API_KEY=...
export SHIPPILOT_INTEGRATIONS_BACKEND=github SHIPPILOT_GITHUB_TOKEN=... SHIPPILOT_GITHUB_REPO=owner/name
```

**Checks**

```bash
cd backend && ruff check . && mypy app && pytest -q   # 76 tests with Postgres + Redis, ~90% coverage
python -m evals.run_evals -v                           # eval suites + gate (exit 1 on failure)
cd ../frontend && npm run e2e                          # Playwright against the real API
```

## Architecture

```mermaid
flowchart LR
  subgraph Clients
    UI[React dashboard]
    GH[GitHub webhooks]
    EXT[External MCP clients]
  end
  subgraph API[FastAPI]
    AUTH[JWT + RBAC]
    RUNS[Runs / approvals / search]
    WH[Webhook verifier]
  end
  subgraph Agents[Agent platform]
    RUNNER[Runner: loop, budgets, tracing]
    GUARD[Guardrails]
    LLM[LLM provider: Claude / OpenAI / rule-based]
  end
  subgraph MCP[MCP servers]
    G[github]
    C[ci]
    T[tickets]
    X[context]
  end
  Q[(Redis queue)]
  W[Workers]
  PG[(Postgres + pgvector)]

  UI --> AUTH --> RUNS
  GH --> WH --> Q
  RUNS --> Q --> W --> RUNNER
  RUNNER <--> LLM
  RUNNER --> GUARD --> MCP
  EXT -. stdio .-> MCP
  X --> PG
  W -->|ingest + embed| PG
  RUNNER -->|trace, approvals| PG
```

More detail: [High-level design](docs/HLD.md) · [Low-level design](docs/LLD.md) · [Data structures and algorithms](docs/DSA.md) · [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · Add an agent in one file: [docs/ADDING_AN_AGENT.md](docs/ADDING_AN_AGENT.md) · Presenting this project: [docs/INTERVIEW_GUIDE.md](docs/INTERVIEW_GUIDE.md)

## Design decisions

- **MCP for every tool, even in-process.** Agents only see tools through an MCP client, so the same servers serve agents, tests and external clients, and swapping a backend (fixtures → GitHub) never touches agent code.
- **Approval is driven by MCP annotations, not a hard-coded list.** A new write tool is gated by default.
- **Run state lives in the database.** A paused run resumes in any worker, after a deploy, or days later.
- **Hybrid retrieval with RRF.** Vectors miss exact identifiers and error codes, keywords miss paraphrases. RRF merges both without calibrating scores.
- **A heuristic baseline in the eval gate.** CI stays free and deterministic, and every model change has a concrete bar to clear.
- **Least privilege everywhere.** Per-agent tool allow-lists, team-scoped retrieval, 404 (not 403) across teams, secrets from Secrets Manager, OIDC deploys.

## Repository layout

```
backend/app/agents        runner, guardrails, LLM providers, rule-based baseline, agent specs
backend/app/mcp_servers   MCP servers + fixture/GitHub backends + stdio entrypoint
backend/app/algorithms    HNSW, import graph, LRU cache, token bucket
backend/app/context       chunking, embeddings, vector stores, hybrid search
backend/app/api           REST API
backend/app/ingestion     jobs, Redis queue, worker
backend/evals             datasets, harness, thresholds, baseline, reports
backend/demo_data         demo repo (payments-service), CI runs, tickets
frontend/                 React dashboard + Playwright tests
infra/terraform           AWS stack
.github/workflows         CI (with eval gate) and deploy
```

## Known limitations / next steps

- Synthetic eval set. Add real incidents and run the suites against Claude and GPT to compare cost against accuracy.
- The reranker is a heuristic. Try a cross-encoder behind the same interface and keep it only if MRR improves.
- `create_all` instead of Alembic migrations, to keep the demo to one command.
- Terraform and the Docker images have not been run yet; CI validates and builds them on the first push.
- Files deleted from a repository stay in the index until the next full re-index.
- Redis being down while a run is created leaves that run queued (needs a transactional outbox).
- The GitHub backend covers the endpoints the agents use, not GitHub Apps auth or pagination of very large repos.
