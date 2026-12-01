"""Provider/model registry, routing, fallback, offline/hybrid modes, health and reproducibility.

No network: HTTP adapters talk to an in-process mock (httpx.MockTransport) that
emulates Ollama, an OpenAI-compatible server and a "cloud" OpenAI-compatible API.
"""

from __future__ import annotations

import base64
import io
import json
import uuid
from types import SimpleNamespace

import httpx
import pytest
from PIL import Image
from sqlalchemy import select

from app.ai import hardware
from app.ai.gateway import AIGateway
from app.ai.router import NoModelAvailable, effective_policy
from app.jobs import queue
from app.jobs.worker import Worker
from app.models import Asset, GenerationJob, PlanDocument, Project, Prompt, Shot, ShotTake
from app.models.ai import AIModel, AIProvider, Capability, GenerationRecord, Location, RoutingPolicy
from app.models.enums import JobStatus, PromptKind, ResourceClass
from app.providers import http as http_mod
from app.providers import registry
from app.providers.anthropic_llm import AnthropicLLM
from app.providers.base import AdapterContext, ProviderError, StructuredRequest, TextRequest
from app.services import planning_schemas as ps
from app.services import production

CLOUD = "https://api.cloud-llm.test/v1"
LOCAL_OAI = "http://127.0.0.1:8001/v1"
OLLAMA = "http://localhost:11434"


# ---------------------------------------------------------------- mock servers


def canned(schema: dict) -> dict:
    props = set(schema.get("properties", {}))
    if "logline" in props:
        return {"working_title": "Blackout", "logline": "The web goes dark.", "audience": "all", "tone": "calm",
                "narrative_approach": "documentary", "key_messages": ["a"], "visual_direction": "v",
                "audio_direction": "a", "originality_notes": "original"}
    if "chapters" in props:
        return {"chapters": [{"title": "Silence", "summary": "It stops.", "target_duration_s": 12,
                              "prompt_index": 0}],
                "characters": [], "environments": [{"key": "city", "name": "City", "description": "a city",
                                                    "lighting": "dusk", "time_of_day": "dusk", "weather": "clear",
                                                    "palette": "blue"}],
                "music_moods": ["tense"]}
    if "scenes" in props:
        shot = {"action": "Dark servers hum.", "camera": {"shot_type": "wide", "movement": "slow push-in", "lens": "35mm"},
                "characters": [], "target_duration_s": 5, "sfx": [], "transition_in": "cut",
                "lines": [{"speaker": "narrator", "text": "At first, nobody noticed the silence.", "delivery": "calm"}]}
        return {"scenes": [{"title": "Morning", "summary": "s", "environment": "city", "mood": "tense",
                            "continuity": "keep dusk light", "shots": [shot, shot | {"action": "Phones flicker."}]}],
                "chapter_summary_for_continuity": "It stops."}
    if "tags" in props:
        return {"title": "Blackout", "description": "d", "tags": ["internet"], "hashtags": ["#internet"],
                "thumbnail_prompt": "dark city"}
    return {}


