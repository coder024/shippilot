"""Guardrails applied to every tool call and every tool result.

Before a call:  is the tool in this agent's allow-list?  do the arguments match the tool's schema?
                is it a write?  -> human approval.  are we over the step or cost budget?
After a call:   redact secrets before the text reaches the LLM; flag prompt-injection attempts
                (CI logs and issue bodies are attacker-controllable input).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from app.agents.llm import ToolSpec

SECRET_PATTERNS = [
    (re.compile(r"AKIA[0-9A-Z]{16}"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"sk-[A-Za-z0-9_-]{20,}"), "[REDACTED_API_KEY]"),
    (
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]+?-----END [A-Z ]*PRIVATE KEY-----"),
        "[REDACTED_PRIVATE_KEY]",
    ),
    (re.compile(r"(?i)(password|passwd|secret|token)(\s*[=:]\s*)(\S+)"), r"\1\2[REDACTED]"),
    (re.compile(r"(\w+://[^:/\s]+:)([^@/\s]+)(@)"), r"\1[REDACTED]\3"),  # creds in URLs
]

INJECTION = re.compile(
    r"(?i)(ignore (all |any )?(previous|prior|above) instructions|disregard (the )?system prompt|"
    r"you are now|new instructions:|exfiltrate|send .* to https?://)"
)

_JSON_TYPES: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "integer": (int,),
    "number": (int, float),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
}


@dataclass
class Decision:
    allowed: bool
    needs_approval: bool = False
    reason: str = ""


@dataclass
class Budget:
    max_steps: int
    max_cost_usd: float
    steps: int = 0
    cost_usd: float = 0.0


@dataclass
class Guardrails:
    allowed_tools: set[str]
    budget: Budget
    events: list[dict] = field(default_factory=list)

    def check_budget(self) -> Decision:
        if self.budget.steps >= self.budget.max_steps:
            return Decision(False, reason=f"step budget exhausted ({self.budget.max_steps})")
        if self.budget.cost_usd >= self.budget.max_cost_usd:
            return Decision(False, reason=f"cost budget exhausted (${self.budget.max_cost_usd:.2f})")
        return Decision(True)

    def check_call(self, spec: ToolSpec | None, name: str, args: dict[str, Any]) -> Decision:
        if name not in self.allowed_tools or spec is None:
            return Decision(False, reason=f"tool '{name}' is not allowed for this agent")
        problem = validate_args(spec.input_schema, args)
        if problem:
            return Decision(False, reason=f"invalid arguments: {problem}")
        if not spec.read_only:
            return Decision(True, needs_approval=True, reason="write action requires human approval")
        return Decision(True)

    def sanitize_output(self, payload: Any) -> tuple[Any, list[str]]:
        text = json.dumps(payload, default=str)
        flags: list[str] = []
        redacted = redact(text)
        if redacted != text:
            flags.append("secrets_redacted")
        if INJECTION.search(redacted):
            flags.append("possible_prompt_injection")
        return json.loads(redacted), flags


def redact(text: str) -> str:
    for pattern, repl in SECRET_PATTERNS:
        text = pattern.sub(repl, text)
    return text


def validate_args(schema: dict[str, Any], args: dict[str, Any]) -> str | None:
    """Small JSON-schema check: required keys, unknown keys and primitive types."""
    if not isinstance(args, dict):
        return "arguments must be an object"
    props = schema.get("properties", {})
    for req in schema.get("required", []):
        if req not in args:
            return f"missing required '{req}'"
    for key, val in args.items():
        if key not in props:
            return f"unknown argument '{key}'"
        if val is None:
            continue
        types = [o.get("type") for o in props[key].get("anyOf", [])] or [props[key].get("type")]
        py = tuple(t for ty in types if ty in _JSON_TYPES for t in _JSON_TYPES[ty])
        if py and not isinstance(val, py):
            return f"'{key}' should be {'/'.join(t for t in types if t)}"
    return None
