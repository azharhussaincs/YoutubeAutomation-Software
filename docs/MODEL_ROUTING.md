# Model routing

The pipeline never names a vendor or a model. It asks the **AI gateway** for a
*capability* and a *task*:

```python
ai = await ctx.ai()                                   # per job: policy resolved once
result, gen = await ai.structured("chapter", request) # LLM, task "chapter"
media, gen  = await ai.image(request, out_dir)        # image
speech, gen = await ai.speech(request, out_dir)       # TTS
```

The **router** (`app/ai/router.py`) decides which model serves it. The **gateway**
(`app/ai/gateway.py`) runs the call, applies fallback, enforces offline mode and writes a
`GenerationRecord`.

```
capability + task + language
        │
        ▼
effective policy  =  system policy  ⊕  project override      (system OFFLINE always wins)
        │
        ▼
candidates  = every registered model for the capability, each marked eligible or not, with reasons:
              provider/model disabled · adapter can't do the capability · dev disabled ·
              mode/location rules · recent health (auth/config error, offline) ·
              language unsupported · context window too small · hardware requirements unmet
        │
        ▼
ranking     = pinned models first (in pinned order), then by profile score
        │
        ▼
chain       = pinned models exactly    — or —    ranked models in the primary's location class
              (fallback=none → first only)
        │
        ▼
gateway     = try the chain in order; fall back only on availability errors; record what ran
```

## Capabilities

`llm`, `image`, `video`, `tts`, `music`, `sfx`, `embedding`, `vision`, `transcription`.
Each capability has its own contract in `app/providers/base.py`. There is no global "AI model" setting.

## Policies

| Field | Values | Meaning |
|---|---|---|
| `mode` | `cloud` · `local` · `hybrid` · `offline` | Which locations are allowed (see below) |
| `profile` | `high_quality` · `balanced` · `fast` · `local` · `offline` · `custom` | How candidates are ranked; `local`/`offline` also set the mode; `custom` uses **only** pinned models |
| `fallback` | `chain` · `none` | Whether later models in the chain may be tried |
| `allow_dev` | bool | Whether the development (FFmpeg placeholder) provider may be used. It is always ranked last. |
| `capabilities.<cap>.models` | ordered model ids | Pin an exact chain |
| `capabilities.<cap>.location` | `any` · `local` · `cloud` | Per-capability location in **hybrid** mode |
| `capabilities.<cap>.fallback` | bool | Per-capability fallback switch |

The **system policy** is the row with `project_id IS NULL`. A **project policy** overrides it field by field
(`inherit` keeps the system value). The one exception: a system-wide `offline` mode cannot be loosened by a project.

### Modes

* **cloud**: cloud models (plus dev, if allowed).
* **local**: local models only (endpoint on loopback or a private network).
* **hybrid**: per-capability `location` preference, for example LLM local, video cloud. `any` prefers local on ties.
* **offline**: local only, **enforced at call time** as well (see [OFFLINE_MODE.md](OFFLINE_MODE.md)).

### Profiles and task hints

Each model carries `quality_tier`, `speed_tier` (1–5), `priority`, and optional `cost`.

* `high_quality` ranks by quality, then priority.
* `fast` ranks by speed, then price.
* `balanced` follows **task hints**: planning tasks (`brief`, `outline`, `chapter`) rank by quality,
  `metadata` by speed, and everything else by quality + speed with a mild cost penalty, preferring local on ties.
  The expensive model is not used for every task.

## Fallback

Fallback happens **only** for errors that say the model couldn't be used at all: `unavailable`
(connection, timeout, 5xx), `auth`, `configuration` and `rate_limited`. Content-level failures
(`refused`, `invalid_output`, rejected requests) are raised, never silently retried on another
model, because another model would change the output.

Without pins, the chain stays inside the primary model's location class (local → local, cloud →
cloud), so a failure never silently moves work from your machine to the cloud. With pins, you
define the chain explicitly and may cross locations (for example `qwen (local) → Claude (cloud)`).

Every fallback is recorded in the `GenerationRecord`:
`routing.fell_back = true` and `attempts = [{provider, model, kind, error}]`.
Retries of the **same** model (for example a 503 while a model loads) are handled by the job system's backoff.

## Concurrency per provider

The gateway holds a per-provider slot around each call. `provider.config.max_concurrency` sets the
limit. Local providers default to **1** per worker process, so two chapter jobs never load two long
contexts into one CPU or GPU at once. Cloud providers are unbounded; their rate limits come back as
`rate_limited`. A call's `elapsed_ms` excludes the time spent waiting for a slot. The limit is per worker
process: when running several workers against one local runtime, also lower `WORKER_CONCURRENCY_LLM`.

## Generation records (reproducibility)

Every AI output writes one immutable `generation_records` row, committed in the same transaction as the
artifact it produced:

| Field | |
|---|---|
| `provider_slug`, `adapter`, `adapter_version` | snapshot of the provider at generation time |
| `model_id`, `model_name`, `model_version` | model as registered, plus the version or digest the provider reported (Ollama digest, OpenAI `system_fingerprint`, Anthropic model id) |
| `location`, `endpoint_type` | local / cloud / dev |
| `prompt`, `system_prompt`, `parameters`, `seed` | exactly what was sent (file inputs recorded by name) |
| `prompt_hash`, `config_hash` | hash of the request, and hash of the provider and model configuration (never the secret) |
| `output` | probed output metadata: asset id, resolution, duration, fps, sample rate, sha256 |
| `routing`, `attempts`, `usage` | mode/profile/chain/rank, fallbacks tried, tokens and latency |
| `job_id`, `target_type`, `target_id` | where it belongs |

`assets.generation_id`, `script_lines.generation_id` and `plan_documents.generation_id` link artifacts to
their record. Records do not depend on the current configuration: deleting a provider sets `model_id`
NULL but keeps the snapshot. Records backfilled for assets created before the registry existed are flagged `legacy`.

**Caching follows identity.** Input hashes for keyframes, clips, voice, music and SFX include the
serving model's identity (`provider/model@adapter.vN`). Switching models therefore regenerates on the
next request instead of reusing the old model's output, and the old take and its record stay intact.

## Adding a new model

* Local runtime: **Settings → AI providers → Discover models** (Ollama, OpenAI-compatible, video servers), or **+ Model**.
* API: `POST /api/ai/providers/{id}/models`.
* Environment: `LLM_PROVIDER=<provider>` with `LLM_MODEL=<model id>` registers and pins it at startup.

Then set its tiers, context window, languages, cost and hardware requirements, so the router can rank it.
Moving from Qwen 2.5 to Qwen 3, or from one API model to another, is a data change. A new adapter is needed only
when the API protocol itself is new.

## Explaining a decision

* `GET /api/ai/overview`: for each capability, the chain and every candidate with its eligibility reasons.
* `GET /api/projects/{id}/ai/route?capability=llm&task=chapter`: the chain for one task in one project.
* The project's **AI models** tab and Settings show the same information.
