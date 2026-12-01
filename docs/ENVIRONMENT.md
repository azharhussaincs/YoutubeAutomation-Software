# Environment variables

Settings are read from the environment and from `.env` in `backend/` or the repository root
(`app/config.py`). Secrets are read only on the server. `.env` is git-ignored; `.env.example` is the template.

| Variable | Default | Purpose |
|---|---|---|
| `ENVIRONMENT` | `development` | `production` refuses to start with the default `SECRET_KEY` |
| `LOG_LEVEL` | `INFO` | JSON logs to stdout |
| `DATABASE_URL` | `postgresql+asyncpg://studio:studio@localhost:5433/studio` | |
| `STORAGE_BACKEND` | `local` | storage implementation |
| `STORAGE_PATH` | `./data/storage` | asset root (never exposed to clients) |
| `WORK_PATH` | `./data/work` | job scratch space and render segment cache |
| `SECRET_KEY` | dev value | signs access tokens and media URLs. **Must be set.** |
| `ACCESS_TOKEN_MINUTES` | `1440` | |
| `CORS_ORIGINS` | `["http://localhost:5173", …]` | JSON list |
| `MAX_UPLOAD_MB` | `25` | reference image limit |
| `RATE_LIMIT_PER_MINUTE` | `120` | per user and route group; generation routes use a fraction |
| `ALLOW_REGISTRATION` | `true` | |
| `AI_MODE` | — | `cloud` · `local` · `hybrid` · `offline`. If set, it wins over the UI. |
| `AI_PROFILE`, `AI_FALLBACK`, `AI_ALLOW_DEV` | — | Routing profile, `chain`/`none`, dev provider on/off |
| `<CAP>_PROVIDER`, `<CAP>_MODEL` | — | Default and pinned model per capability (`LLM`, `IMAGE`, `VIDEO`, `TTS`, `MUSIC`, `SFX`, `EMBEDDING`, `VISION`, `TRANSCRIPTION`). `PROVIDER_<CAP>` is a legacy alias. |
| `OLLAMA_BASE_URL` | — | Registers provider `ollama` |
| `OPENAI_COMPAT_BASE_URL`, `OPENAI_COMPAT_API_KEY` | — | Registers provider `openai-compatible` (vLLM, llama.cpp, LocalAI, LM Studio…) |
| `VIDEO_SERVER_URL`, `VIDEO_SERVER_API_KEY` | — | Registers provider `video-server` (Studio Video Protocol v1) |
| `ANTHROPIC_API_KEY` | — | Registers provider `anthropic` (models from `app/ai/catalog.json`) |
| `OPENAI_API_KEY` | — | Registers provider `openai` |
| `<ANY>_API_KEY` / `<ANY>_TOKEN` | — | Secrets that UI-registered providers reference **by name** (`secret_ref`) |
| `AI_HEALTH_INTERVAL_S` | `300` | Worker health-check interval |
| `WORKER_POLL_SECONDS` | `0.5` | |
| `WORKER_HEARTBEAT_SECONDS` | `10` | |
| `WORKER_STALE_SECONDS` | `120` | a running job with no heartbeat for this long is re-queued |
| `WORKER_CONCURRENCY_{LLM,IMAGE,VIDEO,TTS,CPU}` | `2,2,2,4,2` | per-process concurrency by resource class; `0` disables a class on that worker |
| `FFMPEG_BIN`, `FFPROBE_BIN` | `ffmpeg`, `ffprobe` | |
| `FFMPEG_THREADS` | `0` | 0 lets FFmpeg decide |

Project-level production settings (fps, max shot length, reframe mode, music/SFX, subtitle mode and style,
render profiles, narrator voice) are stored per project in `projects.settings`, not in the environment.
