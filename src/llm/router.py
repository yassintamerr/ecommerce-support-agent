from __future__ import annotations

import asyncio
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

from src.config import Settings, get_settings

# Reference API pricing ($ per 1M tokens) used to estimate cost-per-task even on free tier (C2)
REFERENCE_PRICING_PER_1M: dict[str, dict[str, float]] = {
    "gemini-3.5-flash-lite": {"input": 0.075, "output": 0.30},
    "gemini-2.5-flash": {"input": 0.15, "output": 0.60},
    "gemini-flash-latest": {"input": 0.15, "output": 0.60},
    "gemini-flash-lite-latest": {"input": 0.075, "output": 0.30},
    "gemini-3.1-flash-lite": {"input": 0.075, "output": 0.30},
    "gemini-3.8-flash": {"input": 0.15, "output": 0.60},
    "openai/gpt-oss-20b": {"input": 0.075, "output": 0.30},
    "openai/gpt-oss-120b": {"input": 0.15, "output": 0.60},
    "qwen/qwen3.8-27b": {"input": 0.10, "output": 0.40},
    "mock-deterministic": {"input": 0.0, "output": 0.0},
}


@dataclass
class LLMResponse:
    text: str
    provider: str
    model: str
    latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    estimated_cost_usd: float
    used_fallback: bool = False
    error: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


class _RateLimiter:
    """Sliding-window requests-per-minute throttle for free-tier API protection."""

    def __init__(self, max_rpm: int) -> None:
        self.max_rpm = max(1, max_rpm)
        self._timestamps: deque[float] = deque()

    def allow(self) -> bool:
        now = time.monotonic()
        while self._timestamps and now - self._timestamps[0] >= 60.0:
            self._timestamps.popleft()
        if len(self._timestamps) >= self.max_rpm:
            return False
        self._timestamps.append(now)
        return True


