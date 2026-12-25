"""LLM providers behind one tool-calling interface.

Internal message format (provider-neutral):
    {"role": "user", "content": "..."}
    {"role": "assistant", "content": "...", "tool_calls": [{"id", "name", "arguments"}]}
    {"role": "tool", "tool_call_id": "...", "name": "...", "content": "<json string>"}
Each provider converts to its own wire format. Agents finish by calling the `submit_result` tool,
which gives structured output on every provider.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

# USD per million tokens (input, output). Keep in sync with provider pricing pages.
PRICING: dict[str, tuple[float, float]] = {
    "claude-sonnet-5-5": (3.0, 15.0),
    "claude-haiku-5-5": (1.0, 5.0),
    "claude-opus-5-5": (5.0, 25.0),
    "gpt-4.1-mini": (0.4, 1.6),
    "rule-based": (0.0, 0.0),
}


@dataclass
class ToolSpec:
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool = True


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0
    output_tokens: int = 0


class LLM(Protocol):
    model: str

    async def complete(
        self, system: str, messages: list[dict], tools: list[ToolSpec], context: dict[str, Any]
    ) -> LLMResponse: ...


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float:
    pin, pout = PRICING.get(model, (3.0, 15.0))
    return round((input_tokens * pin + output_tokens * pout) / 1_000_000, 6)


class AnthropicLLM:
    def __init__(self, api_key: str, model: str) -> None:
        self.api_key, self.model = api_key, model

    @staticmethod
    def _to_wire(messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            if m["role"] == "user":
                out.append({"role": "user", "content": m["content"]})
            elif m["role"] == "assistant":
                blocks: list[dict] = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                blocks += [
                    {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
                    for c in m.get("tool_calls", [])
                ]
                out.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                # Consecutive tool results must share one user turn.
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    async def complete(self, system, messages, tools, context) -> LLMResponse:
        body = {
            "model": self.model,
            "max_tokens": 4096,
            "system": system,
            "messages": self._to_wire(messages),
            "tools": [{"name": t.name, "description": t.description, "input_schema": t.input_schema} for t in tools],
        }
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(
                "https://api.anthropic.com/v1/messages",
                json=body,
                headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01"},
            )
            r.raise_for_status()
            data = r.json()
        text = "".join(b["text"] for b in data["content"] if b["type"] == "text")
        calls = [ToolCall(b["id"], b["name"], b["input"]) for b in data["content"] if b["type"] == "tool_use"]
        return LLMResponse(text, calls, data["usage"]["input_tokens"], data["usage"]["output_tokens"])


class OpenAILLM:
    def __init__(self, api_key: str, model: str) -> None:
        self.api_key, self.model = api_key, model

    @staticmethod
    def _to_wire(system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                msg: dict = {"role": "assistant", "content": m.get("content") or None}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {"name": c["name"], "arguments": json.dumps(c["arguments"])},
                        }
                        for c in m["tool_calls"]
                    ]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
            else:
                out.append({"role": "user", "content": m["content"]})
        return out

    async def complete(self, system, messages, tools, context) -> LLMResponse:
        body = {
            "model": self.model,
            "messages": self._to_wire(system, messages),
            "tools": [
                {
                    "type": "function",
                    "function": {"name": t.name, "description": t.description, "parameters": t.input_schema},
                }
                for t in tools
            ],
        }
        async with httpx.AsyncClient(timeout=120) as client:
            r = await client.post(
                "https://api.openai.com/v1/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {self.api_key}"},
            )
            r.raise_for_status()
            data = r.json()
        msg = data["choices"][0]["message"]
        calls = [
            ToolCall(c["id"], c["function"]["name"], json.loads(c["function"]["arguments"] or "{}"))
            for c in msg.get("tool_calls") or []
        ]
        return LLMResponse(
            msg.get("content") or "", calls, data["usage"]["prompt_tokens"], data["usage"]["completion_tokens"]
        )


def get_llm() -> LLM:
    from app.agents.rule_based import RuleBasedLLM
    from app.config import get_settings

    s = get_settings()
    if s.llm_provider == "anthropic":
        if not s.anthropic_api_key:
            raise RuntimeError("SHIPPILOT_ANTHROPIC_API_KEY is required for llm_provider=anthropic")
        return AnthropicLLM(s.anthropic_api_key, s.llm_model)
    if s.llm_provider == "openai":
        if not s.openai_api_key:
            raise RuntimeError("SHIPPILOT_OPENAI_API_KEY is required for llm_provider=openai")
        return OpenAILLM(s.openai_api_key, s.openai_chat_model)
    return RuleBasedLLM()
