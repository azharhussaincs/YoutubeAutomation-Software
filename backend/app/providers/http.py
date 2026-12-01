"""Shared HTTP plumbing for HTTP-based adapters (local servers and cloud APIs)."""

from __future__ import annotations

import json
import re
import time
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from app.providers.base import AdapterContext, HealthResult, ProviderError

# Tests inject an httpx.MockTransport here; production uses the default network transport.
TRANSPORT_OVERRIDE: httpx.AsyncBaseTransport | None = None


def make_client(ctx: AdapterContext, *, default_base: str = "", auth_header: str = "Authorization",
                auth_prefix: str = "Bearer ") -> httpx.AsyncClient:
    base = (ctx.base_url or default_base).rstrip("/")
    if not base:
        raise ProviderError("No endpoint (base_url) configured", retryable=False, kind="configuration")
    headers = {"User-Agent": "studio-provider/1"}
    if ctx.secret is not None:
        headers[auth_header] = f"{auth_prefix}{ctx.secret.get_secret_value()}"
    headers |= {k: str(v) for k, v in ctx.provider_config.get("headers", {}).items()
                if k.lower() not in ("authorization", "x-api-key")}
    return httpx.AsyncClient(base_url=base, headers=headers, transport=TRANSPORT_OVERRIDE,
                             timeout=httpx.Timeout(ctx.timeout_s, connect=10.0))


def raise_for(resp: httpx.Response, what: str) -> None:
    if resp.status_code < 400:
        return
    body = resp.text[:400]
    code = resp.status_code
    if code in (401, 403):
        raise ProviderError(f"{what}: authentication failed ({code})", retryable=False, kind="auth")
    if code == 404:
        raise ProviderError(f"{what}: not found ({code}) {body}", retryable=False, kind="configuration")
    if code == 429:
        raise ProviderError(f"{what}: rate limited", retryable=True, kind="rate_limited")
    if code >= 500:
        raise ProviderError(f"{what}: server error {code} {body}", retryable=True, kind="unavailable")
    raise ProviderError(f"{what}: request rejected ({code}) {body}", retryable=False, kind="error")


def wrap_transport_error(exc: Exception, what: str) -> ProviderError:
    if isinstance(exc, httpx.TimeoutException):
        return ProviderError(f"{what}: timed out", retryable=True, kind="unavailable")
    return ProviderError(f"{what}: cannot connect ({type(exc).__name__})", retryable=True, kind="unavailable")


def health_from_exception(exc: Exception) -> HealthResult:
    if isinstance(exc, ProviderError):
        status = {"auth": "auth_error", "rate_limited": "rate_limited", "configuration": "configuration_error",
                  "unavailable": "offline"}.get(exc.kind, "unknown")
        return HealthResult(status, str(exc)[:300])
    if isinstance(exc, httpx.HTTPError):
        return HealthResult("offline", f"cannot connect: {type(exc).__name__}")
    return HealthResult("unknown", str(exc)[:300])


class Timer:
    def __enter__(self) -> Timer:
        self.t0 = time.monotonic()
        return self

    def __exit__(self, *a: Any) -> None:
        self.ms = round((time.monotonic() - self.t0) * 1000, 1)


# ---------------------------------------------------------------- structured output helpers


def inline_schema(model: type[BaseModel]) -> dict[str, Any]:
    """JSON schema with $refs inlined (many local runtimes do not resolve $defs)."""
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})

    def resolve(node: Any) -> Any:
        """Inline $refs and drop pydantic's cosmetic `title` annotations.

        Keys of a `properties` mapping are field names, not annotations: a field literally called
        `title` must survive, or grammar-constrained decoders (Ollama, llama.cpp) can never produce a
        field that `required` demands.
        """
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].split("/")[-1]])
            return {k: ({name: resolve(sub) for name, sub in v.items()} if k == "properties" and isinstance(v, dict)
                        else resolve(v))
                    for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [resolve(x) for x in node]
        return node

    return resolve(schema)


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def extract_json(text: str) -> Any:
    t = _FENCE.sub("", text.strip()).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        start, end = t.find("{"), t.rfind("}")
        if start >= 0 and end > start:
            return json.loads(t[start : end + 1])
        raise


def validate_output(text: str, schema: type[BaseModel]) -> BaseModel:
    try:
        return schema.model_validate(extract_json(text))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise ProviderError(f"Model output did not match the schema: {str(exc)[:300]}", retryable=True,
                            kind="invalid_output") from exc


def json_instruction(schema: dict[str, Any]) -> str:
    return ("\n\nRespond with a single JSON object only (no prose, no code fences) that validates against "
            f"this JSON schema:\n{json.dumps(schema, ensure_ascii=False)}")
