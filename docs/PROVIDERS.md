# Providers

Studio is an AI video production platform with a **pluggable model ecosystem**. Claude, Qwen, Ollama,
ComfyUI or a future video model are each just one possible provider. Nothing in the production pipeline
depends on any of them.

```
Capability ─▶ Provider (DB row: adapter + endpoint + secret NAME) ─▶ Model (DB row) ─▶ Adapter class
     ▲                                                                                    │
     └──────── router picks per policy ◀── health · hardware · language · profile ───────┘
```

* **Adapter**: Python code that speaks one protocol (`app/providers/*.py`), versioned (`adapter`, `version`).
* **Provider**: a configured endpoint of an adapter (`ai_providers` table): slug, base URL, `secret_ref`
  (the *name* of an env var), location, config JSON, health.
* **Model**: a model offered by a provider for one capability (`ai_models` table): name, tiers,
  limits, languages, cost, hardware requirements, model config JSON.

Model names are never hardcoded in the application. They live in the database, in `.env`, or in the
seed catalog `app/ai/catalog.json` (suggested models for newly registered cloud providers). A test
fails if a production model id appears in `app/**/*.py`.

## Shipped adapters

| Adapter | Capabilities | Location | Use for |
|---|---|---|---|
| `dev` | llm, image, video, tts, music, sfx | dev | Development / Test placeholders (FFmpeg + templated planner). **Not AI**, labelled everywhere. |
| `ollama` | llm, embedding | local | Ollama native API: streamed `/api/chat` with JSON-schema structured output, `/api/tags` + `/api/show` discovery (context length), `num_ctx` sizing, digest as model version. **Verified with real inference** (qwen2.5:7b) |
| `openai_compatible` | llm, image, tts, embedding, transcription | local or cloud | OpenAI's API **and** vLLM, llama.cpp server, LocalAI, LM Studio, Kokoro-FastAPI/openedai-speech, whisper servers |
| `anthropic` | llm | cloud | Claude via the official SDK: structured outputs, adaptive thinking, server-side refusal fallback (configurable) |
| `http_video` | video | local or cloud | Any server implementing **Studio Video Protocol v1**: custom/local video models or a wrapper around a cloud video API |

Interfaces exist for every capability, including `vision`. Vision currently has no adapter; a
vision-capable chat model can be added by implementing `VisionProvider.describe`.

## Contracts (`app/providers/base.py`)

```python
class LLMProvider:   generate(TextRequest) · stream(TextRequest) · generate_structured(StructuredRequest[T])
class ImageProvider: generate(ImageRequest, out_dir) -> GeneratedMedia
class VideoProvider: generate(VideoRequest, out_dir) -> GeneratedMedia     # prompt, negative, refs, duration,
                                                                          # aspect, size, seed, camera, style
class TTSProvider:   synthesize(TTSRequest, out_dir) -> SpeechResult      # voice, language, speed, pitch,
                                                                          # emotion, sample_rate (+ word timings)
class MusicProvider / SFXProvider: generate(...)
class EmbeddingProvider: embed(texts) · VisionProvider: describe(...) · TranscriptionProvider: transcribe(...)

every adapter: capabilities() · health_check() · discover_models() · estimate_cost(...) · model_version()
```

Common parameters such as `temperature`, `max_tokens` and `seed` are typed fields. Provider-specific
parameters go in `request.extra`, merged over `model.config["params"]`. The DB never grows
vendor-specific columns.

Errors: `ProviderError(message, retryable, kind)` where `kind` ∈ `unavailable | auth | configuration |
rate_limited | refused | invalid_output | error`. `retryable` drives job backoff, and `kind` decides
whether fallback to another model is allowed (see [MODEL_ROUTING.md](MODEL_ROUTING.md)).

Costs come from the model registry (`ai_models.cost`, for example
`{"input_per_mtok": 2, "output_per_mtok": 10}` or `{"per_image": 0.04}`). If pricing is missing,
estimates show **Unknown**. Prices are never invented.

## Configuring providers

### From `.env` (applied at every start; environment values win)

```
AI_MODE=hybrid
LLM_PROVIDER=ollama           LLM_MODEL=qwen2.5:7b
IMAGE_PROVIDER=openai-compatible  IMAGE_MODEL=sdxl
TTS_PROVIDER=openai-compatible    TTS_MODEL=kokoro
VIDEO_PROVIDER=video-server       VIDEO_MODEL=my-video-model
OLLAMA_BASE_URL=http://localhost:11434
OPENAI_COMPAT_BASE_URL=http://localhost:8880/v1
VIDEO_SERVER_URL=http://gpu-box:9000
ANTHROPIC_API_KEY=…            # registers "anthropic" with the catalog's suggested models
OPENAI_API_KEY=…               # registers "openai" (OpenAI-compatible adapter, cloud)
```

