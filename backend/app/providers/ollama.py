"""Native Ollama adapters (local runtime). Default endpoint http://localhost:11434.

Uses /api/chat with JSON-schema constrained `format` for structured output,
/api/embed for embeddings, /api/tags for discovery and model digests (the
digest is recorded as the model version for reproducibility).
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.providers.base import (
    Capabilities,
    DiscoveredModel,
    EmbeddingProvider,
    EmbeddingResult,
    HealthResult,
    LLMProvider,
    Provider,
    ProviderError,
    StructuredRequest,
    StructuredResult,
    T,
    TextRequest,
    TextResult,
)
from app.providers.http import (
    Timer,
    health_from_exception,
    inline_schema,
    json_instruction,
    make_client,
    raise_for,
    validate_output,
    wrap_transport_error,
)

DEFAULT_URL = "http://localhost:11434"
# Ollama's own default context is small (4096 in 0.30+). When a model's context window is known we
# request up to this many tokens; raise or lower it per model with config.num_ctx / config.max_num_ctx
# (memory for the KV cache grows linearly with it).
DEFAULT_MAX_NUM_CTX = 16384


class _OllamaMixin(Provider):
    adapter = "ollama"
    version = 1

    def _client(self) -> httpx.AsyncClient:
        return make_client(self.ctx, default_base=DEFAULT_URL)

    async def _call(self, method: str, path: str, what: str, **kw: Any) -> dict[str, Any]:
        async with self._client() as c:
            try:
                resp = await c.request(method, path, **kw)
            except httpx.HTTPError as exc:
                raise wrap_transport_error(exc, what) from exc
        if resp.status_code == 404 and "not found" in resp.text:
            raise ProviderError(f"Ollama model '{self.model}' is not installed (ollama pull {self.model})",
                                retryable=False, kind="configuration")
        raise_for(resp, what)
        return resp.json()

    async def _tags(self) -> list[dict[str, Any]]:
        return (await self._call("GET", "/api/tags", "list models")).get("models", [])

    async def _digest(self) -> str | None:
        if getattr(self, "_digest_cache", None) is None:
            for m in await self._tags():
                if m.get("name") == self.model or m.get("model") == self.model:
                    self._digest_cache = m.get("digest", "")[:16]
                    break
        return getattr(self, "_digest_cache", None)

    async def health_check(self) -> HealthResult:
        try:
            with Timer() as t:
                version = (await self._call("GET", "/api/version", "version")).get("version")
                names = {m.get("name") for m in await self._tags()}
        except Exception as exc:  # noqa: BLE001
            return health_from_exception(exc)
        if self.model and self.model not in names and f"{self.model}:latest" not in names:
            return HealthResult("configuration_error", f"Ollama {version} is up but '{self.model}' is not installed",
                                t.ms, version)
        return HealthResult("online", f"Ollama {version}, {len(names)} model(s) installed", t.ms, version)

    async def _context_length(self, name: str) -> int | None:
        try:
            info = (await self._call("POST", "/api/show", "show model", json={"model": name})).get("model_info") or {}
        except ProviderError:
            return None
        return next((int(v) for k, v in info.items() if k.endswith(".context_length") and isinstance(v, int)), None)

    async def discover_models(self) -> list[DiscoveredModel]:
        out = []
        for m in await self._tags():
            d = m.get("details", {}) or {}
            fam = " ".join([d.get("family", "")] + list(d.get("families") or [])).lower()
            cap = "embedding" if ("bert" in fam or "embed" in m["name"]) else "llm"
            out.append(DiscoveredModel(m["name"], cap, m["name"], context_window=await self._context_length(m["name"]),
                                       details={
                "parameter_size": d.get("parameter_size"), "quantization": d.get("quantization_level"),
                "size_bytes": m.get("size"), "digest": m.get("digest", "")[:16]}))
        return out


class OllamaLLM(_OllamaMixin, LLMProvider):
    def capabilities(self) -> Capabilities:
        return Capabilities(structured_output=True, notes="Local model via Ollama")

    def num_ctx(self) -> int | None:
        """Context size to request: explicit config.num_ctx, else the model's window capped by max_num_ctx."""
        cfg = self.ctx.model_config
        if cfg.get("num_ctx"):
            return int(cfg["num_ctx"])
        window = cfg.get("_context_window")
        return min(int(window), int(cfg.get("max_num_ctx", DEFAULT_MAX_NUM_CTX))) if window else None

    def _options(self, temperature: float | None, seed: int | None, max_tokens: int,
                 extra: dict[str, Any]) -> dict[str, Any]:
        num_ctx = self.num_ctx()
        opts: dict[str, Any] = {"num_predict": min(max_tokens, num_ctx) if num_ctx else max_tokens}
        if temperature is not None:
            opts["temperature"] = temperature
        if seed is not None:
            opts["seed"] = seed
        if num_ctx:
            opts["num_ctx"] = num_ctx
        return opts | self.ctx.model_config.get("options", {}) | extra.get("options", {})

    async def _chat(self, messages: list[dict[str, Any]], options: dict[str, Any],
                    fmt: Any = None) -> tuple[str, dict[str, Any]]:
        body: dict[str, Any] = {"model": self.model, "messages": messages, "stream": True, "options": options}
        if fmt is not None:
            body["format"] = fmt
        if "keep_alive" in self.ctx.model_config:
            body["keep_alive"] = self.ctx.model_config["keep_alive"]
        data = await self._stream_chat(body)
        if data.get("done_reason") == "length":
            raise ProviderError("Output exceeded num_predict (max tokens)", retryable=False, kind="invalid_output")
        self._last_model_version = await self._digest()
        return data.get("message", {}).get("content", ""), {
            "input_tokens": data.get("prompt_eval_count"), "output_tokens": data.get("eval_count")}

    async def _stream_chat(self, body: dict[str, Any]) -> dict[str, Any]:
        """Stream /api/chat so the read timeout applies between tokens, not to the whole generation.

        CPU inference can take many minutes for one long answer; a non-streamed request would hit the
        HTTP read timeout even while the model is making steady progress. Returns the final chunk with
        the accumulated message content.
        """
        parts: list[str] = []
        final: dict[str, Any] = {}
        async with self._client() as c:
            try:
                async with c.stream("POST", "/api/chat", json=body) as resp:
                    if resp.status_code >= 400:
                        await resp.aread()
                        if resp.status_code == 404 and "not found" in resp.text:
                            raise ProviderError(f"Ollama model '{self.model}' is not installed (ollama pull {self.model})",
                                                retryable=False, kind="configuration")
                        raise_for(resp, "chat")
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        chunk = json.loads(line)
                        if chunk.get("error"):
                            raise ProviderError(f"chat: {chunk['error']}"[:400], retryable=True, kind="unavailable")
                        parts.append((chunk.get("message") or {}).get("content", ""))
                        if chunk.get("done"):
                            final = chunk
            except httpx.HTTPError as exc:
                raise wrap_transport_error(exc, "chat") from exc
        if not final:
            raise ProviderError("chat: stream ended before completion", retryable=True, kind="unavailable")
        final["message"] = {"role": "assistant", "content": "".join(parts)}
        return final

    @staticmethod
    def _messages(system: str, prompt: str) -> list[dict[str, Any]]:
        return ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]

    async def generate(self, request: TextRequest) -> TextResult:
        text, u = await self._chat(self._messages(request.system, request.prompt),
                                   self._options(request.temperature, request.seed, request.max_tokens, request.extra))
        return TextResult(text, u["input_tokens"], u["output_tokens"])

    async def generate_structured(self, request: StructuredRequest[T]) -> StructuredResult[T]:
        schema = inline_schema(request.schema)
        messages = self._messages(request.system, request.prompt + json_instruction(schema))
        temp = request.temperature if request.temperature is not None else self.ctx.model_config.get("temperature", 0.4)
        opts = self._options(temp, request.seed, request.max_tokens, request.extra)
        text, u = await self._chat(messages, opts, fmt=schema)
        try:
            out = validate_output(text, request.schema)
        except ProviderError as first:
            messages += [{"role": "assistant", "content": text},
                         {"role": "user", "content": f"That JSON was invalid: {first}. Return corrected JSON only."}]
            text, u2 = await self._chat(messages, opts, fmt=schema)
            out = validate_output(text, request.schema)
            u = {k: (u[k] or 0) + (u2[k] or 0) for k in u}
        return StructuredResult(out, u["input_tokens"], u["output_tokens"])  # type: ignore[arg-type]


class OllamaEmbedding(_OllamaMixin, EmbeddingProvider):
    async def embed(self, texts: list[str]) -> EmbeddingResult:
        data = await self._call("POST", "/api/embed", "embed", json={"model": self.model, "input": texts})
        vectors = data.get("embeddings", [])
        self._last_model_version = await self._digest()
        return EmbeddingResult(vectors, len(vectors[0]) if vectors else 0)
