"""Storage abstraction.

Keys are generated server-side (`projects/<project>/<kind>/<uuid>.<ext>`) and
never derived from user-supplied filenames. Local paths never leave the server.
An S3-compatible backend can implement the same interface.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from abc import ABC, abstractmethod
from pathlib import Path

from app.config import get_settings

_SAFE_EXT = {
    ".png", ".jpg", ".jpeg", ".webp", ".mp4", ".mov", ".webm", ".wav", ".mp3", ".m4a", ".aac",
    ".flac", ".ogg", ".srt", ".vtt", ".ass", ".json", ".txt",
}


class StorageError(Exception):
    pass


class StorageBackend(ABC):
    @abstractmethod
    def put_file(self, src: Path, *, project_id: uuid.UUID, kind: str, ext: str, move: bool = False) -> str:
        """Store a local file; return the new storage key."""

    @abstractmethod
    def local_path(self, key: str) -> Path:
        """Return a local filesystem path for processing (downloads if remote)."""

    @abstractmethod
    def exists(self, key: str) -> bool: ...

    @abstractmethod
    def delete(self, key: str) -> None: ...

    @staticmethod
    def new_key(project_id: uuid.UUID, kind: str, ext: str) -> str:
        ext = ext.lower() if ext.startswith(".") else f".{ext.lower()}"
        if ext not in _SAFE_EXT:
            raise StorageError(f"Extension not allowed: {ext}")
        if not kind.isalnum():
            raise StorageError("Invalid kind")
        return f"projects/{project_id}/{kind}/{uuid.uuid4().hex}{ext}"


class LocalStorage(StorageBackend):
    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _resolve(self, key: str) -> Path:
        if not key or key.startswith("/") or "\\" in key or ".." in Path(key).parts:
            raise StorageError("Invalid storage key")
        path = (self.root / key).resolve()
        if not path.is_relative_to(self.root):
            raise StorageError("Invalid storage key")
        return path

    def put_file(self, src: Path, *, project_id: uuid.UUID, kind: str, ext: str, move: bool = False) -> str:
        key = self.new_key(project_id, kind, ext)
        dest = self._resolve(key)
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        if move:
            shutil.move(str(src), tmp)
        else:
            shutil.copyfile(src, tmp)
        os.replace(tmp, dest)  # atomic publish
        return key

    def local_path(self, key: str) -> Path:
        path = self._resolve(key)
        if not path.exists():
            raise StorageError("Object not found")
        return path

    def exists(self, key: str) -> bool:
        try:
            return self._resolve(key).exists()
        except StorageError:
            return False

    def delete(self, key: str) -> None:
        path = self._resolve(key)
        path.unlink(missing_ok=True)


_storage: StorageBackend | None = None


def get_storage() -> StorageBackend:
    global _storage
    if _storage is None:
        s = get_settings()
        if s.storage_backend != "local":
            raise StorageError(f"Unsupported storage backend: {s.storage_backend}")
        _storage = LocalStorage(s.storage_path)
    return _storage


def reset_storage() -> None:
    global _storage
    _storage = None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
