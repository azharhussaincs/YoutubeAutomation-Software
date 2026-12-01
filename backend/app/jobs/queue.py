"""PostgreSQL-backed job queue with dependencies (DAG), retries and crash recovery.

Why Postgres and not Redis/Celery: job state commits in the same transaction
as the domain changes it describes (e.g. "shot take created" + "job
completed"), so a crash can never leave them disagreeing. `FOR UPDATE SKIP
LOCKED` gives safe concurrent claiming across any number of workers.
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Iterable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import GenerationJob, JobDependency, JobEvent
from app.models.enums import JobStatus, ResourceClass

ACTIVE = (JobStatus.QUEUED, JobStatus.RETRYING, JobStatus.RUNNING, JobStatus.BLOCKED)


def now() -> datetime:
    return datetime.now(UTC)


def _event(job: GenerationJob, event: str, message: str = "", **data: Any) -> JobEvent:
    return JobEvent(
        project_id=job.project_id,
        job_id=job.id,
        event=event,
        status=str(job.status),
        progress=job.progress,
        message=message[:2000],
        data=data,
    )


async def enqueue(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    kind: str,
    resource_class: ResourceClass,
    payload: dict[str, Any] | None = None,
    depends_on: Iterable[uuid.UUID] = (),
    label: str = "",
    stage: str = "",
    target_type: str | None = None,
    target_id: uuid.UUID | None = None,
    priority: int = 100,
    max_attempts: int = 3,
    batch_id: uuid.UUID | None = None,
) -> GenerationJob:
    job = GenerationJob(
        id=uuid.uuid4(),
        project_id=project_id,
        kind=kind,
        resource_class=resource_class,
        payload=payload or {},
        label=label or kind,
        stage=stage,
        target_type=target_type,
        target_id=target_id,
        priority=priority,
        max_attempts=max_attempts,
        batch_id=batch_id,
        status=JobStatus.QUEUED,
        progress=0.0,
        attempts=0,
        run_after=now(),
    )
    session.add(job)
    await session.flush()
    for dep in dict.fromkeys(depends_on):
        session.add(JobDependency(job_id=job.id, depends_on_id=dep))
    session.add(_event(job, "queued", label))
    await session.flush()
    return job


async def add_dependencies(session: AsyncSession, job_id: uuid.UUID, depends_on: Iterable[uuid.UUID]) -> None:
    """Extend a not-yet-started job's dependencies (used to grow the DAG as planning reveals work).

    Safe because the job being extended always already depends on the job
    calling this, so it cannot have started.
    """
    existing = set(
        (await session.scalars(select(JobDependency.depends_on_id).where(JobDependency.job_id == job_id))).all()
    )
    for dep in depends_on:
        if dep not in existing and dep != job_id:
            session.add(JobDependency(job_id=job_id, depends_on_id=dep))
            existing.add(dep)
    await session.flush()


_CLAIM_SQL = text(
    """
    SELECT j.id FROM generation_jobs j
    WHERE j.status IN ('queued', 'retrying')
      AND j.run_after <= now()
      AND j.resource_class = ANY(:classes)
      AND NOT EXISTS (
        SELECT 1 FROM job_dependencies d
        JOIN generation_jobs p ON p.id = d.depends_on_id
        WHERE d.job_id = j.id AND p.status <> 'completed'
      )
    ORDER BY j.priority, j.created_at
    FOR UPDATE OF j SKIP LOCKED
    LIMIT 1
    """
)


async def claim(session: AsyncSession, worker_id: str, classes: Sequence[str]) -> GenerationJob | None:
    """Atomically claim one runnable job. Caller must commit."""
    if not classes:
        return None
    row = (await session.execute(_CLAIM_SQL, {"classes": list(classes)})).first()
    if row is None:
        return None
    job = await session.get(GenerationJob, row[0], populate_existing=True)
    assert job is not None
    job.status = JobStatus.RUNNING
    job.attempts += 1
    job.locked_by = worker_id
    job.heartbeat_at = now()
    job.started_at = now()
    job.finished_at = None
    job.error = None
    session.add(_event(job, "started", f"attempt {job.attempts}", worker=worker_id, attempt=job.attempts))
    await session.flush()
    return job


async def heartbeat(session: AsyncSession, job_id: uuid.UUID) -> bool:
    """Refresh the heartbeat; returns True if cancellation was requested."""
    res = await session.execute(
        update(GenerationJob)
        .where(GenerationJob.id == job_id, GenerationJob.status == JobStatus.RUNNING)
        .values(heartbeat_at=now())
        .returning(GenerationJob.cancel_requested)
    )
    row = res.first()
    return bool(row and row[0])


async def set_progress(session: AsyncSession, job_id: uuid.UUID, progress: float, message: str = "") -> None:
    job = await session.get(GenerationJob, job_id)
    if job is None or job.status != JobStatus.RUNNING:
        return
    job.progress = max(0.0, min(1.0, progress))
    job.heartbeat_at = now()
    session.add(_event(job, "progress", message))


async def complete(session: AsyncSession, job: GenerationJob, result: dict[str, Any] | None = None) -> None:
    job.status = JobStatus.COMPLETED
    job.progress = 1.0
    job.result = result or {}
    job.finished_at = now()
    job.locked_by = None
    duration = (job.finished_at - job.started_at).total_seconds() if job.started_at else None
    session.add(_event(job, "completed", duration_s=duration, provider=job.provider, model=job.model))
    await session.flush()


def backoff_seconds(attempt: int, base: float = 5.0, cap: float = 600.0) -> float:
    return min(cap, base * (2 ** (attempt - 1))) * (0.75 + random.random() * 0.5)


async def fail(session: AsyncSession, job: GenerationJob, error: str, *, retryable: bool = True) -> None:
    job.error = error[:8000]
    job.locked_by = None
    job.finished_at = now()
    if retryable and job.attempts < job.max_attempts:
        job.status = JobStatus.RETRYING
        delay = backoff_seconds(job.attempts)
        job.run_after = now() + timedelta(seconds=delay)
        session.add(_event(job, "retrying", error, attempt=job.attempts, retry_in_s=round(delay, 1)))
    else:
        job.status = JobStatus.FAILED
        session.add(_event(job, "failed", error, attempt=job.attempts, retryable=retryable))
        await _block_descendants(session, job)
    await session.flush()


async def cancel_job_now(session: AsyncSession, job: GenerationJob, reason: str = "cancelled") -> None:
    job.status = JobStatus.CANCELLED
    job.locked_by = None
    job.finished_at = now()
    session.add(_event(job, "cancelled", reason))
    await _block_descendants(session, job)
    await session.flush()


async def _descendants(session: AsyncSession, job_id: uuid.UUID) -> list[uuid.UUID]:
    rows = await session.execute(
        text(
            """
            WITH RECURSIVE down(id) AS (
              SELECT job_id FROM job_dependencies WHERE depends_on_id = :root
              UNION
              SELECT d.job_id FROM job_dependencies d JOIN down ON d.depends_on_id = down.id
            )
            SELECT id FROM down
            """
        ),
        {"root": job_id},
    )
    return [r[0] for r in rows]


async def _block_descendants(session: AsyncSession, job: GenerationJob) -> None:
    ids = await _descendants(session, job.id)
    if not ids:
        return
    jobs = (
        await session.scalars(
            select(GenerationJob).where(
                GenerationJob.id.in_(ids),
                GenerationJob.status.in_([JobStatus.QUEUED, JobStatus.RETRYING]),
            )
        )
    ).all()
    for d in jobs:
        d.status = JobStatus.BLOCKED
        session.add(_event(d, "blocked", f"upstream {job.kind} {job.status}", upstream=str(job.id)))


async def retry(session: AsyncSession, job: GenerationJob) -> None:
    """Re-queue a failed/cancelled/blocked job and un-block everything downstream of it."""
    if job.status not in (JobStatus.FAILED, JobStatus.CANCELLED, JobStatus.BLOCKED):
        raise ValueError(f"Job is {job.status}; only failed, cancelled or blocked jobs can be retried")
    job.status = JobStatus.QUEUED
    job.attempts = 0
    job.error = None
    job.cancel_requested = False
    job.run_after = now()
    job.progress = 0.0
    session.add(_event(job, "requeued", "manual retry"))
    ids = await _descendants(session, job.id)
    if ids:
        downstream = (
            await session.scalars(
                select(GenerationJob).where(
                    GenerationJob.id.in_(ids),
                    GenerationJob.status.in_([JobStatus.BLOCKED, JobStatus.CANCELLED]),
                )
            )
        ).all()
        for d in downstream:
            d.status = JobStatus.QUEUED
            d.attempts = 0
            d.cancel_requested = False
            d.run_after = now()
            session.add(_event(d, "requeued", f"upstream {job.kind} retried"))
    await session.flush()


async def cancel_project_jobs(session: AsyncSession, project_id: uuid.UUID) -> int:
    jobs = (
        await session.scalars(
            select(GenerationJob).where(
                GenerationJob.project_id == project_id, GenerationJob.status.in_(ACTIVE)
            )
        )
    ).all()
    for j in jobs:
        if j.status == JobStatus.RUNNING:
            j.cancel_requested = True
            session.add(_event(j, "cancel_requested"))
        else:
            j.status = JobStatus.CANCELLED
            j.finished_at = now()
            session.add(_event(j, "cancelled", "project cancellation"))
    await session.flush()
    return len(jobs)


async def reap_stale(session: AsyncSession, stale_after_s: float) -> int:
    """Return jobs whose worker died (no heartbeat) to the queue (counts as a failed attempt)."""
    cutoff = now() - timedelta(seconds=stale_after_s)
    stale = (
        await session.scalars(
            select(GenerationJob)
            .where(and_(GenerationJob.status == JobStatus.RUNNING, GenerationJob.heartbeat_at < cutoff))
            .with_for_update(skip_locked=True)
        )
    ).all()
    for job in stale:
        await fail(session, job, f"worker {job.locked_by} stopped responding", retryable=True)
    return len(stale)


async def has_active_jobs(session: AsyncSession, project_id: uuid.UUID) -> bool:
    row = await session.scalar(
        select(GenerationJob.id)
        .where(GenerationJob.project_id == project_id, GenerationJob.status.in_(ACTIVE))
        .limit(1)
    )
    return row is not None
