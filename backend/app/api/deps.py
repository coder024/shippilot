from __future__ import annotations

import math
from dataclasses import dataclass

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.algorithms.ratelimit import TokenBucket
from app.config import get_settings
from app.db import get_db
from app.models import Role, User
from app.security import decode_token

bearer = HTTPBearer(auto_error=False)
_RANK = {Role.viewer: 0, Role.engineer: 1, Role.admin: 2}


@dataclass
class Principal:
    user_id: str
    email: str
    team_id: str
    role: Role


def current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(bearer), db: Session = Depends(get_db)
) -> Principal:
    if creds is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "missing bearer token")
    try:
        claims = decode_token(creds.credentials)
    except jwt.PyJWTError as exc:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid token") from exc
    user = db.get(User, claims["sub"])
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "user no longer exists")
    return Principal(user.id, user.email, user.team_id, user.role)


def require(role: Role):
    def checker(p: Principal = Depends(current_user)) -> Principal:
        if _RANK[p.role] < _RANK[role]:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"requires role {role.value}")
        return p

    return checker


_s = get_settings()
_BUCKETS = {
    "runs": TokenBucket(*_s.rate_limit_runs),
    "search": TokenBucket(*_s.rate_limit_search),
    "login": TokenBucket(*_s.rate_limit_login),
}


def enforce_rate_limit(bucket: str, key: str) -> None:
    wait = _BUCKETS[bucket].take(key)
    if wait > 0:
        raise HTTPException(429, "rate limit exceeded", headers={"Retry-After": str(math.ceil(wait))})
