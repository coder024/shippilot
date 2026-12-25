from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import UTC, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Query, Request
from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session

from app.agents.definitions import AGENTS
from app.api.deps import Principal, current_user, enforce_rate_limit, require
from app.context.engine import get_context_engine
from app.db import get_db
from app.ingestion.queue import get_queue
from app.models import (
    AgentRun,
    Approval,
    ApprovalStatus,
    AuditEvent,
    EvalReport,
    Repository,
    Role,
    RunStatus,
    Team,
    User,
)
from app.schemas import (
    AgentOut,
    ApprovalOut,
    DecisionIn,
    EvalReportOut,
    GraphOut,
    ImpactedFile,
    ImpactOut,
    LoginIn,
    MeOut,
    RepoIn,
    RepoOut,
    RunDetailOut,
    RunIn,
    RunOut,
    SearchHit,
    TokenOut,
)
from app.security import create_token, verify_github_signature, verify_password

router = APIRouter(prefix="/api")


# ---------------- auth ----------------
@router.post("/auth/login", response_model=TokenOut, tags=["auth"])
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)) -> TokenOut:
    # Keyed by address and account, so nobody can lock a colleague out by failing on purpose.
    enforce_rate_limit("login", f"{request.client.host if request.client else '?'}:{body.email.lower()}")
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if user is None or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "invalid email or password")
    return TokenOut(
        access_token=create_token(user.id, user.team_id, user.role.value), role=user.role.value, team_id=user.team_id
    )


@router.get("/me", response_model=MeOut, tags=["auth"])
def me(p: Principal = Depends(current_user), db: Session = Depends(get_db)) -> MeOut:
    team = db.get(Team, p.team_id)
    return MeOut(id=p.user_id, email=p.email, role=p.role.value, team_id=p.team_id, team_name=team.name if team else "")


# ---------------- repositories & search ----------------
def _own_repo(db: Session, p: Principal, repo_id: str) -> Repository:
    repo = db.get(Repository, repo_id)
    if repo is None or repo.team_id != p.team_id:  # 404, not 403: don't reveal other teams' repos
        raise HTTPException(404, "repository not found")
    return repo


@router.get("/repos", response_model=list[RepoOut], tags=["repos"])
def list_repos(p: Principal = Depends(current_user), db: Session = Depends(get_db)):
    return db.scalars(select(Repository).where(Repository.team_id == p.team_id).order_by(Repository.name)).all()


@router.post("/repos", response_model=RepoOut, status_code=201, tags=["repos"])
def create_repo(body: RepoIn, p: Principal = Depends(require(Role.admin)), db: Session = Depends(get_db)):
    if db.scalar(select(Repository).where(Repository.team_id == p.team_id, Repository.name == body.name)):
        raise HTTPException(409, "repository already exists")
    repo = Repository(team_id=p.team_id, name=body.name, source=body.source)
    db.add(repo)
    db.add(AuditEvent(team_id=p.team_id, actor=p.email, action="repo.created", target=body.name))
    db.commit()
    return repo


@router.post("/repos/{repo_id}/ingest", status_code=202, tags=["repos"])
def ingest(
    repo_id: str, bg: BackgroundTasks, p: Principal = Depends(require(Role.engineer)), db: Session = Depends(get_db)
) -> dict:
    repo = _own_repo(db, p, repo_id)
    bg.add_task(get_queue().enqueue, "ingest_repo", {"repo_id": repo.id, "actor": p.email})
    return {"status": "queued", "repo_id": repo.id}


@router.get("/search", response_model=list[SearchHit], tags=["context"])
def search(
    q: str = Query(min_length=2, max_length=500),
    repo_id: str | None = None,
    k: int = Query(5, le=20),
    p: Principal = Depends(current_user),
    db: Session = Depends(get_db),
):
    enforce_rate_limit("search", p.user_id)
    if repo_id:
        _own_repo(db, p, repo_id)
    return [h.__dict__ for h in get_context_engine().search(p.team_id, q, repo_id=repo_id, k=k)]


@router.get("/repos/{repo_id}/graph", response_model=GraphOut, tags=["context"])
def repo_graph(repo_id: str, p: Principal = Depends(current_user), db: Session = Depends(get_db)):
    graph = get_context_engine().import_graph(db, _own_repo(db, p, repo_id).id)
    return GraphOut(files=sorted(graph.files), edges=sum(len(v) for v in graph.edges.values()), cycles=graph.cycles())


@router.get("/repos/{repo_id}/impact", response_model=ImpactOut, tags=["context"])
def repo_impact(
    repo_id: str,
    path: list[str] = Query(min_length=1, max_length=50),
    p: Principal = Depends(current_user),
    db: Session = Depends(get_db),
):
    graph = get_context_engine().import_graph(db, _own_repo(db, p, repo_id).id)
    if unknown := [x for x in path if x not in graph.files]:
        raise HTTPException(404, f"not an indexed code file: {', '.join(unknown)}")
    return ImpactOut(affected=[ImpactedFile(**i.__dict__) for i in graph.impact(path)], tests=graph.tests_for(path))