class MockAI:
    """Programmable fake for Ollama + OpenAI-compatible (local & cloud) servers."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict]] = []
        self.fail: dict[str, tuple[int, str]] = {}  # host -> (status, body) ; status 0 = connect error
        self.ollama_models = ["qwen-test:7b", "embed-test:latest"]
        self.bad_json_once = False
        self.done_reason = "stop"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        host, path = request.url.host, request.url.path
        body = json.loads(request.content) if request.content and request.headers.get("content-type", "").startswith(
            "application/json") else {}
        self.calls.append((host, path, body | {"_auth": request.headers.get("authorization")}))
        if host in self.fail:
            status, text = self.fail[host]
            if status == 0:
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(status, text=text)
        if request.url.port == 11434:
            return self._ollama(path, body)
        return self._openai(path, body)

    def _ollama(self, path: str, body: dict) -> httpx.Response:
        if path == "/api/version":
            return httpx.Response(200, json={"version": "0.30-test"})
        if path == "/api/tags":
            return httpx.Response(200, json={"models": [
                {"name": n, "model": n, "digest": "sha256digest" + str(i) * 10, "size": 1,
                 "details": {"family": "nomic-bert" if "embed" in n else "qwen2", "parameter_size": "7B"}}
                for i, n in enumerate(self.ollama_models)]})
        if path == "/api/chat":
            if body["model"] not in self.ollama_models:
                return httpx.Response(404, json={"error": f"model '{body['model']}' not found"})
            content = json.dumps(canned(body.get("format") or {})) if body.get("format") else "ready"
            if self.bad_json_once:
                self.bad_json_once, content = False, "{not json"
            done_reason = self.done_reason
            if not body.get("stream", True):
                return httpx.Response(200, json={"model": body["model"], "message": {"role": "assistant",
                                      "content": content}, "done": True, "done_reason": done_reason,
                                      "prompt_eval_count": 11, "eval_count": 7})
            half = len(content) // 2  # real Ollama streams NDJSON chunks; split the answer in two
            lines = [{"message": {"content": content[:half]}, "done": False},
                     {"message": {"content": content[half:]}, "done": False},
                     {"message": {"content": ""}, "done": True, "done_reason": done_reason,
                      "prompt_eval_count": 11, "eval_count": 7}]
            return httpx.Response(200, text="\n".join(json.dumps(x) for x in lines) + "\n",
                                  headers={"content-type": "application/x-ndjson"})
        if path == "/api/show":
            return httpx.Response(200, json={"model_info": {"qwen2.context_length": 32768}})
        if path == "/api/embed":
            return httpx.Response(200, json={"embeddings": [[0.1, 0.2, 0.3] for _ in body["input"]]})
        return httpx.Response(404, text="not found")

    def _openai(self, path: str, body: dict) -> httpx.Response:
        if path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "big-model"}, {"id": "tts-1"}, {"id": "img-1"}]})
        if path.endswith("/chat/completions"):
            fmt = (body.get("response_format") or {}).get("json_schema", {}).get("schema")
            content = json.dumps(canned(fmt)) if fmt else "ready"
            return httpx.Response(200, json={"model": body["model"], "system_fingerprint": "fp_1",
                                  "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
                                  "usage": {"prompt_tokens": 5, "completion_tokens": 3}})
        if path.endswith("/images/generations"):
            buf = io.BytesIO()
            Image.new("RGB", (64, 36), (10, 120, 200)).save(buf, "PNG")
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(buf.getvalue()).decode()}]})
        return httpx.Response(404, text="nope")


@pytest.fixture
def mock_ai():
    m = MockAI()
    http_mod.TRANSPORT_OVERRIDE = httpx.MockTransport(m)
    yield m
    http_mod.TRANSPORT_OVERRIDE = None


# ---------------------------------------------------------------- helpers


async def add_provider(session, slug, adapter, base_url=None, location=None, secret_ref=None, **cfg) -> AIProvider:
    from app.ai.bootstrap import classify_location

    p = AIProvider(slug=slug, display_name=slug, adapter=adapter, adapter_version=1, base_url=base_url,
                   location=location or classify_location(adapter, base_url), secret_ref=secret_ref, config=cfg)
    session.add(p)
    await session.flush()
    return p


async def add_model(session, provider, cap, name, **kw) -> AIModel:
    m = AIModel(provider_id=provider.id, capability=Capability(cap), model_name=name, display_name=name, **kw)
    session.add(m)
    await session.flush()
    return m


async def set_system(session, **fields) -> RoutingPolicy:
    pol = await session.scalar(select(RoutingPolicy).where(RoutingPolicy.project_id.is_(None)))
    for k, v in fields.items():
        setattr(pol, k, v)
    await session.flush()
    return pol


def req(**kw) -> StructuredRequest:
    return StructuredRequest(task="brief", system="sys", prompt="make a brief", schema=ps.CreativeBrief, **kw)


# ---------------------------------------------------------------- registry


def test_adapter_registry_versions_and_capabilities():
    spec = registry.get_spec("ollama")
    assert spec.version == 1 and {"llm", "embedding"} <= set(spec.classes)
    assert "tts" in registry.get_spec("openai_compatible").classes
    with pytest.raises(ProviderError):
        registry.get_spec("nope")
    with pytest.raises(ProviderError):
        registry.adapter_class("ollama", 1, "video")
    # A retired version can be mapped to its successor without touching provider rows
    registry.COMPAT[("ollama", 0)] = ("ollama", 1)
    try:
        assert registry.get_spec("ollama", 0).version == 1
    finally:
        registry.COMPAT.pop(("ollama", 0))


def test_no_production_model_ids_in_source():
    """Model identifiers belong in the registry/catalog, not in code."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1] / "app"
    offenders = [str(p) for p in root.rglob("*.py")
                 if any(s in p.read_text() for s in ("claude-opus", "claude-sonnet", "gpt-4", "qwen2.5", "llama3"))]
    assert offenders == []


