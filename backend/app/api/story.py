"""Timeline structure, shot/scene editing & regeneration, characters, environments."""

from __future__ import annotations

import random
import uuid

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api.deps import DB, OwnedProject, rate_limit
from app.config import get_settings
from app.models import (
    Asset,
    Chapter,
    Character,
    CharacterReference,
    Environment,
    Project,
    Scene,
    ScriptLine,
    Shot,
    ShotCharacter,
    ShotTake,
)
from app.models.enums import AssetKind, AssetSource, NodeStatus
from app.schemas.api import (
    AssetOut,
    ChapterOut,
    CharacterIn,
    CharacterOut,
    CharacterPatch,
    CharacterReferenceOut,
    EnvironmentOut,
    LineOut,
    LinePatch,
    RegenerateIn,
    ReorderShotsIn,
    SceneOut,
    SelectTakeIn,
    ShotOut,
    ShotPatch,
    StructureOut,
    TakeOut,
)
from app.services import media_urls, production
from app.services.assets import store_file
from app.services.timeline import load_structure
from app.services.uploads import receive_image

router = APIRouter(prefix="/api/projects/{project_id}", tags=["timeline"])


def asset_out(a: Asset) -> AssetOut:
    out = AssetOut.model_validate(a)
    out.url = media_urls.sign(a.id) or ""
    return out


async def _take_out(session: DB, take: ShotTake | None) -> TakeOut | None:
    if take is None:
        return None
    out = TakeOut.model_validate(take)
    out.keyframe_url = media_urls.sign(take.keyframe_asset_id)
    out.clip_url = media_urls.sign(take.clip_asset_id)
    if take.clip_asset_id:
        a = await session.get(Asset, take.clip_asset_id)
        out.is_dev = bool(a and a.is_dev_placeholder)
    return out


async def _shot_out(session: DB, sh: Shot, takes: dict[uuid.UUID, ShotTake], counts: dict[uuid.UUID, int],
                    language: str | None) -> ShotOut:
    out = ShotOut.model_validate(sh, from_attributes=True)
    out.character_ids = [l.character_id for l in sh.character_links]
    out.lines = []
    for l in sh.lines:
        if language and l.language != language:
            continue
        lo = LineOut.model_validate(l)
        lo.audio_url = media_urls.sign(l.audio_asset_id)
        out.lines.append(lo)
    out.current_take = await _take_out(session, takes.get(sh.current_take_id)) if sh.current_take_id else None
    out.takes_count = counts.get(sh.id, 0)
    return out


async def _character_out(session: DB, c: Character) -> CharacterOut:
    out = CharacterOut.model_validate(
        {f: getattr(c, f) for f in CharacterOut.model_fields if f != "references"})
    refs = (await session.scalars(select(CharacterReference).where(CharacterReference.character_id == c.id)
                                  .order_by(CharacterReference.created_at))).all()
    out.references = []
    for r in refs:
        a = await session.get(Asset, r.asset_id)
        if a:
            out.references.append(CharacterReferenceOut(id=r.id, kind=r.kind, notes=r.notes, asset=asset_out(a)))
    return out


# ---------------------------------------------------------------- structure


