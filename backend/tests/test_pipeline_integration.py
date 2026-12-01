"""End-to-end: project -> plan -> generate -> render -> QC, with dev providers and real FFmpeg."""

from __future__ import annotations

from sqlalchemy import func, select

from app.jobs.worker import Worker
from app.media.ffmpeg import probe
from app.models import (
    Asset,
    GenerationJob,
    PlanDocument,
    Project,
    Prompt,
    Render,
    ScriptLine,
    Shot,
    ShotTake,
    SubtitleTrack,
)
from app.models.enums import JobStatus, ProjectStatus, PromptKind, RenderStatus
from app.services import production
from app.services.assets import asset_path
from app.styles.registry import get_profile


async def _project(session, user, *, duration=24, aspect="16:9", prompts=("What if the Internet vanished?",)):
    p = Project(owner_id=user.id, title="Internet blackout", target_duration_s=duration, primary_language="en",
                visual_style="cinematic-3d", master_aspect=aspect, settings={"max_shot_s": 6})
    session.add(p)
    await session.flush()
    for i, t in enumerate(prompts):
        session.add(Prompt(project_id=p.id, position=i, kind=PromptKind.INITIAL if i == 0 else PromptKind.SECTION,
                           text=t))
    await session.commit()
    return p


async def test_full_pipeline_produces_verified_mp4(session, user):
    project = await _project(session, user, prompts=("Introduction", "How the cables work"))
    pid = project.id
    await production.start_generation(session, project, renders=[
        {"profile": "preview-360p", "subtitle_mode": "both"},
        {"profile": "preview-vertical", "subtitle_mode": "burned"},
    ])
    await session.commit()

    await Worker(worker_id="test").run_until_idle(timeout=300)
    session.expire_all()

    jobs = (await session.scalars(select(GenerationJob))).all()
    failed = [(j.kind, j.error) for j in jobs if j.status != JobStatus.COMPLETED]
    assert not failed, failed

    project = await session.get(Project, pid, populate_existing=True)
    assert project.status == ProjectStatus.COMPLETED

    shots = (await session.scalars(select(Shot).where(Shot.project_id == project.id))).all()
    assert len(shots) >= 4
    assert all(s.current_take_id for s in shots)
    # Two prompts -> chapters tied to each prompt
    docs = {d.kind.value for d in (await session.scalars(select(PlanDocument))).all()}
    assert {"brief", "outline", "metadata"} <= docs

    renders = (await session.scalars(select(Render).order_by(Render.profile))).all()
    assert len(renders) == 2
    for r in renders:
        assert r.status == RenderStatus.COMPLETED, (r.error, r.qc_report)
        assert r.qc_report["passed"] is True
        out = await session.get(Asset, r.output_asset_id)
        info = await probe(asset_path(out))
        prof = get_profile(r.profile)
        assert (info.video.width, info.video.height) == (prof.width, prof.height)
        assert info.video.codec_name == "h264" and info.audio.codec_name == "aac"
        assert abs(info.duration - r.timeline["duration"]) < 0.3
        # Narration is never cut: every shot is at least as long as its voice
        for sh in r.timeline["shots"]:
            for line in sh["lines"]:
                assert line["start"] + line["duration"] <= sh["start"] + sh["duration"] + 1e-3

    tracks = (await session.scalars(select(SubtitleTrack))).all()
    assert {t.format for t in tracks} == {"srt", "vtt"}  # only the "both" render writes files


async def test_resume_does_not_regenerate_completed_work(session, user):
    project = await _project(session, user, duration=12)
    pid = project.id
    await production.start_generation(session, project)
    await session.commit()
    await Worker(worker_id="w1").run_until_idle(timeout=300)
    session.expire_all()

    takes_before = await session.scalar(select(func.count()).select_from(ShotTake))
    audio_before = await session.scalar(select(func.count()).select_from(Asset))
    shot = (await session.scalars(select(Shot).where(Shot.project_id == pid))).first()
    project = await session.get(Project, pid, populate_existing=True)
    shot_id = shot.id

    # Regenerate one shot only
    await production.regenerate_shot(session, project, shot, visual=True, voice=False)
    await session.commit()
    await Worker(worker_id="w2").run_until_idle(timeout=120)
    session.expire_all()

    takes_after = await session.scalar(select(func.count()).select_from(ShotTake))
    assert takes_after == takes_before + 1  # exactly one new take
    assets_after = await session.scalar(select(func.count()).select_from(Asset))
    assert assets_after == audio_before + 2  # one keyframe + one clip; voice reused
    lines = (await session.scalars(select(ScriptLine).where(ScriptLine.shot_id == shot_id))).all()
    assert all(l.audio_asset_id for l in lines)
