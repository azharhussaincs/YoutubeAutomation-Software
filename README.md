# Studio: AI 3D Video Production for YouTube

Studio turns a prompt into a finished YouTube video, for long-form 16:9 or for Shorts.
The steps run as a resumable production pipeline:

```
prompt(s) → creative brief → outline + character/environment bibles → chapters → scenes → shots
         → narration/dialogue (TTS, measured) → keyframes → animated clips → music/SFX
         → subtitles from real timings → assembly per format & language → QC → MP4 + SRT/VTT + metadata
```

It is a **modular monolith**: a React app, a FastAPI API and worker processes. They share a PostgreSQL
database that also serves as the durable job queue.

**Models are replaceable components.** The pipeline asks for a *capability* (LLM, image, video, TTS,
music, SFX, embeddings, vision, transcription), never a vendor. A database-backed provider and model
registry plus a router choose the model for each task under a **Cloud / Local / Hybrid / Offline**
mode and a quality/speed profile, with health checks, fallback chains and full per-generation
provenance. Claude, OpenAI, Ollama (for example Qwen), vLLM, llama.cpp, LocalAI or a custom video
server are configured, not coded in. See [MODEL_ROUTING.md](docs/MODEL_ROUTING.md).

> **Status.** The full pipeline runs end to end and is tested.
> * **LLM:** Ollama, OpenAI-compatible (local or cloud) and Anthropic adapters are implemented.
> * **Other capabilities:** OpenAI-compatible adapters cover image, TTS, embeddings and transcription,
>   and a generic HTTP protocol covers video.
> * **No real model ships for images, video, voice or music yet.** Until you configure one, these
>   capabilities use the **Development / Test** provider. It renders real, verified media with FFmpeg,
>   is labelled as not AI everywhere, and keeps the pipeline testable without paid APIs.

## Quick start

Prerequisites: Docker, Python 3.12 + [uv](https://docs.astral.sh/uv/), Node 20+ + pnpm, FFmpeg 4.4+.

```bash
cp .env.example .env            # then set SECRET_KEY
```

```bash
docker compose up -d            # PostgreSQL 16 on localhost:5433
```

```bash
cd backend && uv sync && uv run alembic upgrade head
```

```bash
cd backend && uv run uvicorn app.main:app --port 8000      # API
```

```bash
cd backend && uv run python -m app.jobs.worker              # worker (a separate terminal)
```

```bash
cd frontend && pnpm install && pnpm dev                     # http://localhost:5173
```

Register in the web app; the first account becomes the admin. Then open **AI providers** to connect
models. For example, set `OLLAMA_BASE_URL=http://localhost:11434` and `LLM_PROVIDER=ollama`,
`LLM_MODEL=qwen2.5:7b` in `.env`.

## Documentation

| Doc | Contents |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | Assessment, design decisions, data model, phases |
| [VIDEO_PIPELINE.md](docs/VIDEO_PIPELINE.md) | Every stage, job kinds, timing, rendering, QC |
| [PROVIDERS.md](docs/PROVIDERS.md) | Provider/model registry, adapters, configuring cloud & local, adding a provider |
| [MODEL_ROUTING.md](docs/MODEL_ROUTING.md) | Capabilities, policies, profiles, fallback, generation records |
| [OFFLINE_MODE.md](docs/OFFLINE_MODE.md) | Offline / local / hybrid modes, Ollama & OpenAI-compatible setup, hardware |
| [API.md](docs/API.md) | REST and SSE endpoints |
| [DEVELOPMENT.md](docs/DEVELOPMENT.md) | Local setup, tests, conventions |
| [ENVIRONMENT.md](docs/ENVIRONMENT.md) | Every configuration variable |
| [DEPLOYMENT.md](docs/DEPLOYMENT.md) | Production topology, scaling, GPU workers |
| [TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | Common problems and fixes |
| [PROJECT_AUDIT.md](docs/PROJECT_AUDIT.md) | Feature completion matrix, verified vs mocked, production-readiness gaps |

## Originality and rights

Studio is built for **original** content. Scripts, visuals and music are generated per project.
Uploaded references require the user to confirm they hold the rights. Assets carry license and
provenance metadata. There is no feature that downloads or re-uploads other people's videos.
Studio does not guarantee YouTube monetization, which depends on YouTube's policies and your channel.
# YoutubeAutomation-Software
