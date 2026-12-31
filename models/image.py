"""DeriveSci-Backend/models/image.py
Copyright (c) 2026 Louis Liu  All rights reserved.

图片资产：draft session + 文件元数据（二进制在磁盘）。
"""

from __future__ import annotations

import mimetypes
import uuid
from datetime import datetime, timedelta, timezone

from flask import current_app

from .base import db, datetime2iso


def _utc_naive_now() -> datetime:
    """MySQL DATETIME is naive; keep comparisons offset-naive UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _ensure_naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


__all__ = [
    "ImageDraftSession",
    "ImageAsset",
]

OWNER_TYPES = (
    "problem",
    "solution",
    "article",
    "comment",
    "message",
    "user",
    "avatar",
)


def _new_uuid() -> str:
    return str(uuid.uuid4())


def _draft_ttl() -> timedelta:
    hours = 24
    try:
        hours = int(current_app.config.get("IMAGE_DRAFT_TTL_HOURS", 24))
    except RuntimeError:
        pass
    return timedelta(hours=max(1, hours))


def _guess_ext(filename: str | None, mime: str | None) -> str:
    if filename:
        name = str(filename)
        if "." in name:
            ext = name.rsplit(".", 1)[-1].lower()
            if ext.isalnum() and len(ext) <= 8:
                return f".{ext}"
    if mime:
        ext = mimetypes.guess_extension(mime) or ""
        if ext == ".jpe":
            ext = ".jpg"
        return ext or ""
    return ""


class ImageDraftSession(db.Model):
    __tablename__ = "image_draft_sessions"

    id = db.Column(db.String(36), primary_key=True, default=_new_uuid)
    uid = db.Column(
        db.Integer, db.ForeignKey("users.uid", ondelete="cascade"), nullable=False
    )
    purpose = db.Column(db.String(32))
    intended_owner_type = db.Column(db.String(16))
    intended_owner_id = db.Column(db.String(64))
    created_at = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
        nullable=False,
    )
    expires_at = db.Column(db.DateTime, nullable=False, index=True)

    user = db.relationship("User", backref="image_draft_sessions")
    # No delete-orphan: bound assets must survive after the draft session row is removed.
    assets = db.relationship(
        "ImageAsset",
        back_populates="draft_session",
    )

    @property
    def is_expired(self) -> bool:
        if self.expires_at is None:
            return False
        return _ensure_naive_utc(self.expires_at) < _utc_naive_now()

    def touch_expiry(self) -> None:
        self.expires_at = _utc_naive_now() + _draft_ttl()

    def to_dict(self):
        return {
            "draftSessionId": self.id,
            "purpose": self.purpose,
            "intendedOwnerType": self.intended_owner_type,
            "intendedOwnerId": self.intended_owner_id,
            "createdAt": datetime2iso(self.created_at),
            "expiresAt": datetime2iso(self.expires_at),
        }

    @classmethod
    def get(cls, session_id: str):
        if not session_id:
            return None
        return db.session.get(cls, str(session_id))

    @classmethod
    def create(
        cls,
        user,
        *,
        purpose: str | None = None,
        intended_owner_type: str | None = None,
        intended_owner_id: str | None = None,
    ):
        session = cls(
            id=_new_uuid(),
            uid=user.uid,
            purpose=(purpose or None),
            intended_owner_type=intended_owner_type or None,
            intended_owner_id=(
                str(intended_owner_id).strip() if intended_owner_id else None
            ),
            expires_at=_utc_naive_now() + _draft_ttl(),
        )
        db.session.add(session)
        db.session.commit()
        return session


class ImageAsset(db.Model):
    __tablename__ = "image_assets"

    id = db.Column(db.String(36), primary_key=True, default=_new_uuid)
    uploader_uid = db.Column(
        db.Integer, db.ForeignKey("users.uid", ondelete="set null")
    )
    storage_key = db.Column(db.String(255), nullable=False, unique=True)
    original_name = db.Column(db.String(128))
    mime_type = db.Column(db.String(64))
    size = db.Column(db.Integer)
    created_at = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
        nullable=False,
    )
    draft_session_id = db.Column(
        db.String(36),
        db.ForeignKey("image_draft_sessions.id", ondelete="set null"),
        index=True,
    )
    owner_type = db.Column(db.String(16), index=True)
    owner_id = db.Column(db.String(64), index=True)
    expires_at = db.Column(db.DateTime, index=True)

    uploader = db.relationship(
        "User",
        foreign_keys=[uploader_uid],
        backref="uploaded_image_assets",
    )
    draft_session = db.relationship("ImageDraftSession", back_populates="assets")

    __table_args__ = (db.Index("ix_image_assets_owner", "owner_type", "owner_id"),)

    @property
    def is_pending(self) -> bool:
        return self.owner_type is None

    @property
    def url(self) -> str:
        return f"/api/images/{self.id}"

    def bind(self, owner_type: str, owner_id: str) -> None:
        self.owner_type = owner_type
        self.owner_id = str(owner_id)
        self.expires_at = None
        self.draft_session_id = None

    def to_dict(self):
        return {
            "id": self.id,
            "url": self.url,
            "originalName": self.original_name or "",
            "name": self.original_name or self.id,
            "size": self.size or 0,
            "mimeType": self.mime_type,
            "ownerType": self.owner_type,
            "ownerId": self.owner_id,
            "createdAt": datetime2iso(self.created_at),
            "uploader": self.uploader.to_dict() if self.uploader else None,
        }

    @classmethod
    def get(cls, image_id: str):
        if not image_id:
            return None
        return db.session.get(cls, str(image_id).lower())

    @classmethod
    def for_owner(cls, owner_type: str, owner_id: str):
        return (
            cls.query.filter_by(owner_type=owner_type, owner_id=str(owner_id))
            .order_by(cls.created_at.asc())
            .all()
        )

    @classmethod
    def _read_upload(cls, imgfile):
        from services import image_storage

        filename = str(getattr(imgfile, "filename", "") or "").strip()
        if not filename:
            return None, "Empty filename."

        data = imgfile.read()
        if not data:
            return None, "Empty image file."

        max_bytes = int(current_app.config.get("IMAGE_MAX_BYTES", 10 * 1024 * 1024))
        if len(data) > max_bytes:
            return None, f"Image exceeds size limit ({max_bytes} bytes)."

        mime = getattr(imgfile, "mimetype", None) or None
        if not mime or mime == "application/octet-stream":
            mime = mimetypes.guess_type(filename)[0]
        if filename.lower().endswith(".svg"):
            mime = "image/svg+xml"
        allowed = current_app.config.get("IMAGE_ALLOWED_MIMES") or frozenset()
        if allowed and mime not in allowed:
            return None, f"Unsupported image type: {mime or 'unknown'}."

        image_id = _new_uuid()
        now = _utc_naive_now()
        ext = _guess_ext(filename, mime)
        storage_key = f"{now.year:04d}/{now.month:02d}/{image_id}{ext}"
        image_storage.put(storage_key, data)
        return {
            "id": image_id,
            "filename": filename[:128],
            "mime": mime,
            "size": len(data),
            "storage_key": storage_key,
        }, None

    @classmethod
    def create_from_upload(cls, user, draft_session: ImageDraftSession, imgfile):
        stored, err = cls._read_upload(imgfile)
        if err:
            return None, err

        asset = cls(
            id=stored["id"],
            uploader_uid=user.uid,
            storage_key=stored["storage_key"],
            original_name=stored["filename"],
            mime_type=stored["mime"],
            size=stored["size"],
            draft_session_id=draft_session.id,
            owner_type=None,
            owner_id=None,
            expires_at=draft_session.expires_at,
        )
        db.session.add(asset)
        draft_session.touch_expiry()
        asset.expires_at = draft_session.expires_at
        db.session.commit()
        return asset, None

    @classmethod
    def create_owned(cls, user, owner_type: str, owner_id: str, imgfile):
        """把上传文件写入 image_storage，并立刻绑定到 owner。不提交事务。"""
        if owner_type not in OWNER_TYPES:
            return None, "Invalid owner type."
        stored, err = cls._read_upload(imgfile)
        if err:
            return None, err
        asset = cls(
            id=stored["id"],
            uploader_uid=user.uid if user is not None else None,
            storage_key=stored["storage_key"],
            original_name=stored["filename"],
            mime_type=stored["mime"],
            size=stored["size"],
            owner_type=owner_type,
            owner_id=str(owner_id),
            expires_at=None,
        )
        db.session.add(asset)
        return asset, None
