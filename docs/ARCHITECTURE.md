# Architecture

This document is the architecture assessment and the reference design for the
platform. It explains what exists, why each technical choice was made, and how
the parts fit together.

---

## 1. Assessment of the starting point

| Item | Finding (2026-11-30) |
|---|---|
| Project directory | **Empty**. No code, no git repo, no docs. Greenfield. |
| Python | 3.10 (system), 3.11, 3.12 available; `uv` 0.11 installed |
| Node | v24, npm 11, pnpm 12 |
| PostgreSQL | System 14 running, credentials unknown → project ships its own Postgres 16 via Docker Compose (port 5433) |
| Redis | Not installed (image available via Docker) — **not required** by the design below |
| FFmpeg | 4.4.2 with `libx264`, `libx265`, `aac`, `libass` (`subtitles`), `loudnorm`, `drawtext` |
| GPU | None detected (`nvidia-smi` missing) → CPU rendering by default, GPU workers are a deployment option |
| Local TTS | None (no espeak/piper) |

**Reusable:** nothing in the repo; the host toolchain (FFmpeg, Docker, uv, pnpm) is good enough to build and test the full render path locally.

**Risks**

1. *Generative video quality and consistency are provider-limited.* Text/image-to-video models produce short clips (typically 4–10 s) and drift in character identity. The platform must treat a "shot" as the atomic generation unit and assemble long videos from many shots; consistency is pursued through reference images, deterministic prompt construction and seeds, not guaranteed.
2. *Cost and latency.* A 60-minute video can be 400–900 shots. Generation must be resumable, cached by input hash, rate-limited per provider, and estimated before it starts.
3. *Storage growth.* Every take is kept for versioning. Storage is behind an interface so it can move to S3-compatible object storage.
4. *No local TTS / video model on this machine.* The development providers generate real, verifiable media with FFmpeg (title cards, motion, tones) so the full pipeline, timing, subtitles, mixing and QC can be exercised end to end. They are labelled `dev` everywhere and never presented as real generation.

---

## 2. Technology choices

| Concern | Choice | Why |
|---|---|---|
| API | FastAPI + Pydantic v2 | Requested; typed contracts, OpenAPI for the frontend |
| ORM / migrations | SQLAlchemy 2.0 (async) + Alembic | Mature, typed, migration-first |
| Database | PostgreSQL 16 | Requested; JSONB for flexible plan metadata; `SKIP LOCKED` for the queue |
| Job queue | **Postgres-backed queue** (own table, `FOR UPDATE SKIP LOCKED`) | Job state lives in the same transaction as domain state, so "shot done + job done" is atomic. Durable, inspectable with SQL, supports dependencies (DAG), retries with backoff, priorities, per-resource concurrency. No extra infra. Redis can be added later for pub/sub fan-out if many API nodes need it. |
| Progress streaming | Server-Sent Events from `job_events` | Simple, proxy-friendly, one-directional (which is all progress needs) |
| Media | FFmpeg/ffprobe via subprocess | Industry standard; every output is probed, never trusted |
| AI models | Capability-based provider/model registry in Postgres, router + gateway (`app/ai/`) | Any model (cloud API, Ollama, OpenAI-compatible local servers, custom HTTP) is a replaceable component; see §15 |
| Frontend | React 19 + TypeScript + Vite, TanStack Query, React Router, Zustand for editor state | Fast dev loop, typed API client, cache/invalidation for live progress |
| Styling | Hand-written CSS design system (CSS variables, dark "studio" theme) | Professional editor look without a heavy UI kit lock-in |
| Tests | pytest + httpx AsyncClient against real Postgres; Vitest + Testing Library | Tests exercise real SQL, real FFmpeg |
| Packaging | `uv` (backend), `pnpm` (frontend), Docker Compose for services | Reproducible |

---

## 3. System overview

```
React SPA ──HTTP/SSE──▶ FastAPI (API layer: auth, validation, rate limits)
                           │
                           ▼
                    Domain services (modular monolith)
   projects · planning · characters · assets · timeline · renders · languages
                           │  enqueue (same DB transaction)
                           ▼
                 PostgreSQL ── generation_jobs (DAG, SKIP LOCKED)
                           │
                           ▼
          Worker processes (N per host, per-resource concurrency limits)
                           │
          ┌────────────────┼──────────────────────────┐
          ▼                ▼                          ▼
   Provider registry   Media toolkit (FFmpeg)    Storage (local / S3)
   LLM·Image·Video·     probe·concat·mix·          content-addressed keys,
   TTS·Music·SFX        subtitles·encode           DB-tracked assets
```

