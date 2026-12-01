"""Production orchestration: turns user actions into job DAGs.

Every operation here enqueues only the work that is actually needed; existing
artifacts with matching input hashes are reused by the handlers.
"""

from __future__ import annotations

import math
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.jobs import queue
from app.languages.registry import estimate_speech_seconds, get_language
from app.models import (
    Chapter,
    GenerationJob,
    Project,
    ProjectVersion,
    Prompt,
    Render,
    Scene,
    ScriptLine,
    Shot,
)
from app.models.enums import (
    JobStatus,
    NodeStatus,
    ProjectStatus,
    PromptKind,
    RenderStatus,
    ResourceClass,
    SubtitleMode,
)
from app.styles.registry import get_profile


class ConflictError(Exception):
    pass


async def _ensure_idle(session: AsyncSession, project_id: uuid.UUID, kinds: tuple[str, ...] | None = None) -> None:
    q = select(GenerationJob.id).where(
        GenerationJob.project_id == project_id,
        GenerationJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRYING]),
    )
    if kinds:
        q = q.where(GenerationJob.kind.in_(kinds))
    if await session.scalar(q.limit(1)):
        raise ConflictError("Generation is already in progress for this project")


async def start_generation(
    session: AsyncSession, project: Project, *, renders: list[dict[str, Any]] | None = None,
    prompt_ids: list[uuid.UUID] | None = None, duration_s: float | None = None, continuation: bool = False,
) -> uuid.UUID:
    """Plan (or extend) and generate a project. Returns the batch id."""
    await _ensure_idle(session, project.id, ("plan.brief", "plan.outline", "plan.chapter", "pipeline.finalize"))
    batch = uuid.uuid4()
    brief = await queue.enqueue(session, project_id=project.id, kind="plan.brief",
                                resource_class=ResourceClass.LLM, label="Creative brief", stage="planning",
                                target_type="project", target_id=project.id, priority=10, batch_id=batch)
    outline = await queue.enqueue(
        session, project_id=project.id, kind="plan.outline", resource_class=ResourceClass.LLM,
        payload={"join_job_id": "", "prompt_ids": [str(p) for p in prompt_ids or []],
                 "duration_s": duration_s, "continuation": continuation},
        depends_on=[brief.id], label="Outline & bibles" if not continuation else "Continuation outline",
        stage="planning", target_type="project", target_id=project.id, priority=10, batch_id=batch)
    music = await queue.enqueue(session, project_id=project.id, kind="audio.music",
                                resource_class=ResourceClass.CPU, depends_on=[outline.id], label="Music",
                                stage="audio", target_type="project", target_id=project.id, priority=60,
                                batch_id=batch)
    fin = await queue.enqueue(session, project_id=project.id, kind="pipeline.finalize",
                              resource_class=ResourceClass.CPU, payload={"renders": renders or []},
                              depends_on=[outline.id, music.id], label="Finalize production", stage="finalize",
                              target_type="project", target_id=project.id, priority=5, batch_id=batch)
    # The outline extends the finalize job's dependencies with every chapter/shot job it creates.
    outline.payload = outline.payload | {"join_job_id": str(fin.id)}
    project.status = ProjectStatus.PLANNING
    await session.flush()
    return batch


async def extend_project(session: AsyncSession, project: Project, *, text: str, duration_s: int,
                         renders: list[dict[str, Any]] | None = None) -> uuid.UUID:
    """'Continue this video for another N minutes' — appends chapters, keeps everything else."""
    pos = len((await session.scalars(select(Prompt.id).where(Prompt.project_id == project.id))).all())
    prompt = Prompt(project_id=project.id, position=pos, kind=PromptKind.CONTINUATION, text=text,
                    target_duration_s=duration_s)
    session.add(prompt)
    await session.flush()
    project.target_duration_s += duration_s
    return await start_generation(session, project, renders=renders, prompt_ids=[prompt.id],
                                  duration_s=duration_s, continuation=True)


async def regenerate_shot(session: AsyncSession, project: Project, shot: Shot, *, visual: bool = True,
                          voice: bool = False) -> dict[str, uuid.UUID]:
    from app.jobs.handlers.pipeline import enqueue_shot_jobs

    await _ensure_idle(session, project.id, ("plan.outline", "plan.chapter"))
    active = await session.scalar(select(GenerationJob.id).where(
        GenerationJob.target_id == shot.id,
        GenerationJob.status.in_([JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRYING])).limit(1))
    if active:
        raise ConflictError("This shot is already being generated")
    shot.status = NodeStatus.STALE
    return await enqueue_shot_jobs(session, project.id, shot.id, project.primary_language,
                                   force_visual=visual, force_voice=voice, priority=30)


