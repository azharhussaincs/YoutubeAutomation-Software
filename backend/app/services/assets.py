"""Asset registration: every file the system keeps gets a DB row with probed metadata."""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path
from typing import Any

from PIL import Image
from sqlalchemy.ext.asyncio import AsyncSession

from app.media.ffmpeg import probe
from app.models import Asset
from app.models.enums import AssetKind, AssetSource
from app.storage.backend import get_storage, sha256_file

EXT_FOR_MIME = {
    "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp", "video/mp4": ".mp4",
    "audio/wav": ".wav", "audio/x-wav": ".wav", "audio/mpeg": ".mp3", "audio/aac": ".aac",
    "audio/flac": ".flac", "audio/ogg": ".ogg", "application/x-subrip": ".srt", "text/vtt": ".vtt",
    "text/x-ass": ".ass", "application/json": ".json",
}


def input_hash(*parts: Any) -> str:
    """Stable hash of everything that influences a generated artifact."""
    blob = json.dumps(parts, sort_keys=True, default=str, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


async def store_file(
    session: AsyncSession,
    *,
    project_id: uuid.UUID,
    path: Path,
    kind: AssetKind,
    source: AssetSource,
    mime_type: str,
    provider: str | None = None,
    model: str | None = None,
    is_dev: bool = False,
    license: dict[str, Any] | None = None,
    original_filename: str | None = None,
    meta: dict[str, Any] | None = None,
    move: bool = True,
    generation: Any = None,
) -> Asset:
    """Register a file as an asset. Pass `generation` (a GenerationRecord) for AI outputs: provider,
    model and dev flag are then taken from the record, and the record gets the probed output metadata."""
    if generation is not None:
        provider, model = generation.provider_slug, generation.model_name
        is_dev = bool(generation.is_dev)
        license = license or {"type": "generated", "provider": generation.provider_slug}
        meta = (meta or {}) | {"provenance": generation.provenance or ("dev" if is_dev else "ai")}
    ext = EXT_FOR_MIME.get(mime_type) or path.suffix
    asset = Asset(
        id=uuid.uuid4(),
        project_id=project_id,
        kind=kind,
        source=source,
        mime_type=mime_type,
        original_filename=original_filename,
        size_bytes=path.stat().st_size,
        sha256=sha256_file(path),
        provider=provider,
        model=model,
        is_dev_placeholder=is_dev,
        license=license or {},
        meta=meta or {},
        storage_key="",
        generation_id=generation.id if generation is not None else None,
    )
    if kind in (AssetKind.VIDEO, AssetKind.AUDIO):
        info = await probe(path)
        asset.duration_s = info.duration
        if info.video:
            asset.width, asset.height, asset.fps = info.video.width, info.video.height, info.video.fps
            asset.codec = info.video.codec_name
        if info.audio:
            asset.sample_rate = info.audio.sample_rate
            asset.codec = asset.codec or info.audio.codec_name
    elif kind == AssetKind.IMAGE:
        with Image.open(path) as im:
            asset.width, asset.height = im.size
    asset.storage_key = get_storage().put_file(path, project_id=project_id, kind=kind.value, ext=ext, move=move)
    if generation is not None:
        generation.output = (generation.output or {}) | {
            k: v for k, v in {"asset_id": str(asset.id), "mime_type": mime_type, "duration_s": asset.duration_s,
                              "width": asset.width, "height": asset.height, "fps": asset.fps,
                              "sample_rate": asset.sample_rate, "sha256": asset.sha256}.items() if v is not None}
    session.add(asset)
    await session.flush()
    return asset


def asset_path(asset: Asset) -> Path:
    return get_storage().local_path(asset.storage_key)


def asset_provenance(asset: Asset) -> str:
    """What made this asset, for the UI: ai | procedural | dev | uploaded | imported | rendered | legacy."""
    if asset.source == AssetSource.UPLOAD:
        return "uploaded"
    if asset.source == AssetSource.LIBRARY:
        return "imported"
    if asset.source == AssetSource.RENDERED:
        return "rendered"
    if asset.is_dev_placeholder:
        return "dev"
    return str((asset.meta or {}).get("provenance") or "ai")
