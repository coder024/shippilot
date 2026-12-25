"""A deterministic, offline "LLM" that drives the same tool-calling loop with heuristics.

Why it exists:
  * The whole platform, its tests and the CI eval gate run with no API key and no cost.
  * It's the baseline every real model must beat on the eval suite. If GPT/Claude doesn't beat
    regexes + ranking on a task, the task doesn't need an LLM.
It speaks the exact same protocol as the real providers (tool calls in, `submit_result` out), so
the runner, guardrails, approvals and tracing are exercised identically.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.agents.llm import LLMResponse, ToolCall, ToolSpec

# ---------- failure classification ----------
_RULES: list[tuple[str, re.Pattern[str]]] = [
    (
        "dependency",
        re.compile(
            r"Could not find a version|No matching distribution|ModuleNotFoundError|ResolutionImpossible|"
            r"npm ERR! (code )?(ERESOLVE|E404)|Cannot find module|version solving failed",
            re.I,
        ),
    ),
    (
        "database_migration",
        re.compile(
            r"psycopg\.errors|relation \"?\w+\"? does not exist|Undefined(Table|Column)|DuplicateTable|"
            r"migration (failed|error)|alembic\.\w+Error",
            re.I,
        ),
    ),
    (
        "lint_or_type_error",
        re.compile(
            r"\b[EFWB]\d{3}\b|error TS\d{4}|: error: .+\[[\w-]+\]|Found \d+ errors? in \d+ files?|"
            r"ruff check|mypy|eslint",
            re.I,
        ),
    ),
    ("test_failure", re.compile(r"^FAILED |AssertionError|\d+ failed|assert .* ==|Expected: .*Received", re.I | re.M)),
    (
        "infra_flaky",
        re.compile(
            r"exceeded the maximum execution time|operation was canceled|connection reset by peer|"
            r"lost communication with the server|No space left on device|rate limit exceeded|"
            r"503 Service Unavailable|Could not resolve host|TLS handshake timeout",
            re.I,
        ),
    ),
]

_ERRORISH = re.compile(r"(error|failed|exception|assert|cannot|could not|not found|exceeded|refused)", re.I)
_PATH = re.compile(r"((?:[\w.-]+/)*[\w.-]+\.(?:py|tsx?|jsx?|txt|toml|json|cfg|ya?ml))")
_DEP_FILES = (
    "requirements",
    "pyproject.toml",
    "package.json",
    "package-lock.json",
    "poetry.lock",
    "setup.cfg",
    "uv.lock",
)


def classify(log: str) -> str:
    for category, pattern in _RULES:
        if pattern.search(log):
            return category
    return "test_failure"


def first_error_lines(log: str, n: int = 3) -> list[str]:
    lines = [ln.strip() for ln in log.splitlines() if _ERRORISH.search(ln) and len(ln.strip()) > 8]
    # Prefer the most specific lines: ones naming a file or an exception type.
    lines.sort(key=lambda ln: (not _PATH.search(ln), "Error" not in ln))
    return lines[:n]


def _is_test(path: str) -> bool:
    return (
        path.startswith(("tests/", "test/", "e2e/"))
        or "/test_" in path
        or path.split("/")[-1].startswith("test_")
        or ".spec." in path
        or ".test." in path
    )


def _is_doc(path: str) -> bool:
    return path.endswith((".md", ".rst", ".txt")) and not path.split("/")[-1].startswith("requirements")


def pick_root_cause(
    category: str, log: str, changed: list[dict], hits: list[dict]
) -> tuple[str | None, float, list[str]]:
    if category == "infra_flaky":
        return None, 0.7, ["failure matches an infrastructure pattern; no code change explains it"]
    paths = [f["path"] for f in changed]
    if not paths:
        return None, 0.2, ["commit has no changed files"]
    if category == "dependency":
        deps = [p for p in paths if any(p.split("/")[-1].startswith(d) for d in _DEP_FILES)]
        if deps:
            return deps[0], 0.9, [f"dependency manifest changed: {deps[0]}"]
    log_low = log.lower()
    log_tokens = set(re.findall(r"[a-z_][a-z0-9_]{2,}", log_low))
    scores: dict[str, float] = {}
    why: dict[str, list[str]] = {}
    for f in changed:
        p = f["path"]
        s, reasons = 0.0, []
        base = p.split("/")[-1]
        stem = base.rsplit(".", 1)[0]
        if p.lower() in log_low:
            s += 3
            reasons.append(f"{p} appears in the log")
        elif base.lower() in log_low:
            s += 2
            reasons.append(f"{base} appears in the log")
        if stem.lower() in log_tokens:
            s += 1
        added = {t for t in re.findall(r"[a-z_][a-z0-9_]{3,}", (f.get("patch") or "").lower())}
        overlap = len(added & log_tokens - {"self", "return", "assert", "import", "from", "none", "true"})
        s += min(overlap, 5) * 0.4
        for rank, h in enumerate(hits[:5]):
            if h.get("path") == p:
                s += 1.5 - 0.25 * rank
                reasons.append(f"context search ranked {p} #{rank + 1}")
                break
        if _is_test(p):
            s -= 1.5
        elif _is_doc(p):
            s -= 3
        else:
            s += 1
        scores[p], why[p] = s, reasons
    best = max(scores, key=lambda p: scores[p])
    ranked = sorted(scores.values(), reverse=True)
    margin = ranked[0] - (ranked[1] if len(ranked) > 1 else 0)
    confidence = round(min(0.95, 0.45 + 0.1 * margin), 2)
    return best, confidence, why[best] or [f"{best} is the only plausible changed source file"]


_FIX_HINTS = {
    "test_failure": "Revert or correct the behaviour change in {f}; if the new behaviour is intended, "
    "update the failing test's expectation in the same PR.",
    "lint_or_type_error": "Fix the reported lint/type error in {f} (see the error line), then run the "
    "linter locally before pushing.",
    "dependency": "Pin a version that exists and is compatible in {f}, regenerate the lockfile and re-run.",
    "database_migration": "Fix migration ordering/definitions in {f} so tables are created before they "
    "are referenced; test on an empty database.",
    "infra_flaky": "Re-run the job. If it recurs, check runner capacity and network; no code change needed.",
}


def _results(messages: list[dict]) -> dict[str, list[Any]]:
    out: dict[str, list[Any]] = {}
    for m in messages:
        if m["role"] == "tool":
            try:
                out.setdefault(m["name"], []).append(json.loads(m["content"]))
            except (json.JSONDecodeError, TypeError):
                out.setdefault(m["name"], []).append(m["content"])
    return out


def _estimate_tokens(obj: Any) -> int:
    return max(1, len(json.dumps(obj, default=str)) // 4)


class RuleBasedLLM:
    model = "rule-based"

    def __init__(self) -> None:
        self._n = 0

    def _call(self, name: str, args: dict[str, Any]) -> ToolCall:
        self._n += 1
        return ToolCall(f"call_{self._n}", name, args)

    async def complete(
        self, system: str, messages: list[dict], tools: list[ToolSpec], context: dict[str, Any]
    ) -> LLMResponse:
        agent, inp = context["agent"], context.get("input", {})
        results = _results(messages)
        planner = {"ci_investigator": self._ci, "test_generator": self._tests, "release_readiness": self._release}[
            agent
        ]
        text, calls = planner(inp, results)
        return LLMResponse(
            text,
            calls,
            _estimate_tokens(messages) + _estimate_tokens(system),
            _estimate_tokens([c.__dict__ for c in calls]),
        )

    # ---------- CI investigator ----------
    def _ci(self, inp: dict, r: dict[str, list[Any]]) -> tuple[str, list[ToolCall]]:
        run_id = str(inp["run_id"])
        if "ci__get_run" not in r:
            return "Reading the CI run.", [self._call("ci__get_run", {"run_id": run_id})]
        if "ci__get_job_logs" not in r:
            return "Fetching failed job logs.", [self._call("ci__get_job_logs", {"run_id": run_id})]
        logs = r["ci__get_job_logs"][-1] or []
        log = "\n".join(j.get("log", "") for j in logs) if isinstance(logs, list) else str(logs)
        run = r["ci__get_run"][-1] if isinstance(r["ci__get_run"][-1], dict) else {}
        if "github__get_commit" not in r and run.get("sha"):
            return "Reading the triggering commit.", [self._call("github__get_commit", {"sha": run["sha"]})]
        errors = first_error_lines(log)
        if "context__search" not in r:
            q = " ".join(errors)[:400] or "test failure"
            return "Searching code for the error.", [self._call("context__search", {"query": q, "k": 5})]
        category = classify(log)
        commit = r.get("github__get_commit", [{}])[-1] or {}
        hits = r["context__search"][-1] if isinstance(r["context__search"][-1], list) else []
        root, confidence, reasons = pick_root_cause(category, log, commit.get("files", []), hits)
        evidence = errors[:2] + reasons
        summary = f"{category.replace('_', ' ')} in {run.get('workflow', 'CI')}" + (
            f": caused by the change to {root} in {str(run.get('sha', ''))[:7]}"
            if root
            else ": infrastructure problem, not a code change"
        )
        issue_id = None
        if category != "infra_flaky":
            created = r.get("tickets__create_issue")
            if created is None:
                body = f"{summary}\n\nEvidence:\n" + "\n".join(f"- {e}" for e in evidence)
                return "Proposing a ticket.", [
                    self._call(
                        "tickets__create_issue",
                        {
                            "title": f"CI failure: {category.replace('_', ' ')} in {root or 'pipeline'}",
                            "body": body,
                            "labels": ["ci-failure", category],
                        },
                    )
                ]
            last = created[-1]
            if isinstance(last, dict):
                issue_id = last.get("id")
        result = {
            "category": category,
            "root_cause_file": root,
            "summary": summary,
            "suggested_fix": _FIX_HINTS[category].format(f=root or "the pipeline"),
            "confidence": confidence,
            "evidence": evidence,
            "issue_id": issue_id,
        }
        return "Done.", [self._call("submit_result", result)]

    # ---------- Test generator ----------
    def _tests(self, inp: dict, r: dict[str, list[Any]]) -> tuple[str, list[ToolCall]]:
        issue_id = str(inp["issue_id"])
        if "tickets__get_issue" not in r:
            return "Reading the ticket.", [self._call("tickets__get_issue", {"issue_id": issue_id})]
        issue = r["tickets__get_issue"][-1] or {}
        criteria = [c for c in issue.get("acceptance_criteria", [])] or [
            ln.lstrip("-* ").strip() for ln in issue.get("body", "").splitlines() if ln.strip().startswith(("-", "*"))
        ]
        if "context__search" not in r:
            q = f"{issue.get('title', '')} React component " + " ".join(criteria)
            return "Finding the UI code.", [
                self._call("context__search", {"query": q[:400], "k": 5, "kinds": ["code"]})
            ]
        hits = r["context__search"][-1] if isinstance(r["context__search"][-1], list) else []
        ui = next((h["path"] for h in hits if h["path"].endswith((".tsx", ".jsx"))), None)
        if ui and "github__get_file" not in r:
            return "Reading the component.", [self._call("github__get_file", {"path": ui})]
        src = (r.get("github__get_file", [{}])[-1] or {}).get("content", "")
        spec_path = f"e2e/{issue_id.lower()}.spec.ts"
        code, used = build_playwright_spec(issue.get("title", issue_id), criteria, src)
        if "github__open_draft_pr" not in r:
            return "Opening a draft PR.", [
                self._call(
                    "github__open_draft_pr",
                    {
                        "title": f"test: e2e coverage for {issue_id}",
                        "branch": f"shippilot/tests-{issue_id.lower()}",
                        "body": f"Generated from the acceptance criteria of {issue_id}.",
                        "files": {spec_path: code},
                    },
                )
            ]
        pr = r["github__open_draft_pr"][-1]
        return "Done.", [
            self._call(
                "submit_result",
                {
                    "test_file": spec_path,
                    "test_code": code,
                    "covered_criteria": criteria,
                    "selectors_used": used,
                    "pr_url": pr.get("url") if isinstance(pr, dict) else None,
                },
            )
        ]

    # ---------- Release readiness ----------
    def _release(self, inp: dict, r: dict[str, list[Any]]) -> tuple[str, list[ToolCall]]:
        branch = inp.get("branch") or "main"
        if "ci__list_runs" not in r:
            return "Checking CI.", [self._call("ci__list_runs", {"limit": 10})]
        if "tickets__search_issues" not in r:
            return "Checking blockers.", [
                self._call(
                    "tickets__search_issues", {"query": "", "labels": ["blocker", "sev1", "sev2"], "state": "open"}
                )
            ]
        if "github__list_recent_commits" not in r:
            return "Reviewing recent changes.", [self._call("github__list_recent_commits", {"limit": 5})]
        commits = r["github__list_recent_commits"][-1] or []
        inspected = len(r.get("github__get_commit", []))
        if inspected < min(3, len(commits)):
            return "Inspecting a commit.", [self._call("github__get_commit", {"sha": commits[inspected]["sha"]})]
        changed = sorted(
            {f["path"] for c in r.get("github__get_commit", []) for f in c.get("files", []) if not _is_test(f["path"])}
        )
        if changed and "context__impact_of_change" not in r:
            return "Measuring blast radius.", [self._call("context__impact_of_change", {"paths": changed})]
        runs = [x for x in (r["ci__list_runs"][-1] or []) if x.get("branch", "main") == branch]
        issues = r["tickets__search_issues"][-1] or []
        blockers, risks = [], []
        if runs and runs[0]["conclusion"] != "success":
            blockers.append(f"latest {branch} CI run {runs[0]['run_id']} is {runs[0]['conclusion']}")
        for i in issues:
            if {"blocker", "sev1"} & set(i.get("labels", [])):
                blockers.append(f"open {'/'.join(i['labels'])} issue {i['id']}: {i['title']}")
            else:
                risks.append(f"open {'/'.join(i['labels'])} issue {i['id']}: {i['title']}")
        risky = ("refund", "ledger", "payment", "auth", "migration", "db.py", "currency")
        for c in r.get("github__get_commit", []):
            files = [f["path"] for f in c.get("files", [])]
            hot = [f for f in files if any(k in f for k in risky) and not _is_test(f)]
            if hot and not any(_is_test(f) for f in files):
                risks.append(f"{str(c.get('sha'))[:7]} changes {', '.join(hot)} without test changes")
        impact = (r.get("context__impact_of_change") or [{}])[-1] or {}
        if impact.get("affected_count"):
            tests = ", ".join(impact["tests_to_run"]) or "none found"
            risks.append(f"recent changes reach {impact['affected_count']} other file(s); tests to run: {tests}")
        decision = "no_go" if blockers else "go"
        summary = f"{'NO-GO' if blockers else 'GO'} for {branch}: {len(blockers)} blocker(s), {len(risks)} risk(s)."
        return "Done.", [
            self._call(
                "submit_result", {"decision": decision, "blockers": blockers, "risks": risks, "summary": summary}
            )
        ]


def build_playwright_spec(title: str, criteria: list[str], component_src: str) -> tuple[str, list[str]]:
    """Map each criterion to selectors that really exist in the component source."""
    buttons = re.findall(r"<button[^>]*>\s*([^<{]+?)\s*</button>", component_src)
    testids = re.findall(r'data-testid="([^"]+)"', component_src)
    roles = re.findall(r'role="(\w+)"', component_src)
    texts = {role: re.findall(rf'role="{role}">([^<]+)<', component_src) for role in roles}
    used: list[str] = []
    tests: list[str] = []
    for c in criteria:
        low = c.lower()
        steps: list[str] = []
        click = any(w in low for w in ("click", "pay", "submit", "press")) and buttons
        if any(t in low for t in testids) or "total" in low:
            tid = next((t for t in testids if t in low or t == "total"), None)
            if tid:
                steps.append(f"await expect(page.getByTestId('{tid}')).toBeVisible();")
                used.append(f"getByTestId('{tid}')")
        if click:
            steps.append(f"await page.getByRole('button', {{ name: '{buttons[0]}' }}).click();")
            used.append(f"getByRole('button', {{ name: '{buttons[0]}' }})")
        if "disabled" in low and buttons:
            steps.append(f"await expect(page.getByRole('button', {{ name: '{buttons[0]}' }})).toBeDisabled();")
        for role, keywords in (("status", ("success", "complete", "confirm")), ("alert", ("fail", "error"))):
            if role in roles and any(k in low for k in keywords):
                if role == "alert":
                    steps.insert(0, "await page.route('**/payments', r => r.fulfill({ status: 402 }));")
                msg = texts.get(role, [""])[0] if texts.get(role) else ""
                steps.append(f"await expect(page.getByRole('{role}')).toHaveText('{msg.strip()}');")
                used.append(f"getByRole('{role}')")
        if not steps:
            steps.append(f"// TODO: no selector in the component matches this criterion: {c}")
        body = "\n    ".join(steps)
        tests.append(
            f"  test({json.dumps(c)}, async ({{ page }}) => {{\n    await page.goto('/checkout');\n    {body}\n  }});"
        )
    code = (
        "import { test, expect } from '@playwright/test';\n\n"
        f"test.describe({json.dumps(title)}, () => {{\n" + "\n\n".join(tests) + "\n});\n"
    )
    return code, sorted(set(used))
