"""Planning and per-shot generation handlers."""

from __future__ import annotations

import random
import re
import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.router import NoModelAvailable
from app.jobs import queue
from app.jobs.worker import JobContext, NonRetryableError, handler, on_failure
from app.languages.registry import get_language
from app.media import alignment
from app.models import (
    AudioCue,
    Chapter,
    Character,
    Environment,
    GenerationJob,
    PlanDocument,
    Project,
    Prompt,
    Scene,
    ScriptLine,
    Shot,
    ShotCharacter,
    ShotTake,
)
from app.models.enums import (
    AssetKind,
    AssetSource,
    AudioCueKind,
    NodeStatus,
    PlanDocumentKind,
    ProjectStatus,
    ResourceClass,
    SpeakerKind,
)
from app.providers.base import (
    ImageRequest,
    MusicRequest,
    ProviderError,
    StructuredRequest,
    TranscriptionRequest,
    TTSRequest,
    VideoRequest,
)
from app.services import planning_prompts as pp
from app.services import planning_schemas as ps
from app.services.assets import asset_path, input_hash, store_file
from app.services.prompt_compiler import compile_shot_prompt
from app.services.timeline import shot_duration
from app.styles.registry import ASPECT_RATIOS, aspect_fraction, get_style

DEFAULT_MAX_SHOT_S = 6.0


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", s.lower()).strip("_")[:40] or "x"


def duration_label(seconds: float) -> str:
    m, s = divmod(int(seconds), 60)
    return f"{m} min {s} s" if m else f"{s} s"


def master_resolution(aspect: str, long_side: int = 1280) -> tuple[int, int]:
    """Generation resolution for the project's master aspect (even dimensions)."""
    f = aspect_fraction(aspect)
    if f >= 1:
        w, h = long_side, round(long_side / f)
    else:
        w, h = round(long_side * f), long_side
    return w - w % 2, h - h % 2


async def get_project(session: AsyncSession, project_id: uuid.UUID) -> Project:
    project = await session.get(Project, project_id)
    if project is None:
        raise NonRetryableError("Project no longer exists")
    return project


async def get_doc(session: AsyncSession, project_id: uuid.UUID, kind: PlanDocumentKind,
                  language: str = "") -> PlanDocument | None:
    return await session.scalar(
        select(PlanDocument).where(PlanDocument.project_id == project_id, PlanDocument.kind == kind,
                                   PlanDocument.language == language)
    )


async def upsert_doc(session: AsyncSession, project_id: uuid.UUID, kind: PlanDocumentKind,
                     content: dict[str, Any], *, provider: str, model: str, language: str = "",
                     generation_id: uuid.UUID | None = None) -> PlanDocument:
    doc = await get_doc(session, project_id, kind, language)
    if doc is None:
        doc = PlanDocument(project_id=project_id, kind=kind, language=language, content=content,
                           provider=provider, model=model, generation_id=generation_id)
        session.add(doc)
    else:
        doc.content = content
        doc.revision += 1
        doc.edited_by_user = False
        doc.provider, doc.model, doc.generation_id = provider, model, generation_id
    await session.flush()
    return doc


async def max_shot_seconds(ctx: JobContext, project: Project) -> float:
    cap = (await (await ctx.ai()).capabilities("video")).max_clip_seconds
    want = float(project.settings.get("max_shot_s", DEFAULT_MAX_SHOT_S))
    return min(want, cap) if cap else want


# ---------------------------------------------------------------- planning