A single codebase runs as two process types: `api` and `worker`. Both import
the same domain packages; boundaries are Python packages, not network hops.

---

## 4. Directory structure

```
Youtube3dAutomation/
├── backend/
│   ├── pyproject.toml
│   ├── alembic.ini, migrations/
│   ├── app/
│   │   ├── main.py               FastAPI app factory
│   │   ├── config.py             Settings (env)
│   │   ├── db.py                 engine/session
│   │   ├── models/               SQLAlchemy entities (one module per aggregate)
│   │   ├── schemas/              Pydantic API contracts
│   │   ├── api/                  routers (thin)
│   │   ├── services/             domain logic (projects, planning, timeline, renders…)
│   │   ├── jobs/                 queue, worker, handlers (one per job kind)
│   │   ├── providers/            interfaces + adapters (dev, anthropic, …)
│   │   ├── media/                ffmpeg/ffprobe toolkit, subtitles, mixing, QC
│   │   ├── storage/              storage backends
│   │   ├── languages/            language registry
│   │   └── styles/               visual style registry
│   └── tests/
├── frontend/
│   └── src/{api,components,features,pages,styles}
├── docs/
├── docker-compose.yml
└── .env.example
```

---

## 5. Data model

All IDs are UUIDv4. All rows carry `created_at`/`updated_at`. Media is never
referenced by path — only by `asset_id`; the storage key is internal.

```
users ─< projects ─< project_versions          (snapshots for revert)
            │
            ├─< prompts                         (ordered user instructions)
            ├─< plan_documents                  (brief, outline, audio plan … editable)
            ├─< characters ─< character_references ─> assets
            ├─< environments
            ├─< chapters ─< scenes ─< shots ─< shot_takes ─> assets (keyframe, clip)
            │                         │
            │                         ├─< script_lines (narration/dialogue, per language)
            │                         │        └─> assets (voice audio)
            │                         └─< shot_characters >─ characters
            ├─< audio_cues (music / sfx / ambience) ─> assets
            ├─< subtitle_tracks ─> assets (srt/vtt)
            ├─< renders (language × profile) ─> assets (mp4), qc_report
            ├─< assets
            └─< generation_jobs ─< job_dependencies
                        └─< job_events
```

Key design points:

* **Takes, not overwrites.** Regenerating a shot creates a new `shot_take`; `shots.current_take_id` points at the selected one. Old takes stay for revert.
* **Language-independent visuals, language-dependent audio.** `script_lines` are keyed by `(shot, language)`; takes are not. A Urdu version reuses every visual take and regenerates only voice and subtitles.
* **Input hashing.** Each generated artifact stores `input_hash` = SHA-256 of everything that affects it (prompt text, style, character refs, provider, model, params). A job whose target already has a valid artifact with the same hash is a no-op. This gives resume, selective regeneration and caching from one mechanism.
* **Project versions** are JSON snapshots of the structure (chapters → scenes → shots with take IDs and line IDs). Reverting restores structure; no media is regenerated.

---

## 6. Video generation pipeline

```
prompt(s)
  └─ plan.brief        LLM → creative brief (audience, tone, structure, length)
  └─ plan.outline      LLM → chapters with target durations + character & environment bible
  └─ plan.chapter[i]   LLM → scenes → shots (visual prompt, camera, narration/dialogue lines)   (parallel per chapter)
        └─ per shot:
             voice.line[j]    TTS per line → measured audio duration          (parallel)
             visual.keyframe  image provider with character/environment references
             visual.clip      video provider; duration = max(planned, voice)  (parallel, GPU/API-limited)
  └─ audio.music       music provider per mood segment (optional)
  └─ subtitles.build   cues from *measured* line timings (word-level when TTS returns alignment)
  └─ render.assemble   per (language, profile): reframe → concat → mix (ducking) → burn subs → encode
  └─ render.qc         ffprobe validation; render is "completed" only if QC passes
  └─ render.metadata   title, description, tags, chapters (from real timeline), thumbnail prompt
```

Each arrow is a row in `generation_jobs` with explicit dependencies. Workers pick
any job whose dependencies are complete.

### Long-video strategy

