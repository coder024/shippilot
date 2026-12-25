"""Create demo teams, users and the demo repository, then index it.

    python -m app.seed

Users (password for all: shippilot):
    admin@payments.example     admin     team Payments
    dev@payments.example       engineer  team Payments
    viewer@payments.example    viewer    team Payments
    dev@identity.example       engineer  team Identity   (proves team isolation)
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import create_all, session_factory
from app.models import Repository, Role, Team, User
from app.security import hash_password

DEMO_PASSWORD = "shippilot"


def seed(db: Session, index: bool = True) -> dict:
    teams = {}
    for name in ("Payments", "Identity"):
        t = db.scalar(select(Team).where(Team.name == name)) or Team(name=name)
        db.add(t)
        teams[name] = t
    db.flush()
    users = [
        ("admin@payments.example", Role.admin, "Payments"),
        ("dev@payments.example", Role.engineer, "Payments"),
        ("viewer@payments.example", Role.viewer, "Payments"),
        ("dev@identity.example", Role.engineer, "Identity"),
    ]
    for email, role, team in users:
        if not db.scalar(select(User).where(User.email == email)):
            db.add(User(email=email, role=role, team_id=teams[team].id, password_hash=hash_password(DEMO_PASSWORD)))
    repo = db.scalar(select(Repository).where(Repository.name == "payments-service"))
    if repo is None:
        repo = Repository(team_id=teams["Payments"].id, name="payments-service", source="acme/payments-service")
        db.add(repo)
    db.commit()
    stats = {}
    if index:
        from app.ingestion.jobs import ingest_repo

        stats = ingest_repo({"repo_id": repo.id, "actor": "seed"})
    return {"team_id": teams["Payments"].id, "repo_id": repo.id, "index": stats}


if __name__ == "__main__":
    create_all()
    with session_factory()() as session:
        print(seed(session))
