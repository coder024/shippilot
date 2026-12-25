from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class LoginIn(BaseModel):
    email: str
    password: str


class TokenOut(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str
    team_id: str


class MeOut(BaseModel):
    id: str
    email: str
    role: str
    team_id: str
    team_name: str


class RepoIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    source: str = Field(min_length=1, max_length=500)


class RepoOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    name: str
    source: str
    last_indexed_sha: str | None
    last_indexed_at: datetime | None
    chunk_count: int


class SearchHit(BaseModel):
    chunk_id: str
    path: str
    symbol: str | None
    kind: str
    start_line: int
    end_line: int
    score: float
    content: str


class GraphOut(BaseModel):
    files: list[str]
    edges: int
    cycles: list[list[str]]


class ImpactedFile(BaseModel):
    path: str
    distance: int
    via: str


class ImpactOut(BaseModel):
    affected: list[ImpactedFile]
    tests: list[str]


class AgentOut(BaseModel):
    name: str
    title: str
    description: str
    tools: list[str]
    input_schema: dict[str, Any]
    output_schema: dict[str, Any]


class RunIn(BaseModel):
    agent: str
    repo_id: str | None = None
    input: dict[str, Any] = Field(default_factory=dict)


class StepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    index: int
    kind: str
    name: str
    input: Any
    output: Any
    latency_ms: float
    ok: bool
    created_at: datetime


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    agent: str
    status: str
    input: dict[str, Any]
    output: dict[str, Any] | None
    error: str | None
    trigger: str
    started_by: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    created_at: datetime
    finished_at: datetime | None


class RunDetailOut(RunOut):
    steps: list[StepOut]


class ApprovalOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: str
    run_id: str
    tool: str
    arguments: dict[str, Any]
    reason: str
    status: str
    decided_by: str | None
    created_at: datetime
    decided_at: datetime | None


class DecisionIn(BaseModel):
    reason: str = ""


class EvalReportOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    suite: str
    git_sha: str
    llm: str
    metrics: dict[str, Any]
    passed_gate: bool
    created_at: datetime