async def regenerate_scene(session: AsyncSession, project: Project, scene: Scene, **kw: bool) -> int:
    shots = (await session.scalars(select(Shot).where(Shot.scene_id == scene.id))).all()
    for sh in shots:
        await regenerate_shot(session, project, sh, **kw)
    return len(shots)


async def queue_render(
    session: AsyncSession, project: Project, *, language: str, profile_slug: str, subtitle_mode: str = "both",
    subtitle_style: dict[str, Any] | None = None, batch_id: uuid.UUID | None = None,
    depends_on: list[uuid.UUID] | None = None,
) -> Render:
    profile = get_profile(profile_slug)
    get_language(language)
    spec = profile.to_dict()
    spec["fps"] = int(project.settings.get("fps", profile.fps)) if profile_slug.startswith("youtube") else profile.fps
    render = Render(project_id=project.id, language=language, profile=profile.slug, profile_spec=spec,
                    subtitle_mode=SubtitleMode(subtitle_mode), subtitle_style=subtitle_style or {},
                    status=RenderStatus.QUEUED)
    session.add(render)
    await session.flush()
    label = f"{profile.name} · {language}"
    asm = await queue.enqueue(session, project_id=project.id, kind="render.assemble",
                              resource_class=ResourceClass.CPU, payload={"render_id": str(render.id)},
                              depends_on=depends_on or [], label=f"Render {label}", stage="render",
                              target_type="render", target_id=render.id, priority=40, batch_id=batch_id,
                              max_attempts=2)
    qc = await queue.enqueue(session, project_id=project.id, kind="render.qc", resource_class=ResourceClass.CPU,
                             payload={"render_id": str(render.id)}, depends_on=[asm.id],
                             label=f"Quality check {label}", stage="qc", target_type="render",
                             target_id=render.id, priority=40, batch_id=batch_id, max_attempts=1)
    await queue.enqueue(session, project_id=project.id, kind="render.metadata", resource_class=ResourceClass.LLM,
                        payload={"render_id": str(render.id)}, depends_on=[qc.id],
                        label=f"YouTube metadata {language}", stage="metadata", target_type="render",
                        target_id=render.id, priority=70, batch_id=batch_id)
    return render


async def localize(session: AsyncSession, project: Project, *, language: str,
                   renders: list[dict[str, Any]] | None = None) -> uuid.UUID:
    """Create a version of the project in another language, reusing every visual."""
    get_language(language)
    if language == project.primary_language:
        raise ValueError("Target language equals the primary language")
    batch = uuid.uuid4()
    join = await queue.enqueue(session, project_id=project.id, kind="pipeline.localized",
                               resource_class=ResourceClass.CPU, payload={"language": language},
                               label=f"Localized audio ready ({language})", stage="finalize",
                               target_type="project", target_id=project.id, priority=5, batch_id=batch)
    tr = await queue.enqueue(session, project_id=project.id, kind="localize.translate",
                             resource_class=ResourceClass.LLM,
                             payload={"language": language, "join_job_id": str(join.id)},
                             label=f"Translate script → {language}", stage="planning", target_type="project",
                             target_id=project.id, priority=10, batch_id=batch)
    await queue.add_dependencies(session, join.id, [tr.id])
    for spec in renders or []:
        await queue_render(session, project, language=language, profile_slug=spec["profile"],
                           subtitle_mode=spec.get("subtitle_mode", "both"),
                           subtitle_style=spec.get("subtitle_style"), batch_id=batch, depends_on=[join.id])
    return batch


# ---------------------------------------------------------------- versions


async def snapshot(session: AsyncSession, project: Project, label: str = "") -> ProjectVersion:
    chapters = (await session.scalars(select(Chapter).where(Chapter.project_id == project.id)
                                      .order_by(Chapter.position))).all()
    data: dict[str, Any] = {"title": project.title, "target_duration_s": project.target_duration_s,
                            "settings": project.settings, "chapters": []}
    for ch in chapters:
        scenes = (await session.scalars(select(Scene).where(Scene.chapter_id == ch.id).order_by(Scene.position))).all()
        ch_d = {"id": str(ch.id), "position": ch.position, "title": ch.title, "summary": ch.summary, "scenes": []}
        for sc in scenes:
            shots = (await session.scalars(select(Shot).where(Shot.scene_id == sc.id).order_by(Shot.position))).all()
            ch_d["scenes"].append({
                "id": str(sc.id), "position": sc.position, "title": sc.title,
                "shots": [{"id": str(sh.id), "position": sh.position, "action": sh.action,
                           "target_duration_s": sh.target_duration_s,
                           "current_take_id": str(sh.current_take_id) if sh.current_take_id else None}
                          for sh in shots],
            })
        data["chapters"].append(ch_d)
    lines = (await session.scalars(select(ScriptLine).where(ScriptLine.project_id == project.id))).all()
    data["lines"] = [{"id": str(l.id), "text": l.text, "audio_asset_id": str(l.audio_asset_id)
                      if l.audio_asset_id else None, "duration_s": l.duration_s, "input_hash": l.input_hash}
                     for l in lines]
    project.current_version += 1
    v = ProjectVersion(project_id=project.id, number=project.current_version, label=label, snapshot=data)
    session.add(v)
    await session.flush()
    return v


