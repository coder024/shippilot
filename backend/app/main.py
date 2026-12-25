from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import health, router
from app.config import get_settings
from app.context.engine import get_context_engine
from app.db import create_all, session_factory
from app.observability import setup_tracing

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = get_settings()
    create_all()  # production uses migrations; create_all keeps the demo one-command
    with session_factory()() as db:
        if s.env == "dev":
            from app.seed import seed

            seed(db, index=False)
        get_context_engine().warm_from_db(db)
        if s.env == "dev" and get_context_engine().store.count() == 0:
            from app.models import Repository

            repo = db.query(Repository).filter_by(name="payments-service").first()
            if repo:
                from app.ingestion.jobs import ingest_repo

                ingest_repo({"repo_id": repo.id, "actor": "startup"})
        if s.env == "dev":
            _import_latest_eval_report(db)
    yield


def _import_latest_eval_report(db) -> None:
    """Dev convenience: show the last local eval run on the dashboard (CI uploads via POST /api/evals)."""
    import json
    from pathlib import Path

    from app.models import EvalReport

    path = Path(__file__).resolve().parent.parent / "evals" / "reports" / "latest.json"
    if not path.exists() or db.query(EvalReport).count():
        return
    report = json.loads(path.read_text())
    for suite, metrics in report["suites"].items():
        failed = any(f.startswith(f"{suite}.") for f in report["failures"])
        db.add(
            EvalReport(
                suite=suite, git_sha=report["git_sha"], llm=report["llm"], metrics=metrics, passed_gate=not failed
            )
        )
    db.commit()


def create_app() -> FastAPI:
    app = FastAPI(
        title="ShipPilot",
        version="0.1.0",
        lifespan=lifespan,
        description="AI release-engineering platform: agents, MCP tools, RAG and eval-gated delivery.",
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:5173"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    app.include_router(router)
    app.include_router(health)
    setup_tracing(app)
    return app


app = create_app()
