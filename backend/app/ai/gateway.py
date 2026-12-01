"""AI gateway: the only way pipeline code reaches a model.

    ai = await AIGateway.create(session, project_id=..., job_id=...)
    result, gen = await ai.structured("chapter", request, target=("chapter", chapter.id))
    media, gen  = await ai.image(request, out_dir, target=("shot", shot.id))

It resolves the routing chain, enforces offline mode, falls back on availability
errors only, and writes an immutable GenerationRecord in the caller's session (so
it commits atomically with the job's results).
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.envvars import resolve_secret
from app.ai.netguard import is_private_endpoint
from app.ai.router import (
    FALLBACK_KINDS,
    Candidate,
    EffectivePolicy,
    NoModelAvailable,
    build_chain,
    candidates,
    effective_policy,
)
from app.models.ai import GenerationRecord, Location
from app.providers import registry
from app.providers.base import (
    AdapterContext,
    Capabilities,
    EmbeddingResult,
    GeneratedMedia,
    ImageRequest,
    MusicRequest,
    Provider,
    ProviderError,
    SFXRequest,
    SpeechResult,
    StructuredRequest,
    StructuredResult,
    TextRequest,
    TextResult,
    TranscriptionRequest,
    TranscriptionResult,
    TTSRequest,
    VideoRequest,
)

R = TypeVar("R")
_INSTANCES: dict[tuple, Provider] = {}


def _hash(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str, ensure_ascii=False).encode()).hexdigest()


def _params(req: Any, drop: tuple[str, ...] = ()) -> dict[str, Any]:
    if dataclasses.is_dataclass(req):
        d = {f.name: getattr(req, f.name) for f in dataclasses.fields(req)}
    else:
        d = dict(req)
    out = {}
    for k, v in d.items():
        if k in drop or k in ("schema", "context"):
            continue
        if isinstance(v, Path):
            v = f"<file:{v.name}>"
        elif isinstance(v, list) and v and isinstance(v[0], Path):
            v = [f"<file:{p.name}>" for p in v]
        out[k] = v
    return out


def config_hash(c: Candidate) -> str:
    p, m = c.provider, c.model
    return _hash({"adapter": p.adapter, "v": p.adapter_version, "base_url": p.base_url, "pconf": p.config,
                  "model": m.model_name, "mconf": m.config, "secret_ref": p.secret_ref})


_SLOTS: dict[tuple[uuid.UUID, int], asyncio.Semaphore] = {}


def max_concurrency(p: Any) -> int | None:
    """Concurrent calls this process may make to one provider.

    `config.max_concurrency` wins. Local runtimes default to 1: a single CPU/GPU box running two large
    models (or two long contexts) at once mostly thrashes memory instead of finishing sooner. Raise it for
    batching servers such as vLLM. Cloud providers are unbounded here (rate limits are reported as errors).
    """
    v = (p.config or {}).get("max_concurrency")
    if v:
        return max(1, int(v))
    return 1 if p.location == Location.LOCAL else None


@contextlib.asynccontextmanager
async def provider_slot(c: Candidate) -> AsyncIterator[None]:
    limit = max_concurrency(c.provider)
    if limit is None:
        yield
        return
    sem = _SLOTS.setdefault((c.provider.id, limit), asyncio.Semaphore(limit))
    async with sem:
        yield


def build_provider(c: Candidate, capability: str) -> Provider:
    p, m = c.provider, c.model
    key = (p.id, p.updated_at, m.id, m.updated_at, capability)
    inst = _INSTANCES.get(key)
    if inst is None:
        try:
            secret = resolve_secret(p.secret_ref)
        except ValueError as exc:
            raise ProviderError(str(exc), retryable=False, kind="configuration") from exc
        spec = registry.get_spec(p.adapter, p.adapter_version)
        if spec.secret == "required" and secret is None:
            raise ProviderError(f"{p.display_name}: secret {p.secret_ref or '(none)'} is not set",
                                retryable=False, kind="configuration")
        ctx = AdapterContext(provider_slug=p.slug, model_name=m.model_name, base_url=p.base_url, secret=secret,
                             provider_config=dict(p.config or {}),
                             model_config=dict(m.config or {}) | {"_cost": m.cost or {},
                                                                  "_context_window": m.context_window},
                             location=c.location,
                             timeout_s=float((m.config or {}).get("timeout_s") or p.config.get("timeout_s", 600)))
        inst = registry.build(p.adapter, p.adapter_version, capability, ctx)
        _INSTANCES[key] = inst
    return inst


class AIGateway:
    def __init__(self, session: AsyncSession, policy: EffectivePolicy, project_id: uuid.UUID | None,
                 job_id: uuid.UUID | None):
        self.session = session
        self.policy = policy
        self.project_id = project_id
        self.job_id = job_id
        self._chains: dict[tuple, list[Candidate]] = {}
        self._cands: dict[tuple, list[Candidate]] = {}
        self.last_attempt: tuple[str, str] | None = None  # (provider slug, model) of the latest call

    @classmethod
    async def create(cls, session: AsyncSession, *, project_id: uuid.UUID | None = None,
                     job_id: uuid.UUID | None = None) -> AIGateway:
        return cls(session, await effective_policy(session, project_id), project_id, job_id)

    # ---------------------------------------------------------------- resolution

    async def chain(self, capability: str, task: str = "", language: str | None = None) -> list[Candidate]:
        key = (capability, task, language)
        if key not in self._chains:
            cands = await candidates(self.session, capability, self.policy, task=task, language=language)
            self._cands[key] = cands
            self._chains[key] = build_chain(cands, self.policy, capability)
        return self._chains[key]

    async def primary(self, capability: str, task: str = "", language: str | None = None) -> Candidate:
        ch = await self.chain(capability, task, language)
        if not ch:
            raise NoModelAvailable(capability, self.policy, self._cands[(capability, task, language)])
        return ch[0]

    async def identity(self, capability: str, task: str = "", language: str | None = None) -> str:
        """Stable identity of the model that will serve this capability (for input hashing)."""
        c = await self.primary(capability, task, language)
        return f"{c.provider.slug}/{c.model.model_name}@{c.provider.adapter}.v{c.provider.adapter_version}"

    async def capabilities(self, capability: str, task: str = "") -> Capabilities:
        return build_provider(await self.primary(capability, task), capability).capabilities()

    # ---------------------------------------------------------------- execution

    async def run(
        self, capability: str, task: str, call: Callable[[Provider], Awaitable[R]], *, prompt: str = "",
        system_prompt: str = "", parameters: dict[str, Any] | None = None, seed: int | None = None,
        target: tuple[str, uuid.UUID] | None = None, language: str | None = None,
        usage_of: Callable[[R], dict[str, Any]] | None = None,
    ) -> tuple[R, GenerationRecord]:
        chain = await self.chain(capability, task, language)
        if not chain:
            raise NoModelAvailable(capability, self.policy, self._cands[(capability, task, language)])
        attempts: list[dict[str, Any]] = []
        last_exc: ProviderError | None = None
        for i, c in enumerate(chain):
            if self.policy.offline and (c.location == "cloud" or not is_private_endpoint(c.provider.base_url)):
                attempts.append({"provider": c.provider.slug, "model": c.model.model_name,
                                 "error": "blocked: offline mode", "kind": "offline"})
                continue
            t0 = time.monotonic()
            self.last_attempt = (c.provider.slug, c.model.model_name)
            try:
                provider = build_provider(c, capability)
                async with provider_slot(c):
                    t0 = time.monotonic()  # time the call itself, not the wait for a free slot
                    result = await call(provider)
            except ProviderError as exc:
                attempts.append({"provider": c.provider.slug, "model": c.model.model_name, "error": str(exc)[:500],
                                 "kind": exc.kind, "elapsed_ms": round((time.monotonic() - t0) * 1000)})
                last_exc = exc
                if exc.kind in FALLBACK_KINDS and i + 1 < len(chain):
                    continue
                if attempts[:-1]:
                    exc.args = (f"{exc} (after fallback attempts: "
                                f"{', '.join(a['provider'] + '/' + a['model'] for a in attempts[:-1])})",)
                raise
            usage = (usage_of(result) if usage_of else {}) | {"elapsed_ms": round((time.monotonic() - t0) * 1000)}
            rec = GenerationRecord(
                project_id=self.project_id, job_id=self.job_id,
                target_type=target[0] if target else None, target_id=target[1] if target else None,
                capability=capability, task=task, provider_slug=c.provider.slug, adapter=c.provider.adapter,
                adapter_version=c.provider.adapter_version, model_id=c.model.id, model_name=c.model.model_name,
                model_version=provider.model_version(), location=c.location,
                endpoint_type=f"{c.provider.adapter}:{capability}", config_hash=config_hash(c),
                prompt_hash=_hash({"s": system_prompt, "p": prompt, "params": parameters or {}}),
                prompt=prompt[:200_000], system_prompt=system_prompt[:50_000], parameters=parameters or {},
                seed=seed, attempts=attempts, usage=usage, is_dev=c.location == "dev",
                provenance="dev" if c.location == "dev" else ("ai" if provider.capabilities().generative
                                                              else "procedural"),
                routing={"mode": self.policy.mode, "profile": self.policy.profile, "fallback": self.policy.fallback,
                         "rank": i, "chain": [x.key for x in chain], "fell_back": i > 0},
            )
            self.session.add(rec)
            await self.session.flush()
            return result, rec
        assert last_exc is not None or attempts
        if last_exc is None:
            raise NoModelAvailable(capability, self.policy, chain)
        raise last_exc

    # ---------------------------------------------------------------- typed helpers

    async def structured(self, task: str, request: StructuredRequest, *, target=None,
                         language: str | None = None) -> tuple[StructuredResult, GenerationRecord]:
        return await self.run(
            "llm", task, lambda p: p.generate_structured(request), prompt=request.prompt, system_prompt=request.system,
            parameters=_params(request, ("prompt", "system")) | {"schema": request.schema.__name__},
            seed=request.seed, target=target, language=language,
            usage_of=lambda r: {"input_tokens": r.input_tokens, "output_tokens": r.output_tokens})

    async def text(self, task: str, request: TextRequest, *, target=None) -> tuple[TextResult, GenerationRecord]:
        return await self.run("llm", task, lambda p: p.generate(request), prompt=request.prompt,
                              system_prompt=request.system, parameters=_params(request, ("prompt", "system")),
                              seed=request.seed, target=target,
                              usage_of=lambda r: {"input_tokens": r.input_tokens, "output_tokens": r.output_tokens})

    async def image(self, request: ImageRequest, out_dir: Path, *, target=None) -> tuple[GeneratedMedia, GenerationRecord]:
        return await self.run("image", "keyframe", lambda p: p.generate(request, out_dir), prompt=request.prompt,
                              parameters=_params(request, ("prompt",)), seed=request.seed, target=target)

    async def video(self, request: VideoRequest, out_dir: Path, *, target=None) -> tuple[GeneratedMedia, GenerationRecord]:
        return await self.run("video", "clip", lambda p: p.generate(request, out_dir), prompt=request.prompt,
                              parameters=_params(request, ("prompt",)), seed=request.seed, target=target)

    async def speech(self, request: TTSRequest, out_dir: Path, *, target=None) -> tuple[SpeechResult, GenerationRecord]:
        return await self.run("tts", "speech", lambda p: p.synthesize(request, out_dir), prompt=request.text,
                              parameters=_params(request, ("text",)), target=target, language=request.language)

    async def music(self, request: MusicRequest, out_dir: Path, *, target=None) -> tuple[GeneratedMedia, GenerationRecord]:
        return await self.run("music", "music", lambda p: p.generate(request, out_dir), prompt=request.prompt,
                              parameters=_params(request, ("prompt",)), seed=request.seed, target=target)

    async def sfx(self, request: SFXRequest, out_dir: Path, *, target=None) -> tuple[GeneratedMedia, GenerationRecord]:
        return await self.run("sfx", "sfx", lambda p: p.generate(request, out_dir), prompt=request.description,
                              parameters=_params(request, ("description",)), seed=request.seed, target=target)

    async def embed(self, texts: list[str], *, task: str = "embed") -> tuple[EmbeddingResult, GenerationRecord]:
        return await self.run("embedding", task, lambda p: p.embed(texts), prompt="\n".join(texts)[:20_000],
                              parameters={"count": len(texts)})

    async def transcribe(self, request: TranscriptionRequest, *, target=None
                         ) -> tuple[TranscriptionResult, GenerationRecord]:
        return await self.run("transcription", "transcribe", lambda p: p.transcribe(request),
                              parameters=_params(request), target=target, language=request.language)


def pydantic_dump(obj: BaseModel) -> dict[str, Any]:
    return obj.model_dump()
