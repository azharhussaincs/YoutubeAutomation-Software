"""Rendering: assemble a (language, profile) output, then verify it with QC."""

from __future__ import annotations

import hashlib
import shutil
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import get_settings
from app.jobs.worker import JobContext, NonRetryableError, handler, on_failure
from app.languages.registry import get_language
from app.media import ffmpeg as ff
from app.media.qc import TimelineSegment, validate_output
from app.media.subtitles import Cue, SubtitleStyle, TimedLine, build_cues, to_ass, to_srt, to_vtt
from app.models import Asset, AudioCue, PlanDocument, Project, Render, SubtitleTrack
from app.models.enums import (
    AssetKind,
    AssetSource,
    AudioCueKind,
    PlanDocumentKind,
    ProjectStatus,
    RenderStatus,
    SubtitleMode,
)
from app.providers.base import SFXRequest, StructuredRequest
from app.services import planning_prompts as pp
from app.services import planning_schemas as ps
from app.services.assets import asset_path, input_hash, store_file
from app.services.timeline import ResolvedTimeline, resolve
from app.styles.registry import profile_from_dict


def _cache_dir() -> Path:
    d = get_settings().work_path / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _fade_for(transition: str) -> float:
    return {"fade_from_black": 0.8, "crossfade": 0.35}.get(transition, 0.0)


async def _load_render(ctx: JobContext) -> tuple[Render, Project]:
    render = await ctx.session.get(Render, uuid.UUID(ctx.payload["render_id"]))
    if render is None:
        raise NonRetryableError("Render deleted")
    project = await ctx.session.get(Project, render.project_id)
    assert project is not None
    return render, project


def timeline_cues(tl: ResolvedTimeline) -> list[Cue]:
    lines = [TimedLine(start=l.start, duration=l.duration, text=l.text, word_timings=l.word_timings)
             for sh in tl.shots for l in sh.lines if l.duration > 0]
    return build_cues(lines)