`<CAP>_PROVIDER` accepts a provider slug or an adapter key. The model is registered if missing and
pinned as the default for that capability. The older `PROVIDER_<CAP>` variable is accepted as an alias.

### From the UI or API (Settings → AI providers)

Add provider → Test connection → Discover models (or + Model) → set tiers and limits → pin per
capability or leave on Automatic. Only admins can do this. Secrets can't be entered in the UI: a
provider stores `secret_ref`, the **name** of a server env var. Only names ending in `_API_KEY` or
`_TOKEN` are accepted (never `SECRET_KEY` or `DATABASE_URL`), so changing a provider's URL can't
exfiltrate server secrets. The API reports only `secret_configured: true/false`.

### Cloud APIs

* **Anthropic**: set `ANTHROPIC_API_KEY`. Models are seeded from `app/ai/catalog.json` (editable),
  or use **Discover**, which calls the Models API. Model config: `{"effort": "high",
  "server_fallbacks": true, "thinking": {"type": "adaptive"}}`.
* **OpenAI or any OpenAI-protocol cloud**: set `OPENAI_API_KEY`, or add a provider with adapter
  `openai_compatible`, its base URL and a `secret_ref`.

### Local runtimes

See [OFFLINE_MODE.md](OFFLINE_MODE.md): Ollama, the OpenAI-compatible servers, and hardware requirements.

## Versioned adapters

Every adapter class has `adapter` (key) and `version`. Provider rows store `adapter_version`, and
every generation record stores the adapter and version that produced it. When a vendor changes its
API:

1. Add `FooProviderV2` with `version = 2` and register it as a new `AdapterSpec`.
2. New providers use the latest version. Existing provider rows keep `adapter_version = 1` until an
   admin migrates them.
3. To retire v1, map it with `registry.COMPAT[("foo", 1)] = ("foo", 2)`. Old rows keep working and old
   records still say v1 produced them.

## Example: add a completely new provider without touching the video pipeline

Say there is a new cloud video API, "Acme Video", with a submit-then-poll REST API.

**Option A: no Python at all.** Run (or write) a small server that implements Studio Video Protocol v1
(`POST /generate`, `GET /jobs/{id}`, `GET /health`, documented in `app/providers/http_video.py`) and
forwards to Acme. Then:

```
VIDEO_SERVER_URL=http://localhost:9100        VIDEO_SERVER_API_KEY=…
VIDEO_PROVIDER=video-server                   VIDEO_MODEL=acme-gen-3
```

**Option B: a native adapter (about 60 lines).**

```python
# app/providers/acme_video.py
class AcmeVideo(VideoProvider):
    adapter, version = "acme_video", 1

    def capabilities(self):
        return Capabilities(max_clip_seconds=self.ctx.model_config.get("max_clip_seconds", 10),
                            reference_images=True, aspect_ratios=["16:9", "9:16", "1:1"])

    async def health_check(self):
        ...  # GET /v1/account -> HealthResult("online") / ("auth_error") …

    async def generate(self, req: VideoRequest, out_dir: Path) -> GeneratedMedia:
        async with make_client(self.ctx) as c:               # base_url + bearer secret from the registry
            job = (await c.post("/v1/videos", json={"model": self.model, "prompt": req.prompt,
                                                    "duration": req.duration_s, "seed": req.seed,
                                                    **req.extra})).json()
            ...                                              # poll, download to out_dir
        return GeneratedMedia(path, "video/mp4", self.name, self.model, req.seed)
```

```python
# app/providers/registry.py — one entry
AdapterSpec("acme_video", 1, "Acme Video", "Acme cloud video API", {"video": acme_video.AcmeVideo},
            "cloud", "https://api.acme.example", "required")
```

Then in Settings → Add provider (adapter *Acme Video*, secret `ACME_API_KEY`) → + Model
`acme-gen-3` → pin it for Video. **No pipeline code changes.** `shot.clip` calls
`ai.video(request)`, the asset is probed and QC'd as before, and the generation record says
`acme/acme-gen-3 @ acme_video.v1`.

## Development provider

The `dev` provider stays for tests and pipeline development. It's a separate location class
(`dev`), always ranked **after** real models, can be disabled (`AI_ALLOW_DEV=false` or Settings), and
every asset it creates is labelled **Development / Test** in the UI and flagged `is_dev` in records.
