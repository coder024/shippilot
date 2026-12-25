# Adding an agent (or a tool)

ShipPilot is a shared framework. A team adds an agent by declaring it; the runner, guardrails, approvals, tracing, UI and eval harness come with it.

## 1. Declare the agent (`backend/app/agents/definitions.py`)

```python
FLAKY_TEST_HUNTER = AgentSpec(
    name="flaky_test_hunter",
    title="Flaky test hunter",
    description="Finds tests that fail intermittently across recent CI runs and files one ticket per test.",
    system_prompt="...process + _SHARED_RULES...",
    tools=["ci__list_runs", "ci__get_job_logs", "context__search", "tickets__search_issues",
           "tickets__create_issue"],                      # least privilege: only what it needs
    input_schema={"type": "object", "properties": {"days": {"type": "integer"}}},
    output_schema={"type": "object", "properties": {"flaky_tests": {"type": "array"}},
                   "required": ["flaky_tests"]},
)
AGENTS = {a.name: a for a in (..., FLAKY_TEST_HUNTER)}
```

It now appears in `GET /api/agents` and in the "Start a run" form. `tickets__create_issue` is a write tool, so the agent can't file anything without an approval.

## 2. Add a tool (if you need one)

Add it to the right MCP server in `backend/app/mcp_servers/servers.py`, and implement it in both backends:

```python
@s.tool(description="Rerun a failed CI job. Requires human approval.", annotations=WRITE)
def rerun_job(run_id: str, job_name: str) -> dict:
    return backend.rerun_job(run_id, job_name)
```

`annotations=WRITE` sets MCP `readOnlyHint=false`. The guardrails read that and require approval. You don't need to touch any list.

## 3. Add evals before you trust it

Add `evals/datasets/flaky_tests.jsonl` with labelled cases, a `suite_flaky` function in `evals/run_evals.py` and thresholds in `evals/thresholds.toml`. From then on, CI blocks any change that makes it worse.