* Target duration is distributed top-down: outline assigns chapter durations; each chapter call assigns scene and shot durations within its budget (shots 3–10 s by default, configurable per provider's max clip length).
* Planning is hierarchical so no single LLM call has to produce a 60-minute script; each chapter call gets the brief, outline, bibles and a summary of the previous chapter for continuity.
* The *real* timeline is computed from measured media durations, never from plan estimates. When narration runs long, the shot is extended (hold / slow motion / extra generation) rather than cut.
* Final assembly concatenates per-scene intermediate renders, so changing one shot re-encodes one scene segment plus the final concat/mux, not the whole film.

### Continuation / extension

"Continue for 5 more minutes" creates a new `prompt` of kind `continuation`; the planner receives the existing brief, bibles, last chapter summaries and produces new chapters appended to the outline. Existing chapters are untouched.

---

## 7. Job / queue architecture

`generation_jobs`: `kind`, `status` (`queued|running|completed|failed|cancelled|retrying|blocked`), `priority`, `attempts/max_attempts`, `run_after` (backoff), `resource_class` (`llm`, `image`, `video`, `tts`, `cpu`), `locked_by`, `heartbeat_at`, `progress`, `payload`, `result`, `error`, `provider`, `model`, timing columns.

* **Claim**: `SELECT … WHERE status IN ('queued','retrying') AND run_after <= now() AND all deps completed ORDER BY priority, created_at FOR UPDATE SKIP LOCKED LIMIT 1`.
* **Concurrency**: each worker runs an asyncio pool with a semaphore per `resource_class`, configured in env (e.g. `WORKER_CONCURRENCY_VIDEO=2`). Providers may impose their own rate limits.
* **Retries**: exponential backoff with jitter; non-retryable errors (validation, policy) fail immediately.
* **Crash recovery**: heartbeat every 10 s; a reaper re-queues `running` jobs with stale heartbeats.
* **Failure isolation**: a failed shot fails only its own job and blocks downstream jobs (`blocked`). Retrying it un-blocks the rest. Completed work is never redone.
* **Cancellation**: cooperative; handlers check a cancel flag between steps.
* **Observability**: `job_events` log every transition with structured fields (job, project, target, provider, model, attempt, duration, error). The same fields go to structured JSON logs.

---

## 8. Provider abstraction

Superseded by the model registry and router described in §15, [PROVIDERS.md](PROVIDERS.md) and
[MODEL_ROUTING.md](MODEL_ROUTING.md). The capability contracts in `app/providers/base.py` remain the
stable interface. Configuration moved from `PROVIDER_<CAP>` env vars to database rows plus `.env`
bootstrap; the old variables still work as aliases.

---

## 9. Character & scene consistency

* **Character Bible**: each character has structured appearance fields, reference images (uploaded assets), a canonical *identity prompt* compiled from those fields, a fixed seed, and an assigned voice.
* **Prompt compiler**: shot prompts are built deterministically: `style prefix + environment block + character identity blocks + shot action + camera` — the LLM writes only the shot-specific part, the rest comes from the bibles, so descriptions cannot drift between scenes.
* **Reference workflows**: providers that accept reference images receive the character's references (and the previous shot's last frame for continuity within a scene).
* **Environment Bible**: lighting, time of day, weather, palette, architecture, props per environment; scenes reference an environment ID and may override fields.
* Consistency depends on the underlying model; the platform maximizes it but does not promise perfect identity preservation.

---

## 10. Multilingual strategy

* `languages/` registry: BCP-47 code, English and native names, direction (RTL for ar/ur/fa), script, subtitle font family, and per-provider voice availability. Adding a language is a data change.
* Script generation happens in the project's primary language. A *localization* job translates `script_lines` into a target language (LLM), preserving timing hints; TTS then synthesizes per language.
* Visuals, music and SFX are shared across languages. Each render is `(language, profile)`.
* Subtitles use fonts that cover the script (Noto families); RTL text is handled by libass.

---

## 11. Rendering strategy

