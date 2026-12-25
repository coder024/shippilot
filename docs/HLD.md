# High-level design

How ShipPilot is shaped, and what changes when it grows. Practise drawing this from memory in 10 minutes.

## 1. Requirements

**Functional:** investigate failed CI runs, generate UI tests from tickets, judge release readiness, search code, show what a change affects. Every write needs a human.

**Non-functional:** no write without approval; no data across teams; a dead worker loses no work; API answers fast while agents take minutes; quality is measured on every change.

## 2. Shape

```mermaid
flowchart LR
  UI[React + TypeScript] --> API[FastAPI, stateless]
  GH[GitHub webhook, HMAC] --> API
  API --> PG[(Postgres + pgvector)]
  API --> Q[(Redis queue + leases)]
  Q --> W[Workers: ingestion and agent runs]
  W --> PG
  W --> LLM[LLM provider]
  W --> MCP[MCP servers: github, ci, tickets, context]
```

The one decision everything follows from: **agent runs are slow (minutes) and HTTP requests must be fast**, so the API only records intent and enqueues. All run state lives in Postgres, so API and workers are both disposable.

## 3. Sizing exercise

These are assumptions to practise with, not measurements. Change them and redo the sums.

| Assumption | Value |
|---|---|
| Teams / repositories | 500 / 2,000 |
| Chunks per repository | 2,000 |
| CI runs per repository per day, failing | 20, 15% |
| Peak over average | 5x |
| One investigation with a real model | 60 s, 48k input + 2k output tokens |

- **Investigations:** 2,000 x 20 x 0.15 = 6,000/day = 0.07/s on average, 0.35/s at peak.
- **Workers:** 0.35/s x 60 s = 21 in flight at peak (Little's law). One worker runs one job at a time, so about 21, plus headroom.
- **Vectors:** 2,000 x 2,000 = 4M chunks. At 1,536 dimensions x 4 bytes that is about 25 GB raw, plus an HNSW index of similar size. One large Postgres holds it, but the index should fit in RAM.
- **Model cost:** at $3 / $15 per million tokens, about $0.17 per run, or about $1,050/day. **The model is the main cost, not the servers**, which is why there is a budget per run and an eval report that tracks cost.

## 4. Key decisions

| Decision | Alternative | Why this one | When I'd switch |
|---|---|---|---|
| pgvector | Dedicated vector DB | One database, transactional with chunks, SQL team filter | Index no longer fits in one machine's RAM |
| Redis list + leases | SQS, Kafka, Celery | Small enough to explain fully, no extra service | Need replay (Kafka) or managed durability (SQS) |
| Shared tables with `team_id` | Database per team | Cheap, simple migrations | Contractual isolation, or one very large team |
| Hybrid search + RRF | Vectors only | Vectors miss exact error codes and identifiers | Never dropped; the reranker is what I'd upgrade |
| Pause by saving state | Hold the worker while waiting | Approvals can take days; a waiting run costs nothing | - |
| React SPA + FastAPI | Next.js | Behind a login, so server rendering and SEO bring little; one backend, in Python with the agents | Public pages, or a team that wants a TypeScript backend-for-frontend |

## 5. What fails, and what happens

| Failure | Behaviour |
|---|---|
| Worker dies during an investigation | Lease expires (15 min), job is requeued, run starts over. Safe: nothing was written |
| Worker dies during an approved write | Run is marked failed with "check whether it was applied". Never repeated blindly |
| Job keeps failing | 3 attempts, then the dead-letter list |
| Two reviewers decide at once | One conditional UPDATE wins, the other gets 409 |
| Redis is down | Workers back off and retry. **Gap:** a run created meanwhile stays `queued`; the fix is a transactional outbox |
| LLM errors | The run fails with the error recorded. **Gap:** no retry with backoff yet |
| One user floods the API | Token bucket, 429 with `Retry-After` |

## 6. What breaks first at 10x

1. **Model spend and provider rate limits.** Route easy failures to a cheap model or the heuristic; cache results for identical failures.
2. **One queue for everything.** A large re-index delays investigations. Split queues by job type.
3. **The index's memory.** Partition by team, or reduce dimensions.
4. **Rate limits are per API process.** Move the bucket into a Redis script.
