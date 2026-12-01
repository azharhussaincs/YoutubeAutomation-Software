"""OpenAI-compatible adapters.

One protocol, many backends: OpenAI's cloud API, and local/self-hosted servers
that implement it - vLLM, llama.cpp `llama-server`, LocalAI, LM Studio,
Kokoro-FastAPI / openedai-speech (TTS), faster-whisper servers (transcription),
and others. Only the base URL, optional key and model name differ - all of which
come from the registry.

Provider config keys (all optional):
  structured_mode: "json_schema" | "json_object" | "prompt"   (default json_schema)
  headers: {extra request headers}
  model_capability_hints: {"model-name": "tts", ...}  (used by discovery)
"""

from __future__ import annotations

import base64
import uuid
from pathlib import Path
from typing import Any

import httpx

from app.providers.base import (
    CAPABILITY_BASES,
    Capabilities,
    DiscoveredModel,
    EmbeddingProvider,
    EmbeddingResult,
    GeneratedMedia,
    HealthResult,
    ImageProvider,
    ImageRequest,
    LLMProvider,
    Provider,
    ProviderError,
    SpeechResult,
    StructuredRequest,
    StructuredResult,
    T,
    TextRequest,
    TextResult,
    TranscriptionProvider,
    TranscriptionRequest,
    TranscriptionResult,
    TTSProvider,
    TTSRequest,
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


def guess_capability(name: str, hints: dict[str, str] | None = None) -> str:
    if hints and name in hints:
        return hints[name]
    n = name.lower()
    if "embed" in n:
        return "embedding"
    if "whisper" in n or "transcri" in n:
        return "transcription"
    if "tts" in n or "kokoro" in n or "speech" in n:
        return "tts"
    if any(k in n for k in ("dall-e", "gpt-image", "stable-diffusion", "sdxl", "flux")):
        return "image"
    return "llm"


class _OpenAICompatMixin(Provider):
    adapter = "openai_compatible"
    version = 1

    def _client(self) -> httpx.AsyncClient:
        return make_client(self.ctx)

    async def _post(self, path: str, what: str, **kw: Any) -> httpx.Response:
        async with self._client() as c:
            try:
                resp = await c.post(path, **kw)
            except httpx.HTTPError as exc:
                raise wrap_transport_error(exc, what) from exc
        raise_for(resp, what)
        return resp

    async def _models(self) -> list[dict[str, Any]]:
        async with self._client() as c:
            try:
                resp = await c.get("/models")
            except httpx.HTTPError as exc:
                raise wrap_transport_error(exc, "list models") from exc
        raise_for(resp, "list models")
        return resp.json().get("data", [])

    async def health_check(self) -> HealthResult:
        try:
            with Timer() as t:
                models = await self._models()
        except Exception as exc:  # noqa: BLE001
            return health_from_exception(exc)
        ids = {m.get("id") for m in models}
        if self.model and ids and self.model not in ids:
            return HealthResult("configuration_error", f"server is up but does not serve '{self.model}'", t.ms)
        return HealthResult("online", f"{len(ids)} model(s) served", t.ms)

    async def discover_models(self) -> list[DiscoveredModel]:
        hints = self.ctx.provider_config.get("model_capability_hints", {})
        out = []
        for m in await self._models():
            if not m.get("id"):
                continue
            # Servers may declare a capability (Studio's local audio server does); hints win, then guessing.
            cap = hints.get(m["id"]) or (m.get("capability") if m.get("capability") in CAPABILITY_BASES else None) \
                or guess_capability(m["id"], hints)
            langs = [x for x in (m.get("languages") or []) if x != "*"]
            config: dict[str, Any] = {}
            if cap == "tts" and (voices := await self._voices()):
                config = {"voices": voices}
            out.append(DiscoveredModel(m["id"], cap, m["id"], languages=langs, config=config,
                                       details={k: v for k, v in m.items() if k in ("owned_by", "max_model_len",
                                                                                   "license")}))
        return out

    async def _voices(self) -> list[dict[str, str]]:
        """Voices from servers that list them (/audio/voices: Kokoro-FastAPI, Studio audio server)."""
        async with self._client() as c:
            try:
                resp = await c.get("/audio/voices")
            except httpx.HTTPError:
                return []
        if resp.status_code != 200:
            return []
        data = resp.json()
        items = data.get("voices", data if isinstance(data, list) else [])
        return [v if isinstance(v, dict) else {"id": str(v), "name": str(v)} for v in items]


class OpenAICompatLLM(_OpenAICompatMixin, LLMProvider):
    def capabilities(self) -> Capabilities:
        return Capabilities(structured_output=True, notes="OpenAI-compatible chat completions")

    def _body(self, system: str, prompt: str, max_tokens: int, temperature: float | None, seed: int | None,
              extra: dict[str, Any]) -> dict[str, Any]:
        messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
        body: dict[str, Any] = {"model": self.model, "messages": messages, "max_tokens": max_tokens}
        if temperature is not None:
            body["temperature"] = temperature
        if seed is not None:
            body["seed"] = seed
        return body | self.ctx.model_config.get("params", {}) | extra

    async def _chat(self, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        data = (await self._post("/chat/completions", "chat completion", json=body)).json()
        try:
            choice = data["choices"][0]
            text = choice["message"].get("content") or ""
        except (KeyError, IndexError, TypeError) as exc:
            raise ProviderError("Malformed chat completion response", kind="invalid_output") from exc
        if choice.get("finish_reason") == "length":
            raise ProviderError("Output exceeded max_tokens", retryable=False, kind="invalid_output")
        self._last_model_version = data.get("model") or data.get("system_fingerprint")
        return text, data.get("usage") or {}

    async def generate(self, request: TextRequest) -> TextResult:
        text, usage = await self._chat(self._body(request.system, request.prompt, request.max_tokens,
                                                  request.temperature, request.seed, request.extra))
        return TextResult(text, usage.get("prompt_tokens"), usage.get("completion_tokens"))

    async def generate_structured(self, request: StructuredRequest[T]) -> StructuredResult[T]:
        schema = inline_schema(request.schema)
        mode = self.ctx.provider_config.get("structured_mode", "json_schema")
        prompt = request.prompt + json_instruction(schema)
        body = self._body(request.system, prompt, request.max_tokens, request.temperature, request.seed,
                          request.extra)
        if mode == "json_schema":
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": request.schema.__name__, "schema": schema}}
        elif mode == "json_object":
            body["response_format"] = {"type": "json_object"}
        text, usage = await self._chat(body)
        try:
            out = validate_output(text, request.schema)
        except ProviderError as first:
            # One repair round: show the model its own output and the validation error.
            body["messages"] += [{"role": "assistant", "content": text},
                                 {"role": "user", "content": f"That JSON was invalid: {first}. Return corrected JSON only."}]
            text, usage2 = await self._chat(body)
            out = validate_output(text, request.schema)
            usage = {k: (usage.get(k) or 0) + (usage2.get(k) or 0) for k in ("prompt_tokens", "completion_tokens")}
        return StructuredResult(out, usage.get("prompt_tokens"), usage.get("completion_tokens"))  # type: ignore[arg-type]


class OpenAICompatImage(_OpenAICompatMixin, ImageProvider):
    def capabilities(self) -> Capabilities:
        return Capabilities(aspect_ratios=["*"], notes="OpenAI-compatible /images/generations")

    async def generate(self, request: ImageRequest, out_dir: Path) -> GeneratedMedia:
        size = request.extra.get("size") or self.ctx.model_config.get("size") or f"{request.width}x{request.height}"
        prompt = request.prompt + (f"\nAvoid: {request.negative_prompt}" if request.negative_prompt else "")
        body = {"model": self.model, "prompt": prompt, "n": 1, "size": size, "response_format": "b64_json"}
        body |= self.ctx.model_config.get("params", {}) | {k: v for k, v in request.extra.items() if k != "size"}
        data = (await self._post("/images/generations", "image generation", json=body)).json()
        item = (data.get("data") or [{}])[0]
        out = out_dir / f"img_{uuid.uuid4().hex}.png"
        if item.get("b64_json"):
            out.write_bytes(base64.b64decode(item["b64_json"]))
        elif item.get("url"):
            async with self._client() as c:
                r = await c.get(item["url"])
            raise_for(r, "image download")
            out.write_bytes(r.content)
        else:
            raise ProviderError("Image response contained no image", kind="invalid_output")
        return GeneratedMedia(out, "image/png", self.name, self.model, request.seed,
                              meta={"revised_prompt": item.get("revised_prompt")})


class OpenAICompatTTS(_OpenAICompatMixin, TTSProvider):
    def _voice_list(self) -> list[dict[str, str]]:
        return [v if isinstance(v, dict) else {"id": str(v), "name": str(v)}
                for v in self.ctx.model_config.get("voices", [])]

    def capabilities(self) -> Capabilities:
        voices = self._voice_list()
        langs = sorted({v["language"] for v in voices if v.get("language")})
        return Capabilities(voices=[{"id": v["id"], "name": v.get("name", v["id"]), "gender": v.get("gender", ""),
                                     "language": v.get("language", "")} for v in voices],
                            languages=langs, notes="OpenAI-compatible /audio/speech")

    def pick_voice(self, requested: str | None, language: str) -> str:
        """The requested voice, validated against its language when the server says which one it speaks."""
        lang = language.split("-")[0].lower()
        voices = {v["id"]: v for v in self._voice_list()}
        if requested:
            v = voices.get(requested)
            if voices and v is None:
                raise ProviderError(f"Voice '{requested}' is not offered by {self.model}", retryable=False,
                                    kind="configuration")
            if v and v.get("language") and v["language"] != lang:
                raise ProviderError(f"Voice '{requested}' speaks '{v['language']}', not '{lang}'", retryable=False,
                                    kind="configuration")
            return requested
        same_lang = [v["id"] for v in voices.values() if v.get("language") == lang]
        default = self.ctx.model_config.get("default_voice")
        if default and (not voices or voices.get(default, {}).get("language") in (None, "", lang)):
            return default
        if same_lang:
            return same_lang[0]
        if voices and any(v.get("language") for v in voices.values()):
            raise ProviderError(f"{self.model} has no voice for language '{lang}'", retryable=False,
                                kind="configuration")
        return default or "alloy"

    async def synthesize(self, request: TTSRequest, out_dir: Path) -> SpeechResult:
        voice = self.pick_voice(request.voice_id, request.language)
        body: dict[str, Any] = {"model": self.model, "input": request.text, "voice": voice,
                                "response_format": "wav", "speed": request.speed}
        # Only servers that declare per-voice languages are known to accept a `language` field.
        if self.ctx.model_config.get("send_language", any(v.get("language") for v in self._voice_list())):
            body["language"] = request.language
        if request.delivery and self.ctx.model_config.get("supports_instructions"):
            body["instructions"] = request.delivery
        body |= self.ctx.model_config.get("params", {}) | request.extra
        resp = await self._post("/audio/speech", "speech synthesis", json=body)
        out = out_dir / f"tts_{uuid.uuid4().hex}.wav"
        out.write_bytes(resp.content)
        return SpeechResult(GeneratedMedia(out, "audio/wav", self.name, self.model, meta={"voice_id": voice}))


class OpenAICompatEmbedding(_OpenAICompatMixin, EmbeddingProvider):
    async def embed(self, texts: list[str]) -> EmbeddingResult:
        data = (await self._post("/embeddings", "embeddings", json={"model": self.model, "input": texts})).json()
        vectors = [d["embedding"] for d in sorted(data.get("data", []), key=lambda d: d.get("index", 0))]
        return EmbeddingResult(vectors, len(vectors[0]) if vectors else 0)


class OpenAICompatTranscription(_OpenAICompatMixin, TranscriptionProvider):
    async def transcribe(self, request: TranscriptionRequest) -> TranscriptionResult:
        form: dict[str, Any] = {"model": self.model, "response_format": "verbose_json"}
        if request.language:
            form["language"] = request.language
        if request.word_timestamps:
            form["timestamp_granularities[]"] = "word"
        with request.audio.open("rb") as f:
            resp = await self._post("/audio/transcriptions", "transcription",
                                    data=form, files={"file": (request.audio.name, f, "application/octet-stream")})
        d = resp.json()
        return TranscriptionResult(d.get("text", ""), d.get("language"), d.get("segments", []), d.get("words", []))