@router.get("/structure", response_model=StructureOut)
async def structure(project: OwnedProject, session: DB, language: str | None = None) -> StructureOut:
    chapters = await load_structure(session, project.id)
    take_ids = [sh.current_take_id for ch in chapters for sc in ch.scenes for sh in sc.shots if sh.current_take_id]
    takes = {t.id: t for t in (await session.scalars(select(ShotTake).where(ShotTake.id.in_(take_ids))))}
    from sqlalchemy import func

    counts = dict((await session.execute(
        select(ShotTake.shot_id, func.count()).join(Shot, Shot.id == ShotTake.shot_id)
        .where(Shot.project_id == project.id).group_by(ShotTake.shot_id))).all())
    lang = language or project.primary_language
    ch_out = []
    for ch in chapters:
        co = ChapterOut.model_validate(ch, from_attributes=True)
        co.scenes = []
        for sc in ch.scenes:
            so = SceneOut.model_validate(sc, from_attributes=True)
            so.shots = [await _shot_out(session, sh, takes, counts, lang) for sh in sc.shots]
            co.scenes.append(so)
        ch_out.append(co)
    chars = (await session.scalars(select(Character).where(Character.project_id == project.id)
                                   .order_by(Character.created_at))).all()
    envs = (await session.scalars(select(Environment).where(Environment.project_id == project.id)
                                  .order_by(Environment.created_at))).all()
    langs = sorted({r[0] for r in (await session.execute(
        select(ScriptLine.language).where(ScriptLine.project_id == project.id).distinct())).all()})
    return StructureOut(chapters=ch_out, characters=[await _character_out(session, c) for c in chars],
                        environments=[EnvironmentOut.model_validate(e) for e in envs], languages=langs)


async def _get_shot(session: DB, project: Project, shot_id: uuid.UUID) -> Shot:
    shot = await session.scalar(select(Shot).where(Shot.id == shot_id).options(
        selectinload(Shot.lines), selectinload(Shot.character_links)))
    if shot is None or shot.project_id != project.id:
        raise HTTPException(404, "Shot not found")
    return shot


async def _single_shot_out(session: DB, project: Project, shot: Shot) -> ShotOut:
    takes = {t.id: t for t in (await session.scalars(select(ShotTake).where(ShotTake.shot_id == shot.id)))}
    await session.refresh(shot, ["lines", "character_links"])
    return await _shot_out(session, shot, takes, {shot.id: len(takes)}, project.primary_language)


@router.get("/shots/{shot_id}", response_model=ShotOut)
async def get_shot(shot_id: uuid.UUID, project: OwnedProject, session: DB) -> ShotOut:
    return await _single_shot_out(session, project, await _get_shot(session, project, shot_id))


@router.patch("/shots/{shot_id}", response_model=ShotOut)
async def edit_shot(shot_id: uuid.UUID, body: ShotPatch, project: OwnedProject, session: DB) -> ShotOut:
    shot = await _get_shot(session, project, shot_id)
    data = body.model_dump(exclude_unset=True)
    visual_change = False
    if "character_ids" in data:
        ids = set(data.pop("character_ids") or [])
        valid = {c.id for c in (await session.scalars(select(Character).where(
            Character.project_id == project.id, Character.id.in_(ids))))}
        if valid != ids:
            raise HTTPException(422, "Unknown character id")
        for link in list(shot.character_links):
            await session.delete(link)
        await session.flush()
        for cid in ids:
            session.add(ShotCharacter(shot_id=shot.id, character_id=cid))
        visual_change = True
    for k, v in data.items():
        if v is not None:
            setattr(shot, k, v)
            visual_change = visual_change or k in ("action", "camera")
    if visual_change or "target_duration_s" in data:
        shot.status = NodeStatus.STALE
    await session.commit()
    return await _single_shot_out(session, project, shot)


@router.delete("/shots/{shot_id}", status_code=204)
async def delete_shot(shot_id: uuid.UUID, project: OwnedProject, session: DB) -> None:
    shot = await _get_shot(session, project, shot_id)
    siblings = (await session.scalars(select(Shot).where(Shot.scene_id == shot.scene_id)
                                      .order_by(Shot.position))).all()
    if len(siblings) == 1:
        raise HTTPException(422, "A scene needs at least one shot; delete the scene instead")
    shot.current_take_id = None
    await session.flush()
    await session.delete(shot)
    for i, s in enumerate(x for x in siblings if x.id != shot.id):
        s.position = i
    await session.commit()