* **Render profiles** are data: `youtube_1080p` (1920×1080), `youtube_720p`, `shorts_1080` (1080×1920), `square_1080`, `portrait_4_5` (1080×1350), each with fps, codec (`h264`/`h265`), CRF, preset, audio bitrate.
* **Reframing**: when a take's aspect differs from the target, the renderer uses a blurred-background fit (no content cropped) or center-crop (configurable). Providers that support it can generate native-aspect takes.
* **Audio**: narration/dialogue bus, music bus with sidechain ducking under voice, SFX bus; final `loudnorm` to −14 LUFS integrated (YouTube's playback target), true peak −1 dBTP, 48 kHz AAC.
* **Encode**: H.264 High profile, `yuv420p`, `+faststart` MP4 (H.265 optional).
* **QC** (`media/qc.py`): probes every input and the output: streams present, codecs, resolution = profile, fps, sample rate, duration ≈ timeline, no zero-length shots, no timeline overlap, subtitle cues inside duration and monotonically ordered, file decodes (sampled frame decode).

---

## 12. Security

* JWT bearer auth (access token), Argon2 password hashing, per-project ownership checks in every query.
* Uploads: size limit, MIME sniffing by magic bytes (not extension), image re-validation with Pillow, random storage keys, original filename stored only as metadata.
* Storage keys are generated server-side; the API serves media by asset ID through an authorized endpoint; filesystem paths never leave the server.
* Rate limiting per user on mutating and generation endpoints.
* CORS restricted to configured origins; secrets only in env; `.env` git-ignored.

---

## 13. Testing strategy

* **Unit**: prompt compiler, duration allocation, subtitle timing, input hashing, language registry, upload validation.
* **DB/API**: real Postgres (separate test database), per-test transaction rollback.
* **Jobs**: claim/dependency/retry/backoff/stale-recovery tests with concurrent workers.
* **Integration**: create project → plan (dev LLM) → generate (dev providers) → render → QC → MP4 probed for codec, resolution, duration, audio.
* **Frontend**: component tests for wizard, timeline, progress; API mocked at fetch level.

---

## 14. Development phases

1. **Foundation** (this phase): config, DB models + migration, auth, projects, assets/uploads, languages, styles, job queue + worker, provider interfaces + dev providers + Anthropic LLM, planning pipeline, TTS → subtitles → render → QC, SSE progress, React shell (dashboard, wizard, workspace with pipeline/timeline/preview), tests, docs.
2. **Editing**: scene/shot editing UI, take selection, per-shot regeneration with downstream invalidation, prompt reordering, project versions & revert.
2b. **Model ecosystem** (done): provider/model registry, routing, offline/hybrid, health, discovery, generation records, settings UI.
3. **Real media providers**: ComfyUI image workflows, local TTS (Kokoro/Piper) with word alignment via the transcription capability, image-to-video adapters, licensed music/SFX libraries.
4. **Localization**: translation jobs, per-language renders, RTL subtitle QA.
5. **Scale**: S3 storage, multiple worker hosts, GPU pools, Redis pub/sub for SSE fan-out, metrics (Prometheus/OpenTelemetry).
6. **Publishing aids**: thumbnails, metadata editor, chapter markers, export bundles.

---

## 15. AI provider & model architecture (phase 2)

```
pipeline handler ──ai.structured("chapter", req)──▶ AIGateway ──▶ Router ──▶ chain of (provider, model)
                                                      │            ▲
                                  GenerationRecord ◀──┤            ├── RoutingPolicy (system ⊕ project)
                                  (same transaction)  │            ├── ai_models / ai_providers (+ health)
                                                      ▼            └── hardware, netguard (local vs external)
                                             Adapter (ollama | openai_compatible | anthropic | http_video | dev | …)
```

* **Tables**: `ai_providers`, `ai_models`, `ai_routing_policies` (system row + per-project rows),
  `generation_records`; `generation_id` on `assets`, `script_lines` and `plan_documents`.
  Migration `eed797005bab` seeds the dev provider and the system policy, and backfills `legacy` records for existing assets.
* **Bootstrap** (`app/ai/bootstrap.py`) syncs `.env` into the registry at API and worker start.
  Environment values win; everything else is managed in the UI.
* **Router**: modes (cloud/local/hybrid/offline), profiles, task hints, pins, eligibility reasons.
  **Gateway**: execution, availability-only fallback, offline enforcement at call time, records.
* **Health**: on demand (Test connection) and every `AI_HEALTH_INTERVAL_S` in the worker.
  Recent auth/config errors remove a provider from routing.
* **Reproducibility**: records snapshot provider, adapter version, model, model version, prompts,
  parameters, seed, hashes and probed output. Cache keys include the serving model's identity.
