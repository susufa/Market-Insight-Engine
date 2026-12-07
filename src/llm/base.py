"""
src/llm/base.py
~~~~~~~~~~~~~~~
Abstract LLM client protocol (`BaseLLMClient`) and shared JSON fence-stripping +
lightweight bilingual token estimation utilities (`0.7.2`).
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel

from llm.entities import LLMHealthResult, LLMJsonResponse

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", flags=re.IGNORECASE | re.DOTALL)
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]")


def strip_json_fences(raw_text: str) -> str:
    """
    Strip Markdown ```json ... ``` fences and isolate the outermost `{...}` payload.
    Raises `ValueError` when no valid JSON object structure is present.
    """
    text = str(raw_text or "").strip()
    if not text:
        raise ValueError("Empty LLM completion text; expected JSON object.")

    fenced = _FENCE_RE.search(text)
    if fenced:
        candidate = fenced.group(1).strip()
        if candidate:
            text = candidate

    # Trim surrounding prose when model wraps JSON object in brief text
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return text[start : end + 1]
    raise ValueError("LLM response did not contain a JSON object.")


def parse_and_validate_json(
    raw_text: str,
    schema: type[BaseModel] | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract JSON payload cleanly and optionally validate against Pydantic model or keys."""
    clean_json = strip_json_fences(raw_text)
    parsed = json.loads(clean_json)
    if not isinstance(parsed, dict):
        raise ValueError("LLM JSON completion must decode to a top-level JSON object.")

    if isinstance(schema, type) and issubclass(schema, BaseModel):
        validated = schema.model_validate(parsed)
        return dict(validated.model_dump())

    if isinstance(schema, dict):
        required = schema.get("required")
        if isinstance(required, (list, tuple, set)):
            missing = [str(k) for k in required if str(k) not in parsed]
            if missing:
                raise ValueError(f"LLM JSON response missing required fields: {', '.join(missing)}")
    return parsed


def estimate_mixed_tokens(text: str) -> int:
    """
    Lightweight offline token estimator calibrated for mixed CJK + English prose.

    Heuristic: ~1.5 tokens per CJK ideograph and ~0.28 tokens per non-CJK character
    (roughly 3.6 chars/token), requiring zero heavy tokenizer dependencies.
    """
    clean = str(text or "")
    if not clean:
        return 0
    cjk_count = len(_CJK_CHAR_RE.findall(clean))
    other_count = max(0, len(clean) - cjk_count)
    est = int(round(cjk_count * 1.5 + other_count * 0.28))
    return max(1, est)


class BaseLLMClient(ABC):
    """Unified asynchronous LLM gateway interface across cloud & reserved local adapters."""

    @abstractmethod
    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[BaseModel] | dict[str, Any] | None = None,
    ) -> LLMJsonResponse:
        """Execute a structured JSON completion with validation & retry resilience."""

    @abstractmethod
    async def health_check(self) -> LLMHealthResult:
        """Probe model endpoint connectivity and return latency + sanitized status."""

    def estimate_tokens(self, text: str) -> int:
        """Estimate token footprint offline for mixed Chinese/English prompts."""
        return estimate_mixed_tokens(text)
