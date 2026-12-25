"""Data backends behind the MCP servers.

`FixtureBackend` serves demo_data/ (and per-case overlays during evals) and records writes in memory,
so agents can be developed, tested and evaluated with zero external access.
`GitHubBackend` talks to the real GitHub REST API: commits, Actions runs/logs and Issues.
Both implement the same methods, so MCP servers never know which one they're using.
"""

from __future__ import annotations

import base64
import json
import re
from pathlib import Path
from typing import Any, Protocol

import httpx

from app.config import get_settings


class IntegrationBackend(Protocol):
    # source control
    def get_commit(self, sha: str) -> dict: ...
    def list_recent_commits(self, limit: int) -> list[dict]: ...
    def get_file(self, path: str, ref: str | None) -> str | None: ...
    def list_files(self) -> dict[str, str]: ...
    def open_draft_pr(self, title: str, body: str, branch: str, files: dict[str, str]) -> dict: ...
    # CI
    def list_runs(self, status: str | None, limit: int) -> list[dict]: ...
    def get_run(self, run_id: str) -> dict | None: ...
    def get_job_logs(self, run_id: str, job_name: str | None) -> list[dict]: ...
    # tickets
    def search_issues(self, query: str, labels: list[str] | None, state: str) -> list[dict]: ...
    def get_issue(self, issue_id: str) -> dict | None: ...
    def create_issue(self, title: str, body: str, labels: list[str]) -> dict: ...
    def add_comment(self, issue_id: str, body: str) -> dict: ...


_WORD = re.compile(r"\w+")


class FixtureBackend:
    def __init__(
        self, root: Path, repo_dir: str = "repos/payments-service", overlay: dict[str, Any] | None = None
    ) -> None:
        self.root = root
        self.repo_root = root / repo_dir
        self.commits: dict[str, dict] = self._load("commits.json", {})
        self.runs: dict[str, dict] = self._load("ci_runs.json", {})
        self.issues: list[dict] = self._load("tickets.json", [])
        self.writes: list[dict] = []  # everything an agent "wrote", for audit and eval scoring
        if overlay:
            self.commits.update(overlay.get("commits", {}))
            self.runs.update(overlay.get("ci_runs", {}))
            self.issues.extend(overlay.get("tickets", []))

    def _load(self, name: str, default: Any) -> Any:
        p = self.root / name
        return json.loads(p.read_text()) if p.exists() else default

    # ----- source control -----
    def get_commit(self, sha: str) -> dict:
        c = self.commits.get(sha) or next((v for k, v in self.commits.items() if k.startswith(sha)), None)
        if not c:
            return {"error": f"commit {sha} not found"}
        return {"sha": sha, **c}

    def list_recent_commits(self, limit: int) -> list[dict]:
        items = sorted(self.commits.items(), key=lambda kv: kv[1].get("date", ""), reverse=True)
        return [
            {
                "sha": k,
                "message": v["message"],
                "author": v.get("author"),
                "date": v.get("date"),
                "files": [f["path"] for f in v.get("files", [])],
            }
            for k, v in items[:limit]
        ]

    def get_file(self, path: str, ref: str | None = None) -> str | None:
        p = (self.repo_root / path).resolve()
        if not str(p).startswith(str(self.repo_root.resolve())) or not p.is_file():
            return None  # also blocks ../ path traversal
        return p.read_text()

    def list_files(self) -> dict[str, str]:
        return {
            str(p.relative_to(self.repo_root)): p.read_text() for p in sorted(self.repo_root.rglob("*")) if p.is_file()
        }

    def open_draft_pr(self, title: str, body: str, branch: str, files: dict[str, str]) -> dict:
        n = 100 + len(self.writes)
        rec = {
            "type": "pull_request",
            "number": n,
            "title": title,
            "body": body,
            "branch": branch,
            "files": files,
            "draft": True,
            "url": f"https://github.example/payments-service/pull/{n}",
        }
        self.writes.append(rec)
        return {"number": n, "url": rec["url"], "draft": True}

    # ----- CI -----
    def list_runs(self, status: str | None, limit: int) -> list[dict]:
        runs = sorted(self.runs.items(), key=lambda kv: kv[1].get("created_at", ""), reverse=True)
        out = [
            {
                "run_id": k,
                "workflow": v["workflow"],
                "branch": v.get("branch", "main"),
                "sha": v["sha"],
                "conclusion": v["conclusion"],
                "created_at": v.get("created_at"),
            }
            for k, v in runs
            if status is None or v["conclusion"] == status
        ]
        return out[:limit]

    def get_run(self, run_id: str) -> dict | None:
        r = self.runs.get(str(run_id))
        if not r:
            return None
        return {
            "run_id": str(run_id),
            "workflow": r["workflow"],
            "sha": r["sha"],
            "branch": r.get("branch"),
            "conclusion": r["conclusion"],
            "jobs": [{"name": j["name"], "conclusion": j["conclusion"]} for j in r["jobs"]],
        }

    def get_job_logs(self, run_id: str, job_name: str | None) -> list[dict]:
        r = self.runs.get(str(run_id))
        if not r:
            return []
        return [
            {"job": j["name"], "conclusion": j["conclusion"], "log": j.get("log", "")}
            for j in r["jobs"]
            if (job_name is None and j["conclusion"] == "failure") or j["name"] == job_name
        ]

    # ----- tickets -----
    def search_issues(self, query: str, labels: list[str] | None, state: str) -> list[dict]:
        q = set(w.lower() for w in _WORD.findall(query or ""))
        out = []
        for i in self.issues:
            if state != "all" and i.get("state", "open") != state:
                continue
            if labels and not set(labels) & set(i.get("labels", [])):
                continue
            text = set(w.lower() for w in _WORD.findall(i["title"] + " " + i.get("body", "")))
            score = len(q & text) if q else 1
            if score:
                out.append((score, i))
        return [
            {"id": i["id"], "title": i["title"], "labels": i.get("labels", []), "state": i.get("state", "open")}
            for _, i in sorted(out, key=lambda x: -x[0])
        ][:20]

    def get_issue(self, issue_id: str) -> dict | None:
        return next((i for i in self.issues if str(i["id"]) == str(issue_id)), None)

    def create_issue(self, title: str, body: str, labels: list[str]) -> dict:
        iid = f"PAY-{200 + len(self.writes)}"
        issue = {"id": iid, "title": title, "body": body, "labels": labels, "state": "open"}
        self.issues.append(issue)
        self.writes.append({"type": "issue", **issue})
        return {"id": iid, "url": f"https://tickets.example/{iid}"}

    def add_comment(self, issue_id: str, body: str) -> dict:
        self.writes.append({"type": "comment", "issue_id": issue_id, "body": body})
        return {"ok": True}


