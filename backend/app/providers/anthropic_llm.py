"""Anthropic Claude adapter (cloud LLM). One provider among many - nothing depends on it.

The model id comes from the model registry; this file contains no model names.
"""

from __future__ import annotations

import time
from typing import Any

import anthropic

from app.providers.base import (
    Capabilities,
    DiscoveredModel,
    HealthResult,
    LLMProvider,
    ProviderError,
    StructuredRequest,
    StructuredResult,
    T,
    TextRequest,
    TextResult,
)


def _map_error(exc: Exception) -> ProviderError:
    if isinstance(exc, anthropic.RateLimitError):
        return ProviderError(f"Anthropic rate limited: {exc}", retryable=True, kind="rate_limited")
    if isinstance(exc, anthropic.AuthenticationError | anthropic.PermissionDeniedError):
        return ProviderError(f"Anthropic auth error: {exc}", retryable=False, kind="auth")
    if isinstance(exc, anthropic.NotFoundError):
        return ProviderError(f"Anthropic model not found: {exc}", retryable=False, kind="configuration")
    if isinstance(exc, anthropic.BadRequestError):
        return ProviderError(f"Anthropic rejected request: {exc}", retryable=False, kind="error")
    if isinstance(exc, anthropic.APIStatusError):
        return ProviderError(f"Anthropic API error {exc.status_code}: {exc}", retryable=True, kind="unavailable")
    if isinstance(exc, anthropic.APIConnectionError):
        return ProviderError(f"Anthropic connection error: {exc}", retryable=True, kind="unavailable")
    return ProviderError(str(exc))


class AnthropicLLM(LLMProvider):
    adapter = "anthropic"
    version = 1

    def __init__(self, ctx=None):  # type: ignore[no-untyped-def]
        super().__init__(ctx)
        if self.ctx.secret is None:
            raise ProviderError("Anthropic API key is not configured", retryable=False, kind="configuration")
        if not self.ctx.model_name:
            raise ProviderError("No Anthropic model selected", retryable=False, kind="configuration")
        kwargs: dict[str, Any] = {"api_key": self.ctx.secret.get_secret_value(), "timeout": self.ctx.timeout_s}
        if self.ctx.base_url:
            kwargs["base_url"] = self.ctx.base_url
        self._client = anthropic.AsyncAnthropic(**kwargs)

    def capabilities(self) -> Capabilities:
        return Capabilities(structured_output=True, notes="Claude via the Anthropic API")

    def _common(self) -> dict[str, Any]:
        # Server-side refusal fallback is opt-in per model config (on by default for current models).
        cfg = self.ctx.model_config
        out: dict[str, Any] = {"thinking": cfg.get("thinking", {"type": "adaptive"})}
        if cfg.get("server_fallbacks", True):
            out |= {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}
        if cfg.get("effort"):
            out["output_config"] = {"effort": cfg["effort"]}
        return out

    def _check(self, response: Any) -> None:
        if response.stop_reason == "refusal":
            raise ProviderError("The model declined this request", retryable=False, kind="refused")
        if response.stop_reason == "max_tokens":
            raise ProviderError("Output exceeded max_tokens", retryable=False, kind="invalid_output")
        self._last_model_version = getattr(response, "model", None)

    async def generate_structured(self, request: StructuredRequest[T]) -> StructuredResult[T]:
        try:
            response = await self._client.beta.messages.parse(
                model=self.model, max_tokens=request.max_tokens, system=request.system,
                messages=[{"role": "user", "content": request.prompt}], output_format=request.schema,
                **self._common(),
            )
        except anthropic.AnthropicError as exc:
            raise _map_error(exc) from exc
        self._check(response)
        parsed = response.parsed_output
        if parsed is None:
            raise ProviderError("No structured output returned", retryable=True, kind="invalid_output")
        return StructuredResult(output=parsed, input_tokens=response.usage.input_tokens,
                                output_tokens=response.usage.output_tokens)

    async def generate(self, request: TextRequest) -> TextResult:
        try:
            response = await self._client.beta.messages.create(
                model=self.model, max_tokens=request.max_tokens, system=request.system or anthropic.omit,
                messages=[{"role": "user", "content": request.prompt}], **self._common(),
            )
        except anthropic.AnthropicError as exc:
            raise _map_error(exc) from exc
        self._check(response)
        text = "".join(b.text for b in response.content if getattr(b, "type", "") == "text")
        return TextResult(text, response.usage.input_tokens, response.usage.output_tokens)

    async def health_check(self) -> HealthResult:
        t0 = time.monotonic()
        try:
            info = await self._client.models.retrieve(self.model) if self.model else None
        except anthropic.AnthropicError as exc:
            err = _map_error(exc)
            status = {"auth": "auth_error", "rate_limited": "rate_limited", "configuration": "configuration_error",
                      "unavailable": "offline"}.get(err.kind, "unknown")
            return HealthResult(status, str(err)[:300])
        return HealthResult("online", f"model {getattr(info, 'id', self.model)} available",
                            round((time.monotonic() - t0) * 1000, 1))

    async def discover_models(self) -> list[DiscoveredModel]:
        out = []
        try:
            async for m in self._client.models.list(limit=100):
                out.append(DiscoveredModel(m.id, "llm", getattr(m, "display_name", m.id),
                                           getattr(m, "max_input_tokens", None)))
        except anthropic.AnthropicError as exc:
            raise _map_error(exc) from exc
        return out
