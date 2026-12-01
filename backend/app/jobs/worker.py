"""Worker process: claims jobs and runs handlers with per-resource concurrency limits.

Run with:  uv run python -m app.jobs.worker
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import socket
import time
import traceback
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.db import session_factory
from app.jobs import queue
from app.logging_setup import configure_logging
from app.models import GenerationJob
from app.models.enums import JobStatus, ResourceClass
from app.providers.base import ProviderError

log = logging.getLogger("worker")


class JobCancelled(Exception):
    pass


class NonRetryableError(Exception):
    """Raise from a handler for errors that retrying cannot fix (bad input, policy)."""


@dataclass
class JobContext:
    job: GenerationJob
    session: AsyncSession  # handler's unit of work; committed with job completion
    sessions: async_sessionmaker[AsyncSession]
    workdir: Path
    provider: str | None = None
    model: str | None = None
    _cancelled: asyncio.Event = field(default_factory=asyncio.Event)
    _ai: Any = None

    async def ai(self) -> Any:
        """The AI gateway for this job (routing policy resolved once per job)."""
        if self._ai is None:
            from app.ai.gateway import AIGateway

            self._ai = await AIGateway.create(self.session, project_id=self.job.project_id, job_id=self.job.id)
        return self._ai

    def used(self, gen: Any) -> Any:
        """Record on the job which provider/model actually produced the result."""
        self.provider, self.model = gen.provider_slug, gen.model_name
        return gen

    @property
    def payload(self) -> dict[str, Any]:
        return self.job.payload

    async def progress(self, value: float, message: str = "") -> None:
        async with self.sessions() as s:
            await queue.set_progress(s, self.job.id, value, message)
            await s.commit()
        self.check_cancelled()

    def check_cancelled(self) -> None:
        if self._cancelled.is_set():
            raise JobCancelled()

    def set_provider(self, provider: str, model: str) -> None:
        # Kept on the context, written with the completion: the handler session must never
        # touch the job row early, or concurrent progress/heartbeat updates would block on it.
        self.provider, self.model = provider, model


Handler = Callable[[JobContext], Awaitable[dict[str, Any] | None]]
FailureHook = Callable[[AsyncSession, GenerationJob], Awaitable[None]]
HANDLERS: dict[str, Handler] = {}
FAILURE_HOOKS: dict[str, FailureHook] = {}


def handler(kind: str) -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        HANDLERS[kind] = fn
        return fn

    return deco


def on_failure(kind: str) -> Callable[[FailureHook], FailureHook]:
    """Register a hook that updates domain state when a job of `kind` fails for good."""

    def deco(fn: FailureHook) -> FailureHook:
        FAILURE_HOOKS[kind] = fn
        return fn

    return deco


def load_handlers() -> None:
    # Importing registers handlers via the decorator.
    from app.jobs.handlers import localize, pipeline, render  # noqa: F401


async def run_job(sessions: async_sessionmaker[AsyncSession], job_id: uuid.UUID, worker_id: str) -> None:
    settings = get_settings()
    workdir = settings.work_path / "jobs" / str(job_id)
    workdir.mkdir(parents=True, exist_ok=True)
    async with sessions() as session:
        job = await session.get(GenerationJob, job_id)
        if job is None:
            return
        ctx = JobContext(job=job, session=session, sessions=sessions, workdir=workdir)
        kind = job.kind  # captured: the ORM object is expired after a rollback
        fn = HANDLERS.get(kind)
        hb_task = asyncio.create_task(_heartbeat_loop(sessions, job_id, ctx._cancelled))
        started = time.monotonic()
        log.info("job.start", extra={"job_id": str(job.id), "kind": job.kind, "project_id": str(job.project_id),
                                     "target_id": str(job.target_id), "attempt": job.attempts})
        try:
            if fn is None:
                raise NonRetryableError(f"No handler registered for job kind '{kind}'")
            result = await fn(ctx)
            job.provider, job.model = ctx.provider, ctx.model
            await queue.complete(session, job, result)
            await session.commit()
            log.info("job.completed", extra={"job_id": str(job_id), "kind": kind,
                                             "duration_s": round(time.monotonic() - started, 3),
                                             "provider": job.provider, "model": job.model})
        except JobCancelled:
            await session.rollback()
            await _finish_error(sessions, job_id, "cancelled", cancelled=True)
            log.info("job.cancelled", extra={"job_id": str(job_id)})
        except Exception as exc:  # noqa: BLE001 - every failure must be recorded
            await session.rollback()
            retryable = not isinstance(exc, NonRetryableError | ValueError | KeyError | NotImplementedError)
            if isinstance(exc, ProviderError):
                retryable = exc.retryable
            msg = f"{type(exc).__name__}: {exc}"
            log.warning("job.failed", extra={"job_id": str(job_id), "kind": kind, "error": msg,
                                             "retryable": retryable, "trace": traceback.format_exc()[-4000:]})
            attempted = ctx._ai.last_attempt if ctx._ai is not None and ctx._ai.last_attempt else (None, None)
            await _finish_error(sessions, job_id, msg, retryable=retryable, provider=ctx.provider or attempted[0],
                                model=ctx.model or attempted[1])
        finally:
            hb_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hb_task


async def _finish_error(
    sessions: async_sessionmaker[AsyncSession], job_id: uuid.UUID, msg: str, *, retryable: bool = True,
    cancelled: bool = False, provider: str | None = None, model: str | None = None,
) -> None:
    async with sessions() as s:
        job = await s.get(GenerationJob, job_id, with_for_update=True)
        if job is None or job.status != JobStatus.RUNNING:
            return
        job.provider, job.model = provider or job.provider, model or job.model
        if cancelled:
            await queue.cancel_job_now(s, job)
        else:
            await queue.fail(s, job, msg, retryable=retryable)
        if job.status in (JobStatus.FAILED, JobStatus.CANCELLED) and job.kind in FAILURE_HOOKS:
            try:
                await FAILURE_HOOKS[job.kind](s, job)
            except Exception:  # noqa: BLE001
                log.exception("failure hook error", extra={"job_id": str(job_id)})
        await s.commit()


async def _heartbeat_loop(
    sessions: async_sessionmaker[AsyncSession], job_id: uuid.UUID, cancelled: asyncio.Event
) -> None:
    interval = get_settings().worker_heartbeat_seconds
    while True:
        await asyncio.sleep(interval)
        try:
            async with sessions() as s:
                if await queue.heartbeat(s, job_id):
                    cancelled.set()
                await s.commit()
        except Exception:  # noqa: BLE001
            log.exception("heartbeat failed")


class Worker:
    def __init__(self, worker_id: str | None = None, classes: list[ResourceClass] | None = None):
        self.settings = get_settings()
        self.worker_id = worker_id or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
        self.classes = classes or list(ResourceClass)
        self.limits = {c.value: self.settings.concurrency_for(c.value) for c in self.classes}
        self.running: dict[str, set[asyncio.Task[None]]] = {c.value: set() for c in self.classes}
        self._stop = asyncio.Event()
        self.sessions = session_factory()

    def stop(self) -> None:
        self._stop.set()

    def _free_classes(self) -> list[str]:
        return [c for c, tasks in self.running.items() if len(tasks) < self.limits[c]]

    async def tick(self) -> int:
        """Claim and start as many jobs as there is capacity for. Returns number started."""
        started = 0
        while True:
            free = self._free_classes()
            if not free:
                return started
            async with self.sessions() as s:
                job = await queue.claim(s, self.worker_id, free)
                if job is None:
                    await s.commit()
                    return started
                rc, jid = job.resource_class.value, job.id
                await s.commit()
            task = asyncio.create_task(run_job(self.sessions, jid, self.worker_id))
            self.running[rc].add(task)
            task.add_done_callback(self.running[rc].discard)
            started += 1

    async def reap(self) -> None:
        async with self.sessions() as s:
            n = await queue.reap_stale(s, self.settings.worker_stale_seconds)
            await s.commit()
        if n:
            log.warning("reaped stale jobs", extra={"count": n})

    async def refresh_ai(self, *, health: bool) -> None:
        from app.ai.bootstrap import sync_registry
        from app.ai.health import refresh_all
        from app.ai.router import effective_policy

        async with self.sessions() as s:
            await sync_registry(s)
            if health:
                await refresh_all(s, await effective_policy(s, None))
            await s.commit()

    async def run_forever(self) -> None:
        load_handlers()
        log.info("worker.start", extra={"worker_id": self.worker_id, "limits": self.limits})
        last_reap = 0.0
        last_health = 0.0
        while not self._stop.is_set():
            try:
                if time.monotonic() - last_health > self.settings.ai_health_interval_s:
                    last_health = time.monotonic()
                    await self.refresh_ai(health=True)
                if time.monotonic() - last_reap > 30:
                    await self.reap()
                    last_reap = time.monotonic()
                await self.tick()
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._stop.wait(), timeout=self.settings.worker_poll_seconds)
        await self.drain()

    async def drain(self) -> None:
        tasks = [t for ts in self.running.values() for t in ts]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def run_until_idle(self, timeout: float = 600.0) -> None:
        """Process jobs until nothing is running and nothing is runnable (tests / CLI).

        Jobs waiting on a retry backoff count as runnable, so this waits for them.
        Jobs whose dependencies failed (blocked) do not.
        """
        load_handlers()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            await self.tick()
            if any(self.running.values()):
                await asyncio.sleep(0.05)
                continue
            if not await self._any_runnable():
                return
            await asyncio.sleep(0.2)
        raise TimeoutError("run_until_idle timed out")

    async def _any_runnable(self) -> bool:
        from sqlalchemy import text

        async with self.sessions() as s:
            row = await s.execute(
                text(
                    """SELECT 1 FROM generation_jobs j WHERE j.status IN ('queued','retrying')
                    AND NOT EXISTS (SELECT 1 FROM job_dependencies d JOIN generation_jobs p
                    ON p.id = d.depends_on_id WHERE d.job_id = j.id AND p.status <> 'completed') LIMIT 1"""
                )
            )
            return row.first() is not None


async def main() -> None:
    configure_logging()
    worker = Worker()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, worker.stop)
    await worker.run_forever()


if __name__ == "__main__":
    # Run via the canonical module: under `python -m`, this file is `__main__`, and handler modules
    # would register into `app.jobs.worker.HANDLERS`, a different registry from this module's.
    from app.jobs import worker as _canonical

    asyncio.run(_canonical.main())