# ---------------- agents & runs ----------------
@router.get("/agents", response_model=list[AgentOut], tags=["agents"])
def list_agents(_: Principal = Depends(current_user)):
    return [
        AgentOut(
            name=a.name,
            title=a.title,
            description=a.description,
            tools=a.tools,
            input_schema=a.input_schema,
            output_schema=a.output_schema,
        )
        for a in AGENTS.values()
    ]


def _start_run(
    db: Session, team_id: str, agent: str, repo_id: str | None, inp: dict, actor: str, trigger: str
) -> AgentRun:
    run = AgentRun(team_id=team_id, repo_id=repo_id, agent=agent, input=inp, started_by=actor, trigger=trigger)
    db.add(run)
    db.add(AuditEvent(team_id=team_id, actor=actor, action="run.started", target=agent, detail=inp))
    db.commit()
    return run


@router.post("/runs", response_model=RunOut, status_code=202, tags=["runs"])
def create_run(
    body: RunIn, bg: BackgroundTasks, p: Principal = Depends(require(Role.engineer)), db: Session = Depends(get_db)
):
    enforce_rate_limit("runs", p.user_id)
    if body.agent not in AGENTS:
        raise HTTPException(422, f"unknown agent '{body.agent}'")
    if body.repo_id:
        _own_repo(db, p, body.repo_id)
    run = _start_run(db, p.team_id, body.agent, body.repo_id, body.input, p.email, "manual")
    bg.add_task(get_queue().enqueue, "run_agent", {"run_id": run.id})
    return run


@router.get("/runs", response_model=list[RunOut], tags=["runs"])
def list_runs(
    status: RunStatus | None = None,
    agent: str | None = None,
    limit: int = Query(50, le=200),
    p: Principal = Depends(current_user),
    db: Session = Depends(get_db),
):
    q = select(AgentRun).where(AgentRun.team_id == p.team_id)
    if status:
        q = q.where(AgentRun.status == status)
    if agent:
        q = q.where(AgentRun.agent == agent)
    return db.scalars(q.order_by(AgentRun.created_at.desc()).limit(limit)).all()


@router.get("/runs/{run_id}", response_model=RunDetailOut, tags=["runs"])
def get_run(run_id: str, p: Principal = Depends(current_user), db: Session = Depends(get_db)):
    run = db.get(AgentRun, run_id)
    if run is None or run.team_id != p.team_id:
        raise HTTPException(404, "run not found")
    return run


# ---------------- approvals ----------------
@router.get("/approvals", response_model=list[ApprovalOut], tags=["approvals"])
def list_approvals(
    status: ApprovalStatus | None = ApprovalStatus.pending,
    p: Principal = Depends(current_user),
    db: Session = Depends(get_db),
):
    q = select(Approval).where(Approval.team_id == p.team_id)
    if status:
        q = q.where(Approval.status == status)
    return db.scalars(q.order_by(Approval.created_at.desc())).all()


def _decide(
    approval_id: str, approve: bool, body: DecisionIn, bg: BackgroundTasks, p: Principal, db: Session
) -> Approval:
    a = db.get(Approval, approval_id)
    if a is None or a.team_id != p.team_id:
        raise HTTPException(404, "approval not found")
    # Compare-and-set in one statement: if two reviewers click at once, the database lets exactly one win.
    won = db.execute(
        update(Approval)
        .where(Approval.id == a.id, Approval.status == ApprovalStatus.pending)
        .values(
            status=ApprovalStatus.approved if approve else ApprovalStatus.rejected,
            decided_by=p.email,
            decided_at=datetime.now(UTC),
            reason=body.reason or a.reason,
        )
        .execution_options(synchronize_session=False)
    )
    db.refresh(a)
    if won.rowcount != 1:  # type: ignore[attr-defined]
        raise HTTPException(409, f"already {a.status.value}")
    db.add(
        AuditEvent(
            team_id=p.team_id,
            actor=p.email,
            action=f"approval.{a.status.value}",
            target=a.id,
            detail={"tool": a.tool, "run_id": a.run_id},
        )
    )
    db.commit()
    bg.add_task(get_queue().enqueue, "resume_run", {"approval_id": a.id})
    return a


@router.post("/approvals/{approval_id}/approve", response_model=ApprovalOut, tags=["approvals"])
def approve(
    approval_id: str,
    bg: BackgroundTasks,
    body: DecisionIn | None = None,
    p: Principal = Depends(require(Role.engineer)),
    db: Session = Depends(get_db),
):
    return _decide(approval_id, True, body or DecisionIn(), bg, p, db)


@router.post("/approvals/{approval_id}/reject", response_model=ApprovalOut, tags=["approvals"])
def reject(
    approval_id: str,
    bg: BackgroundTasks,
    body: DecisionIn | None = None,
    p: Principal = Depends(require(Role.engineer)),
    db: Session = Depends(get_db),
):
    return _decide(approval_id, False, body or DecisionIn(), bg, p, db)


