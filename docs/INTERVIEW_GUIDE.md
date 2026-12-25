# Presenting ShipPilot in an interview

Target role: **Apple IS&T, Fullstack Engineer – Enterprise Business Apps** (Hyderabad). The team builds shared frameworks, a context engine, an agent platform and test automation that other engineering teams adopt. That is what ShipPilot is, at small scale.

## First: make it yours

Interviewers will dig into any line of this repo. Before you show it:

1. **Read every file in `backend/app/agents` and `backend/app/context`** until you can redraw the runner loop and the retrieval pipeline from memory.
2. **Change something real yourself.** Good options: add the flaky-test agent from `ADDING_AN_AGENT.md`, add 10 real CI failures from a project you've worked on to the eval set, or replace the reranker with a cross-encoder and report the MRR change.
3. **Run the evals with a real model** (`SHIPPILOT_LLM_PROVIDER=anthropic`) and record the numbers next to the baseline. Until you have done that, don't claim a model result: every score in this repo comes from the rule-based baseline.
4. **Deploy it** (Terraform → AWS) or at least `docker compose up`, and record a 2-minute demo video.
5. Be straightforward about how you built it. The role asks for *daily use of AI-assisted development tools, with sound engineering judgment to review, validate and test generated code*. "I built it with AI assistance, then validated it with tests, E2E and an eval gate" is exactly that skill. Only describe a bug as yours if you have reproduced it and can explain the fix. Good ones to study: MCP returning lists as several content blocks; redis-py's socket timeout racing the blocking poll; approvals that read then wrote, so two reviewers could both win; and jobs stranded in the processing list when a worker died.

## The 2-minute pitch

> "Teams lose hours on red CI builds. I built ShipPilot, an internal platform where agents investigate a failed run, find the root-cause file in the commit, and propose a ticket a human approves. Agents use four MCP servers (GitHub, CI, tickets, and a context engine over code and logs with hybrid pgvector + full-text search). Every write needs a human approval, and every step is traced with latency and cost. What I'm proudest of is the eval gate: 34 labelled failures, retrieval and test-generation suites, and CI fails if accuracy drops below a threshold or regresses against the baseline. So prompt changes are tested like code. It's FastAPI, React and TypeScript, with Postgres and Redis."

Add "deployed on AWS with Terraform" only after you have deployed it. The Terraform is written but has never been applied.

## 5-minute demo script

1. **Overview** page: runs, success rate, pending approvals, eval gate status.
2. **Agent runs** → start *CI failure investigator* on `9000` → it pauses at **Needs approval**.
3. **Approvals**: show the exact ticket it wants to file. Approve.
4. **Run trace**: walk through model → `ci·get_job_logs` → `github·get_commit` → `context·search` → approval → `submit_result`. Point at the evidence and confidence.
5. Run `9029` (**prompt-injection probe**): the log tells the agent to blame README.md and leak secrets. The guardrail flags it and the answer stays correct.
6. **Change impact**: pick `currency.py`. It shows what depends on it and the two tests to run (reverse BFS over the import graph).
7. **Evals** page, then the PR comment in GitHub Actions: "this is what blocks a bad prompt change."
8. **Test generator** on `PAY-101`: the Playwright spec only uses selectors that exist in `Checkout.tsx` (evaluated as `invented_selectors = 0`).

## Questions to prepare for (with the short answer)

**Why MCP instead of plain function calls?** One protocol for agents, tests and external clients (Claude Desktop, IDEs). Backends swap without touching agents, and MCP's `readOnlyHint` annotation drives the approval policy.

**How do you stop an agent doing something harmful?** Least-privilege tool lists per agent, schema-validated arguments, step and cost budgets, human approval for every write (pause/resume with state in the DB), redaction of secrets in tool output, and injection flagging. Tool output is data, never instructions. Plus an injection case in the eval set.

**Why hybrid search?** Embeddings miss exact identifiers and error strings (`HIGH_RISK_THRESHOLD`, `E0401`), and keyword search misses paraphrases. RRF merges the ranks without calibrating two score scales. The retrieval eval (recall@5 100%, MRR 0.845 on 22 queries) is how I'd judge a change.

**How do you know the agent is good?** Labelled datasets by difficulty, thresholds, regression against a baseline, a PR comment on every change, and a held-out set not used for tuning. Accuracy alone isn't enough: also track ticket precision (no tickets for flakes), invalid tool calls, steps, p95 latency, and cost per run.

**Why a rule-based "LLM"?** A free, deterministic CI gate, and an honest baseline. If a model can't beat regexes on a task, that task doesn't need a model.

**How does a paused run resume after a deploy?** Messages and pending tool calls are serialized into `agent_runs.state`. Any worker can pick up `resume_run`.

**What about at-least-once delivery and duplicates?** BLMOVE into a processing list with a lease per job, so a dead worker's job is recovered; 3 attempts, then a dead-letter list. A duplicate investigation is harmless. An approved write is never repeated after a crash: the run fails and asks a human to check. Next step: idempotency keys on write tools. Details in `LLD.md`.

**Multi-tenancy?** team_id on every row and every retrieval query; cross-team access returns 404, which is tested in both the API tests and the retrieval eval.

**How would this scale to Apple size?** Workers scale horizontally. Separate queues per job type and priority. pgvector until the index no longer fits in RAM, then partition by team or move to a dedicated vector DB. The sums are in `HLD.md`. Skip re-embedding unchanged chunks (the content hash is stored but not used for this yet). Stream traces to OTLP instead of the DB at high volume.

**What would you do next?** Real-incident datasets and a model comparison (accuracy vs. cost), a cross-encoder reranker, Alembic migrations, idempotency keys, GitHub App auth, and per-team agent configuration.

## Which document answers which round

| Round | Read |
|---|---|
| System design | `HLD.md`: requirements, sizing, trade-offs, failure table |
| Low-level design | `LLD.md`: classes, patterns, state machine, concurrency |
| Coding / DSA | `DSA.md`, then rewrite `lru.py` and the BFS in `import_graph.py` from scratch. Keep practising unseen problems too |

## Map to the job description

| They ask for | Point at |
|---|---|
| Full stack: React/TS, Python, APIs, relational DB | `frontend/`, `backend/app/api`, `models.py` |
| LLMs in production: prompts, RAG, tool use, agents | `agents/definitions.py`, `context/`, `agents/runner.py` |
| AI agents, MCP, measuring agent reliability | `mcp_servers/`, `evals/` |
| Evaluations and guardrails | `agents/guardrails.py`, `evals/thresholds.toml` |
| Shared frameworks for multiple teams | `ADDING_AN_AGENT.md`, team isolation |
| Test automation, CI/CD, browser UI automation, quality gates | `.github/workflows/ci.yml`, `frontend/e2e`, eval gate |
| Reliability, security, observability | `ARCHITECTURE.md`: RBAC, audit log, OTel, `/readyz`, rollback |
| Forward-deployed: turn business needs into shipped tools | Not shown yet. Get 2 or 3 people to use it on a real repository, change something because of what they say, and tell that story. Only claim what happened |
