"""Authorized media delivery by asset id (signed URL). Range requests supported for video seeking."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import FileResponse

from app.api.deps import DB
from app.models import Asset
from app.services import media_urls
from app.storage.backend import StorageError, get_storage

router = APIRouter(prefix="/api/assets", tags=["assets"])


@router.get("/{asset_id}/content")
async def content(asset_id: uuid.UUID, session: DB, sig: str = Query(..., max_length=2000),
                  download: bool = False) -> FileResponse:
    if not media_urls.verify(asset_id, sig):
        raise HTTPException(403, "Invalid or expired media link")
    asset = await session.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(404, "Asset not found")
    try:
        path = get_storage().local_path(asset.storage_key)
    except StorageError:
        raise HTTPException(404, "Asset content missing") from None
    ext = {"video/mp4": "mp4", "image/png": "png", "image/jpeg": "jpg", "image/webp": "webp",
           "audio/wav": "wav", "application/x-subrip": "srt", "text/vtt": "vtt"}.get(asset.mime_type, "bin")
    filename = f"{asset.kind.value}-{str(asset.id)[:8]}.{ext}"
    return FileResponse(
        path, media_type=asset.mime_type, filename=filename if download else None,
        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"},
        content_disposition_type="attachment" if download else "inline",
    )