@router.post("/scenes/{scene_id}/reorder", response_model=list[uuid.UUID])
async def reorder_shots(scene_id: uuid.UUID, body: ReorderShotsIn, project: OwnedProject, session: DB) -> list:
    scene = await session.get(Scene, scene_id)
    if scene is None or scene.project_id != project.id:
        raise HTTPException(404, "Scene not found")
    shots = {s.id: s for s in (await session.scalars(select(Shot).where(Shot.scene_id == scene.id)))}
    if set(body.ids) != set(shots):
        raise HTTPException(422, "ids must list every shot of the scene exactly once")
    for i, sid in enumerate(body.ids):
        shots[sid].position = i
    await session.commit()
    return body.ids


@router.patch("/lines/{line_id}", response_model=LineOut)
async def edit_line(line_id: uuid.UUID, body: LinePatch, project: OwnedProject, session: DB) -> LineOut:
    line = await session.get(ScriptLine, line_id)
    if line is None or line.project_id != project.id:
        raise HTTPException(404, "Line not found")
    for k, v in body.model_dump(exclude_unset=True).items():
        if v is not None:
            setattr(line, k, v)
    shot = await session.get(Shot, line.shot_id)
    if shot:
        shot.status = NodeStatus.STALE
    await session.commit()
    out = LineOut.model_validate(line)
    out.audio_url = media_urls.sign(line.audio_asset_id)
    return out


@router.post("/shots/{shot_id}/regenerate", status_code=202, dependencies=[rate_limit(0.3)])
async def regenerate_shot(shot_id: uuid.UUID, body: RegenerateIn, project: OwnedProject, session: DB) -> dict:
    shot = await _get_shot(session, project, shot_id)
    try:
        ids = await production.regenerate_shot(session, project, shot, visual=body.visual, voice=body.voice)
    except production.ConflictError as exc:
        raise HTTPException(409, str(exc)) from None
    await session.commit()
    return {k: str(v) for k, v in ids.items()}


@router.post("/scenes/{scene_id}/regenerate", status_code=202, dependencies=[rate_limit(0.3)])
async def regenerate_scene(scene_id: uuid.UUID, body: RegenerateIn, project: OwnedProject, session: DB) -> dict:
    scene = await session.get(Scene, scene_id)
    if scene is None or scene.project_id != project.id:
        raise HTTPException(404, "Scene not found")
    try:
        n = await production.regenerate_scene(session, project, scene, visual=body.visual, voice=body.voice)
    except production.ConflictError as exc:
        raise HTTPException(409, str(exc)) from None
    await session.commit()
    return {"shots": n}


@router.get("/shots/{shot_id}/takes", response_model=list[TakeOut])
async def list_takes(shot_id: uuid.UUID, project: OwnedProject, session: DB) -> list[TakeOut]:
    shot = await _get_shot(session, project, shot_id)
    takes = (await session.scalars(select(ShotTake).where(ShotTake.shot_id == shot.id)
                                   .order_by(ShotTake.version.desc()))).all()
    return [t for t in [await _take_out(session, t) for t in takes] if t]


@router.post("/shots/{shot_id}/select-take", response_model=ShotOut)
async def select_take(shot_id: uuid.UUID, body: SelectTakeIn, project: OwnedProject, session: DB) -> ShotOut:
    shot = await _get_shot(session, project, shot_id)
    take = await session.get(ShotTake, body.take_id)
    if take is None or take.shot_id != shot.id or take.clip_asset_id is None:
        raise HTTPException(422, "Take not found or not fully generated")
    shot.current_take_id, shot.status = take.id, NodeStatus.READY
    await session.commit()
    return await _single_shot_out(session, project, shot)


@router.delete("/chapters/{chapter_id}", status_code=204)
async def delete_chapter(chapter_id: uuid.UUID, project: OwnedProject, session: DB) -> None:
    ch = await session.get(Chapter, chapter_id)
    if ch is None or ch.project_id != project.id:
        raise HTTPException(404, "Chapter not found")
    shots = (await session.scalars(select(Shot).join(Scene).where(Scene.chapter_id == ch.id))).all()
    for sh in shots:
        sh.current_take_id = None
    await session.flush()
    await session.delete(ch)
    await session.commit()


