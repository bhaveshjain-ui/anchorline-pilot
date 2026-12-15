"""Thin LLM clients (Gemini default, Claude optional): JSON (structured output) calls, cost tracking,
validate-or-retry-once. Both expose json_call(model, system, user, schema, max_tokens, effort) -> LLMResult."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Optional, Type, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings, get_settings
from app.models import CostLedger, RunLog

log = logging.getLogger(__name__)
M = TypeVar("M", bound=BaseModel)

# USD per 1M tokens (input, output). Thinking tokens are billed as output.
PRICES: dict[str, tuple[float, float]] = {
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-opus-5-5": (4.00, 20.00),
    # Gemini (ai.google.dev pricing, Dec 2026; <=200k-token prompts). Thinking tokens billed as output.
    "gemini-3.5-flash-lite": (0.30, 2.50),
    "gemini-3.1-pro-preview": (2.00, 12.00),
    "gemini-3.5-flash": (1.50, 9.00),
    "gemini-3.6-flash": (0.75, 3.75),   # introductory rate until 31 Dec 2026
    "gemini-3.7-flash": (0.75, 3.75),   # introductory rate until 31 Dec 2026
}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
FALLBACK_MODELS = {"claude-opus-5-5", "claude-sonnet-5-5"}


@dataclass
class LLMResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    stop_reason: str

    @property
    def usd(self) -> float:
        pin, pout = PRICES.get(self.model, (4.0, 20.0))
        return (self.input_tokens * pin + self.output_tokens * pout) / 1_000_000


class LLMUnavailable(RuntimeError):
    pass


class AnthropicLLM:
    """Real client. Timeouts + SDK retries (max_retries=2); refusal-fallbacks on Opus/Sonnet 5.5."""

    def __init__(self, settings: Optional[Settings] = None, client: Any = None):
        self.settings = settings or get_settings()
        if client is None:
            if not self.settings.ANTHROPIC_API_KEY:
                raise LLMUnavailable("ANTHROPIC_API_KEY is not set")
            import anthropic
            client = anthropic.Anthropic(api_key=self.settings.ANTHROPIC_API_KEY, timeout=90.0, max_retries=2)
        self.client = client

    def json_call(self, *, model: str, system: str, user: str, schema: dict, max_tokens: int = 4000,
                  effort: str = "medium") -> LLMResult:
        kw: dict[str, Any] = dict(
            model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": user}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
        if model in FALLBACK_MODELS:
            resp = self.client.beta.messages.create(betas=[FALLBACK_BETA], extra_body={"fallbacks": "default"}, **kw)
        else:
            resp = self.client.messages.create(**kw)
        text = next((b.text for b in resp.content if getattr(b, "type", "") == "text"), "")
        u = resp.usage
        return LLMResult(text=text, model=getattr(resp, "model", model) or model,
                         input_tokens=int(getattr(u, "input_tokens", 0) or 0)
                         + int(getattr(u, "cache_read_input_tokens", 0) or 0)
                         + int(getattr(u, "cache_creation_input_tokens", 0) or 0),
                         output_tokens=int(getattr(u, "output_tokens", 0) or 0),
                         stop_reason=str(getattr(resp, "stop_reason", "")))


GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
GEMINI_BLOCKED = {"SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION", "IMAGE_SAFETY"}


def _gemini_schema(schema: Any) -> Any:
    """Gemini's responseSchema is an OpenAPI subset: drop keys it does not accept."""
    if isinstance(schema, dict):
        return {k: _gemini_schema(v) for k, v in schema.items() if k != "additionalProperties"}
    if isinstance(schema, list):
        return [_gemini_schema(v) for v in schema]
    return schema