# ---------------------------------------------------------------- adapters


async def test_local_llm_ollama_structured_and_version(mock_ai):
    from app.providers.ollama import OllamaLLM

    llm = OllamaLLM(AdapterContext("ollama", "qwen-test:7b", OLLAMA))
    res = await llm.generate_structured(req())
    assert res.output.working_title == "Blackout" and res.output_tokens == 7
    assert llm.model_version().startswith("sha256digest")
    chat = next(c for c in mock_ai.calls if c[1] == "/api/chat")
    assert chat[2]["format"]["type"] == "object" and "$defs" not in json.dumps(chat[2]["format"])
    # one repair round on invalid JSON
    mock_ai.bad_json_once = True
    assert (await llm.generate_structured(req())).output.logline
    assert (await llm.health_check()).status == "online"
    assert (await OllamaLLM(AdapterContext("ollama", "missing:1b", OLLAMA)).health_check()).status == \
        "configuration_error"


async def test_ollama_context_sizing_streaming_and_failures(mock_ai):
    """[mocked HTTP] num_ctx sizing, streamed NDJSON assembly, truncation, timeout, repair exhaustion."""
    from app.providers.ollama import OllamaLLM

    # context window known -> num_ctx capped at the default, num_predict clamped to num_ctx
    llm = OllamaLLM(AdapterContext("ollama", "qwen-test:7b", OLLAMA, model_config={"_context_window": 32768}))
    await llm.generate_structured(req())
    chat = [c for c in mock_ai.calls if c[1] == "/api/chat"][-1][2]
    assert chat["stream"] is True and chat["options"]["num_ctx"] == 16384 and chat["options"]["num_predict"] <= 16384
    # explicit num_ctx wins; unknown window leaves Ollama's default alone
    llm2 = OllamaLLM(AdapterContext("ollama", "qwen-test:7b", OLLAMA, model_config={"num_ctx": 8192}))
    await llm2.generate(TextRequest(prompt="hi", max_tokens=20000))
    assert [c for c in mock_ai.calls if c[1] == "/api/chat"][-1][2]["options"] == {"num_predict": 8192, "num_ctx": 8192}
    plain = OllamaLLM(AdapterContext("ollama", "qwen-test:7b", OLLAMA))
    assert (await plain.generate(TextRequest(prompt="hi"))).text == "ready"
    assert "num_ctx" not in [c for c in mock_ai.calls if c[1] == "/api/chat"][-1][2]["options"]
    # truncated output (context/num_predict exhausted) is an invalid_output error, never partial JSON
    mock_ai.done_reason = "length"
    with pytest.raises(ProviderError) as e:
        await llm.generate_structured(req())
    assert e.value.kind == "invalid_output" and not e.value.retryable
    mock_ai.done_reason = "stop"
    # still-invalid JSON after the single repair round fails loudly
    import app.providers.ollama as ol
    orig = ol.validate_output
    ol.validate_output = lambda text, schema: (_ for _ in ()).throw(ProviderError("bad", kind="invalid_output"))
    try:
        n = len([c for c in mock_ai.calls if c[1] == "/api/chat"])
        with pytest.raises(ProviderError):
            await llm.generate_structured(req())
        assert len([c for c in mock_ai.calls if c[1] == "/api/chat"]) - n == 2  # original + exactly one repair
    finally:
        ol.validate_output = orig
    # timeout -> unavailable (fallback-eligible); missing model -> configuration (not retried)
    http_mod.TRANSPORT_OVERRIDE = httpx.MockTransport(
        lambda r: (_ for _ in ()).throw(httpx.ReadTimeout("slow", request=r)))
    with pytest.raises(ProviderError) as e:
        await llm.generate(TextRequest(prompt="hi"))
    assert e.value.kind == "unavailable" and "timed out" in str(e.value)
    http_mod.TRANSPORT_OVERRIDE = httpx.MockTransport(mock_ai)
    with pytest.raises(ProviderError) as e:
        await OllamaLLM(AdapterContext("ollama", "missing:1b", OLLAMA)).generate(TextRequest(prompt="x"))
    assert e.value.kind == "configuration" and "ollama pull" in str(e.value)
    # discovery records the model's real context length
    found = {d.model_name: d for d in await plain.discover_models()}
    assert found["qwen-test:7b"].context_window == 32768


