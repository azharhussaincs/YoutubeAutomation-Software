from __future__ import annotations

import asyncio
import json
import uuid
from collections import defaultdict
from typing import Any

import jwt
from fastapi import APIRouter, HTTPException, Query, Request, status
from sqlalchemy import func, or_, select
from sse_starlette.sse import EventSourceResponse

from app.api.deps import DB, CurrentUser, OwnedProject, rate_limit
from app.db import session_factory
from app.jobs import queue
from app.models import (
    Asset,
    GenerationJob,
    JobEvent,
    PlanDocument,
    Project,
    ProjectVersion,
    Prompt,
    Render,
    Shot,
    ShotTake,
    SubtitleTrack,
    User,
)
from app.models.enums import JobStatus, NodeStatus, PlanDocumentKind, PromptKind, RenderStatus
from app.schemas.api import (
    ExtendIn,
    GenerateIn,
    JobOut,
    LocalizeIn,
    PlanDocOut,
    PlanDocPatch,
    ProgressOut,
    ProjectCreate,
    ProjectOut,
    ProjectSummary,
    ProjectUpdate,
    PromptIn,
    PromptOut,
    PromptPatch,
    RenderOut,
    RenderRequest,
    ReorderIn,
    StageProgress,
    VersionIn,
    VersionOut,
)
from app.services import media_urls, production
from app.services.auth import decode_access_token

router = APIRouter(prefix="/api/projects", tags=["projects"])

STAGE_ORDER = ["planning", "voice", "visuals", "audio", "finalize", "render", "qc", "metadata"]


def _conflict(exc: Exception) -> HTTPException:
    return HTTPException(status.HTTP_409_CONFLICT, str(exc))


def _render_requests(project: Project, reqs: list[RenderRequest] | None) -> list[dict[str, Any]]:
    if reqs is not None:
        return [r.model_dump() for r in reqs]
    st = project.settings
    return [{"profile": p, "language": project.primary_language,
             "subtitle_mode": st.get("subtitle_mode", "both"), "subtitle_style": st.get("subtitle_style")}
            for p in st.get("render_profiles", ["youtube-1080p"])]


# ---------------------------------------------------------------- CRUD


@router.get("", response_model=list[ProjectSummary])
async def list_projects(session: DB, user: CurrentUser) -> list[ProjectSummary]:
    projects = (await session.scalars(select(Project).where(Project.owner_id == user.id)
                                      .order_by(Project.updated_at.desc()))).all()
    if not projects:
        return []
    ids = [p.id for p in projects]
    shot_rows = (await session.execute(
        select(Shot.project_id, func.count(), func.count(Shot.current_take_id))
        .where(Shot.project_id.in_(ids)).group_by(Shot.project_id))).all()
    shots = {r[0]: (r[1], r[2]) for r in shot_rows}
    render_rows = (await session.execute(
        select(Render.project_id, func.count()).where(Render.project_id.in_(ids),
                                                      Render.status == RenderStatus.COMPLETED)
        .group_by(Render.project_id))).all()
    renders = dict(render_rows)  # type: ignore[arg-type]
    # thumbnail = first shot's keyframe
    thumbs: dict[uuid.UUID, uuid.UUID] = {}
    rows = (await session.execute(
        select(ShotTake.keyframe_asset_id, Shot.project_id)
        .join(Shot, Shot.current_take_id == ShotTake.id)
        .where(Shot.project_id.in_(ids)).order_by(Shot.created_at))).all()
    for kf, pid in rows:
        if kf and pid not in thumbs:
            thumbs[pid] = kf
    out = []
    for p in projects:
        s = ProjectSummary.model_validate(p)
        s.shots_total, s.shots_ready = shots.get(p.id, (0, 0))
        s.renders_completed = renders.get(p.id, 0)
        s.thumbnail_url = media_urls.sign(thumbs.get(p.id))
        out.append(s)
    return out


@router.post("", response_model=ProjectOut, status_code=201, dependencies=[rate_limit(0.2)])
async def create_project(body: ProjectCreate, session: DB, user: CurrentUser) -> Project:
    project = Project(owner_id=user.id, title=body.title, description=body.description,
                      target_duration_s=body.target_duration_s, primary_language=body.primary_language,
                      visual_style=body.visual_style, master_aspect=body.master_aspect,
                      settings=body.settings.model_dump())
    session.add(project)
    await session.flush()
    session.add(Prompt(project_id=project.id, position=0, kind=PromptKind.INITIAL, text=body.prompt))
    await session.commit()
    return project