# ---------------- webhooks ----------------
@router.post("/webhooks/github", status_code=202, tags=["webhooks"])
async def github_webhook(
    request: Request,
    bg: BackgroundTasks,
    db: Session = Depends(get_db),
    x_github_event: str = Header(""),
    x_hub_signature_256: str | None = Header(None),
) -> dict:
    body = await request.body()
    if not verify_github_signature(body, x_hub_signature_256):
        raise HTTPException(401, "bad signature")
    event = json.loads(body or b"{}")
    full_name = event.get("repository", {}).get("full_name") or event.get("repository", {}).get("name", "")
    repos = db.scalars(select(Repository).where(Repository.source.in_([full_name, full_name.split("/")[-1]]))).all()
    if not repos:
        return {"ignored": "unknown repository"}
    actions = []
    for repo in repos:
        if x_github_event == "push":
            changed = sorted({f for c in event.get("commits", []) for f in c.get("added", []) + c.get("modified", [])})
            bg.add_task(
                get_queue().enqueue,
                "ingest_repo",
                {"repo_id": repo.id, "sha": event.get("after"), "paths": changed or None, "actor": "webhook"},
            )
            actions.append(f"reindex:{repo.name}")
        elif x_github_event == "workflow_run" and event.get("workflow_run", {}).get("conclusion") == "failure":
            run = _start_run(
                db,
                repo.team_id,
                "ci_investigator",
                repo.id,
                {"run_id": str(event["workflow_run"]["id"])},
                "github-webhook",
                "webhook",
            )
            bg.add_task(get_queue().enqueue, "run_agent", {"run_id": run.id})
            actions.append(f"investigate:{run.id}")
    return {"actions": actions}


# ---------------- metrics & evals ----------------
@router.get("/metrics/summary", tags=["metrics"])
def metrics_summary(p: Principal = Depends(current_user), db: Session = Depends(get_db)) -> dict:
    runs = db.scalars(select(AgentRun).where(AgentRun.team_id == p.team_id)).all()
    by_agent: dict[str, dict] = defaultdict(
        lambda: {"runs": 0, "succeeded": 0, "finished": 0, "cost_usd": 0.0, "durations": []}
    )
    for r in runs:
        a = by_agent[r.agent]
        a["runs"] += 1
        a["succeeded"] += r.status == RunStatus.succeeded
        a["finished"] += r.status in (RunStatus.succeeded, RunStatus.failed, RunStatus.rejected)
        a["cost_usd"] += r.cost_usd
        if r.finished_at and r.created_at:
            a["durations"].append((_aware(r.finished_at) - _aware(r.created_at)).total_seconds())
    agents = {}
    for name, a in by_agent.items():
        d = sorted(a.pop("durations"))
        agents[name] = {
            **a,
            "cost_usd": round(a["cost_usd"], 4),
            "success_rate": round(a["succeeded"] / a["finished"], 3) if a["finished"] else None,
            "p50_seconds": d[len(d) // 2] if d else None,
            "p95_seconds": d[min(len(d) - 1, int(len(d) * 0.95))] if d else None,
        }
    pending = db.scalar(
        select(func.count())
        .select_from(Approval)
        .where(Approval.team_id == p.team_id, Approval.status == ApprovalStatus.pending)
    )
    return {
        "total_runs": len(runs),
        "status_counts": dict(Counter(r.status.value for r in runs)),
        "pending_approvals": pending,
        "total_cost_usd": round(sum(r.cost_usd for r in runs), 4),
        "agents": agents,
    }


@router.get("/evals", response_model=list[EvalReportOut], tags=["evals"])
def list_evals(
    suite: str | None = None,
    limit: int = Query(30, le=200),
    _: Principal = Depends(current_user),
    db: Session = Depends(get_db),
):
    q = select(EvalReport)
    if suite:
        q = q.where(EvalReport.suite == suite)
    return db.scalars(q.order_by(EvalReport.created_at.desc()).limit(limit)).all()


@router.post("/evals", response_model=EvalReportOut, status_code=201, tags=["evals"])
def upload_eval(report: dict, _: Principal = Depends(require(Role.admin)), db: Session = Depends(get_db)):
    """CI posts each eval report here so the dashboard shows quality over time."""
    rec = EvalReport(
        suite=report["suite"],
        git_sha=report.get("git_sha", "unknown"),
        llm=report.get("llm", "?"),
        metrics=report["metrics"],
        passed_gate=report.get("passed_gate", True),
    )
    db.add(rec)
    db.commit()
    return rec


# ---------------- health ----------------
health = APIRouter(tags=["health"])


@health.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@health.get("/readyz")
def readyz(db: Session = Depends(get_db)) -> dict:
    db.execute(text("SELECT 1"))
    return {"ok": True, "chunks_indexed": get_context_engine().store.count()}


def _aware(dt: datetime) -> datetime:
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