class GeminiLLM:
    """Gemini REST client (httpx). 60 s timeout, retries on 5xx/timeouts, and automatic switch to the next
    API key when a key is rejected (401/403) or rate-limited (429)."""

    def __init__(self, settings: Optional[Settings] = None, http: Any = None, sleep: Any = None):
        import httpx
        self.settings = settings or get_settings()
        self.keys = [k for k in (self.settings.GEMINI_API_KEY, self.settings.GEMINI_API_KEY_2,
                                 self.settings.GEMINI_API_KEY_3) if k]
        if not self.keys:
            raise LLMUnavailable("GEMINI_API_KEY is not set")
        self.http = http or httpx.Client(timeout=60.0)
        self.sleep = sleep
        self._key = 0

    def _post(self, model: str, body: dict) -> dict:
        from app.retry import call_with_retries, default_is_retryable, http_status
        multi = len(self.keys) > 1
        # with spare keys, a 429 switches key at once instead of waiting on the same one
        retryable = (lambda e: http_status(e) != 429 and default_is_retryable(e)) if multi else default_is_retryable
        last: Exception = LLMUnavailable("no key worked")
        for _ in range(len(self.keys)):
            key = self.keys[self._key]

            def go() -> Any:
                r = self.http.post(GEMINI_URL.format(model=model), json=body, headers={"x-goog-api-key": key})
                r.raise_for_status()
                return r.json()
            try:
                kw = {"sleep": self.sleep} if self.sleep else {}
                return call_with_retries(go, what=f"gemini {model}", attempts=3, is_retryable=retryable, **kw)
            except Exception as e:  # noqa: BLE001
                last = e
                status = http_status(getattr(e, "cause", e))
                if status in (400, 401, 403, 429) and multi and (status != 400 or "API key" in str(getattr(e, "cause", e))):
                    log.warning("Gemini key #%d failed (%s); switching key", self._key + 1, status)
                    self._key = (self._key + 1) % len(self.keys)
                    continue
                raise
        raise last

    def json_call(self, *, model: str, system: str, user: str, schema: dict, max_tokens: int = 4000,
                  effort: str = "medium") -> LLMResult:
        gen: dict[str, Any] = {"responseMimeType": "application/json", "responseSchema": _gemini_schema(schema),
                               "maxOutputTokens": max(max_tokens, 8192)}
        if model.startswith("gemini-3"):
            gen["thinkingConfig"] = {"thinkingLevel": "low" if effort == "low" else "high"}
        body = {"systemInstruction": {"parts": [{"text": system}]},
                "contents": [{"role": "user", "parts": [{"text": user}]}], "generationConfig": gen}
        data = self._post(model, body)
        cands = data.get("candidates") or []
        c0 = cands[0] if cands else {}
        parts = (c0.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        finish = str(c0.get("finishReason", "") or (data.get("promptFeedback") or {}).get("blockReason", ""))
        u = data.get("usageMetadata") or {}
        return LLMResult(text=text, model=model, input_tokens=int(u.get("promptTokenCount", 0) or 0),
                         output_tokens=int(u.get("candidatesTokenCount", 0) or 0) + int(u.get("thoughtsTokenCount", 0) or 0),
                         stop_reason="refusal" if (finish in GEMINI_BLOCKED or not cands) else finish.lower())


def make_llm(settings: Optional[Settings] = None) -> Any:
    s = settings or get_settings()
    return AnthropicLLM(s) if s.LLM_PROVIDER.lower() == "anthropic" else GeminiLLM(s)


def llm_configured(settings: Optional[Settings] = None) -> bool:
    s = settings or get_settings()
    if s.LLM_PROVIDER.lower() == "anthropic":
        return bool(s.ANTHROPIC_API_KEY)
    return bool(s.GEMINI_API_KEY or s.GEMINI_API_KEY_2 or s.GEMINI_API_KEY_3)


def record_cost(session: Session, r: LLMResult, description: str, now: Optional[datetime] = None) -> None:
    now = now or datetime.now(timezone.utc)
    session.add(CostLedger(date=now.date(), category="llm", description=f"{r.model}: {description}"[:500],
                           input_tokens=r.input_tokens, output_tokens=r.output_tokens, usd=round(r.usd, 6)))
    session.flush()


def llm_spend_today(session: Session, now: Optional[datetime] = None) -> float:
    d = (now or datetime.now(timezone.utc)).date()
    return float(session.scalar(select(func.coalesce(func.sum(CostLedger.usd), 0))
                                .where(CostLedger.date == d, CostLedger.category == "llm")) or 0)


def call_validated(session: Session, llm: Any, model_cls: Type[M], *, model: str, system: str, user: str,
                   schema: dict, description: str, max_tokens: int = 4000, effort: str = "medium",
                   now: Optional[datetime] = None) -> Optional[M]:
    """Call, record cost, validate. Broken answer -> one more try -> None (caller skips safely)."""
    last_err = ""
    for attempt in (1, 2):
        try:
            r = llm.json_call(model=model, system=system, user=user, schema=schema, max_tokens=max_tokens,
                              effort=effort)
        except Exception as e:  # noqa: BLE001 - API down / timeout: skip safely
            last_err = f"{type(e).__name__}: {e}"
            continue
        record_cost(session, r, f"{description} (try {attempt})", now)
        if r.stop_reason == "refusal":
            last_err = "model refused"
            continue
        try:
            return model_cls.model_validate(json.loads(r.text))
        except (ValueError, ValidationError) as e:
            last_err = f"invalid JSON/schema: {str(e)[:300]}"
    session.add(RunLog(job="analysis.llm", status="error", message=f"{description}: skipped after 2 tries: {last_err}"))
    session.flush()
    return None