async def test_openai_compatible_llm_local_server(mock_ai):
    from app.providers.openai_compat import OpenAICompatLLM

    llm = OpenAICompatLLM(AdapterContext("vllm", "big-model", LOCAL_OAI,
                                         provider_config={"model_capability_hints": {"img-1": "image"}}))
    res = await llm.generate_structured(req(seed=7, temperature=0.2))
    assert res.output.tone == "calm"
    body = next(c for c in mock_ai.calls if c[1].endswith("/chat/completions"))[2]
    assert body["seed"] == 7 and body["response_format"]["type"] == "json_schema" and body["_auth"] is None
    found = await llm.discover_models()
    assert {(d.model_name, d.capability) for d in found} >= {("big-model", "llm"), ("tts-1", "tts"), ("img-1", "image")}


async def test_api_llm_anthropic_adapter_with_stub_client():
    from pydantic import SecretStr

    llm = AnthropicLLM(AdapterContext("anthropic", "some-model", secret=SecretStr("k"), location="cloud"))
    parsed = ps.CreativeBrief(**canned({"properties": {"logline": 1}}))

    async def parse(**kw):
        assert kw["model"] == "some-model" and kw["output_format"] is ps.CreativeBrief
        return SimpleNamespace(stop_reason="end_turn", parsed_output=parsed, model="some-model-2026",
                               usage=SimpleNamespace(input_tokens=3, output_tokens=4))

    llm._client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(parse=parse)))
    res = await llm.generate_structured(req())
    assert res.output.logline == parsed.logline and llm.model_version() == "some-model-2026"
    with pytest.raises(ProviderError) as e:
        AnthropicLLM(AdapterContext("anthropic", "m"))  # no key
    assert e.value.kind == "configuration"


async def test_health_statuses(mock_ai):
    from app.providers.openai_compat import OpenAICompatLLM

    llm = OpenAICompatLLM(AdapterContext("c", "big-model", CLOUD))
    assert (await llm.health_check()).status == "online"
    mock_ai.fail["api.cloud-llm.test"] = (401, "bad key")
    assert (await llm.health_check()).status == "auth_error"
    mock_ai.fail["api.cloud-llm.test"] = (429, "slow down")
    assert (await llm.health_check()).status == "rate_limited"
    mock_ai.fail["api.cloud-llm.test"] = (0, "")
    assert (await llm.health_check()).status == "offline"


# ---------------------------------------------------------------- routing


async def test_profiles_task_hints_and_dev_last(session):
    local = await add_provider(session, "loc", "openai_compatible", LOCAL_OAI)
    cloud = await add_provider(session, "cl", "openai_compatible", CLOUD)
    fast = await add_model(session, local, "llm", "small", quality_tier=2, speed_tier=5)
    best = await add_model(session, cloud, "llm", "large", quality_tier=5, speed_tier=2)
    await session.commit()
    ai = await AIGateway.create(session)
    assert (await ai.primary("llm", "chapter")).model.id == best.id  # planning wants quality
    assert (await ai.primary("llm", "metadata")).model.id == fast.id  # metadata wants speed
    chain = await ai.chain("llm", "chapter")
    assert all(c.location != "dev" for c in chain)  # dev never chained after a real model (same-location rule)
    await set_system(session, profile="fast")
    await session.commit()
    ai = await AIGateway.create(session)
    assert (await ai.primary("llm", "chapter")).model.id == fast.id


