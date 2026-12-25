"""The agent loop: plan -> call tool -> observe -> repeat, with guardrails, approvals and full tracing.

A run can pause. When the agent wants a write tool, the runner stores the whole conversation in
`AgentRun.state`, creates an Approval and returns. Approving or rejecting resumes the run from exactly
that point, possibly in another process (the state is in the database, not in memory).
"""

from __future__ import annotations

import json
import time
import traceback
from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.agents.definitions import AGENTS, AgentSpec
from app.agents.guardrails import Budget, Guardrails, validate_args
from app.agents.llm import LLM, ToolSpec, cost_usd, get_llm
from app.agents.tools import ToolRegistry
from app.config import get_settings
from app.mcp_servers.backends import IntegrationBackend, get_backend
from app.mcp_servers.servers import build_all
from app.models import AgentRun, Approval, ApprovalStatus, AuditEvent, RunStatus, RunStep
from app.observability import span

ApprovalPolicy = Literal["human", "auto_approve", "auto_reject"]


def _submit_spec(agent: AgentSpec) -> ToolSpec:
    return ToolSpec(
        "submit_result",
        "Submit the final structured result. Call exactly once, last.",
        agent.output_schema,
        read_only=True,
    )


def _validate_output(schema: dict, data: dict) -> str | None:
    for key in schema.get("required", []):
        if key not in data:
            return f"missing '{key}'"
    for key, prop in schema.get("properties", {}).items():
        if key in data and "enum" in prop and data[key] not in prop["enum"]:
            return f"'{key}' must be one of {prop['enum']}"
    return None