class GitHubBackend:
    """Real GitHub. Needs SHIPPILOT_GITHUB_TOKEN (fine-grained: contents, actions, issues, pull requests)."""

    API = "https://api.github.com"

    def __init__(self, token: str, repo: str) -> None:
        self.repo = repo
        self.client = httpx.Client(
            base_url=self.API,
            timeout=30,
            follow_redirects=True,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )

    def _get(self, path: str, **params: Any) -> Any:
        r = self.client.get(path, params=params)
        r.raise_for_status()
        return r.json()

    def get_commit(self, sha: str) -> dict:
        c = self._get(f"/repos/{self.repo}/commits/{sha}")
        return {
            "sha": c["sha"],
            "message": c["commit"]["message"],
            "author": c["commit"]["author"]["name"],
            "date": c["commit"]["author"]["date"],
            "files": [
                {"path": f["filename"], "status": f["status"], "patch": f.get("patch", "")[:4000]}
                for f in c.get("files", [])
            ],
        }

    def list_recent_commits(self, limit: int) -> list[dict]:
        return [
            {
                "sha": c["sha"],
                "message": c["commit"]["message"].split("\n")[0],
                "author": c["commit"]["author"]["name"],
                "date": c["commit"]["author"]["date"],
            }
            for c in self._get(f"/repos/{self.repo}/commits", per_page=limit)
        ]

    def get_file(self, path: str, ref: str | None = None) -> str | None:
        try:
            data = self._get(f"/repos/{self.repo}/contents/{path}", **({"ref": ref} if ref else {}))
        except httpx.HTTPStatusError:
            return None
        return base64.b64decode(data["content"]).decode(errors="replace") if data.get("content") else None

    def list_files(self) -> dict[str, str]:
        repo = self._get(f"/repos/{self.repo}")
        tree = self._get(f"/repos/{self.repo}/git/trees/{repo['default_branch']}", recursive=1)
        wanted = (".py", ".ts", ".tsx", ".js", ".jsx", ".md", ".txt", ".toml", ".yml", ".yaml")
        out = {}
        for item in tree["tree"]:
            if item["type"] == "blob" and item["path"].endswith(wanted) and item.get("size", 0) < 200_000:
                content = self.get_file(item["path"])
                if content is not None:
                    out[item["path"]] = content
        return out

    def open_draft_pr(self, title: str, body: str, branch: str, files: dict[str, str]) -> dict:
        repo = self._get(f"/repos/{self.repo}")
        base = repo["default_branch"]
        head_sha = self._get(f"/repos/{self.repo}/git/ref/heads/{base}")["object"]["sha"]
        self.client.post(
            f"/repos/{self.repo}/git/refs", json={"ref": f"refs/heads/{branch}", "sha": head_sha}
        ).raise_for_status()
        for path, content in files.items():
            existing = self.client.get(f"/repos/{self.repo}/contents/{path}", params={"ref": branch})
            payload = {
                "message": f"shippilot: {title}",
                "branch": branch,
                "content": base64.b64encode(content.encode()).decode(),
            }
            if existing.status_code == 200:
                payload["sha"] = existing.json()["sha"]
            self.client.put(f"/repos/{self.repo}/contents/{path}", json=payload).raise_for_status()
        pr = self.client.post(
            f"/repos/{self.repo}/pulls",
            json={"title": title, "body": body, "head": branch, "base": base, "draft": True},
        )
        pr.raise_for_status()
        return {"number": pr.json()["number"], "url": pr.json()["html_url"], "draft": True}

    def list_runs(self, status: str | None, limit: int) -> list[dict]:
        params: dict[str, Any] = {"per_page": limit}
        if status:
            params["status"] = status
        return [
            {
                "run_id": str(r["id"]),
                "workflow": r["name"],
                "branch": r["head_branch"],
                "sha": r["head_sha"],
                "conclusion": r["conclusion"],
                "created_at": r["created_at"],
            }
            for r in self._get(f"/repos/{self.repo}/actions/runs", **params)["workflow_runs"]
        ]

    def get_run(self, run_id: str) -> dict | None:
        r = self._get(f"/repos/{self.repo}/actions/runs/{run_id}")
        jobs = self._get(f"/repos/{self.repo}/actions/runs/{run_id}/jobs")["jobs"]
        return {
            "run_id": str(run_id),
            "workflow": r["name"],
            "sha": r["head_sha"],
            "branch": r["head_branch"],
            "conclusion": r["conclusion"],
            "jobs": [{"name": j["name"], "conclusion": j["conclusion"], "id": j["id"]} for j in jobs],
        }

    def get_job_logs(self, run_id: str, job_name: str | None) -> list[dict]:
        jobs = self._get(f"/repos/{self.repo}/actions/runs/{run_id}/jobs")["jobs"]
        out = []
        for j in jobs:
            if (job_name is None and j["conclusion"] == "failure") or j["name"] == job_name:
                text = self.client.get(f"/repos/{self.repo}/actions/jobs/{j['id']}/logs").text
                out.append({"job": j["name"], "conclusion": j["conclusion"], "log": text[-20000:]})
        return out

    def search_issues(self, query: str, labels: list[str] | None, state: str) -> list[dict]:
        q = f"repo:{self.repo} is:issue {query}".strip()
        if state != "all":
            q += f" state:{state}"
        for lab in labels or []:
            q += f' label:"{lab}"'
        return [
            {
                "id": str(i["number"]),
                "title": i["title"],
                "labels": [lb["name"] for lb in i["labels"]],
                "state": i["state"],
            }
            for i in self._get("/search/issues", q=q, per_page=20)["items"]
        ]

    def get_issue(self, issue_id: str) -> dict | None:
        i = self._get(f"/repos/{self.repo}/issues/{issue_id}")
        return {
            "id": str(i["number"]),
            "title": i["title"],
            "body": i.get("body") or "",
            "labels": [lb["name"] for lb in i["labels"]],
            "state": i["state"],
        }

    def create_issue(self, title: str, body: str, labels: list[str]) -> dict:
        r = self.client.post(f"/repos/{self.repo}/issues", json={"title": title, "body": body, "labels": labels})
        r.raise_for_status()
        return {"id": str(r.json()["number"]), "url": r.json()["html_url"]}

    def add_comment(self, issue_id: str, body: str) -> dict:
        r = self.client.post(f"/repos/{self.repo}/issues/{issue_id}/comments", json={"body": body})
        r.raise_for_status()
        return {"ok": True, "url": r.json()["html_url"]}


def get_backend(overlay: dict | None = None) -> IntegrationBackend:
    s = get_settings()
    if s.integrations_backend == "github":
        if not (s.github_token and s.github_repo):
            raise RuntimeError("SHIPPILOT_GITHUB_TOKEN and SHIPPILOT_GITHUB_REPO are required")
        return GitHubBackend(s.github_token, s.github_repo)
    return FixtureBackend(Path(s.demo_data_dir), overlay=overlay)
