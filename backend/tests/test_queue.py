from __future__ import annotations

import asyncio
from datetime import timedelta

from sqlalchemy import select

from app.db import session_factory
from app.jobs import queue
from app.jobs.worker import HANDLERS, JobContext, NonRetryableError, Worker, handler
from app.models import GenerationJob, JobEvent, Project
from app.models.enums import JobStatus, ResourceClass

calls: list[str] = []


@handler("test.ok")
async def _ok(ctx: JobContext):
    calls.append(ctx.payload.get("name", "ok"))
    await ctx.progress(0.5, "halfway")
    return {"name": ctx.payload.get("name")}


@handler("test.flaky")
async def _flaky(ctx: JobContext):
    if ctx.job.attempts < 2:
        raise RuntimeError("transient")
    return {"ok": True}


@handler("test.fatal")
async def _fatal(ctx: JobContext):
    raise NonRetryableError("bad input")


async def _project(session, user) -> Project:
    p = Project(owner_id=user.id, title="q", target_duration_s=30, primary_language="en",
                visual_style="cinematic-3d", master_aspect="16:9", settings={})
    session.add(p)
    await session.commit()
    return p


async def _reload(job_id):
    async with session_factory()() as s:
        return await s.get(GenerationJob, job_id)


async def test_dependencies_run_in_order(session, user):
    calls.clear()
    p = await _project(session, user)
    a = await queue.enqueue(session, project_id=p.id, kind="test.ok", resource_class=ResourceClass.CPU,
                            payload={"name": "a"})
    b = await queue.enqueue(session, project_id=p.id, kind="test.ok", resource_class=ResourceClass.CPU,
                            payload={"name": "b"}, depends_on=[a.id], priority=1)
    await session.commit()
    await Worker("t").run_until_idle(timeout=30)
    assert calls == ["a", "b"]  # b had higher priority but waited for its dependency
    assert (await _reload(b.id)).status == JobStatus.COMPLETED


async def test_retry_with_backoff_then_success(session, user):
    p = await _project(session, user)
    j = await queue.enqueue(session, project_id=p.id, kind="test.flaky", resource_class=ResourceClass.CPU)
    await session.commit()
    w = Worker("t")
    await w.tick()
    await w.drain()
    job = await _reload(j.id)
    assert job.status == JobStatus.RETRYING and job.run_after > queue.now()
    async with session_factory()() as s:  # skip the backoff wait
        jj = await s.get(GenerationJob, j.id)
        jj.run_after = queue.now() - timedelta(seconds=1)
        await s.commit()
    await w.run_until_idle(timeout=30)
    job = await _reload(j.id)
    assert job.status == JobStatus.COMPLETED and job.attempts == 2


async def test_failure_blocks_downstream_and_manual_retry_unblocks(session, user):
    p = await _project(session, user)
    bad = await queue.enqueue(session, project_id=p.id, kind="test.fatal", resource_class=ResourceClass.CPU)
    down = await queue.enqueue(session, project_id=p.id, kind="test.ok", resource_class=ResourceClass.CPU,
                               depends_on=[bad.id])
    down2 = await queue.enqueue(session, project_id=p.id, kind="test.ok", resource_class=ResourceClass.CPU,
                                depends_on=[down.id])
    await session.commit()
    await Worker("t").run_until_idle(timeout=30)
    assert (await _reload(bad.id)).status == JobStatus.FAILED
    assert (await _reload(down.id)).status == JobStatus.BLOCKED
    assert (await _reload(down2.id)).status == JobStatus.BLOCKED

    # Fix the cause, then retry only the failed job
    HANDLERS["test.fatal"] = HANDLERS["test.ok"]
    try:
        async with session_factory()() as s:
            await queue.retry(s, await s.get(GenerationJob, bad.id))
            await s.commit()
        await Worker("t").run_until_idle(timeout=30)
    finally:
        HANDLERS["test.fatal"] = _fatal
    for jid in (bad.id, down.id, down2.id):
        assert (await _reload(jid)).status == JobStatus.COMPLETED


async def test_concurrent_workers_never_double_claim(session, user):
    calls.clear()
    p = await _project(session, user)
    for i in range(30):
        await queue.enqueue(session, project_id=p.id, kind="test.ok", resource_class=ResourceClass.CPU,
                            payload={"name": f"j{i}"})
    await session.commit()
    workers = [Worker(f"w{i}") for i in range(4)]
    await asyncio.gather(*(w.run_until_idle(timeout=60) for w in workers))
    assert sorted(calls) == sorted(f"j{i}" for i in range(30))
    started = (await session.scalars(select(JobEvent).where(JobEvent.event == "started"))).all()
    assert len(started) == 30


async def test_stale_jobs_are_reaped(session, user):
    p = await _project(session, user)
    j = await queue.enqueue(session, project_id=p.id, kind="test.ok", resource_class=ResourceClass.CPU)
    await session.commit()
    async with session_factory()() as s:
        claimed = await queue.claim(s, "dead-worker", ["cpu"])
        claimed.heartbeat_at = queue.now() - timedelta(minutes=10)
        await s.commit()
    async with session_factory()() as s:
        assert await queue.reap_stale(s, 120) == 1
        await s.commit()
    job = await _reload(j.id)
    assert job.status == JobStatus.RETRYING and "stopped responding" in job.error


async def test_cancel_project_jobs(session, user):
    p = await _project(session, user)
    j = await queue.enqueue(session, project_id=p.id, kind="test.ok", resource_class=ResourceClass.CPU)
    await session.commit()
    async with session_factory()() as s:
        assert await queue.cancel_project_jobs(s, p.id) == 1
        await s.commit()
    assert (await _reload(j.id)).status == JobStatus.CANCELLED