async def revert(session: AsyncSession, project: Project, version: ProjectVersion) -> None:
    """Restore selected takes, line texts/audio and ordering. No media is regenerated or deleted."""
    snap = version.snapshot
    for ch_d in snap["chapters"]:
        ch = await session.get(Chapter, uuid.UUID(ch_d["id"]))
        if ch is None:
            continue
        ch.position, ch.title = ch_d["position"], ch_d["title"]
        for sc_d in ch_d["scenes"]:
            sc = await session.get(Scene, uuid.UUID(sc_d["id"]))
            if sc is None:
                continue
            sc.position, sc.title = sc_d["position"], sc_d["title"]
            for sh_d in sc_d["shots"]:
                sh = await session.get(Shot, uuid.UUID(sh_d["id"]))
                if sh is None:
                    continue
                sh.position, sh.action = sh_d["position"], sh_d["action"]
                sh.target_duration_s = sh_d["target_duration_s"]
                sh.current_take_id = uuid.UUID(sh_d["current_take_id"]) if sh_d["current_take_id"] else None
    for l_d in snap.get("lines", []):
        line = await session.get(ScriptLine, uuid.UUID(l_d["id"]))
        if line is not None:
            line.text, line.duration_s, line.input_hash = l_d["text"], l_d["duration_s"], l_d["input_hash"]
            line.audio_asset_id = uuid.UUID(l_d["audio_asset_id"]) if l_d["audio_asset_id"] else None
    await session.flush()


# ---------------------------------------------------------------- estimates


async def estimate(session: AsyncSession, project: Project, *, max_shot_s: float = 6.0, renders: int = 1,
                   languages: int = 1) -> dict[str, Any]:
    """Pre-flight estimate of production size and provider cost, using the models the router would pick.

    Cost lines are None where a model has no pricing in the registry (never invented)."""
    from app.ai.gateway import AIGateway, build_provider
    from app.ai.router import NoModelAvailable

    duration = project.target_duration_s
    chapters = max(1, round(duration / 90))
    scenes = max(chapters, round(duration / 40))
    shots = max(scenes, math.ceil(duration / max_shot_s))
    wpm = get_language(project.primary_language).words_per_minute
    words = int(duration / 60 * wpm * 0.85)
    chars = words * 6
    est_llm_in = 3000 * (2 + chapters)
    est_llm_out = 1500 + 400 * shots
    ai = await AIGateway.create(session, project_id=project.id)
    plan: dict[str, Any] = {}
    lines: dict[str, float | None] = {}
    units = {"llm": ("chapter", lambda p: p.estimate_cost(est_llm_in, est_llm_out)),
             "image": ("keyframe", lambda p: p.estimate_cost(shots)),
             "video": ("clip", lambda p: p.estimate_cost(duration)),
             "tts": ("speech", lambda p: p.estimate_cost(chars * languages)),
             "music": ("music", lambda p: p.estimate_cost(min(duration, 360)))}
    for cap, (task, fn) in units.items():
        try:
            c = await ai.primary(cap, task)
        except NoModelAvailable as exc:
            plan[cap] = {"error": str(exc)}
            lines[cap] = None
            continue
        plan[cap] = {"provider": c.provider.slug, "model": c.model.model_name, "location": c.location}
        lines[cap] = fn(build_provider(c, cap)).amount_usd
    known = [v for v in lines.values() if v is not None]
    return {
        "duration_s": duration, "chapters": chapters, "scenes": scenes, "shots": shots,
        "narration_words": words, "renders": renders * languages,
        "cost_usd": {"lines": lines, "total_known": round(sum(known), 4) if known else None,
                     "complete": len(known) == len(lines)},
        "providers": {k: (f"{v['provider']}/{v['model']}" if "model" in v else "unavailable") for k, v in plan.items()},
        "routing": plan, "mode": ai.policy.mode, "profile": ai.policy.profile,
        "speech_seconds_estimate": round(estimate_speech_seconds(" ".join(["word"] * words),
                                                                 project.primary_language), 1),
    }