async def test_offline_mode_blocks_cloud_and_reports(session):
    cloud = await add_provider(session, "cl", "openai_compatible", CLOUD)
    m = await add_model(session, cloud, "llm", "large", quality_tier=5)
    sneaky = await add_provider(session, "sneaky", "openai_compatible", CLOUD, location=Location.LOCAL)
    await add_model(session, sneaky, "llm", "x", quality_tier=5)
    await set_system(session, mode="offline", allow_dev=False,
                     capabilities={"llm": {"models": [str(m.id)]}})
    await session.commit()
    ai = await AIGateway.create(session)
    with pytest.raises(NoModelAvailable) as e:
        await ai.primary("llm", "chapter")
    assert "OFFLINE MODE" in str(e.value) and "cloud providers not allowed" in str(e.value)
    # A provider declared "local" but pointing at an external host is treated as cloud
    from app.ai.router import candidates

    cands = await candidates(session, "llm", ai.policy)
    assert next(c for c in cands if c.provider.slug == "sneaky").location == "cloud"


async def test_project_cannot_escape_system_offline(session, user):
    p = Project(owner_id=user.id, title="x", target_duration_s=30, primary_language="en",
                visual_style="cinematic-3d", master_aspect="16:9", settings={})
    session.add(p)
    await session.flush()
    session.add(RoutingPolicy(project_id=p.id, mode="cloud", profile="high_quality", fallback="inherit"))
    await set_system(session, mode="offline")
    await session.commit()
    pol = await effective_policy(session, p.id)
    assert pol.mode == "offline" and pol.profile == "high_quality" and pol.sources["mode"] == "system"


async def test_hybrid_per_capability_locations(session, mock_ai):
    local = await add_provider(session, "ol", "ollama", OLLAMA)
    cloud = await add_provider(session, "cl", "openai_compatible", CLOUD)
    await add_model(session, local, "llm", "qwen-test:7b", quality_tier=2)
    await add_model(session, cloud, "llm", "big-model", quality_tier=5)
    await add_model(session, cloud, "image", "img-1", quality_tier=4)
    await set_system(session, mode="hybrid", capabilities={"llm": {"location": "local"}, "image": {"location": "cloud"}})
    await session.commit()
    ai = await AIGateway.create(session)
    assert (await ai.primary("llm", "chapter")).provider.slug == "ol"  # local even though cloud is "better"
    assert (await ai.primary("image")).provider.slug == "cl"
    res, gen = await ai.structured("brief", req())
    assert gen.location == "local" and gen.provider_slug == "ol" and res.output.logline


async def test_fallback_on_availability_only_and_recorded(session, mock_ai):
    a = await add_provider(session, "primary", "openai_compatible", "http://10.0.0.5:8000/v1")
    b = await add_provider(session, "backup", "ollama", OLLAMA)
    m1 = await add_model(session, a, "llm", "big-model", quality_tier=5)
    m2 = await add_model(session, b, "llm", "qwen-test:7b", quality_tier=3)
    await set_system(session, capabilities={"llm": {"models": [str(m1.id), str(m2.id)], "fallback": True}})
    await session.commit()
    mock_ai.fail["10.0.0.5"] = (0, "")
    ai = await AIGateway.create(session)
    res, gen = await ai.structured("brief", req())
    assert gen.provider_slug == "backup" and gen.routing["fell_back"] is True
    assert gen.attempts[0]["provider"] == "primary" and gen.attempts[0]["kind"] == "unavailable"
    # Content errors never fall back (another model would change the output)
    mock_ai.fail["10.0.0.5"] = (400, "bad request")
    ai = await AIGateway.create(session)
    with pytest.raises(ProviderError) as e:
        await ai.structured("brief", req())
    assert e.value.kind == "error"
    # Fallback disabled -> chain of one
    await set_system(session, capabilities={"llm": {"models": [str(m1.id), str(m2.id)], "fallback": False}})
    await session.commit()
    mock_ai.fail["10.0.0.5"] = (0, "")
    ai = await AIGateway.create(session)
    with pytest.raises(ProviderError):
        await ai.structured("brief", req())


async def test_hardware_requirements_mark_unavailable(session, monkeypatch):
    monkeypatch.setattr(hardware, "detect", lambda max_age_s=60: {
        "gpus": [], "vram_total_gb": 0.0, "ram_total_gb": 16, "cpu_count": 8, "cuda": False})
    monkeypatch.setattr("app.ai.router.detect", hardware.detect)
    p = await add_provider(session, "inproc", "http_video", "http://localhost:9000")
    await add_model(session, p, "video", "huge-video", requirements={"min_vram_gb": 24, "gpu": True})
    await session.commit()
    from app.ai.router import candidates

    pol = await effective_policy(session, None)
    cands = await candidates(session, "video", pol)
    huge = next(c for c in cands if c.model.model_name == "huge-video")
    assert not huge.eligible and any("GPU" in r or "VRAM" in r for r in huge.reasons)