@router.get("/{project_id}", response_model=ProjectOut)
async def get_project(project: OwnedProject) -> Project:
    return project


@router.patch("/{project_id}", response_model=ProjectOut)
async def update_project(body: ProjectUpdate, project: OwnedProject, session: DB) -> Project:
    data = body.model_dump(exclude_unset=True)
    if "settings" in data and data["settings"] is not None:
        project.settings = body.settings.model_dump()  # type: ignore[union-attr]
        data.pop("settings")
    for k, v in data.items():
        if v is not None:
            setattr(project, k, v)
    await session.commit()
    await session.refresh(project)
    return project


@router.delete("/{project_id}", status_code=204)
async def delete_project(project: OwnedProject, session: DB) -> None:
    if await queue.has_active_jobs(session, project.id):
        raise HTTPException(status.HTTP_409_CONFLICT, "Cancel running generation before deleting")
    # Assets are deleted with the project rows; files are removed by the storage GC (see DEPLOYMENT.md).
    await session.delete(project)
    await session.commit()


# ---------------------------------------------------------------- prompts


@router.get("/{project_id}/prompts", response_model=list[PromptOut])
async def list_prompts(project: OwnedProject, session: DB) -> list[Prompt]:
    return list((await session.scalars(select(Prompt).where(Prompt.project_id == project.id)
                                       .order_by(Prompt.position))).all())


@router.post("/{project_id}/prompts", response_model=PromptOut, status_code=201)
async def add_prompt(body: PromptIn, project: OwnedProject, session: DB) -> Prompt:
    pos = await session.scalar(select(func.coalesce(func.max(Prompt.position), -1))
                               .where(Prompt.project_id == project.id))
    p = Prompt(project_id=project.id, position=int(pos if pos is not None else -1) + 1,
               kind=PromptKind(body.kind), text=body.text, target_duration_s=body.target_duration_s)
    session.add(p)
    await session.commit()
    return p


