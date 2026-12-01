# Deployment

## Topology

```
            ┌──────────── reverse proxy (TLS, static frontend, /api → API) ────────────┐
browser ───▶│  frontend/dist (static)          API × N (uvicorn, stateless)             │
            └──────────────────────────────────────┬────────────────────────────────────┘
                                                   │
                                   PostgreSQL (state + job queue)
                                                   │
            worker pools: CPU render hosts · GPU hosts (video/image) · API-bound (llm/tts)
                                                   │
                               shared storage (NFS today, S3-compatible next)
```

* **API** processes are stateless. Run several behind the proxy. The in-process rate limiter is
  per process, so use a shared (Redis) limiter when running more than one replica.
* **Workers** can run anywhere that reaches Postgres and storage. Specialize them with concurrency
  variables, for example a GPU box with `WORKER_CONCURRENCY_VIDEO=1 WORKER_CONCURRENCY_CPU=0 WORKER_CONCURRENCY_LLM=0`.
  Claiming uses `SKIP LOCKED`, so any number of workers is safe.
* **Storage** is local paths today; every worker and API host must see the same `STORAGE_PATH`.
  An S3 backend only needs to implement `StorageBackend`.

## Checklist

- `ENVIRONMENT=production`, a strong `SECRET_KEY` (48+ random bytes), and an exact `CORS_ORIGINS`
- `ALLOW_REGISTRATION=false` after creating accounts, if the instance is private
- `uv run alembic upgrade head` on deploy, before new code starts
- Serve `frontend/dist` with `Content-Security-Policy: default-src 'self'; media-src 'self' blob:; img-src 'self' data:`
- Postgres backups: assets are referenced by ID, so back up the DB and storage together
- Collect stdout JSON logs. Every job log line includes `job_id`, `kind`, `project_id`, `provider`,
  `model`, `attempt` and `duration_s`.

## Render performance

The final encode uses x264 `medium` at CRF 18. On CPU it runs at roughly 1× real time per render at
1080p (measured on a 12-core machine with two renders in parallel). For long videos:

* add CPU render workers (`WORKER_CONCURRENCY_CPU`), or
* add an NVENC or QSV encoder option to render profiles (planned) on GPU hosts.

Per-shot normalized segments are cached in `WORK_PATH/cache`, so re-renders after small edits are
much faster. The cache is derived data and safe to delete.

## Storage garbage collection

Deleting a project removes its rows. Files of deleted assets are not removed automatically yet; run a
periodic sweep that deletes storage keys absent from `assets.storage_key` (planned as a maintenance job).
