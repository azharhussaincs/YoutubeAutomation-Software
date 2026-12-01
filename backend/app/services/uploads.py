"""Secure upload handling: size limits, magic-byte sniffing, image re-validation.

The client's filename and content-type are never trusted; the stored file gets
a server-generated key and the original name is kept only as metadata.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path

from fastapi import HTTPException, UploadFile, status
from PIL import Image, UnidentifiedImageError

from app.config import get_settings

Image.MAX_IMAGE_PIXELS = 64_000_000  # decompression-bomb guard

_SIGNATURES: list[tuple[bytes, int, str]] = [
    (b"\x89PNG\r\n\x1a\n", 0, "image/png"),
    (b"\xff\xd8\xff", 0, "image/jpeg"),
    (b"WEBP", 8, "image/webp"),
]
ALLOWED_IMAGE = {"image/png", "image/jpeg", "image/webp"}


def sniff(head: bytes) -> str | None:
    for sig, offset, mime in _SIGNATURES:
        if head[offset : offset + len(sig)] == sig:
            if mime == "image/webp" and head[:4] != b"RIFF":
                continue
            return mime
    return None


def safe_display_name(name: str | None) -> str:
    base = Path(name or "upload").name  # strips any directory components
    base = re.sub(r"[^\w.\- ]+", "_", base).strip(" .") or "upload"
    return base[:120]


async def receive_image(upload: UploadFile, workdir: Path) -> tuple[Path, str, str]:
    """Stream an upload to a temp file with limits; return (path, mime, display_name)."""
    limit = get_settings().max_upload_mb * 1024 * 1024
    workdir.mkdir(parents=True, exist_ok=True)
    tmp = workdir / f"upload_{uuid.uuid4().hex}"
    size = 0
    head = b""
    with tmp.open("wb") as f:
        while chunk := await upload.read(1 << 20):
            size += len(chunk)
            if size > limit:
                f.close()
                tmp.unlink(missing_ok=True)
                raise HTTPException(status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                                    f"File exceeds {get_settings().max_upload_mb} MB")
            if len(head) < 32:
                head += chunk[: 32 - len(head)]
            f.write(chunk)
    mime = sniff(head)
    if mime not in ALLOWED_IMAGE:
        tmp.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, "Only PNG, JPEG or WebP images are accepted")
    try:
        with Image.open(tmp) as im:
            im.verify()
        with Image.open(tmp) as im:
            im.load()
            if im.width < 64 or im.height < 64:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Image is too small (min 64x64)")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        tmp.unlink(missing_ok=True)
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Corrupt or unsupported image") from None
    return tmp, mime, safe_display_name(upload.filename)