@handler("render.assemble")
async def render_assemble(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    render, project = await _load_render(ctx)
    profile = profile_from_dict(render.profile_spec)
    async with ctx.sessions() as s2:  # make RUNNING visible immediately
        r2 = await s2.get(Render, render.id)
        if r2:
            r2.status = RenderStatus.RUNNING
            p2 = await s2.get(Project, project.id)
            if p2:
                p2.status = ProjectStatus.RENDERING
            await s2.commit()

    tl = await resolve(s, project.id, render.language)
    if tl.missing:
        raise NonRetryableError("Timeline incomplete: " + "; ".join(tl.missing[:10]))
    if not tl.shots:
        raise NonRetryableError("Timeline is empty")
    assets = {str(a.id): a for a in (await s.scalars(select(Asset).where(Asset.project_id == project.id)))}
    work = ctx.workdir
    fit = project.settings.get("reframe", "blur")
    n = len(tl.shots)

    # 1) Video: normalize each shot to profile (cached by take+profile+duration+fit) then concat.
    parts: list[Path] = []
    for i, sh in enumerate(tl.shots):
        clip = assets[sh.clip_asset_id]  # type: ignore[index]
        fade = _fade_for(sh.transition_in)
        key = hashlib.sha256(
            f"{clip.sha256}|{profile.width}x{profile.height}@{profile.fps}|{sh.duration:.3f}|{fit}|{fade}".encode()
        ).hexdigest()
        cached = _cache_dir() / f"seg_{key}.mp4"
        if not cached.exists():
            tmp = work / f"seg_{i}.mp4"
            await ff.normalize_clip(asset_path(clip), tmp, width=profile.width, height=profile.height,
                                    fps=profile.fps, duration=sh.duration, fit=fit, fade_in=fade)
            shutil.move(tmp, cached)
        parts.append(cached)
        await ctx.progress(0.5 * (i + 1) / n, f"video {i + 1}/{n}")
    video = work / "video.mp4"
    await ff.concat_videos(parts, video, workdir=work)

    # 2) Voice track: one PCM segment per shot with lines at their measured offsets.
    seg_audio: list[Path] = []
    for i, sh in enumerate(tl.shots):
        placed = [(asset_path(assets[l.audio_asset_id]), l.start - sh.start)  # type: ignore[index]
                  for l in sh.lines if l.audio_asset_id]
        p = work / f"voice_{i}.wav"
        await ff.build_segment_audio(placed, p, total=sh.duration, workdir=work)
        seg_audio.append(p)
    voice = work / "voice.wav"
    await ff.concat_audio(seg_audio, voice, workdir=work)
    await ctx.progress(0.65, "voice track")

    # 3) Music beds (spread moods evenly across the programme) + SFX at shot starts.
    music_cues = (await s.scalars(select(AudioCue).where(AudioCue.project_id == project.id,
                                                         AudioCue.kind == AudioCueKind.MUSIC,
                                                         AudioCue.asset_id.is_not(None))
                                  .order_by(AudioCue.created_at))).all()
    beds: list[ff.MusicBed] = []
    if music_cues and project.settings.get("music", True):
        seg = tl.duration / len(music_cues)
        for i, cue in enumerate(music_cues):
            beds.append(ff.MusicBed(asset_path(assets[str(cue.asset_id)]), start=i * seg,
                                    duration=seg if i < len(music_cues) - 1 else tl.duration - i * seg,
                                    gain_db=cue.gain_db))
    sfx_hits: list[ff.SfxHit] = []
    if project.settings.get("sfx", True) and any(sh.sfx for sh in tl.shots):
        sfx_paths = await _sfx_assets(ctx, project, {d for sh in tl.shots for d in sh.sfx[:1]})
        for sh in tl.shots:
            for desc in sh.sfx[:1]:
                sfx_hits.append(ff.SfxHit(sfx_paths[desc], start=sh.start, gain_db=-14.0))
    mixed = work / "mix.wav"
    await ff.mix_program_audio(voice, mixed, total=tl.duration, music=beds, sfx=sfx_hits,
                               loudness_lufs=profile.loudness_lufs)
    await ctx.progress(0.75, "mixed audio")

    # 4) Subtitles from measured timeline.
    lang = get_language(render.language)
    cues = timeline_cues(tl)
    style = SubtitleStyle.from_dict({"font": lang.subtitle_font} | (render.subtitle_style or {}))
    ass_path = None
    if render.subtitle_mode != SubtitleMode.NONE and cues:
        if render.subtitle_mode in (SubtitleMode.FILE, SubtitleMode.BOTH):
            for fmt, content, mime in (("srt", to_srt(cues), "application/x-subrip"),
                                       ("vtt", to_vtt(cues), "text/vtt")):
                p = work / f"subs.{fmt}"
                p.write_text(content, encoding="utf-8")
                a = await store_file(s, project_id=project.id, path=p, kind=AssetKind.SUBTITLE,
                                     source=AssetSource.RENDERED, mime_type=mime,
                                     meta={"render_id": str(render.id), "language": render.language})
                s.add(SubtitleTrack(project_id=project.id, render_id=render.id, language=render.language,
                                    format=fmt, asset_id=a.id, cue_count=len(cues)))
        if render.subtitle_mode in (SubtitleMode.BURNED, SubtitleMode.BOTH):
            ass_path = work / "subs.ass"
            ass_path.write_text(to_ass(cues, width=profile.width, height=profile.height, style=style,
                                       rtl=lang.direction == "rtl"), encoding="utf-8")

    # 5) Final encode.
    out = work / "final.mp4"
    await ff.encode_final(video, mixed, out, codec=profile.video_codec, crf=profile.crf, preset=profile.preset,
                          fps=profile.fps, audio_bitrate=profile.audio_bitrate, subtitles_ass=ass_path)
    await ctx.progress(0.95, "encoded")
    is_dev = any(a.is_dev_placeholder for a in assets.values() if a.kind in (AssetKind.VIDEO, AssetKind.AUDIO))
    out_asset = await store_file(s, project_id=project.id, path=out, kind=AssetKind.VIDEO,
                                 source=AssetSource.RENDERED, mime_type="video/mp4", is_dev=is_dev,
                                 meta={"render_id": str(render.id), "profile": render.profile,
                                       "language": render.language})
    render.output_asset_id = out_asset.id
    render.duration_s = out_asset.duration_s
    render.timeline = tl.to_dict()
    render.status = RenderStatus.QC
    return {"output_asset_id": str(out_asset.id), "duration_s": out_asset.duration_s, "cues": len(cues)}


async def _sfx_assets(ctx: JobContext, project: Project, descriptions: set[str]) -> dict[str, Path]:
    """SFX through the provider layer, cached per (description, model) as project audio cues."""
    s = ctx.session
    ai = await ctx.ai()
    ident = await ai.identity("sfx", "sfx")
    out: dict[str, Path] = {}
    for desc in sorted(descriptions):
        h = input_hash("sfx", desc, ident)
        cue = await s.scalar(select(AudioCue).where(AudioCue.project_id == project.id, AudioCue.kind == AudioCueKind.SFX,
                                                    AudioCue.input_hash == h, AudioCue.asset_id.is_not(None)))
        if cue is None:
            media, gen = await ai.sfx(SFXRequest(description=desc), ctx.workdir, target=("project", project.id))
            asset = await store_file(s, project_id=project.id, path=media.path, kind=AssetKind.AUDIO,
                                     source=AssetSource.GENERATED, mime_type=media.mime_type, generation=gen,
                                     meta={"sfx": desc})
            cue = AudioCue(project_id=project.id, kind=AudioCueKind.SFX, prompt=desc, asset_id=asset.id,
                           input_hash=h, duck_under_voice=False, gain_db=-14.0)
            s.add(cue)
            await s.flush()
        a = await s.get(Asset, cue.asset_id)
        out[desc] = asset_path(a)  # type: ignore[arg-type]
    return out


@handler("render.qc")
async def render_qc(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    render, project = await _load_render(ctx)
    if render.output_asset_id is None or render.timeline is None:
        raise NonRetryableError("Nothing to validate")
    profile = profile_from_dict(render.profile_spec)
    out = await s.get(Asset, render.output_asset_id)
    assert out is not None
    tl_dict = render.timeline
    segments = [TimelineSegment(id=sh["shot_id"], start=sh["start"], duration=sh["duration"],
                                asset_ok=bool(sh["clip_asset_id"])) for sh in tl_dict["shots"]]
    tl = await resolve(s, project.id, render.language)
    cues = timeline_cues(tl) if render.subtitle_mode != SubtitleMode.NONE else []
    report = await validate_output(asset_path(out), profile, float(tl_dict["duration"]), segments=segments,
                                   cues=cues, full_decode=tl_dict["duration"] < 1800)
    render.qc_report = report.to_dict()
    if not report.passed:
        render.status = RenderStatus.FAILED
        failed = [c.name for c in report.checks if not c.ok and c.severity == "error"]
        render.error = f"QC failed: {', '.join(failed)}"
        project.status = ProjectStatus.FAILED
        # Recorded on the render; the job itself completes so the report is kept.
        return {"passed": False, "failed_checks": failed}
    render.status = RenderStatus.COMPLETED
    render.completed_at = datetime.now(UTC)
    project.status = ProjectStatus.COMPLETED
    return {"passed": True}


@handler("render.metadata")
async def render_metadata(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    render, project = await _load_render(ctx)
    if not render.timeline:
        raise NonRetryableError("Render has no timeline")
    brief = await s.scalar(select(PlanDocument).where(PlanDocument.project_id == project.id,
                                                      PlanDocument.kind == PlanDocumentKind.BRIEF))
    chapters = []
    seen = set()
    for sh in render.timeline["shots"]:
        if sh["chapter_id"] not in seen:
            seen.add(sh["chapter_id"])
            chapters.append({"title": sh["chapter_title"], "start_s": sh["start"]})
    lang = get_language(render.language)
    ai = await ctx.ai()
    c = {"title": project.title, "brief": brief.content if brief else {}, "chapters": chapters,
         "language_name": lang.name, "prompts": [project.title, project.description],
         "logline": (brief.content.get("logline") if brief else project.title)}
    res, gen = await ai.structured("metadata", StructuredRequest(
        task="metadata", system=pp.planner_system(lang.words_per_minute), prompt=pp.metadata_prompt(c),
        schema=ps.YouTubeMetadata, context=c, max_tokens=4000), target=("render", render.id))
    ctx.used(gen)
    meta = res.output.model_dump()

    def ts(x: float) -> str:
        m, sec = divmod(int(x), 60)
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"

    # YouTube chapter markers require the first at 0:00 and >= 3 chapters of >= 10 s.
    valid = len(chapters) >= 3 and chapters[0]["start_s"] == 0
    meta["chapters"] = chapters
    meta["chapters_text"] = "\n".join(f"{ts(ch['start_s'])} {ch['title']}" for ch in chapters) if valid else ""
    doc = await s.scalar(select(PlanDocument).where(PlanDocument.project_id == project.id,
                                                    PlanDocument.kind == PlanDocumentKind.METADATA,
                                                    PlanDocument.language == render.language))
    if doc is None:
        s.add(PlanDocument(project_id=project.id, kind=PlanDocumentKind.METADATA, language=render.language,
                           content=meta, provider=gen.provider_slug, model=gen.model_name, generation_id=gen.id))
    else:
        doc.content, doc.revision = meta, doc.revision + 1
        doc.provider, doc.model, doc.generation_id = gen.provider_slug, gen.model_name, gen.id
    return {"title": meta["title"]}


async def _render_failed(session, job) -> None:  # type: ignore[no-untyped-def]
    render = await session.get(Render, uuid.UUID(job.payload["render_id"]))
    if render is not None and render.status not in (RenderStatus.COMPLETED,):
        render.status = RenderStatus.CANCELLED if str(job.status) == "cancelled" else RenderStatus.FAILED
        render.error = job.error


on_failure("render.assemble")(_render_failed)
on_failure("render.qc")(_render_failed)