@handler("plan.brief")
async def plan_brief(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    project = await get_project(s, ctx.job.project_id)
    existing = await get_doc(s, project.id, PlanDocumentKind.BRIEF)
    if existing and existing.edited_by_user:
        return {"skipped": "user-edited brief kept"}
    prompts = (await s.scalars(select(Prompt).where(Prompt.project_id == project.id)
                                .order_by(Prompt.position))).all()
    lang = get_language(project.primary_language)
    style = get_style(project.visual_style)
    ai = await ctx.ai()
    c = {
        "title": project.title, "prompts": [p.text for p in prompts],
        "target_duration_s": project.target_duration_s, "duration_label": duration_label(project.target_duration_s),
        "aspect": project.master_aspect, "aspect_label": ASPECT_RATIOS.get(project.master_aspect, ""),
        "language_name": lang.name, "style_name": style.name, "style_prompt": style.prompt_prefix,
    }
    res, gen = await ai.structured("brief", StructuredRequest(
        task="brief", system=pp.planner_system(lang.words_per_minute), prompt=pp.brief_prompt(c),
        schema=ps.CreativeBrief, context=c, max_tokens=8000), target=("project", project.id))
    ctx.used(gen)
    await upsert_doc(s, project.id, PlanDocumentKind.BRIEF, res.output.model_dump(),
                     provider=gen.provider_slug, model=gen.model_name, generation_id=gen.id)
    project.status = ProjectStatus.PLANNING
    return {"input_tokens": res.input_tokens, "output_tokens": res.output_tokens}


@handler("plan.outline")
async def plan_outline(ctx: JobContext) -> dict[str, Any]:
    """Create chapters (+ bibles) and fan out one chapter-planning job per new chapter.

    payload: join_job_id, prompt_ids (prompts this outline covers), duration_s, continuation(bool)
    """
    s = ctx.session
    project = await get_project(s, ctx.job.project_id)
    lang = get_language(project.primary_language)
    brief_doc = await get_doc(s, project.id, PlanDocumentKind.BRIEF)
    if brief_doc is None:
        raise NonRetryableError("Creative brief missing")
    prompt_ids = [uuid.UUID(p) for p in ctx.payload.get("prompt_ids", [])]
    all_prompts = (await s.scalars(select(Prompt).where(Prompt.project_id == project.id)
                                   .order_by(Prompt.position))).all()
    prompts = [p for p in all_prompts if p.id in prompt_ids] if prompt_ids else list(all_prompts)
    prompt_offset = all_prompts.index(prompts[0]) if prompts else 0
    duration = float(ctx.payload.get("duration_s") or project.target_duration_s)

    existing_chapters = (await s.scalars(select(Chapter).where(Chapter.project_id == project.id)
                                         .order_by(Chapter.position))).all()
    existing_chars = (await s.scalars(select(Character).where(Character.project_id == project.id))).all()
    existing_envs = (await s.scalars(select(Environment).where(Environment.project_id == project.id))).all()
    outline_doc = await get_doc(s, project.id, PlanDocumentKind.OUTLINE)
    outline_content: dict[str, Any] = dict(outline_doc.content) if outline_doc else {}
    char_keys: dict[str, str] = dict(outline_content.get("character_keys", {}))
    env_keys: dict[str, str] = dict(outline_content.get("environment_keys", {}))
    for ch in existing_chars:
        char_keys.setdefault(slug(ch.name), str(ch.id))

    ai = await ctx.ai()
    c = {
        "brief": brief_doc.content, "prompts": [p.text for p in prompts], "prompt_offset": prompt_offset,
        "target_duration_s": duration,
        "existing_outline": [{"title": ch.title, "summary": ch.summary} for ch in existing_chapters],
        "existing_characters": [{"key": k, "name": ch.name, "description": ch.description}
                                for ch in existing_chars for k in [slug(ch.name)]],
        "title": project.title,
    }
    res, gen = await ai.structured("outline", StructuredRequest(
        task="outline", system=pp.planner_system(lang.words_per_minute), prompt=pp.outline_prompt(c),
        schema=ps.Outline, context=c), target=("project", project.id))
    ctx.used(gen)
    outline = res.output
    if not outline.chapters:
        raise NonRetryableError("Planner returned no chapters")

    # Bibles
    for spec in outline.characters:
        if spec.key in char_keys:
            continue
        ch = Character(project_id=project.id, name=spec.name, role=spec.role, description=spec.description,
                       appearance=spec.appearance, clothing=spec.clothing, colors=spec.colors,
                       personality=spec.personality, age_category=spec.age_category,
                       seed=random.randrange(1, 2**31))
        s.add(ch)
        await s.flush()
        char_keys[spec.key] = str(ch.id)
    env_by_name = {slug(e.name): e for e in existing_envs}
    for spec in outline.environments:
        if spec.key in env_keys:
            continue
        env = env_by_name.get(slug(spec.name))
        if env is None:
            env = Environment(project_id=project.id, name=spec.name, description=spec.description,
                              lighting=spec.lighting, time_of_day=spec.time_of_day, weather=spec.weather,
                              palette=spec.palette, details={"key": spec.key})
            s.add(env)
            await s.flush()
        env_keys[spec.key] = str(env.id)

    # Normalize chapter durations so they sum to the requested duration
    total_planned = sum(max(1.0, c.target_duration_s) for c in outline.chapters)
    scale = duration / total_planned
    next_pos = (max((ch.position for ch in existing_chapters), default=-1)) + 1
    new_chapters: list[Chapter] = []
    for i, spec in enumerate(outline.chapters):
        idx = spec.prompt_index - prompt_offset
        prompt = prompts[idx] if 0 <= idx < len(prompts) else (prompts[0] if prompts else None)
        ch = Chapter(project_id=project.id, prompt_id=prompt.id if prompt else None, position=next_pos + i,
                     title=spec.title[:300], summary=spec.summary,
                     target_duration_s=round(max(1.0, spec.target_duration_s) * scale, 2))
        s.add(ch)
        new_chapters.append(ch)
    await s.flush()

    outline_content |= {
        "chapters": [{"id": str(ch.id), "title": ch.title, "summary": ch.summary,
                      "target_duration_s": ch.target_duration_s}
                     for ch in [*existing_chapters, *new_chapters]],
        "character_keys": char_keys, "environment_keys": env_keys,
        "music_moods": [*outline_content.get("music_moods", []), *outline.music_moods],
    }
    await upsert_doc(s, project.id, PlanDocumentKind.OUTLINE, outline_content, provider=gen.provider_slug,
                     model=gen.model_name, generation_id=gen.id)

    join_id = uuid.UUID(ctx.payload["join_job_id"])
    chapter_jobs = []
    for ch in new_chapters:
        j = await queue.enqueue(
            s, project_id=project.id, kind="plan.chapter", resource_class=ResourceClass.LLM,
            payload={"chapter_id": str(ch.id), "join_job_id": str(join_id)},
            depends_on=[ctx.job.id], label=f"Plan {ch.title}", stage="planning",
            target_type="chapter", target_id=ch.id, priority=20, batch_id=ctx.job.batch_id)
        chapter_jobs.append(j.id)
    await queue.add_dependencies(s, join_id, chapter_jobs)
    project.status = ProjectStatus.GENERATING
    return {"chapters": len(new_chapters), "input_tokens": res.input_tokens, "output_tokens": res.output_tokens}


@handler("plan.chapter")
async def plan_chapter(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    project = await get_project(s, ctx.job.project_id)
    chapter = await s.get(Chapter, uuid.UUID(ctx.payload["chapter_id"]))
    if chapter is None:
        raise NonRetryableError("Chapter deleted")
    existing_scenes = await s.scalar(select(func.count()).select_from(Scene).where(Scene.chapter_id == chapter.id))
    if existing_scenes:
        # Idempotent: a previous attempt already committed this chapter's breakdown.
        return {"skipped": "chapter already planned"}
    lang = get_language(project.primary_language)
    brief = await get_doc(s, project.id, PlanDocumentKind.BRIEF)
    outline = await get_doc(s, project.id, PlanDocumentKind.OUTLINE)
    if brief is None or outline is None:
        raise NonRetryableError("Brief/outline missing")
    char_keys: dict[str, str] = outline.content.get("character_keys", {})
    env_keys: dict[str, str] = outline.content.get("environment_keys", {})
    chars = {str(c.id): c for c in (await s.scalars(select(Character).where(Character.project_id == project.id)))}
    envs = {str(e.id): e for e in (await s.scalars(select(Environment)
                                                   .where(Environment.project_id == project.id)))}
    chapter_index = next((i for i, c in enumerate(outline.content.get("chapters", []))
                          if c["id"] == str(chapter.id)), chapter.position)
    c = {
        "brief": brief.content, "outline": [{"title": x["title"], "summary": x["summary"]}
                                            for x in outline.content.get("chapters", [])],
        "chapter": {"title": chapter.title, "summary": chapter.summary,
                    "target_duration_s": chapter.target_duration_s},
        "chapter_index": chapter_index,
        "characters": [{"key": k, "name": chars[v].name, "role": chars[v].role,
                        "description": chars[v].description, "personality": chars[v].personality}
                       for k, v in char_keys.items() if v in chars],
        "environments": [{"key": k, "name": envs[v].name, "description": envs[v].description}
                         for k, v in env_keys.items() if v in envs],
        "language": lang.code, "language_name": lang.name, "max_shot_s": await max_shot_seconds(ctx, project),
    }
    ai = await ctx.ai()
    res, gen = await ai.structured("chapter", StructuredRequest(
        task="chapter", system=pp.planner_system(lang.words_per_minute), prompt=pp.chapter_prompt(c),
        schema=ps.ChapterBreakdown, context=c), target=("chapter", chapter.id))
    ctx.used(gen)
    breakdown = res.output
    if not breakdown.scenes:
        raise NonRetryableError("Planner returned no scenes")

    shots: list[Shot] = []
    for si, sc_spec in enumerate(breakdown.scenes):
        env_id = env_keys.get(sc_spec.environment)
        scene = Scene(project_id=project.id, chapter_id=chapter.id, position=si, title=sc_spec.title[:300],
                      summary=sc_spec.summary, mood=sc_spec.mood[:120],
                      environment_id=uuid.UUID(env_id) if env_id else None,
                      target_duration_s=sum(x.target_duration_s for x in sc_spec.shots),
                      continuity={"notes": sc_spec.continuity})
        s.add(scene)
        await s.flush()
        for shi, sh_spec in enumerate(sc_spec.shots):
            shot = Shot(project_id=project.id, scene_id=scene.id, position=shi, action=sh_spec.action,
                        camera=sh_spec.camera.model_dump(), transition_in=sh_spec.transition_in[:40],
                        target_duration_s=max(1.0, min(sh_spec.target_duration_s, c["max_shot_s"] * 3)),
                        sfx=sh_spec.sfx[:4])
            s.add(shot)
            await s.flush()
            for key in dict.fromkeys(sh_spec.characters):
                if key in char_keys and char_keys[key] in chars:
                    s.add(ShotCharacter(shot_id=shot.id, character_id=uuid.UUID(char_keys[key])))
            for li, line in enumerate(sh_spec.lines):
                if not line.text.strip():
                    continue
                cid = char_keys.get(line.speaker)
                s.add(ScriptLine(project_id=project.id, shot_id=shot.id, position=li, language=lang.code,
                                 speaker_kind=SpeakerKind.CHARACTER if cid else SpeakerKind.NARRATOR,
                                 character_id=uuid.UUID(cid) if cid else None, text=line.text.strip(),
                                 delivery=line.delivery[:200]))
            shots.append(shot)
    await s.flush()
    chapter.status = NodeStatus.GENERATING

    join_id = uuid.UUID(ctx.payload["join_job_id"])
    clip_jobs = []
    for shot in shots:
        ids = await enqueue_shot_jobs(s, project.id, shot.id, project.primary_language,
                                      after=[ctx.job.id], batch_id=ctx.job.batch_id)
        clip_jobs.append(ids["clip"])
    await queue.add_dependencies(s, join_id, clip_jobs)
    return {"scenes": len(breakdown.scenes), "shots": len(shots),
            "input_tokens": res.input_tokens, "output_tokens": res.output_tokens}


async def enqueue_shot_jobs(
    s: AsyncSession, project_id: uuid.UUID, shot_id: uuid.UUID, language: str, *,
    after: list[uuid.UUID] | None = None, force_visual: bool = False, force_voice: bool = False,
    batch_id: uuid.UUID | None = None, priority: int = 50,
) -> dict[str, uuid.UUID]:
    after = after or []
    voice = await queue.enqueue(
        s, project_id=project_id, kind="shot.voice", resource_class=ResourceClass.TTS,
        payload={"shot_id": str(shot_id), "language": language, "force": force_voice},
        depends_on=after, label="Voice", stage="voice", target_type="shot", target_id=shot_id,
        priority=priority, batch_id=batch_id)
    key = await queue.enqueue(
        s, project_id=project_id, kind="shot.keyframe", resource_class=ResourceClass.IMAGE,
        payload={"shot_id": str(shot_id), "force": force_visual},
        depends_on=after, label="Keyframe", stage="visuals", target_type="shot", target_id=shot_id,
        priority=priority, batch_id=batch_id)
    clip = await queue.enqueue(
        s, project_id=project_id, kind="shot.clip", resource_class=ResourceClass.VIDEO,
        payload={"shot_id": str(shot_id), "keyframe_job_id": str(key.id), "language": language,
                 "force": force_visual},
        depends_on=[voice.id, key.id], label="Animate", stage="visuals", target_type="shot",
        target_id=shot_id, priority=priority, batch_id=batch_id)
    return {"voice": voice.id, "keyframe": key.id, "clip": clip.id}


# ---------------------------------------------------------------- per-shot generation


def _voice_for(project: Project, line: ScriptLine, chars: dict[uuid.UUID, Character]) -> str | None:
    if line.character_id and line.character_id in chars and chars[line.character_id].voice_id:
        return chars[line.character_id].voice_id
    voices = project.settings.get("narrator_voices", {})
    return voices.get(line.language) or project.settings.get("narrator_voice")


@handler("shot.voice")
async def shot_voice(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    shot = await s.get(Shot, uuid.UUID(ctx.payload["shot_id"]))
    if shot is None:
        raise NonRetryableError("Shot deleted")
    project = await get_project(s, shot.project_id)
    language = ctx.payload["language"]
    force = bool(ctx.payload.get("force"))
    lines = (await s.scalars(select(ScriptLine).where(ScriptLine.shot_id == shot.id,
                                                      ScriptLine.language == language)
                             .order_by(ScriptLine.position))).all()
    chars = {c.id: c for c in (await s.scalars(select(Character).where(Character.project_id == project.id)))}
    ai = await ctx.ai()
    tts_id = await ai.identity("tts", "speech", language) if lines else ""
    made = skipped = 0
    want_alignment = (project.settings.get("subtitle_mode", "both") != "none"
                      and project.settings.get("word_alignment", True))
    aligned = 0
    for i, line in enumerate(lines):
        voice = _voice_for(project, line, chars)
        h = input_hash("voice", line.text, line.language, voice, line.delivery, tts_id)
        if not force and line.input_hash == h and line.audio_asset_id and line.duration_s:
            skipped += 1
            # Audio is current; still align it if it was only estimated and a transcription model exists now.
            if want_alignment and (line.timing or {}).get("source") == "estimated" \
                    and (line.timing or {}).get("reason") != "alignment rejected":
                from app.models import Asset
                audio = await s.get(Asset, line.audio_asset_id)
                if audio is not None:
                    aligned += await _align_line(ctx, ai, line, asset_path(audio), language)
            continue
        result, gen = await ai.speech(TTSRequest(text=line.text, language=language, voice_id=voice,
                                                 delivery=line.delivery), ctx.workdir, target=("line", line.id))
        ctx.used(gen)
        voice = (result.media.meta or {}).get("voice_id") or voice  # the voice actually used (provider default)
        asset = await store_file(
            s, project_id=project.id, path=result.media.path, kind=AssetKind.AUDIO,
            source=AssetSource.GENERATED, mime_type=result.media.mime_type, generation=gen,
            meta={"line_id": str(line.id), "voice_id": voice})
        measured = asset.duration_s or 0.0
        if measured <= 0:
            raise RuntimeError("TTS produced empty audio")
        if measured < 0.2 or (asset.sample_rate or 0) < 8000:
            raise RuntimeError(f"TTS returned implausible audio (duration={measured}s, rate={asset.sample_rate})")
        timings = result.word_timings
        line.audio_asset_id, line.duration_s = asset.id, measured
        line.input_hash, line.voice_id, line.generation_id = h, voice, gen.id
        if timings:  # provider-reported timings, clamped to the measured audio
            line.word_timings = alignment.sanitize(
                [w for w in timings if float(w["start"]) < measured], measured)
            line.timing = {"source": "dev" if gen.is_dev else "tts", "provider": gen.provider_slug,
                           "model": gen.model_name, "generation_id": str(gen.id)}
        else:
            line.word_timings = None
            line.timing = {"source": "estimated", "reason": "TTS reports no word timings"}
            if want_alignment:
                aligned += await _align_line(ctx, ai, line, asset_path(asset), language)
        made += 1
        await ctx.progress((i + 1) / max(1, len(lines)), f"line {i + 1}/{len(lines)}")
    return {"lines": len(lines), "generated": made, "reused": skipped, "aligned": aligned}


async def _align_line(ctx: JobContext, ai: Any, line: ScriptLine, audio: Any, language: str) -> int:
    """Measure real word times by transcribing the narration, then map them onto the script text.

    Never fails the voice job: without a transcription model, or when the audio does not match the
    script, the line keeps `timing.source = "estimated"` with the reason, and subtitles say so.
    """
    try:
        if not await ai.chain("transcription", "transcribe", language):
            line.timing = {"source": "estimated", "reason": f"no transcription model for '{language}'"}
            return 0
        res, gen = await ai.transcribe(TranscriptionRequest(audio=audio, language=language, word_timestamps=True),
                                       target=("line", line.id))
    except (ProviderError, NoModelAvailable) as exc:
        line.timing = {"source": "estimated", "reason": f"alignment failed: {str(exc)[:200]}"}
        return 0
    ctx.used(gen)
    result = alignment.align(line.text, res.words, line.duration_s or 0.0)
    base = {"provider": gen.provider_slug, "model": gen.model_name, "generation_id": str(gen.id),
            "coverage": round(result.coverage, 3), "heard": res.text[:500]}
    if not result.accepted:
        line.timing = base | {"source": "estimated", "reason": "alignment rejected", "issues": result.issues}
        return 0
    line.word_timings = result.words
    line.timing = base | {"source": "aligned",
                          "interpolated_words": sum(1 for w in result.words if w.get("interpolated"))}
    return 1


async def _shot_inputs(s: AsyncSession, project: Project, shot: Shot) -> tuple[Any, list[Character], Any]:
    scene = await s.get(Scene, shot.scene_id)
    env = await s.get(Environment, scene.environment_id) if scene and scene.environment_id else None
    char_ids = [l.character_id for l in (await s.scalars(select(ShotCharacter)
                                                          .where(ShotCharacter.shot_id == shot.id)))]
    chars = list((await s.scalars(select(Character).where(Character.id.in_(char_ids)))).all()) if char_ids else []
    compiled = compile_shot_prompt(
        style=get_style(project.visual_style), action=shot.action, camera=shot.camera, environment=env,
        continuity=scene.continuity if scene else None, characters=chars,
        base_seed=int(shot.id.int % (2**31)))
    return compiled, chars, scene


async def _reference_paths(s: AsyncSession, chars: list[Character]) -> list[Any]:
    from app.models import Asset, CharacterReference

    paths = []
    for c in chars:
        refs = (await s.scalars(select(CharacterReference).where(CharacterReference.character_id == c.id))).all()
        for r in refs[:3]:
            a = await s.get(Asset, r.asset_id)
            if a:
                paths.append(asset_path(a))
    return paths


@handler("shot.keyframe")
async def shot_keyframe(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    shot = await s.get(Shot, uuid.UUID(ctx.payload["shot_id"]))
    if shot is None:
        raise NonRetryableError("Shot deleted")
    project = await get_project(s, shot.project_id)
    compiled, chars, _scene = await _shot_inputs(s, project, shot)
    ai = await ctx.ai()
    ref_ids = sorted(str(c.id) for c in chars)
    h = input_hash("visual", compiled.prompt, compiled.negative_prompt, compiled.seed, project.master_aspect,
                   ref_ids, await ai.identity("image", "keyframe"), await ai.identity("video", "clip"))
    force = bool(ctx.payload.get("force"))
    if not force and shot.current_take_id:
        cur = await s.get(ShotTake, shot.current_take_id)
        if cur and cur.input_hash == h and cur.keyframe_asset_id:
            return {"take_id": str(cur.id), "reused": True}
    # Resume: a previous attempt may have created the take but failed before the clip.
    pending = await s.scalar(select(ShotTake).where(ShotTake.shot_id == shot.id, ShotTake.input_hash == h,
                                                    ShotTake.clip_asset_id.is_(None),
                                                    ShotTake.keyframe_asset_id.is_not(None))
                             .order_by(ShotTake.version.desc()))
    if pending and not force:
        return {"take_id": str(pending.id), "reused": True}
    shot.status = NodeStatus.GENERATING
    w, h_px = master_resolution(project.master_aspect)
    refs = await _reference_paths(s, chars) if (await ai.capabilities("image", "keyframe")).reference_images else []
    media, gen = await ai.image(ImageRequest(
        prompt=compiled.prompt, negative_prompt=compiled.negative_prompt, width=w, height=h_px,
        seed=compiled.seed, reference_images=refs, label=f"shot {str(shot.id)[:8]}",
        style=project.visual_style), ctx.workdir, target=("shot", shot.id))
    ctx.used(gen)
    asset = await store_file(s, project_id=project.id, path=media.path, kind=AssetKind.IMAGE,
                             source=AssetSource.GENERATED, mime_type=media.mime_type, generation=gen,
                             meta={"shot_id": str(shot.id), "role": "keyframe"})
    version = (await s.scalar(select(func.max(ShotTake.version)).where(ShotTake.shot_id == shot.id)) or 0) + 1
    take = ShotTake(shot_id=shot.id, version=version, aspect=project.master_aspect,
                    compiled_prompt=compiled.prompt, input_hash=h, keyframe_asset_id=asset.id,
                    provider=gen.provider_slug, model=gen.model_name, seed=compiled.seed)
    s.add(take)
    await s.flush()
    return {"take_id": str(take.id), "reused": False}


@handler("shot.clip")
async def shot_clip(ctx: JobContext) -> dict[str, Any]:
    from app.models import Asset

    s = ctx.session
    shot = await s.get(Shot, uuid.UUID(ctx.payload["shot_id"]))
    if shot is None:
        raise NonRetryableError("Shot deleted")
    project = await get_project(s, shot.project_id)
    key_job = await s.get(GenerationJob, uuid.UUID(ctx.payload["keyframe_job_id"]))
    if key_job is None or not key_job.result or "take_id" not in key_job.result:
        raise NonRetryableError("Keyframe result missing")
    take = await s.get(ShotTake, uuid.UUID(key_job.result["take_id"]))
    if take is None or take.keyframe_asset_id is None:
        raise NonRetryableError("Take or keyframe missing")
    lines = (await s.scalars(select(ScriptLine).where(ScriptLine.shot_id == shot.id,
                                                      ScriptLine.language == ctx.payload["language"])
                             .order_by(ScriptLine.position))).all()
    needed = shot_duration(shot.target_duration_s, None, [l.duration_s or 0.0 for l in lines])
    ai = await ctx.ai()
    vcaps = await ai.capabilities("video", "clip")
    if take.clip_asset_id and take.duration_s and take.duration_s >= needed - 0.05 and not ctx.payload.get("force"):
        shot.current_take_id, shot.status = take.id, NodeStatus.READY
        return {"take_id": str(take.id), "reused": True}
    cap = vcaps.max_clip_seconds
    if cap and needed > cap:
        # Provider cannot make clips this long; generate the max and the renderer holds the last frame.
        # (Phase 3: split into continuation segments using last-frame conditioning.)
        gen_duration = cap
    else:
        gen_duration = needed
    keyframe = await s.get(Asset, take.keyframe_asset_id)
    w, h = master_resolution(project.master_aspect)
    compiled, chars, _ = await _shot_inputs(s, project, shot)
    refs = await _reference_paths(s, chars) if vcaps.reference_images else []
    fps = int(project.settings.get("fps", 30))
    await ctx.progress(0.1, "generating clip")
    media, gen = await ai.video(VideoRequest(
        prompt=take.compiled_prompt, negative_prompt=compiled.negative_prompt, duration_s=gen_duration,
        width=w, height=h, fps=fps, seed=take.seed or compiled.seed, camera=shot.camera,
        init_image=asset_path(keyframe), reference_images=refs, label=str(shot.id), style=project.visual_style,
        aspect_ratio=project.master_aspect), ctx.workdir, target=("shot", shot.id))
    ctx.used(gen)
    asset = await store_file(s, project_id=project.id, path=media.path, kind=AssetKind.VIDEO,
                             source=AssetSource.GENERATED, mime_type=media.mime_type, generation=gen,
                             meta={"shot_id": str(shot.id), "take_id": str(take.id)})
    if not asset.duration_s or asset.duration_s < 0.2 or not asset.width:
        raise RuntimeError(f"Video provider returned invalid media (duration={asset.duration_s})")
    take.clip_asset_id, take.duration_s = asset.id, asset.duration_s
    take.provider, take.model = gen.provider_slug, gen.model_name
    shot.current_take_id, shot.status = take.id, NodeStatus.READY
    return {"take_id": str(take.id), "duration_s": asset.duration_s}


# ---------------------------------------------------------------- music & finalize


@handler("audio.music")
async def audio_music(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    project = await get_project(s, ctx.job.project_id)
    if not project.settings.get("music", True):
        return {"skipped": "music disabled"}
    outline = await get_doc(s, project.id, PlanDocumentKind.OUTLINE)
    moods = list(dict.fromkeys((outline.content.get("music_moods") if outline else None) or ["calm"]))[:6]
    ai = await ctx.ai()
    music_id = await ai.identity("music", "music")
    existing = {c.mood: c for c in (await s.scalars(select(AudioCue).where(
        AudioCue.project_id == project.id, AudioCue.kind == AudioCueKind.MUSIC, AudioCue.scene_id.is_(None))))}
    made = 0
    for i, mood in enumerate(moods):
        h = input_hash("music", mood, music_id)
        cue = existing.get(mood)
        if cue and cue.input_hash == h and cue.asset_id:
            continue
        media, gen = await ai.music(MusicRequest(prompt=f"{mood} underscore for a 3D video", mood=mood,
                                                 duration_s=60, seed=i + 1), ctx.workdir,
                                    target=("project", project.id))
        ctx.used(gen)
        asset = await store_file(s, project_id=project.id, path=media.path, kind=AssetKind.AUDIO,
                                 source=AssetSource.GENERATED, mime_type=media.mime_type, generation=gen,
                                 meta={"mood": mood})
        if cue is None:
            cue = AudioCue(project_id=project.id, kind=AudioCueKind.MUSIC, mood=mood,
                           prompt=f"{mood} underscore", gain_db=-16.0)
            s.add(cue)
        cue.asset_id, cue.input_hash = asset.id, h
        made += 1
    return {"moods": moods, "generated": made}


@handler("pipeline.finalize")
async def pipeline_finalize(ctx: JobContext) -> dict[str, Any]:
    """All planned shots are generated. Mark the project ready and queue requested renders."""
    from app.services.production import queue_render

    s = ctx.session
    project = await get_project(s, ctx.job.project_id)
    shots = (await s.scalars(select(Shot).where(Shot.project_id == project.id))).all()
    not_ready = [str(sh.id) for sh in shots if sh.current_take_id is None]
    if not_ready:
        raise NonRetryableError(f"{len(not_ready)} shots have no generated take")
    for ch in (await s.scalars(select(Chapter).where(Chapter.project_id == project.id))).all():
        ch.status = NodeStatus.READY
    for sc in (await s.scalars(select(Scene).where(Scene.project_id == project.id))).all():
        sc.status = NodeStatus.READY
    project.status = ProjectStatus.READY
    renders = []
    for spec in ctx.payload.get("renders", []):
        r = await queue_render(s, project, language=spec.get("language") or project.primary_language,
                               profile_slug=spec["profile"], subtitle_mode=spec.get("subtitle_mode", "both"),
                               subtitle_style=spec.get("subtitle_style"), batch_id=ctx.job.batch_id)
        renders.append(str(r.id))
    return {"shots": len(shots), "renders": renders}


async def _shot_failed(session: AsyncSession, job: GenerationJob) -> None:
    shot = await session.get(Shot, uuid.UUID(job.payload["shot_id"]))
    if shot is not None:
        shot.status = NodeStatus.FAILED


for _kind in ("shot.voice", "shot.keyframe", "shot.clip"):
    on_failure(_kind)(_shot_failed)
