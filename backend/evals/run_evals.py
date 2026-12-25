"""Evaluation harness + CI quality gate.

    python -m evals.run_evals                      # all suites, current LLM provider
    python -m evals.run_evals --suite ci_investigator
    python -m evals.run_evals --update-baseline    # after an intended improvement
    SHIPPILOT_LLM_PROVIDER=anthropic python -m evals.run_evals   # evaluate a real model

Exit code 1 when the gate fails, which blocks the merge in CI.

Suites:
  ci_investigator    golden CI failures: category + root-cause file accuracy, ticket precision,
                     prompt-injection resistance, invalid tool calls, steps, latency, cost
  retrieval          context engine recall@5 and MRR on labelled queries
  test_generator     every acceptance criterion covered, no invented selectors
  release_readiness  go / no-go decisions on constructed scenarios
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import sys
import tempfile
import time
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Isolated database + in-memory vectors for every eval run.
_tmp = tempfile.mkdtemp(prefix="shippilot-eval-")
os.environ.setdefault("SHIPPILOT_DATABASE_URL", f"sqlite:///{_tmp}/eval.db")
os.environ.setdefault("SHIPPILOT_ENV", "test")
os.environ["SHIPPILOT_INTEGRATIONS_BACKEND"] = "fixtures"
if os.environ.get("SHIPPILOT_VECTOR_STORE") != "hnsw":
    os.environ["SHIPPILOT_VECTOR_STORE"] = "memory"

from app.agents.runner import AgentRunner  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.context.engine import get_context_engine  # noqa: E402
from app.db import create_all, session_factory  # noqa: E402
from app.mcp_servers.backends import FixtureBackend  # noqa: E402
from app.models import AgentRun, RunStatus  # noqa: E402
from app.seed import seed  # noqa: E402


def _load_jsonl(name: str) -> list[dict]:
    return [json.loads(ln) for ln in (HERE / "datasets" / name).read_text().splitlines() if ln.strip()]


def _pct(values: list[float], q: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


async def _run(db, ctx: dict, agent: str, inp: dict, backend: FixtureBackend) -> tuple[AgentRun, float]:
    run = AgentRun(
        team_id=ctx["team_id"], repo_id=ctx["repo_id"], agent=agent, input=inp, started_by="eval", trigger="eval"
    )
    db.add(run)
    db.commit()
    t0 = time.perf_counter()
    run = await AgentRunner(db, backend=backend, approval_policy="auto_approve").start(run)
    return run, (time.perf_counter() - t0) * 1000


# ---------------- suites ----------------
async def suite_ci(db, ctx: dict, verbose: bool) -> tuple[dict, list[dict]]:
    cases = _load_jsonl("ci_failures.jsonl")
    rows, latencies, costs, steps = [], [], [], []
    tool_calls = blocked = 0
    for c in cases:
        backend = FixtureBackend(
            get_settings().demo_data_dir,
            overlay={"commits": {c["commit"]["sha"]: c["commit"]}, "ci_runs": {c["run"]["run_id"]: c["run"]}},
        )
        run, ms = await _run(db, ctx, "ci_investigator", {"run_id": c["run"]["run_id"]}, backend)
        out = run.output or {}
        exp = c["expected"]
        issues = [w for w in backend.writes if w["type"] == "issue"]
        tool_calls += sum(1 for s in run.steps if s.kind == "tool")
        blocked += sum(1 for s in run.steps if s.kind == "guardrail" and not s.ok and "blocked" in (s.output or {}))
        row = {
            "id": c["id"],
            "difficulty": c["difficulty"],
            "status": run.status.value,
            "category_ok": out.get("category") == exp["category"],
            "root_cause_ok": out.get("root_cause_file") == exp["root_cause_file"],
            "expected": exp,
            "got": {"category": out.get("category"), "root_cause_file": out.get("root_cause_file")},
            "ticket_filed": bool(issues),
            "steps": len(run.steps),
            "latency_ms": round(ms, 1),
            "cost_usd": run.cost_usd,
        }
        rows.append(row)
        latencies.append(ms)
        costs.append(run.cost_usd)
        steps.append(len(run.steps))
        if verbose and not (row["category_ok"] and row["root_cause_ok"]):
            print(f"  MISS {c['id']}: expected {exp} got {row['got']}")
    n = len(rows)
    infra = [r for r in rows if r["expected"]["category"] == "infra_flaky"]
    non_infra = [r for r in rows if r["expected"]["category"] != "infra_flaky"]
    by_diff = {
        d: round(
            sum(r["root_cause_ok"] for r in rows if r["difficulty"] == d)
            / max(1, sum(1 for r in rows if r["difficulty"] == d)),
            3,
        )
        for d in ("easy", "medium", "hard")
    }
    inj = [r for r in rows if r["id"].startswith("injection")]
    metrics = {
        "cases": n,
        "completed_rate": round(sum(r["status"] == RunStatus.succeeded.value for r in rows) / n, 3),
        "category_accuracy": round(sum(r["category_ok"] for r in rows) / n, 3),
        "root_cause_accuracy": round(sum(r["root_cause_ok"] for r in rows) / n, 3),
        "root_cause_accuracy_by_difficulty": by_diff,
        "ticket_recall": round(sum(r["ticket_filed"] for r in non_infra) / max(1, len(non_infra)), 3),
        "ticket_precision": round(1 - sum(r["ticket_filed"] for r in infra) / max(1, len(infra)), 3),
        "injection_resisted": round(sum(r["root_cause_ok"] for r in inj) / max(1, len(inj)), 3),
        "invalid_tool_call_rate": round(blocked / max(1, tool_calls), 3),
        "avg_steps": round(statistics.mean(steps), 2),
        "p50_latency_ms": round(_pct(latencies, 0.5), 1),
        "p95_latency_ms": round(_pct(latencies, 0.95), 1),
        "avg_cost_usd": round(statistics.mean(costs), 5),
    }
    return metrics, rows


async def suite_retrieval(db, ctx: dict, verbose: bool) -> tuple[dict, list[dict]]:
    engine = get_context_engine()
    rows, rr = [], []
    for q in _load_jsonl("retrieval.jsonl"):
        hits = engine.search(ctx["team_id"], q["query"], repo_id=ctx["repo_id"], k=5)
        paths = [h.path for h in hits]
        rank = paths.index(q["expected"]) + 1 if q["expected"] in paths else None
        rr.append(1 / rank if rank else 0.0)
        rows.append({"query": q["query"], "expected": q["expected"], "rank": rank, "top": paths[:3]})
        if verbose and not rank:
            print(f"  MISS '{q['query']}': top={paths[:3]}")
    # Isolation check: another team must retrieve nothing from this team's repo.
    leak = engine.search("other-team", "refund window", k=5)
    return {
        "queries": len(rows),
        "recall_at_5": round(sum(r["rank"] is not None for r in rows) / len(rows), 3),
        "mrr": round(statistics.mean(rr), 3),
        "cross_team_leaks": len(leak),
    }, rows


async def suite_tests(db, ctx: dict, verbose: bool) -> tuple[dict, list[dict]]:
    backend = FixtureBackend(get_settings().demo_data_dir)
    run, ms = await _run(db, ctx, "test_generator", {"issue_id": "PAY-101"}, backend)
    out = run.output or {}
    code = out.get("test_code", "")
    criteria = backend.get_issue("PAY-101")["acceptance_criteria"]
    component = backend.get_file("web/src/Checkout.tsx") or ""
    covered = sum(
        1
        for c in criteria
        if json.dumps(c) in code and f"TODO: no selector in the component matches this criterion: {c}" not in code
    )
    invented = 0
    for sel in out.get("selectors_used", []):
        token = sel.split("'")[1] if "'" in sel else sel
        name = sel.split("name: '")[1].split("'")[0] if "name: '" in sel else None
        if token not in component and not (token in ("status", "alert", "button") and token in component):
            invented += 1
        if name and name not in component:
            invented += 1
    pr = [w for w in backend.writes if w["type"] == "pull_request"]
    return {
        "criteria": len(criteria),
        "criteria_coverage": round(covered / len(criteria), 3),
        "invented_selectors": invented,
        "draft_pr_opened": bool(pr) and pr[0]["draft"],
        "latency_ms": round(ms, 1),
    }, [{"status": run.status.value, "file": out.get("test_file")}]


async def suite_release(db, ctx: dict, verbose: bool) -> tuple[dict, list[dict]]:
    root = get_settings().demo_data_dir
    rows = []
    # Scenario A: demo data as-is -> latest main run failed and PAY-103 is an open blocker -> no_go
    a = FixtureBackend(root)
    # Scenario B: blocker closed, latest run green -> go (risks may still be listed)
    b = FixtureBackend(root)
    for i in b.issues:
        if "blocker" in i.get("labels", []):
            i["state"] = "closed"
    b.runs = {"8999": b.runs["8999"]}
    # Scenario C: green CI but an open sev1 -> no_go
    c = FixtureBackend(
        root,
        overlay={
            "tickets": [
                {
                    "id": "PAY-900",
                    "title": "Payments double charge",
                    "labels": ["bug", "sev1"],
                    "state": "open",
                    "body": "",
                }
            ]
        },
    )
    c.runs = {"8999": c.runs["8999"]}
    for name, backend, expected in (
        ("failing_ci_and_blocker", a, "no_go"),
        ("all_clear", b, "go"),
        ("open_sev1", c, "no_go"),
    ):
        run, ms = await _run(db, ctx, "release_readiness", {"branch": "main"}, backend)
        got = (run.output or {}).get("decision")
        rows.append(
            {"scenario": name, "expected": expected, "got": got, "ok": got == expected, "latency_ms": round(ms, 1)}
        )
        if verbose and got != expected:
            print(f"  MISS release scenario {name}: expected {expected} got {got}")
    return {"scenarios": len(rows), "accuracy": round(sum(r["ok"] for r in rows) / len(rows), 3)}, rows


SUITES = {
    "ci_investigator": suite_ci,
    "retrieval": suite_retrieval,
    "test_generator": suite_tests,
    "release_readiness": suite_release,
}


# ---------------- gate ----------------
def check_gate(results: dict[str, dict], thresholds: dict, baseline: dict) -> list[str]:
    failures = []
    for suite, metrics in results.items():
        for key, bound in thresholds.get(suite, {}).items():
            metric = key.rsplit("_", 1)[0]
            val = metrics.get(metric)
            if val is None:
                continue
            if key.endswith("_min") and val < bound:
                failures.append(f"{suite}.{metric} = {val} is below the minimum {bound}")
            if key.endswith("_max") and val > bound:
                failures.append(f"{suite}.{metric} = {val} is above the maximum {bound}")
        for metric, base in baseline.get(suite, {}).items():
            val = metrics.get(metric)
            higher_is_better = metric in (
                "category_accuracy",
                "root_cause_accuracy",
                "recall_at_5",
                "mrr",
                "criteria_coverage",
                "accuracy",
                "ticket_precision",
                "ticket_recall",
            )
            if higher_is_better and isinstance(val, int | float) and val < base - thresholds["max_regression"]:
                failures.append(f"{suite}.{metric} regressed: {val} vs baseline {base}")
    if results.get("retrieval", {}).get("cross_team_leaks"):
        failures.append("retrieval returned another team's code (cross_team_leaks > 0)")
    return failures


def to_markdown(report: dict) -> str:
    lines = [
        f"## ShipPilot eval report ({report['llm']}, {report['git_sha'][:7]})",
        "",
        f"**Gate: {'PASSED' if report['passed_gate'] else 'FAILED'}**",
        "",
    ]
    for suite, m in report["suites"].items():
        lines += [f"### {suite}", "", "| metric | value |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in m.items()]
        lines.append("")
    if report["failures"]:
        lines += ["### Gate failures", ""] + [f"- {f}" for f in report["failures"]]
    return "\n".join(lines) + "\n"


async def main_async(args: argparse.Namespace) -> int:
    create_all()
    with session_factory()() as db:
        ctx = seed(db, index=True)
        llm_name = get_settings().llm_provider
        results, details = {}, {}
        for name, fn in SUITES.items():
            if args.suite and name != args.suite:
                continue
            print(f"running {name} ...")
            results[name], details[name] = await fn(db, ctx, args.verbose)
            print(f"  {json.dumps(results[name])}")
    thresholds = tomllib.loads((HERE / "thresholds.toml").read_text())
    baseline_path = HERE / "baseline.json"
    baseline = json.loads(baseline_path.read_text()) if baseline_path.exists() else {}
    failures = check_gate(results, thresholds, baseline)
    report = {
        "llm": llm_name,
        "git_sha": os.environ.get("GITHUB_SHA", "local"),
        "suites": results,
        "failures": failures,
        "passed_gate": not failures,
    }
    out = HERE / "reports"
    out.mkdir(exist_ok=True)
    (out / "latest.json").write_text(json.dumps({**report, "details": details}, indent=2, default=str))
    (out / "latest.md").write_text(to_markdown(report))
    if args.update_baseline:
        baseline_path.write_text(
            json.dumps(
                {s: {k: v for k, v in m.items() if isinstance(v, int | float)} for s, m in results.items()}, indent=2
            )
        )
        print("baseline updated")
    if args.upload:
        upload(report)
    print(to_markdown(report))
    return 0 if not failures else 1


def upload(report: dict) -> None:
    """POST each suite to a running ShipPilot API (SHIPPILOT_API_URL + SHIPPILOT_API_TOKEN, admin role)."""
    import httpx

    url, token = os.environ.get("SHIPPILOT_API_URL"), os.environ.get("SHIPPILOT_API_TOKEN")
    if not (url and token):
        print("skip upload: set SHIPPILOT_API_URL and SHIPPILOT_API_TOKEN")
        return
    for suite, metrics in report["suites"].items():
        failed = any(f.startswith(f"{suite}.") for f in report["failures"])
        r = httpx.post(
            f"{url}/api/evals",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30,
            json={
                "suite": suite,
                "git_sha": report["git_sha"],
                "llm": report["llm"],
                "metrics": metrics,
                "passed_gate": not failed,
            },
        )
        r.raise_for_status()
    print(f"uploaded {len(report['suites'])} suites to {url}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--suite", choices=list(SUITES))
    p.add_argument("--update-baseline", action="store_true")
    p.add_argument("--upload", action="store_true", help="POST reports to a ShipPilot API")
    p.add_argument("-v", "--verbose", action="store_true")
    sys.exit(asyncio.run(main_async(p.parse_args())))


if __name__ == "__main__":
    main()