# ---------------------------------------------------------------- API


async def test_ai_api_admin_registry_and_secret_safety(auth_client, client, mock_ai):
    ov = (await auth_client.get("/api/ai/overview")).json()
    assert any(p["slug"] == "dev" and p["is_dev"] for p in ov["providers"])
    assert "llm" in ov["routing"]["capabilities"]
    bad = {"slug": "evil", "display_name": "x", "adapter": "openai_compatible", "base_url": "https://evil.example/v1",
           "secret_ref": "SECRET_KEY"}
    assert (await auth_client.post("/api/ai/providers", json=bad)).status_code == 422
    r = await auth_client.post("/api/ai/providers", json={
        "slug": "ollama-box", "display_name": "Ollama", "adapter": "ollama", "base_url": OLLAMA,
        "secret_ref": "OLLAMA_PROXY_TOKEN"})
    assert r.status_code == 201, r.text
    prov = r.json()
    assert prov["location"] == "local" and prov["secret_configured"] is False and "value" not in json.dumps(prov)
    # cannot claim "local" for an external endpoint
    r = await auth_client.post("/api/ai/providers", json={"slug": "fake-local", "display_name": "x",
                               "adapter": "openai_compatible", "base_url": CLOUD, "location": "local"})
    assert r.status_code == 422
    t = (await auth_client.post(f"/api/ai/providers/{prov['id']}/test")).json()
    assert t["status"] == "online"
    d = (await auth_client.post(f"/api/ai/providers/{prov['id']}/discover")).json()
    assert {(f["model_name"], f["capability"]) for f in d["found"]} == {("qwen-test:7b", "llm"),
                                                                       ("embed-test:latest", "embedding")}
    ov = (await auth_client.get("/api/ai/overview")).json()
    qwen = next(m for p in ov["providers"] if p["slug"] == "ollama-box" for m in p["models"] if m["capability"] == "llm")
    tm = (await auth_client.post(f"/api/ai/models/{qwen['id']}/test")).json()
    assert tm["ok"] and tm["output"] == "ready" and tm["model_version"]
    r = await auth_client.put("/api/ai/policy", json={"mode": "local", "capabilities": {"llm": {"models": [qwen["id"]]}}})
    assert r.status_code == 200
    assert r.json()["routing"]["capabilities"]["llm"]["chain"][0]["model"] == "qwen-test:7b"
    # non-admins cannot manage providers
    other = await client.post("/api/auth/register", json={"email": "u2@example.com", "password": "long-enough-pw",
                                                          "display_name": "U2"})
    h = {"Authorization": f"Bearer {other.json()['access_token']}"}
    assert (await client.post("/api/ai/providers", json=bad | {"secret_ref": None}, headers=h)).status_code == 403
    assert (await client.put("/api/ai/policy", json={"mode": "cloud"}, headers=h)).status_code == 403


async def test_project_override_and_estimate_route(auth_client, mock_ai):
    pid = (await auth_client.post("/api/projects", json={
        "title": "t", "prompt": "a prompt here", "target_duration_s": 12,
        "settings": {"render_profiles": ["preview-360p"]}})).json()["id"]
    r = await auth_client.put(f"/api/projects/{pid}/ai", json={"profile": "offline"})
    assert r.status_code == 200 and r.json()["routing"]["policy"]["mode"] == "offline"
    est = (await auth_client.get(f"/api/projects/{pid}/estimate")).json()
    assert est["mode"] == "offline" and est["routing"]["llm"]["location"] == "dev"


# ---------------------------------------------------------------- pipeline: metadata & reproducibility


async def _project(session, user) -> Project:
    p = Project(owner_id=user.id, title="Blackout", target_duration_s=12, primary_language="en",
                visual_style="cinematic-3d", master_aspect="16:9", settings={"max_shot_s": 6})
    session.add(p)
    await session.flush()
    session.add(Prompt(project_id=p.id, position=0, kind=PromptKind.INITIAL, text="What if the Internet vanished?"))
    await session.commit()
    return p


