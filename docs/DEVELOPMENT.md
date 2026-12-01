# Development

## Layout

```
backend/   FastAPI app, workers, migrations, tests (uv, Python 3.12)
frontend/  React 19 + TypeScript + Vite app (pnpm)
docs/      architecture and operations docs
docker-compose.yml   PostgreSQL 16 (port 5433) with a studio_test database for tests
```

## First run

```bash
cp .env.example .env
```

```bash
docker compose up -d
```

```bash
cd backend && uv sync && uv run alembic upgrade head
```

```bash
cd frontend && pnpm install
```

Run three processes: `uv run uvicorn app.main:app --reload --port 8000` and
`uv run python -m app.jobs.worker` (both in `backend/`), plus `pnpm dev` (in `frontend/`).
Vite proxies `/api` to port 8000, so the browser only talks to its own origin.

`.claude/launch.json` defines `api` and `web` launch configs; the worker runs separately.

## Tests

Backend tests run against the **real** Postgres test database (`studio_test`) and real FFmpeg:

```bash
cd backend && uv run pytest
```

* `test_units.py`: subtitles, timing, QC rules, prompt compiler, storage traversal, upload sniffing
* `test_queue.py`: dependencies, retry and backoff, blocking and unblocking, concurrent workers, stale-job reaping, cancellation
* `test_pipeline_integration.py`: prompt → plan → generate → 16:9 and 9:16 renders → QC, plus resume and regenerate-one-shot
* `test_api.py`: auth, isolation between users, validation, upload security, generate/render/edit/revert, localization, extension
* `test_ai.py`: adapters (Ollama, OpenAI-compatible, Anthropic stub), registry and versions, health statuses, routing
  profiles and task hints, offline/hybrid, availability-only fallback, hardware filters, admin API and secret
  safety, project overrides, full pipeline on a local LLM with provenance, regeneration with a new model,
  retry via the job system, and a guard against hardcoded model ids. HTTP providers are emulated with
  `httpx.MockTransport` (`app.providers.http.TRANSPORT_OVERRIDE`), so no network or paid API is needed.

The suite downgrades and upgrades the test database's migrations at start, so migrations are tested too.

```bash
cd frontend && pnpm test && pnpm typecheck && pnpm build
```

## Conventions

* Routers are thin. Business logic lives in `services/`, long-running work in `jobs/handlers/`.
* Handlers do their domain writes in `ctx.session`, which commits **together with** job completion.
  Never modify the job row from the handler session: use `ctx.progress()` and `ctx.set_provider()`.
  An early write locks the row and blocks heartbeats (see TROUBLESHOOTING).
* Use `NonRetryableError` for failures that a retry cannot fix.
* Every generated file goes through `services.assets.store_file()`, which records an `Asset` row with
  probed metadata. Never reference media by path.
* Schema changes go through Alembic: `uv run alembic revision --autogenerate -m "..."`, then review the file.
* Lint: `uv run ruff check app tests` and `pnpm lint`.

## AI providers in development

* Pipeline code calls `await ctx.ai()` and a capability helper (`structured`, `image`, `video`, `speech`,
  `music`, `sfx`, `embed`, `transcribe`), then passes `generation=gen` to `store_file()`. Never import an adapter in a handler.
* Local LLM: `OLLAMA_BASE_URL=http://localhost:11434` plus `LLM_PROVIDER=ollama` and `LLM_MODEL=<model>` (see OFFLINE_MODE.md).
* Claude: `ANTHROPIC_API_KEY=…`, then pin a model in Settings or set `LLM_PROVIDER=anthropic` and `LLM_MODEL=<id>`.
* Tests start from an unpinned registry that contains only the dev provider (`tests/conftest.py`).
