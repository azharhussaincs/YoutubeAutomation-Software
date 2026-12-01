# Troubleshooting

**Jobs stay "queued" forever.** No worker is running, or none has capacity for that resource class.
Start `uv run python -m app.jobs.worker` and check its `WORKER_CONCURRENCY_*` values.

**"No handler registered for job kind …".** The worker was started some way other than
`python -m app.jobs.worker` and the handler registry wasn't shared. Use that command; it runs through
the canonical module. Then press **Retry failed**: completed work is kept.

**A job is "running" but nothing happens.** Look at the worker log. If the worker died, the reaper
re-queues the job after `WORKER_STALE_SECONDS` (default 120 s).

**Handler code hangs on a progress update.** A handler modified the job row through `ctx.session`
(for example `ctx.job.something = …`), and autoflush locked the row. The progress and heartbeat sessions
then wait on that lock. Use `ctx.set_provider()` and `ctx.progress()`; never write to `ctx.job` directly.

**Render fails with "Timeline incomplete".** Some shot has no clip or some line has no audio in the
render's language. Check the Production tab for failed voice or clip jobs and retry them. For a new
language, run **Add language** first.

**Render fails QC.** The render's QC report (Export tab) lists the failed check, such as resolution,
duration or decode. The job completes so the report is kept. Fix the cause and create a new render.

**Burned subtitles show boxes instead of characters.** The subtitle font for that language isn't
installed on the worker host. Install the Noto font families (`fonts-noto`, `fonts-noto-cjk`,
`fonts-noto-extra`) or set a custom `subtitle_style.font`.

**`psql: password authentication failed` on port 5432.** The project uses its own Postgres on **5433**
(`docker compose up -d`). Port 5432 may be a different, system-wide server.

**Tests fail with connection errors.** The test database is `studio_test` on port 5433, created by
`scripts/init-test-db.sql` when the container starts for the first time. If the volume predates that
file, create it manually: `docker exec -it youtube3dautomation-postgres-1 createdb -U studio studio_test`.

**Uploads rejected with 415.** Uploads are checked by magic bytes, not by extension. Only real PNG,
JPEG or WebP files are accepted.

**Ollama answers but every model call fails with "llama-server binary not found".** The Ollama
installation is incomplete: the API server runs, but its model runner is missing. Reinstall Ollama
(`curl -fsSL https://ollama.com/install.sh | sh`) or restore the `lib/ollama` directory. Studio
reports this as `unavailable` and uses the next model in an explicit fallback chain, if configured.

**A local model keeps failing with "Model output did not match the schema … Field required".** On
versions before 2026-11-30, the JSON schema sent to grammar-constrained runtimes lost properties literally
named `title`, so the model could never produce them. Update the code (`inline_schema` keeps them now).
If a different field is missing, the model is too weak for that schema; use a larger one for planning.

**Planning with a local model on CPU is very slow.** That's expected: about 2–3 tokens/s for a 7B model on
a laptop CPU, so a 60-second video takes tens of minutes to plan. Calls stream, so they don't time out
while the model is making progress. Use a smaller model for `fast` tasks, a GPU, or a remote server.

**"OFFLINE MODE - No usable … model".** Offline mode is on and no local model serves that capability.
Register a local provider (see OFFLINE_MODE.md), or switch the mode. Studio will not silently use the cloud.

**"'mode' is set by an environment variable" (409 in Settings).** A value in `.env` (for example
`AI_MODE`, `LLM_PROVIDER`) wins at every start. Clear it in `.env` to manage it in the UI.

**A small local model returns invalid JSON.** Adapters retry once with the validation error. If it
still fails, raise `num_ctx` (Ollama model config), use a larger model for planning tasks (set its
`quality_tier` higher), or pin a stronger model for `llm`.