# ---------------------------------------------------------------- characters


@router.get("/characters", response_model=list[CharacterOut])
async def list_characters(project: OwnedProject, session: DB) -> list[CharacterOut]:
    chars = (await session.scalars(select(Character).where(Character.project_id == project.id)
                                   .order_by(Character.created_at))).all()
    return [await _character_out(session, c) for c in chars]


@router.post("/characters", response_model=CharacterOut, status_code=201)
async def create_character(body: CharacterIn, project: OwnedProject, session: DB) -> CharacterOut:
    c = Character(project_id=project.id, seed=random.randrange(1, 2**31), **body.model_dump())
    session.add(c)
    await session.commit()
    return await _character_out(session, c)


async def _get_character(session: DB, project: Project, cid: uuid.UUID) -> Character:
    c = await session.get(Character, cid)
    if c is None or c.project_id != project.id:
        raise HTTPException(404, "Character not found")
    return c


@router.patch("/characters/{character_id}", response_model=CharacterOut)
async def update_character(character_id: uuid.UUID, body: CharacterPatch, project: OwnedProject,
                           session: DB) -> CharacterOut:
    c = await _get_character(session, project, character_id)
    for k, v in body.model_dump(exclude_unset=True).items():
        setattr(c, k, v)
    await session.commit()
    return await _character_out(session, c)


@router.delete("/characters/{character_id}", status_code=204)
async def delete_character(character_id: uuid.UUID, project: OwnedProject, session: DB) -> None:
    c = await _get_character(session, project, character_id)
    await session.delete(c)
    await session.commit()


@router.post("/characters/{character_id}/references", response_model=CharacterReferenceOut, status_code=201,
             dependencies=[rate_limit(0.3)])
async def upload_reference(
    character_id: uuid.UUID, project: OwnedProject, session: DB, file: UploadFile = File(...),
    kind: str = Form("appearance", max_length=40), notes: str = Form("", max_length=2000),
    rights_confirmed: bool = Form(False),
) -> CharacterReferenceOut:
    if not rights_confirmed:
        raise HTTPException(422, "Confirm you own or have permission to use this image")
    c = await _get_character(session, project, character_id)
    path, mime, name = await receive_image(file, get_settings().work_path / "uploads")
    asset = await store_file(session, project_id=project.id, path=path, kind=AssetKind.IMAGE,
                             source=AssetSource.UPLOAD, mime_type=mime, original_filename=name,
                             license={"type": "user-provided", "rights_confirmed": True},
                             meta={"character_id": str(c.id), "role": "reference"})
    ref = CharacterReference(character_id=c.id, asset_id=asset.id, kind=kind, notes=notes)
    session.add(ref)
    await session.commit()
    return CharacterReferenceOut(id=ref.id, kind=ref.kind, notes=ref.notes, asset=asset_out(asset))


@router.delete("/characters/{character_id}/references/{ref_id}", status_code=204)
async def delete_reference(character_id: uuid.UUID, ref_id: uuid.UUID, project: OwnedProject, session: DB) -> None:
    await _get_character(session, project, character_id)
    ref = await session.get(CharacterReference, ref_id)
    if ref is None or ref.character_id != character_id:
        raise HTTPException(404, "Reference not found")
    await session.delete(ref)
    await session.commit()


@router.get("/environments", response_model=list[EnvironmentOut])
async def list_environments(project: OwnedProject, session: DB) -> list[Environment]:
    return list((await session.scalars(select(Environment).where(Environment.project_id == project.id))).all())


@router.get("/assets", response_model=list[AssetOut])
async def list_assets(project: OwnedProject, session: DB, kind: str | None = None, limit: int = 200) -> list:
    q = select(Asset).where(Asset.project_id == project.id).order_by(Asset.created_at.desc()).limit(min(limit, 1000))
    if kind:
        q = q.where(Asset.kind == AssetKind(kind))
    return [asset_out(a) for a in (await session.scalars(q)).all()]
