"""Timeline resolution.

The *real* timeline is computed from measured media durations. Plan estimates
(`target_duration_s`) are only a floor for visuals; narration is never cut.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models import Asset, Chapter, Scene, ScriptLine, Shot, ShotTake

LEAD_IN_S = 0.25
GAP_S = 0.2
TAIL_S = 0.35


def voice_span(durations: Sequence[float]) -> float:
    if not durations:
        return 0.0
    return LEAD_IN_S + sum(durations) + GAP_S * (len(durations) - 1) + TAIL_S


def line_offsets(durations: Sequence[float]) -> list[float]:
    offsets, t = [], LEAD_IN_S
    for d in durations:
        offsets.append(t)
        t += d + GAP_S
    return offsets


def shot_duration(target: float, clip_duration: float | None, durations: Sequence[float]) -> float:
    visual = clip_duration if clip_duration else target
    return round(max(visual, voice_span(durations), 0.5), 3)


@dataclass
class ResolvedLine:
    line_id: str
    start: float  # absolute
    duration: float
    text: str
    speaker: str
    audio_asset_id: str | None
    word_timings: list[dict[str, Any]] | None = None


@dataclass
class ResolvedShot:
    shot_id: str
    chapter_id: str
    scene_id: str
    chapter_title: str
    scene_title: str
    start: float
    duration: float
    take_id: str | None
    clip_asset_id: str | None
    transition_in: str
    sfx: list[str]
    lines: list[ResolvedLine] = field(default_factory=list)


@dataclass
class ResolvedTimeline:
    language: str
    duration: float
    shots: list[ResolvedShot]
    missing: list[str]  # human-readable problems (missing clip / audio)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def chapters(self) -> list[dict[str, Any]]:
        seen: dict[str, dict[str, Any]] = {}
        for s in self.shots:
            if s.chapter_id not in seen:
                seen[s.chapter_id] = {"chapter_id": s.chapter_id, "title": s.chapter_title, "start": s.start}
        return list(seen.values())


async def load_structure(session: AsyncSession, project_id: uuid.UUID) -> list[Chapter]:
    res = await session.scalars(
        select(Chapter)
        .where(Chapter.project_id == project_id)
        .order_by(Chapter.position)
        .options(
            selectinload(Chapter.scenes).selectinload(Scene.shots).selectinload(Shot.lines),
            selectinload(Chapter.scenes).selectinload(Scene.shots).selectinload(Shot.character_links),
        )
    )
    return list(res.unique().all())


async def resolve(session: AsyncSession, project_id: uuid.UUID, language: str) -> ResolvedTimeline:
    chapters = await load_structure(session, project_id)
    take_ids = [sh.current_take_id for ch in chapters for sc in ch.scenes for sh in sc.shots if sh.current_take_id]
    takes = {t.id: t for t in (await session.scalars(select(ShotTake).where(ShotTake.id.in_(take_ids)))).all()}
    clip_ids = [t.clip_asset_id for t in takes.values() if t.clip_asset_id]
    clips = {a.id: a for a in (await session.scalars(select(Asset).where(Asset.id.in_(clip_ids)))).all()}

    shots: list[ResolvedShot] = []
    missing: list[str] = []
    t = 0.0
    for ch in chapters:
        for sc in ch.scenes:
            for sh in sc.shots:
                lines: list[ScriptLine] = [l for l in sh.lines if l.language == language]
                label = f"{ch.title} / {sc.title} / shot {sh.position + 1}"
                take = takes.get(sh.current_take_id) if sh.current_take_id else None
                clip = clips.get(take.clip_asset_id) if take and take.clip_asset_id else None
                if clip is None:
                    missing.append(f"{label}: no rendered clip")
                durs = []
                for l in lines:
                    if l.audio_asset_id is None or not l.duration_s:
                        missing.append(f"{label}: line {l.position + 1} has no {language} audio")
                    durs.append(l.duration_s or 0.0)
                dur = shot_duration(sh.target_duration_s, clip.duration_s if clip else None, durs)
                offs = line_offsets(durs)
                shots.append(
                    ResolvedShot(
                        shot_id=str(sh.id), chapter_id=str(ch.id), scene_id=str(sc.id),
                        chapter_title=ch.title, scene_title=sc.title, start=round(t, 3), duration=dur,
                        take_id=str(take.id) if take else None,
                        clip_asset_id=str(clip.id) if clip else None,
                        transition_in=sh.transition_in, sfx=list(sh.sfx or []),
                        lines=[
                            ResolvedLine(
                                line_id=str(l.id), start=round(t + off, 3), duration=l.duration_s or 0.0,
                                text=l.text,
                                speaker=l.speaker_kind.value if l.character_id is None else str(l.character_id),
                                audio_asset_id=str(l.audio_asset_id) if l.audio_asset_id else None,
                                word_timings=l.word_timings,
                            )
                            for l, off in zip(lines, offs, strict=True)
                        ],
                    )
                )
                t += dur
    return ResolvedTimeline(language=language, duration=round(t, 3), shots=shots, missing=missing)