async def test_pipeline_with_local_llm_records_full_metadata(session, user, mock_ai):
    ol = await add_provider(session, "ollama", "ollama", OLLAMA)
    qwen = await add_model(session, ol, "llm", "qwen-test:7b")
    await set_system(session, mode="hybrid", capabilities={"llm": {"models": [str(qwen.id)]}})
    await session.commit()
    project = await _project(session, user)
    pid = project.id
    await production.start_generation(session, project, renders=[{"profile": "preview-360p", "subtitle_mode": "file"}])
    await session.commit()
    await Worker("ai-test").run_until_idle(timeout=300)
    session.expire_all()
    bad = [(j.kind, j.error) for j in (await session.scalars(select(GenerationJob))).all()
           if j.status != JobStatus.COMPLETED]
    assert not bad, bad

    brief = await session.scalar(select(PlanDocument).where(PlanDocument.project_id == pid,
                                                            PlanDocument.kind == "brief"))
    rec = await session.get(GenerationRecord, brief.generation_id)
    assert rec.provider_slug == "ollama" and rec.model_name == "qwen-test:7b" and rec.location == "local"
    assert rec.model_version.startswith("sha256digest") and rec.system_prompt and "brief" in rec.prompt
    assert rec.parameters["schema"] == "CreativeBrief" and len(rec.prompt_hash) == 64 and len(rec.config_hash) == 64
    job = await session.scalar(select(GenerationJob).where(GenerationJob.kind == "plan.brief"))
    assert (job.provider, job.model) == ("ollama", "qwen-test:7b")
    # every generated asset links to a record; media came from dev providers and says so
    assets = (await session.scalars(select(Asset).where(Asset.project_id == pid, Asset.source == "generated"))).all()
    assert assets and all(a.generation_id for a in assets)
    recs = {r.id: r for r in (await session.scalars(select(GenerationRecord))).all()}
    assert all(recs[a.generation_id].is_dev for a in assets)
    assert {recs[a.generation_id].capability for a in assets} >= {"image", "video", "tts", "music"}


async def test_regeneration_with_new_model_keeps_history(session, user, mock_ai):
    project = await _project(session, user)
    pid = project.id
    await production.start_generation(session, project)
    await session.commit()
    await Worker("r1").run_until_idle(timeout=300)
    session.expire_all()
    shot = (await session.scalars(select(Shot).where(Shot.project_id == pid))).first()
    shot_id = shot.id
    take1 = await session.get(ShotTake, shot.current_take_id)
    old_rec = await session.get(GenerationRecord, (await session.get(Asset, take1.keyframe_asset_id)).generation_id)
    assert old_rec.model_name == "dev-ffmpeg-1"
    old_id = old_rec.id

    # Switch the image model (a configuration change only) and regenerate one shot
    cloud = await add_provider(session, "img-cloud", "openai_compatible", CLOUD)
    await add_model(session, cloud, "image", "img-1", quality_tier=5)
    await set_system(session, mode="hybrid")
    await session.commit()
    project = await session.get(Project, pid, populate_existing=True)
    shot = await session.get(Shot, shot_id, populate_existing=True)
    await production.regenerate_shot(session, project, shot, visual=True)
    await session.commit()
    await Worker("r2").run_until_idle(timeout=120)
    session.expire_all()

    takes = (await session.scalars(select(ShotTake).where(ShotTake.shot_id == shot_id)
                                   .order_by(ShotTake.version))).all()
    assert len(takes) == 2
    new_rec = await session.get(GenerationRecord, (await session.get(Asset, takes[1].keyframe_asset_id)).generation_id)
    assert (new_rec.provider_slug, new_rec.model_name, new_rec.location) == ("img-cloud", "img-1", "cloud")
    again = await session.get(GenerationRecord, old_id, populate_existing=True)
    assert (again.provider_slug, again.model_name) == ("dev", "dev-ffmpeg-1")  # history untouched
    assert takes[0].input_hash != takes[1].input_hash  # model identity is part of the cache key