@router.patch("/{project_id}/prompts/{prompt_id}", response_model=PromptOut)
async def edit_prompt(prompt_id: uuid.UUID, body: PromptPatch, project: OwnedProject, session: DB) -> Prompt:
    p = await session.get(Prompt, prompt_id)
    if p is None or p.project_id != project.id:
        raise HTTPException(404, "Prompt not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(p, k, v)
    await session.commit()
    return p


@router.delete("/{project_id}/prompts/{prompt_id}", status_code=204)
async def delete_prompt(prompt_id: uuid.UUID, project: OwnedProject, session: DB) -> None:
    p = await session.get(Prompt, prompt_id)
    if p is None or p.project_id != project.id:
        raise HTTPException(404, "Prompt not found")
    count = await session.scalar(select(func.count()).select_from(Prompt).where(Prompt.project_id == project.id))
    if count == 1:
        raise HTTPException(422, "A project needs at least one prompt")
    await session.delete(p)
    await session.commit()


@router.post("/{project_id}/prompts/reorder", response_model=list[PromptOut])
async def reorder_prompts(body: ReorderIn, project: OwnedProject, session: DB) -> list[Prompt]:
    prompts = {p.id: p for p in (await session.scalars(select(Prompt).where(Prompt.project_id == project.id)))}
    if set(body.ids) != set(prompts):
        raise HTTPException(422, "ids must contain every prompt of the project exactly once")
    for i, pid in enumerate(body.ids):
        prompts[pid].position = i
    await session.commit()
    return [prompts[i] for i in body.ids]


# ---------------------------------------------------------------- production


@router.get("/{project_id}/estimate")
async def estimate(project: OwnedProject, session: DB) -> dict[str, Any]:
    st = project.settings
    return await production.estimate(session, project, max_shot_s=float(st.get("max_shot_s", 6.0)),
                                     renders=len(st.get("render_profiles", ["youtube-1080p"])))


@router.post("/{project_id}/generate", status_code=202, dependencies=[rate_limit(0.1)])
async def generate(project: OwnedProject, session: DB, body: GenerateIn | None = None) -> dict[str, Any]:
    has_chapters = await session.scalar(select(func.count()).select_from(Shot).where(Shot.project_id == project.id))
    if has_chapters:
        raise HTTPException(409, "Project already planned. Use extend, regenerate or render instead.")
    try:
        batch = await production.start_generation(
            session, project, renders=_render_requests(project, body.renders if body else None))
    except production.ConflictError as exc:
        raise _conflict(exc) from None
    await session.commit()
    return {"batch_id": str(batch)}


@router.post("/{project_id}/extend", status_code=202, dependencies=[rate_limit(0.1)])
async def extend(body: ExtendIn, project: OwnedProject, session: DB) -> dict[str, Any]:
    try:
        batch = await production.extend_project(session, project, text=body.prompt, duration_s=body.duration_s,
                                                renders=_render_requests(project, body.renders))
    except production.ConflictError as exc:
        raise _conflict(exc) from None
    await session.commit()
    return {"batch_id": str(batch)}


@router.post("/{project_id}/localize", status_code=202, dependencies=[rate_limit(0.1)])
async def localize(body: LocalizeIn, project: OwnedProject, session: DB) -> dict[str, Any]:
    reqs = _render_requests(project, body.renders)
    for r in reqs:
        r["language"] = body.language
    try:
        batch = await production.localize(session, project, language=body.language, renders=reqs)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    await session.commit()
    return {"batch_id": str(batch)}


@router.post("/{project_id}/renders", response_model=RenderOut, status_code=202, dependencies=[rate_limit(0.2)])
async def create_render(body: RenderRequest, project: OwnedProject, session: DB) -> RenderOut:
    shots = (await session.scalars(select(Shot).where(Shot.project_id == project.id))).all()
    if not shots or any(s.current_take_id is None for s in shots):
        raise HTTPException(409, "All shots must be generated before rendering")
    active = await session.scalar(select(GenerationJob.id).where(
        GenerationJob.project_id == project.id, GenerationJob.kind.like("shot.%"),
        GenerationJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRYING])).limit(1))
    if active:
        raise HTTPException(409, "Shots are still being generated")
    render = await production.queue_render(
        session, project, language=body.language or project.primary_language, profile_slug=body.profile,
        subtitle_mode=body.subtitle_mode,
        subtitle_style=body.subtitle_style or project.settings.get("subtitle_style"))
    await session.commit()
    return await _render_out(session, render)


async def _render_out(session: DB, r: Render) -> RenderOut:
    out = RenderOut.model_validate(r)
    if r.output_asset_id:
        out.video_url = media_urls.sign(r.output_asset_id)
        a = await session.get(Asset, r.output_asset_id)
        out.is_dev = bool(a and a.is_dev_placeholder)
    tracks = (await session.scalars(select(SubtitleTrack).where(SubtitleTrack.render_id == r.id))).all()
    out.subtitles = [{"format": t.format, "language": t.language, "cues": t.cue_count,
                      "url": media_urls.sign(t.asset_id)} for t in tracks]
    return out


@router.get("/{project_id}/renders", response_model=list[RenderOut])
async def list_renders(project: OwnedProject, session: DB) -> list[RenderOut]:
    renders = (await session.scalars(select(Render).where(Render.project_id == project.id)
                                     .order_by(Render.created_at.desc()))).all()
    return [await _render_out(session, r) for r in renders]


@router.post("/{project_id}/cancel")
async def cancel(project: OwnedProject, session: DB) -> dict[str, int]:
    n = await queue.cancel_project_jobs(session, project.id)
    await session.commit()
    return {"cancelled": n}


# ---------------------------------------------------------------- jobs & progress


async def _current_jobs(session: DB, project_id: uuid.UUID) -> list[GenerationJob]:
    latest_batch = await session.scalar(
        select(GenerationJob.batch_id).where(GenerationJob.project_id == project_id,
                                             GenerationJob.batch_id.is_not(None))
        .order_by(GenerationJob.created_at.desc()).limit(1))
    active = [JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRYING, JobStatus.BLOCKED, JobStatus.FAILED]
    conds = [GenerationJob.status.in_(active)]
    if latest_batch:
        conds.append(GenerationJob.batch_id == latest_batch)
    return list((await session.scalars(select(GenerationJob).where(GenerationJob.project_id == project_id,
                                                                   or_(*conds))
                                       .order_by(GenerationJob.created_at))).all())


