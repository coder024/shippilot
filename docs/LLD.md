# Low-level design

## Core classes

```mermaid
classDiagram
  class LLM { <<protocol>> +complete() }
  class VectorStore { <<protocol>> +upsert() +search_vector() +search_keyword() }
  class IntegrationBackend { <<protocol>> +get_commit() +create_issue() }
  class TaskQueue { <<protocol>> +enqueue() }
  LLM <|.. AnthropicLLM
  LLM <|.. OpenAILLM
  LLM <|.. RuleBasedLLM
  VectorStore <|.. MemoryVectorStore
  MemoryVectorStore <|-- HnswVectorStore
  VectorStore <|.. PgVectorStore
  IntegrationBackend <|.. FixtureBackend
  IntegrationBackend <|.. GitHubBackend
  TaskQueue <|.. InlineQueue
  TaskQueue <|.. RedisQueue
  AgentRunner --> LLM
  AgentRunner --> Guardrails
  AgentRunner --> ToolRegistry
  ContextEngine --> VectorStore
  ContextEngine --> LRUCache
  HnswVectorStore --> HNSWIndex
```

## Patterns, and the problem each one solves

| Pattern | Where | Problem it solves |
|---|---|---|
| Strategy | `LLM`, `VectorStore`, `Embedder` | Swap the model or store by config; tests run offline |
| Adapter | `AnthropicLLM._to_wire`, `OpenAILLM._to_wire` | Two providers, one internal message format |
| Factory | `get_llm`, `get_queue`, `get_context_engine` | One place decides which implementation is built |
| Command | Queue jobs `{job, payload}` | Work travels between processes, and can be retried |
| Memento | `AgentRun.state` | A paused run resumes in a different process |
| Registry | `AGENTS`, `ToolRegistry` | Add an agent or tool without editing the runner |

SOLID in one line each: the runner only runs the loop (S); a new agent is a new `AgentSpec` (O); any `VectorStore` passes the same retrieval eval (L); protocols stay small (I); `AgentRunner` receives its LLM and backend (D).

## Run lifecycle

```mermaid
stateDiagram-v2
  [*] --> queued
  queued --> running: worker picks it up
  running --> awaiting_approval: agent wants to write
  awaiting_approval --> running: approved or rejected
  running --> succeeded: valid submit_result
  running --> failed: error, budget, or crash during a write
```

A rejection does not end the run: the agent is told, and finishes without the write.

## Concurrency, step by step

**Approvals.** Reading `pending` and then writing `approved` lets two reviewers both succeed. It is now one statement:

```sql
UPDATE approvals SET status = 'approved' WHERE id = :id AND status = 'pending'
```

Row count 1 means you won; 0 means 409. `test_simultaneous_decisions_have_exactly_one_winner` fires 8 decisions at once.

**Queue.** `BLMOVE` moves a job to `processing` atomically, then a lease (sorted set, score = deadline) is written. Any worker may reap expired leases, and `ZREM` returning 1 decides who requeues. Moving a job between lists is a `MULTI`, so it is never lost or duplicated.

**Delivery semantics.** Jobs arrive *at least once*. Investigations may repeat because nothing has been written. Approved writes run *at most once*: after a crash the run stops and asks a human. The next step is an idempotency key per write, checked by the target system.

## Database

| Table | Index that matters | Query it serves |
|---|---|---|
| `agent_runs` | `team_id`, `created_at` | Runs page, newest first |
| `chunk_embeddings` | HNSW on `embedding`, GIN on `tsv` | The two search legs |
| `import_specs` | `repo_id`, `path` | Rebuild the graph; replace one file's imports |

`import_specs` stores import statements *unresolved*. Which file `payments.db` means depends on what other files exist, so storing resolved edges would go stale when a file is added.

## API conventions

`202` for work that is queued, `404` (not `403`) across teams, `409` for a lost race, `422` for bad input, `429` with `Retry-After`.
