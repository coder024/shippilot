"""Background jobs. Each takes a JSON-serializable payload so it can travel through Redis."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select

from app.agents.runner import AgentRunner
from app.context.engine import get_context_engine
from app.db import session_factory
from app.mcp_servers.backends import get_backend
from app.models import AgentRun, Approval, AuditEvent, Repository, RunStatus

log = logging.getLogger("shippilot.jobs")


def ingest_repo(payload: dict) -> dict:
    """Full (re)index of a repository. payload: {repo_id, sha?, paths?}. paths -> incremental update."""
    with session_factory()() as db:
        repo = db.get(Repository, payload["repo_id"])
        if repo is None:
            return {"error": "repo not found"}
        backend = get_backend()
        files = backend.list_files()
        paths = payload.get("paths")
        if paths:
            files = {p: c for p, c in files.items() if p in set(paths)}
        # CI logs are indexed too, so agents can find "has this error happened before?".
        if not paths:
            for run in backend.list_runs("failure", 20):
                for job in backend.get_job_logs(run["run_id"], None):
                    files[f"ci-logs/{run['run_id']}/{job['job']}.log"] = job["log"]
        stats = get_context_engine().index_files(db, repo, files, sha=payload.get("sha"), full=not paths)
        db.add(
            AuditEvent(
                team_id=repo.team_id,
                actor=payload.get("actor", "system"),
                action="repo.indexed",
                target=repo.id,
                detail=stats,
            )
        )
        db.commit()
        log.info("indexed %s: %s", repo.name, stats)
        return stats


def run_agent(payload: dict) -> dict:
    with session_factory()() as db:
        run = db.get(AgentRun, payload["run_id"])
        if run is None:
            return {"error": "run not found"}
        # Delivery is at-least-once. Starting over is safe only while nothing could have been written, and
        # writes need an approval: so never restart a run that got as far as asking for one.
        asked = db.scalar(select(Approval.id).where(Approval.run_id == run.id).limit(1))
        if asked or run.status not in (RunStatus.queued, RunStatus.running):
            return {"run_id": run.id, "status": run.status.value, "skipped": "duplicate delivery"}
        run = asyncio.run(AgentRunner(db).start(run))
        return {"run_id": run.id, "status": run.status.value}


def resume_run(payload: dict) -> dict:
    with session_factory()() as db:
        approval = db.get(Approval, payload["approval_id"])
        run = db.get(AgentRun, approval.run_id) if approval else None
        if run is None or approval is None:
            return {"error": "not found"}
        if run.status == RunStatus.running:
            # A worker died after taking this decision. The approved write may or may not have happened, and
            # repeating it could file a duplicate, so stop and say so instead of guessing.
            run.status, run.finished_at = RunStatus.failed, datetime.now(UTC)
            run.error = "Worker stopped during an approved action. Check whether it was applied before re-running."
            db.commit()
            return {"run_id": run.id, "status": run.status.value}
        run = asyncio.run(AgentRunner(db).resume(run, approval))
        return {"run_id": run.id, "status": run.status.value}


def reindex_stale(_: dict) -> dict:
    """Periodic job: re-index repos not indexed in the last 24h."""
    with session_factory()() as db:
        cutoff = datetime.now(UTC).timestamp() - 86400
        repos = db.scalars(select(Repository)).all()
        stale = [r.id for r in repos if r.last_indexed_at is None or r.last_indexed_at.timestamp() < cutoff]
    for rid in stale:
        ingest_repo({"repo_id": rid})
    return {"reindexed": len(stale)}


JOBS = {"ingest_repo": ingest_repo, "run_agent": run_agent, "resume_run": resume_run, "reindex_stale": reindex_stale}
