"""Local filesystem image storage (S3-ready interface)."""

from __future__ import annotations

import os
from pathlib import Path

from flask import current_app


class ImageStorageError(Exception):
    pass


def _root() -> Path:
    root = current_app.config.get("IMAGE_STORAGE_ROOT")
    if not root:
        raise ImageStorageError("IMAGE_STORAGE_ROOT is not configured.")
    path = Path(root)
    path.mkdir(parents=True, exist_ok=True)
    return path


def put(storage_key: str, data: bytes) -> None:
    if not storage_key or ".." in storage_key.split("/"):
        raise ImageStorageError("Invalid storage key.")
    target = _root() / storage_key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def get(storage_key: str) -> bytes | None:
    if not storage_key or ".." in storage_key.split("/"):
        return None
    target = _root() / storage_key
    if not target.is_file():
        return None
    return target.read_bytes()


def delete(storage_key: str) -> None:
    if not storage_key or ".." in storage_key.split("/"):
        return
    target = _root() / storage_key
    try:
        target.unlink(missing_ok=True)
    except OSError:
        pass
    # Best-effort cleanup of empty year/month dirs.
    parent = target.parent
    root = _root()
    for _ in range(2):
        if parent == root or not parent.exists():
            break
        try:
            if not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
            else:
                break
        except OSError:
            break


def exists(storage_key: str) -> bool:
    if not storage_key or ".." in storage_key.split("/"):
        return False
    return (_root() / storage_key).is_file()
