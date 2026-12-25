"""Four MCP servers: github, ci, tickets and context.

Each is a real MCP server (MCP Python SDK). Agents reach them through an MCP client, either in-process
(fast, used by the API and evals) or over stdio (`python -m app.mcp_servers.stdio github`) so any other
MCP client, e.g. Claude Desktop or an IDE, can use the same tools.

Write tools are marked with MCP's `readOnlyHint=False`. The agent guardrails read that annotation to
decide which calls need a human approval, so a new write tool is safe by default.
"""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from app.mcp_servers.backends import IntegrationBackend

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False)


def build_github_server(backend: IntegrationBackend) -> MCPServer:
    s = MCPServer("github", instructions="Read commits and files; open draft pull requests.")

    @s.tool(description="Get a commit: message, author and the diff (patch) of every changed file.", annotations=READ)
    def get_commit(sha: str) -> dict:
        return backend.get_commit(sha)

    @s.tool(description="List the most recent commits on the default branch.", annotations=READ)
    def list_recent_commits(limit: int = 10) -> list[dict]:
        return backend.list_recent_commits(min(limit, 50))

    @s.tool(description="Read a file from the repository at an optional git ref.", annotations=READ)
    def get_file(path: str, ref: str | None = None) -> dict:
        content = backend.get_file(path, ref)
        if content is None:
            return {"error": f"{path} not found"}
        return {"path": path, "content": content[:12000], "truncated": len(content) > 12000}

    @s.tool(
        description="Open a DRAFT pull request that adds or updates files. Requires human approval.", annotations=WRITE
    )
    def open_draft_pr(title: str, body: str, branch: str, files: dict[str, str]) -> dict:
        return backend.open_draft_pr(title, body, branch, files)

    return s


def build_ci_server(backend: IntegrationBackend) -> MCPServer:
    s = MCPServer("ci", instructions="Inspect CI workflow runs and their logs.")

    @s.tool(description="List recent CI runs. status: 'failure', 'success' or omit for all.", annotations=READ)
    def list_runs(status: str | None = None, limit: int = 10) -> list[dict]:
        return backend.list_runs(status, min(limit, 50))

    @s.tool(description="Get one CI run: workflow, commit sha, branch and each job's conclusion.", annotations=READ)
    def get_run(run_id: str) -> dict:
        return backend.get_run(run_id) or {"error": f"run {run_id} not found"}

    @s.tool(
        description="Get logs of a run's failed jobs (or one named job). Returns the last `tail` lines.",
        annotations=READ,
    )
    def get_job_logs(run_id: str, job_name: str | None = None, tail: int = 200) -> list[dict]:
        logs = backend.get_job_logs(run_id, job_name)
        return [{**j, "log": "\n".join(j["log"].splitlines()[-tail:])} for j in logs]

    return s


def build_tickets_server(backend: IntegrationBackend) -> MCPServer:
    s = MCPServer("tickets", instructions="Search, read and create issues in the team's tracker.")

    @s.tool(
        description="Search issues by text. labels filters (any match). state: open | closed | all.", annotations=READ
    )
    def search_issues(query: str = "", labels: list[str] | None = None, state: str = "open") -> list[dict]:
        return backend.search_issues(query, labels, state)

    @s.tool(description="Get one issue with its full body and acceptance criteria.", annotations=READ)
    def get_issue(issue_id: str) -> dict:
        return backend.get_issue(issue_id) or {"error": f"issue {issue_id} not found"}

    @s.tool(description="Create an issue. Requires human approval.", annotations=WRITE)
    def create_issue(title: str, body: str, labels: list[str] | None = None) -> dict:
        return backend.create_issue(title, body, labels or [])

    @s.tool(description="Comment on an issue. Requires human approval.", annotations=WRITE)
    def add_comment(issue_id: str, body: str) -> dict:
        return backend.add_comment(issue_id, body)

    return s


def build_context_server(team_id: str, repo_id: str | None) -> MCPServer:
    """Scoped to one team (and optionally repo) at construction: the agent can't search outside it."""
    from app.context.engine import get_context_engine

    s = MCPServer("context", instructions="Hybrid semantic + keyword search over code, docs and CI logs.")

    @s.tool(
        description="Search the indexed codebase and docs. Put error messages, identifiers or file "
        "names in the query. kinds filters: code, doc, log.",
        annotations=READ,
    )
    def search(query: str, k: int = 5, kinds: list[str] | None = None) -> list[dict[str, Any]]:
        hits = get_context_engine().search(team_id, query, repo_id=repo_id, k=min(k, 10), kinds=kinds)
        return [h.to_dict() for h in hits]

    @s.tool(
        description="Blast radius of changing files: which files import them (directly or transitively, nearest "
        "first) and which tests to run. Static imports only.",
        annotations=READ,
    )
    def impact_of_change(paths: list[str]) -> dict[str, Any]:
        from app.db import session_factory
        from app.models import Repository

        with session_factory()() as db:
            repo = db.get(Repository, repo_id) if repo_id else None
            if repo is None or repo.team_id != team_id:
                return {"error": "this run is not linked to a repository"}
            graph = get_context_engine().import_graph(db, repo.id)
        impacted = graph.impact(paths)
        return {
            "affected": [i.__dict__ for i in impacted[:50]],
            "affected_count": len(impacted),
            "tests_to_run": graph.tests_for(paths),
            "unknown_paths": [p for p in paths if p not in graph.files],
        }

    return s


def build_all(backend: IntegrationBackend, team_id: str, repo_id: str | None) -> dict[str, MCPServer]:
    return {
        "github": build_github_server(backend),
        "ci": build_ci_server(backend),
        "tickets": build_tickets_server(backend),
        "context": build_context_server(team_id, repo_id),
    }