@router.get("/{project_id}/jobs", response_model=list[JobOut])
async def list_jobs(project: OwnedProject, session: DB, scope: str = Query("current", pattern="^(current|all)$"),
                    limit: int = Query(500, le=5000)) -> list[GenerationJob]:
    if scope == "current":
        return (await _current_jobs(session, project.id))[:limit]
    return list((await session.scalars(select(GenerationJob).where(GenerationJob.project_id == project.id)
                                       .order_by(GenerationJob.created_at.desc()).limit(limit))).all())


@router.get("/{project_id}/progress", response_model=ProgressOut)
async def progress(project: OwnedProject, session: DB) -> ProgressOut:
    jobs = await _current_jobs(session, project.id)
    by_stage: dict[str, list[GenerationJob]] = defaultdict(list)
    for j in jobs:
        by_stage[j.stage or "other"].append(j)
    stages = []
    for st in sorted(by_stage, key=lambda s: STAGE_ORDER.index(s) if s in STAGE_ORDER else 99):
        js = by_stage[st]
        c = {k: sum(1 for j in js if j.status == k) for k in JobStatus}
        prog = sum(1.0 if j.status == JobStatus.COMPLETED else j.progress for j in js) / len(js)
        if c[JobStatus.FAILED] or c[JobStatus.BLOCKED]:
            state = "failed"
        elif c[JobStatus.RUNNING] or c[JobStatus.RETRYING]:
            state = "running"
        elif c[JobStatus.COMPLETED] == len(js):
            state = "completed"
        elif c[JobStatus.CANCELLED]:
            state = "cancelled"
        else:
            state = "queued"
        stages.append(StageProgress(stage=st, total=len(js), completed=c[JobStatus.COMPLETED],
                                    running=c[JobStatus.RUNNING] + c[JobStatus.RETRYING],
                                    failed=c[JobStatus.FAILED] + c[JobStatus.BLOCKED],
                                    queued=c[JobStatus.QUEUED], progress=round(prog, 4), status=state))
    overall = (sum(s.progress * s.total for s in stages) / sum(s.total for s in stages)) if stages else 0.0
    active = any(j.status in (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRYING) for j in jobs)
    return ProgressOut(project_status=project.status.value, overall=round(overall, 4), stages=stages, active=active)


@router.post("/{project_id}/jobs/{job_id}/retry", response_model=JobOut)
async def retry_job(job_id: uuid.UUID, project: OwnedProject, session: DB) -> GenerationJob:
    job = await session.get(GenerationJob, job_id, with_for_update=True)
    if job is None or job.project_id != project.id:
        raise HTTPException(404, "Job not found")
    try:
        await queue.retry(session, job)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    if job.target_type == "render" and job.target_id:
        r = await session.get(Render, job.target_id)
        if r:
            r.status, r.error = RenderStatus.QUEUED, None
    if job.target_type == "shot" and job.target_id:
        sh = await session.get(Shot, job.target_id)
        if sh and sh.status == NodeStatus.FAILED:
            sh.status = NodeStatus.STALE
    await session.commit()
    return job


@router.post("/{project_id}/jobs/retry-failed")
async def retry_failed(project: OwnedProject, session: DB) -> dict[str, int]:
    failed = (await session.scalars(select(GenerationJob).where(
        GenerationJob.project_id == project.id, GenerationJob.status == JobStatus.FAILED))).all()
    for j in failed:
        await session.refresh(j)
        if j.status == JobStatus.FAILED:
            await queue.retry(session, j)
    await session.commit()
    return {"retried": len(failed)}


async def _sse_user(request: Request, token: str | None) -> uuid.UUID:
    raw = token or request.headers.get("authorization", "").removeprefix("Bearer ").strip()
    try:
        return decode_access_token(raw)
    except (jwt.InvalidTokenError, ValueError):
        raise HTTPException(401, "Invalid or expired token") from None