async def test_provider_failure_retries_through_job_system(session, user, mock_ai):
    ol = await add_provider(session, "ollama", "ollama", OLLAMA)
    qwen = await add_model(session, ol, "llm", "qwen-test:7b")
    await set_system(session, capabilities={"llm": {"models": [str(qwen.id)]}})
    project = await _project(session, user)
    job = await queue.enqueue(session, project_id=project.id, kind="plan.brief", resource_class=ResourceClass.LLM)
    job_id = job.id
    await session.commit()
    mock_ai.fail["localhost"] = (503, "loading model")
    w = Worker("retry")
    await w.tick()
    await w.drain()
    session.expire_all()
    j = await session.get(GenerationJob, job_id, populate_existing=True)
    assert j.status == JobStatus.RETRYING and "server error 503" in j.error and j.provider == "ollama"
    mock_ai.fail.clear()
    j.run_after = queue.now()
    await session.commit()
    await w.run_until_idle(timeout=60)
    session.expire_all()
    assert (await session.get(GenerationJob, job_id, populate_existing=True)).status == JobStatus.COMPLETED


async def test_offline_job_fails_clearly_without_local_model(session, user):
    await set_system(session, mode="offline", allow_dev=False)
    project = await _project(session, user)
    job = await queue.enqueue(session, project_id=project.id, kind="plan.brief", resource_class=ResourceClass.LLM)
    job_id = job.id
    await session.commit()
    await Worker("off").run_until_idle(timeout=60)
    session.expire_all()
    j = await session.get(GenerationJob, job_id, populate_existing=True)
    assert j.status == JobStatus.FAILED and "OFFLINE MODE" in j.error and j.attempts == 1  # not retried


async def test_shot_generation_audit_endpoint(auth_client):
    pid = (await auth_client.post("/api/projects", json={
        "title": "t", "prompt": "a prompt here", "target_duration_s": 12,
        "settings": {"render_profiles": []}})).json()["id"]
    await auth_client.post(f"/api/projects/{pid}/generate", json={"renders": []})
    await Worker("audit").run_until_idle(timeout=300)
    structure = (await auth_client.get(f"/api/projects/{pid}/structure")).json()
    shot = structure["chapters"][0]["scenes"][0]["shots"][0]
    recs = (await auth_client.get(f"/api/projects/{pid}/shots/{shot['id']}/generations")).json()
    caps = {r["capability"] for r in recs}
    assert {"image", "video", "tts"} <= caps
    assert all(r["provider"] == "dev" and r["is_dev"] and r["location"] == "dev" for r in recs)
    assert uuid.UUID(recs[0]["id"])


async def test_local_provider_concurrency_slot():
    """Local runtimes default to one in-flight call per process; config.max_concurrency overrides."""
    import asyncio

    from app.ai import gateway as gw

    def cand(loc: Location, cfg: dict) -> SimpleNamespace:
        return SimpleNamespace(provider=SimpleNamespace(id=uuid.uuid4(), location=loc, config=cfg))

    async def peak(c: SimpleNamespace) -> int:
        live = top = 0

        async def one() -> None:
            nonlocal live, top
            async with gw.provider_slot(c):
                live += 1
                top = max(top, live)
                await asyncio.sleep(0.02)
                live -= 1

        await asyncio.gather(*(one() for _ in range(4)))
        return top

    assert await peak(cand(Location.LOCAL, {})) == 1
    assert await peak(cand(Location.LOCAL, {"max_concurrency": 2})) == 2
    assert await peak(cand(Location.CLOUD, {})) == 4


def test_inlined_schemas_keep_every_required_field():
    """Regression (found with real qwen2.5:7b): stripping pydantic `title` annotations must not delete
    properties literally named `title`, or a grammar-constrained model can never satisfy `required`."""
    from pydantic import BaseModel as _BM

    from app.providers.http import inline_schema

    def walk(node, path="$"):
        if isinstance(node, dict):
            if node.get("type") == "object" or "properties" in node:
                missing = set(node.get("required", [])) - set(node.get("properties", {}))
                assert not missing, f"{path}: required but not defined: {missing}"
            for k, v in node.items():
                walk(v, f"{path}.{k}")
        elif isinstance(node, list):
            for i, v in enumerate(node):
                walk(v, f"{path}[{i}]")

    schemas = [v for v in vars(ps).values() if isinstance(v, type) and issubclass(v, _BM) and v is not _BM]
    assert schemas
    for schema in schemas:
        walk(inline_schema(schema), schema.__name__)
    assert "title" in inline_schema(ps.Outline)["properties"]["chapters"]["items"]["properties"]