class AgentRunner:
    def __init__(
        self,
        db: Session,
        llm: LLM | None = None,
        backend: IntegrationBackend | None = None,
        approval_policy: ApprovalPolicy = "human",
    ) -> None:
        self.db = db
        self.llm = llm or get_llm()
        self.backend = backend or get_backend()
        self.policy = approval_policy

    # ---------- public API ----------
    async def start(self, run: AgentRun) -> AgentRun:
        agent = AGENTS[run.agent]
        problem = validate_args(agent.input_schema, run.input)
        if problem:
            return self._fail(run, f"invalid input: {problem}")
        user_msg = f"Task input:\n{json.dumps(run.input, indent=2)}"
        run.state = {"messages": [{"role": "user", "content": user_msg}], "steps": 0, "queue": []}
        return await self._loop(run)

    async def resume(self, run: AgentRun, approval: Approval) -> AgentRun:
        if run.status != RunStatus.awaiting_approval:
            return run
        return await self._loop(run, decided=approval)

    # ---------- internals ----------
    def _step(self, run: AgentRun, kind: str, name: str, inp: Any, out: Any, ms: float, ok: bool = True) -> None:
        n = len(run.steps)
        run.steps.append(
            RunStep(run_id=run.id, index=n, kind=kind, name=name, input=inp, output=out, latency_ms=round(ms, 1), ok=ok)
        )
        self.db.commit()

    def _fail(self, run: AgentRun, error: str) -> AgentRun:
        run.status, run.error, run.finished_at = RunStatus.failed, error, datetime.now(UTC)
        self._step(run, "final", "error", None, {"error": error}, 0, ok=False)
        self.db.commit()
        return run

    async def _loop(self, run: AgentRun, decided: Approval | None = None) -> AgentRun:
        agent = AGENTS[run.agent]
        s = get_settings()
        state = dict(run.state)
        messages: list[dict] = list(state["messages"])
        queue: list[dict] = list(state.get("queue", []))
        guard = Guardrails(
            set(agent.tools),
            Budget(min(agent.max_steps, s.agent_max_steps), s.agent_max_cost_usd, state.get("steps", 0), run.cost_usd),
        )
        run.status = RunStatus.running
        self.db.commit()
        servers = build_all(self.backend, run.team_id, run.repo_id)
        try:
            with span("agent.run", agent=run.agent, run_id=run.id):
                async with await ToolRegistry.connect(servers) as tools:
                    specs = [tools.specs[t] for t in agent.tools if t in tools.specs] + [_submit_spec(agent)]
                    if decided is not None:
                        await self._apply_decision(run, decided, queue.pop(0), tools, guard, messages)
                    while True:
                        # Drain tool calls left over from the last LLM turn before asking it again.
                        while queue:
                            call = queue.pop(0)
                            outcome = await self._handle_call(run, agent, call, tools, guard, messages)
                            if outcome == "paused":
                                queue.insert(0, call)
                                return self._pause(run, messages, queue, guard)
                            if outcome == "done":
                                return run
                        budget = guard.check_budget()
                        if not budget.allowed:
                            return self._fail(run, budget.reason)
                        t0 = time.perf_counter()
                        with span("llm.complete", model=self.llm.model):
                            resp = await self.llm.complete(
                                agent.system_prompt, messages, specs, {"agent": run.agent, "input": run.input}
                            )
                        guard.budget.steps += 1
                        run.input_tokens += resp.input_tokens
                        run.output_tokens += resp.output_tokens
                        run.cost_usd = round(
                            run.cost_usd + cost_usd(self.llm.model, resp.input_tokens, resp.output_tokens), 6
                        )
                        guard.budget.cost_usd = run.cost_usd
                        calls = [c.__dict__ for c in resp.tool_calls]
                        self._step(
                            run,
                            "llm",
                            self.llm.model,
                            {"messages": len(messages)},
                            {
                                "text": resp.text,
                                "tool_calls": [c["name"] for c in calls],
                                "tokens": [resp.input_tokens, resp.output_tokens],
                            },
                            (time.perf_counter() - t0) * 1000,
                        )
                        messages.append({"role": "assistant", "content": resp.text, "tool_calls": calls})
                        if not calls:
                            messages.append({"role": "user", "content": "Call a tool or submit_result."})
                        queue.extend(calls)
        except Exception as exc:  # noqa: BLE001 - a run must always end in a recorded state
            return self._fail(run, f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}")

    async def _handle_call(
        self, run: AgentRun, agent: AgentSpec, call: dict, tools: ToolRegistry, guard: Guardrails, messages: list[dict]
    ) -> str:
        name, args = call["name"], call["arguments"] or {}
        if name == "submit_result":
            problem = _validate_output(agent.output_schema, args)
            if problem:
                self._tool_msg(messages, call, {"error": f"invalid result: {problem}"})
                self._step(run, "guardrail", "submit_result", args, {"error": problem}, 0, ok=False)
                return "continue"
            run.output, run.status, run.finished_at = args, RunStatus.succeeded, datetime.now(UTC)
            run.state = {**run.state, "messages": messages, "queue": []}
            self._step(run, "final", "submit_result", None, args, 0)
            return "done"
        decision = guard.check_call(tools.specs.get(name), name, args)
        if not decision.allowed:
            self._step(run, "guardrail", name, args, {"blocked": decision.reason}, 0, ok=False)
            self._tool_msg(messages, call, {"error": f"blocked by guardrail: {decision.reason}"})
            return "continue"
        if decision.needs_approval:
            if self.policy == "human":
                return "paused"
            approved = self.policy == "auto_approve"
            self._step(run, "approval", name, args, {"auto": self.policy}, 0, ok=approved)
            if not approved:
                self._tool_msg(messages, call, {"rejected": True, "reason": "auto-rejected by policy"})
                return "continue"
        await self._execute(run, call, tools, guard, messages)
        return "continue"

    async def _execute(
        self, run: AgentRun, call: dict, tools: ToolRegistry, guard: Guardrails, messages: list[dict]
    ) -> None:
        t0 = time.perf_counter()
        with span("tool.call", tool=call["name"]):
            ok, payload = await tools.call(call["name"], call["arguments"] or {})
        clean, flags = guard.sanitize_output(payload)
        ms = (time.perf_counter() - t0) * 1000
        self._step(run, "tool", call["name"], call["arguments"], _preview(clean), ms, ok=ok)
        if flags:
            self._step(
                run, "guardrail", call["name"], None, {"flags": flags}, 0, ok="possible_prompt_injection" not in flags
            )
        self._tool_msg(messages, call, clean if ok else {"error": clean})

    async def _apply_decision(
        self,
        run: AgentRun,
        approval: Approval,
        call: dict,
        tools: ToolRegistry,
        guard: Guardrails,
        messages: list[dict],
    ) -> None:
        self._step(
            run,
            "approval",
            call["name"],
            call["arguments"],
            {"status": approval.status.value, "by": approval.decided_by},
            0,
            ok=approval.status == ApprovalStatus.approved,
        )
        if approval.status == ApprovalStatus.approved:
            await self._execute(run, call, tools, guard, messages)
        else:
            self._tool_msg(messages, call, {"rejected": True, "reason": approval.reason or "rejected by reviewer"})

    def _pause(self, run: AgentRun, messages: list[dict], queue: list[dict], guard: Guardrails) -> AgentRun:
        call = queue[0]
        run.state = {"messages": messages, "queue": queue, "steps": guard.budget.steps}
        run.status = RunStatus.awaiting_approval
        self.db.add(
            Approval(
                run_id=run.id,
                team_id=run.team_id,
                tool=call["name"],
                arguments=call["arguments"],
                reason="write action requires human approval",
            )
        )
        self.db.add(
            AuditEvent(
                team_id=run.team_id,
                actor=f"agent:{run.agent}",
                action="approval.requested",
                target=run.id,
                detail={"tool": call["name"]},
            )
        )
        self._step(run, "approval", call["name"], call["arguments"], {"status": "pending"}, 0)
        self.db.commit()
        return run

    @staticmethod
    def _tool_msg(messages: list[dict], call: dict, payload: Any) -> None:
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call["id"],
                "name": call["name"],
                "content": json.dumps(payload, default=str),
            }
        )


def _preview(payload: Any, limit: int = 4000) -> Any:
    text = json.dumps(payload, default=str)
    return payload if len(text) <= limit else {"truncated": True, "preview": text[:limit]}