@router.get("/{project_id}/events")
async def events(project_id: uuid.UUID, request: Request, token: str | None = None,
                 after: int = 0) -> EventSourceResponse:
    """Server-Sent Events stream of job transitions for a project.

    EventSource cannot set headers, so the access token may be passed as `?token=`.
    """
    user_id = await _sse_user(request, token)
    async with session_factory()() as s:
        project = await s.get(Project, project_id)
        user = await s.get(User, user_id)
        if project is None or user is None or (project.owner_id != user_id and user.role.value != "admin"):
            raise HTTPException(404, "Project not found")
        if after == 0:
            after = await s.scalar(select(func.coalesce(func.max(JobEvent.id), 0))
                                   .where(JobEvent.project_id == project_id)) or 0

    async def stream():
        last = after
        idle = 0
        while not await request.is_disconnected():
            async with session_factory()() as s:
                rows = (await s.execute(
                    select(JobEvent, GenerationJob.kind, GenerationJob.label, GenerationJob.stage,
                           GenerationJob.target_type, GenerationJob.target_id)
                    .join(GenerationJob, GenerationJob.id == JobEvent.job_id)
                    .where(JobEvent.project_id == project_id, JobEvent.id > last)
                    .order_by(JobEvent.id).limit(500))).all()
            for ev, kind, label, stage, ttype, tid in rows:
                last = ev.id
                yield {"id": str(ev.id), "event": "job", "data": json.dumps({
                    "id": ev.id, "job_id": str(ev.job_id), "event": ev.event, "status": ev.status,
                    "progress": ev.progress, "message": ev.message, "kind": kind, "label": label, "stage": stage,
                    "target_type": ttype, "target_id": str(tid) if tid else None,
                    "at": ev.created_at.isoformat()})}
            if rows:
                idle = 0
            else:
                idle += 1
                if idle % 15 == 0:
                    yield {"event": "ping", "data": "{}"}
            await asyncio.sleep(0.5 if rows else 1.0)

    return EventSourceResponse(stream())


# ---------------------------------------------------------------- plan documents


@router.get("/{project_id}/documents", response_model=list[PlanDocOut])
async def list_documents(project: OwnedProject, session: DB) -> list[PlanDocument]:
    return list((await session.scalars(select(PlanDocument).where(PlanDocument.project_id == project.id)
                                       .order_by(PlanDocument.kind))).all())


@router.patch("/{project_id}/documents/{kind}", response_model=PlanDocOut)
async def edit_document(kind: str, body: PlanDocPatch, project: OwnedProject, session: DB,
                        language: str = "") -> PlanDocument:
    try:
        k = PlanDocumentKind(kind)
    except ValueError:
        raise HTTPException(404, "Unknown document kind") from None
    doc = await session.scalar(select(PlanDocument).where(PlanDocument.project_id == project.id,
                                                          PlanDocument.kind == k, PlanDocument.language == language))
    if doc is None:
        raise HTTPException(404, "Document not found")
    if len(json.dumps(body.content)) > 500_000:
        raise HTTPException(413, "Document too large")
    doc.content, doc.revision, doc.edited_by_user = body.content, doc.revision + 1, True
    await session.commit()
    return doc


# ---------------------------------------------------------------- versions


@router.get("/{project_id}/versions", response_model=list[VersionOut])
async def list_versions(project: OwnedProject, session: DB) -> list[ProjectVersion]:
    return list((await session.scalars(select(ProjectVersion).where(ProjectVersion.project_id == project.id)
                                       .order_by(ProjectVersion.number.desc()))).all())


@router.post("/{project_id}/versions", response_model=VersionOut, status_code=201)
async def create_version(body: VersionIn, project: OwnedProject, session: DB) -> ProjectVersion:
    v = await production.snapshot(session, project, body.label)
    await session.commit()
    return v


@router.post("/{project_id}/versions/{number}/revert", response_model=VersionOut)
async def revert_version(number: int, project: OwnedProject, session: DB) -> ProjectVersion:
    v = await session.scalar(select(ProjectVersion).where(ProjectVersion.project_id == project.id,
                                                          ProjectVersion.number == number))
    if v is None:
        raise HTTPException(404, "Version not found")
    if await queue.has_active_jobs(session, project.id):
        raise HTTPException(409, "Wait for generation to finish before reverting")
    # Snapshot the current state first so a revert is itself reversible.
    await production.snapshot(session, project, f"Before revert to v{number}")
    await production.revert(session, project, v)
    await session.commit()
    return v

