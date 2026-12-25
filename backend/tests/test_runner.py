from typing import Any

from app.agents.llm import LLMResponse, ToolCall, ToolSpec
from app.agents.runner import AgentRunner
from app.config import get_settings
from app.mcp_servers.backends import FixtureBackend
from app.models import AgentRun, Approval, ApprovalStatus, RunStatus

DEMO_FAILED_RUN = "9000"  # refund-window regression in the demo fixtures


def _new_run(db, seeded, agent="ci_investigator", inp=None) -> AgentRun:
    run = AgentRun(
        team_id=seeded["team_id"],
        repo_id=seeded["repo_id"],
        agent=agent,
        input=inp or {"run_id": DEMO_FAILED_RUN},
        started_by="test",
    )
    db.add(run)
    db.commit()
    return run


def _backend() -> FixtureBackend:
    return FixtureBackend(get_settings().demo_data_dir)


async def test_run_pauses_for_approval_then_finishes(db, seeded):
    backend = _backend()
    run = await AgentRunner(db, backend=backend).start(_new_run(db, seeded))
    assert run.status == RunStatus.awaiting_approval
    approval = db.query(Approval).filter_by(run_id=run.id).one()
    assert approval.tool == "tickets__create_issue" and backend.writes == []  # nothing written yet

    approval.status, approval.decided_by = ApprovalStatus.approved, "lead@payments.example"
    db.commit()
    run = await AgentRunner(db, backend=backend).resume(run, approval)
    assert run.status == RunStatus.succeeded
    assert run.output["root_cause_file"] == "src/payments/refunds.py"
    assert run.output["issue_id"] and backend.writes[0]["type"] == "issue"
    kinds = [s.kind for s in run.steps]
    assert kinds.count("approval") == 2 and kinds[-1] == "final"


async def test_rejected_write_is_not_executed(db, seeded):
    backend = _backend()
    run = await AgentRunner(db, backend=backend).start(_new_run(db, seeded))
    approval = db.query(Approval).filter_by(run_id=run.id).one()
    approval.status, approval.reason = ApprovalStatus.rejected, "duplicate of PAY-102"
    db.commit()
    run = await AgentRunner(db, backend=backend).resume(run, approval)
    assert run.status == RunStatus.succeeded
    assert run.output["issue_id"] is None and backend.writes == []


async def test_invalid_input_fails_fast(db, seeded):
    run = await AgentRunner(db, backend=_backend()).start(_new_run(db, seeded, inp={"wrong": 1}))
    assert run.status == RunStatus.failed and "invalid input" in run.error


class RogueLLM:
    """Tries a tool outside its allow-list, then loops forever."""

    model = "rule-based"

    async def complete(self, system, messages, tools: list[ToolSpec], context: dict[str, Any]) -> LLMResponse:
        if len(messages) == 1:
            return LLMResponse(
                "", [ToolCall("1", "github__open_draft_pr", {"title": "x", "body": "y", "branch": "z", "files": {}})]
            )
        return LLMResponse("", [ToolCall(str(len(messages)), "ci__get_run", {"run_id": DEMO_FAILED_RUN})])


async def test_guardrails_block_tools_and_enforce_budget(db, seeded):
    backend = _backend()
    run = await AgentRunner(db, llm=RogueLLM(), backend=backend).start(_new_run(db, seeded))
    assert run.status == RunStatus.failed and "step budget" in run.error
    blocked = [s for s in run.steps if s.kind == "guardrail" and not s.ok]
    assert blocked and "not allowed" in blocked[0].output["blocked"]
    assert backend.writes == []


class BadResultLLM:
    model = "rule-based"

    def __init__(self) -> None:
        self.n = 0

    async def complete(self, system, messages, tools, context) -> LLMResponse:
        self.n += 1
        if self.n == 1:
            return LLMResponse("", [ToolCall("1", "submit_result", {"category": "made_up"})])
        return LLMResponse(
            "",
            [
                ToolCall(
                    "2",
                    "submit_result",
                    {
                        "category": "infra_flaky",
                        "root_cause_file": None,
                        "summary": "s",
                        "suggested_fix": "f",
                        "confidence": 0.5,
                    },
                )
            ],
        )


async def test_invalid_structured_output_is_sent_back_for_retry(db, seeded):
    run = await AgentRunner(db, llm=BadResultLLM(), backend=_backend()).start(_new_run(db, seeded))
    assert run.status == RunStatus.succeeded and run.output["category"] == "infra_flaky"
    assert any(s.kind == "guardrail" and s.name == "submit_result" for s in run.steps)


async def test_test_generator_uses_real_selectors(db, seeded):
    backend = _backend()
    run = await AgentRunner(db, backend=backend, approval_policy="auto_approve").start(
        _new_run(db, seeded, "test_generator", {"issue_id": "PAY-101"})
    )
    assert run.status == RunStatus.succeeded
    code = run.output["test_code"]
    assert "getByRole('button', { name: 'Pay now' })" in code and "getByTestId('total')" in code
    assert "TODO" not in code
    assert backend.writes[0]["files"]["e2e/pay-101.spec.ts"] == code


async def test_release_readiness_blocks_on_blocker(db, seeded):
    run = await AgentRunner(db, backend=_backend()).start(_new_run(db, seeded, "release_readiness", {"branch": "main"}))
    assert run.output["decision"] == "no_go"
    assert any("PAY-103" in b for b in run.output["blockers"])
