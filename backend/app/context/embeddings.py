"""Embedding providers behind one interface.

`HashingEmbedder` is a deterministic, dependency-free baseline (feature hashing of code-aware tokens).
It lets the platform, tests and CI evals run offline. `OpenAIEmbedder` is the production option.
Swapping providers is a config change, and the retrieval eval tells you whether it was worth it.
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

import httpx

from app.config import get_settings

_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|\d+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def tokenize(text: str) -> list[str]:
    """Split identifiers too: `getRefundAmount` -> get, refund, amount; `ledger_entry` -> ledger, entry."""
    out: list[str] = []
    for tok in _TOKEN.findall(text):
        low = tok.lower()
        out.append(low)
        parts = [p.lower() for p in _CAMEL.sub(" ", tok).replace("_", " ").split() if p]
        if len(parts) > 1:
            out.extend(parts)
    return out


class Embedder(Protocol):
    dim: int
    name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


class HashingEmbedder:
    name = "hashing-v1"

    def __init__(self, dim: int = 384) -> None:
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        toks = tokenize(text)
        grams = toks + [f"{a}_{b}" for a, b in zip(toks, toks[1:], strict=False)]
        for g in grams:
            h = int.from_bytes(hashlib.blake2b(g.encode(), digest_size=8).digest(), "little")
            v[h % self.dim] += 1.0 if (h >> 63) & 1 else -1.0
        norm = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / norm for x in v]

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]


class OpenAIEmbedder:
    name = "openai"

    def __init__(self, api_key: str, model: str, dim: int = 1536) -> None:
        self.api_key, self.model, self.dim = api_key, model, dim
        self.name = f"openai:{model}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        with httpx.Client(timeout=60) as client:
            for i in range(0, len(texts), 96):  # batch to stay under request limits
                resp = client.post(
                    "https://api.openai.com/v1/embeddings",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={"model": self.model, "input": [t[:8000] for t in texts[i : i + 96]]},
                )
                resp.raise_for_status()
                out.extend(d["embedding"] for d in resp.json()["data"])
        return out


def get_embedder() -> Embedder:
    s = get_settings()
    if s.embedder == "openai":
        if not s.openai_api_key:
            raise RuntimeError("SHIPPILOT_OPENAI_API_KEY is required for the openai embedder")
        return OpenAIEmbedder(s.openai_api_key, s.openai_embedding_model)
    return HashingEmbedder(s.embedding_dim)