def estimate_tokens(text: str) -> int:
    """Fast heuristic token estimator (~4 chars/token) used for context budgets & fallback stats."""
    return max(1, len(text) // 4)


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    rates = REFERENCE_PRICING_PER_1M.get(model, {"input": 0.10, "output": 0.30})
    return round(
        (prompt_tokens / 1_000_000) * rates["input"]
        + (completion_tokens / 1_000_000) * rates["output"],
        6,
    )


class LLMRouter:
    """Unified router over Gemini, Groq, and deterministic mock mode (C2, ADR-003)."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._limiters = {
            "gemini": _RateLimiter(self.settings.gemini_max_rpm),
            "groq": _RateLimiter(self.settings.groq_max_rpm),
        }

    def status(self) -> dict[str, Any]:
        return {
            "default_provider": self.settings.llm_provider,
            "fallback_provider": self.settings.fallback_llm_provider,
            "gemini_configured": bool(self.settings.gemini_api_key and "your_" not in self.settings.gemini_api_key),
            "groq_configured": bool(self.settings.groq_api_key and "your_" not in self.settings.groq_api_key),
            "gemini_model": self.settings.gemini_model,
            "groq_model": self.settings.groq_model,
        }

    async def generate(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        provider: str | None = None,
        temperature: float = 0.1,
        max_tokens: int = 400,
    ) -> LLMResponse:
        chosen = (provider or self.settings.llm_provider).lower()
        fallback = self.settings.fallback_llm_provider.lower()

        if chosen == "mock":
            return self._mock_response(system_prompt, user_prompt)

        try:
            return await self._call_with_retry(chosen, system_prompt, user_prompt, temperature, max_tokens)
        except Exception as primary_exc:
            if fallback and fallback != chosen and fallback != "mock":
                try:
                    resp = await self._call_with_retry(fallback, system_prompt, user_prompt, temperature, max_tokens)
                    resp.used_fallback = True
                    resp.metadata["primary_error"] = str(primary_exc)
                    return resp
                except Exception as fallback_exc:
                    return self._mock_response(
                        system_prompt,
                        user_prompt,
                        used_fallback=True,
                        error=f"primary={primary_exc}; fallback={fallback_exc}",
                    )
            return self._mock_response(
                system_prompt,
                user_prompt,
                used_fallback=True,
                error=str(primary_exc),
            )

    async def _call_with_retry(
        self,
        provider: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> LLMResponse:
        limiter = self._limiters.get(provider)
        if limiter and not limiter.allow():
            raise RuntimeError(f"Rate limit reached locally for provider '{provider}'")

        last_exc: Exception | None = None
        for attempt in range(self.settings.llm_max_retries + 1):
            start = time.perf_counter()
            try:
                if provider == "gemini":
                    text, model, p_tok, c_tok = await asyncio.wait_for(
                        asyncio.to_thread(self._call_gemini_sync, system_prompt, user_prompt, temperature, max_tokens),
                        timeout=self.settings.llm_timeout_seconds,
                    )
                elif provider == "groq":
                    text, model, p_tok, c_tok = await asyncio.wait_for(
                        asyncio.to_thread(self._call_groq_sync, system_prompt, user_prompt, temperature, max_tokens),
                        timeout=self.settings.llm_timeout_seconds,
                    )
                else:
                    raise ValueError(f"Unsupported LLM provider: {provider}")

                latency_ms = round((time.perf_counter() - start) * 1000, 2)
                return LLMResponse(
                    text=text,
                    provider=provider,
                    model=model,
                    latency_ms=latency_ms,
                    prompt_tokens=p_tok,
                    completion_tokens=c_tok,
                    estimated_cost_usd=estimate_cost(model, p_tok, c_tok),
                )
            except Exception as exc:
                last_exc = exc
                if attempt < self.settings.llm_max_retries:
                    await asyncio.sleep(0.25 * (2**attempt))

        raise RuntimeError(f"LLM call failed for '{provider}': {last_exc}")

    def _call_gemini_sync(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[str, str, int, int]:
        key = self.settings.gemini_api_key
        if not key or "your_" in key:
            raise RuntimeError("GEMINI_API_KEY is not configured.")

        from google import genai
        from google.genai import types

        client = genai.Client(api_key=key)
        model = self.settings.gemini_model
        resp = client.models.generate_content(
            model=model,
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=system_prompt,
                temperature=temperature,
                max_output_tokens=max_tokens,
            ),
        )
        text = (resp.text or "").strip()
        usage = getattr(resp, "usage_metadata", None)
        p_tok = getattr(usage, "prompt_token_count", None) or estimate_tokens(system_prompt + user_prompt)
        c_tok = getattr(usage, "candidates_token_count", None) or estimate_tokens(text)
        return text, model, int(p_tok), int(c_tok)

    def _call_groq_sync(
        self,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
    ) -> tuple[str, str, int, int]:
        key = self.settings.groq_api_key
        if not key or "your_" in key:
            raise RuntimeError("GROQ_API_KEY is not configured.")

        from groq import Groq

        client = Groq(api_key=key)
        model = self.settings.groq_model
        resp = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_tokens=max_tokens,
        )
        text = (resp.choices[0].message.content or "").strip()
        usage = getattr(resp, "usage", None)
        p_tok = getattr(usage, "prompt_tokens", None) or estimate_tokens(system_prompt + user_prompt)
        c_tok = getattr(usage, "completion_tokens", None) or estimate_tokens(text)
        return text, model, int(p_tok), int(c_tok)

    def _mock_response(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        used_fallback: bool = False,
        error: str | None = None,
    ) -> LLMResponse:
        p_tok = estimate_tokens(system_prompt + user_prompt)
        text = "MOCK_SYNTHESIS"
        return LLMResponse(
            text=text,
            provider="mock",
            model="mock-deterministic",
            latency_ms=1.0,
            prompt_tokens=p_tok,
            completion_tokens=estimate_tokens(text),
            estimated_cost_usd=0.0,
            used_fallback=used_fallback,
            error=error,
        )
