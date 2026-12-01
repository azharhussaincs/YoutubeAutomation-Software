"""Localization: translate the script into another language and voice it. Visuals are reused."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import delete, select

from app.jobs import queue
from app.jobs.worker import JobContext, NonRetryableError, handler
from app.languages.registry import get_language
from app.models import Project, ScriptLine, Shot
from app.models.enums import ResourceClass
from app.providers.base import StructuredRequest
from app.services import planning_prompts as pp
from app.services import planning_schemas as ps

BATCH = 60  # lines per translation request


@handler("localize.translate")
async def localize_translate(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    project = await s.get(Project, ctx.job.project_id)
    if project is None:
        raise NonRetryableError("Project deleted")
    target = get_language(ctx.payload["language"])
    source = get_language(project.primary_language)
    src_lines = (await s.scalars(select(ScriptLine).where(ScriptLine.project_id == project.id,
                                                          ScriptLine.language == source.code))).all()
    if not src_lines:
        raise NonRetryableError("Nothing to translate: generate the primary language first")
    # Replace any previous translation of this language (old audio assets stay in storage).
    await s.execute(delete(ScriptLine).where(ScriptLine.project_id == project.id,
                                             ScriptLine.language == target.code))
    ai = await ctx.ai()
    translated: dict[str, str] = {}
    for i in range(0, len(src_lines), BATCH):
        chunk = src_lines[i : i + BATCH]
        c = {"source_language_name": source.name, "target_language_name": target.name,
             "target_language": target.code, "lines": [{"id": str(l.id), "text": l.text} for l in chunk]}
        res, gen = await ai.structured("translate", StructuredRequest(
            task="translate", system=pp.planner_system(target.words_per_minute), prompt=pp.translate_prompt(c),
            schema=ps.Translation, context=c), target=("project", project.id), language=target.code)
        ctx.used(gen)
        for tl in res.output.lines:
            translated[tl.id] = tl.text
        await ctx.progress(min(0.9, (i + BATCH) / len(src_lines)), "translating")
    missing = [str(l.id) for l in src_lines if str(l.id) not in translated]
    if missing:
        raise RuntimeError(f"Translation missing {len(missing)} lines")
    for l in src_lines:
        s.add(ScriptLine(project_id=project.id, shot_id=l.shot_id, position=l.position, language=target.code,
                         speaker_kind=l.speaker_kind, character_id=l.character_id,
                         text=translated[str(l.id)], delivery=l.delivery))
    await s.flush()
    shot_ids = list(dict.fromkeys(l.shot_id for l in src_lines))
    voice_jobs = []
    for sid in shot_ids:
        j = await queue.enqueue(s, project_id=project.id, kind="shot.voice", resource_class=ResourceClass.TTS,
                                payload={"shot_id": str(sid), "language": target.code}, depends_on=[ctx.job.id],
                                label=f"Voice ({target.code})", stage="voice", target_type="shot", target_id=sid,
                                priority=50, batch_id=ctx.job.batch_id)
        voice_jobs.append(j.id)
    await queue.add_dependencies(s, uuid.UUID(ctx.payload["join_job_id"]), voice_jobs)
    return {"lines": len(src_lines), "shots": len(shot_ids)}


@handler("pipeline.localized")
async def pipeline_localized(ctx: JobContext) -> dict[str, Any]:
    s = ctx.session
    lang = ctx.payload["language"]
    shots = (await s.scalars(select(Shot).where(Shot.project_id == ctx.job.project_id))).all()
    lines = (await s.scalars(select(ScriptLine).where(ScriptLine.project_id == ctx.job.project_id,
                                                      ScriptLine.language == lang))).all()
    unvoiced = [str(l.id) for l in lines if not l.audio_asset_id]
    if unvoiced:
        raise NonRetryableError(f"{len(unvoiced)} {lang} lines have no audio")
    return {"language": lang, "lines": len(lines), "shots": len(shots)}
