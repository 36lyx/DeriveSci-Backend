"""DeriveSci-Backend/blueprints/images.py
Copyright (c) 2026 Louis Liu  All rights reserved.
Copyright (c) 2026 Zatursure  All rights reserved.

图片路由：
POST   /api/images/drafts
DELETE /api/images/drafts/<session_id>
POST   /api/images/drafts/<session_id>/files
POST   /api/images/drafts/<session_id>/commit
GET    /api/images/?ownerType=&ownerId=
GET    /api/images/<image_id>
PUT    /api/images/<image_id>
DELETE /api/images/<image_id>
"""

from __future__ import annotations

import hashlib
import mimetypes
import uuid
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import User

from flask import Blueprint, current_app, make_response, request
from sqlalchemy.orm import joinedload

from models import ImageAsset, ImageDraftSession, db, get_post
from services import image_bind, image_storage
from services.image_bind import VALID_OWNER_TYPES, abandon_draft, commit_draft_to_owner
from utils import login_required, optional_login

images_bp = Blueprint("images", __name__, url_prefix="/api/images")


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (TypeError, ValueError):
        return False


def _owner_post(owner_type: str, owner_id: str):
    """Map new owner_type to legacy get_post for permission checks."""
    if owner_type == "problem":
        return get_post(0, owner_id)
    if owner_type == "solution":
        return get_post(1, owner_id)
    if owner_type == "article":
        return get_post(3, owner_id)
    if owner_type == "comment":
        from models import Comment

        return Comment.get(owner_id)
    if owner_type in ("user", "avatar"):
        from models import User

        try:
            return User.get_by(int(owner_id))
        except (TypeError, ValueError):
            return None
    return None


def _asset_viewable(user: User | None, asset: ImageAsset) -> bool:
    # Pending (draft) assets use the UUID as a capability URL so <img src>
    # previews work without an Authorization header. Guesses are impractical
    # (UUIDv4); TTL / abandon still reclaim storage.
    if asset.is_pending:
        return True
    owner = _owner_post(asset.owner_type, asset.owner_id)
    if owner is None:
        # Orphan bound row: allow uploader/admin
        return user is not None and (
            user.isadmin or asset.uploader_uid == user.uid
        )
    if hasattr(owner, "viewable_for"):
        return bool(owner.viewable_for(user))
    # Comment: viewable if parent post is viewable
    if asset.owner_type == "comment":
        post = owner.get_post() if hasattr(owner, "get_post") else None
        if post is not None and hasattr(post, "viewable_for"):
            return bool(post.viewable_for(user))
        # Private message (post_type=2): participants only
        if getattr(owner, "post_type", None) == 2:
            if user is None:
                return False
            return user.isadmin or user.uid in (
                owner.uid,
                int(owner.post_ident) if str(owner.post_ident).isdigit() else -1,
            )
    return False


def _asset_editable(user: User | None, asset: ImageAsset) -> bool:
    if user is None:
        return False
    if user.isadmin:
        return True
    if asset.is_pending:
        return asset.uploader_uid == user.uid
    owner = _owner_post(asset.owner_type, asset.owner_id)
    if owner is not None and hasattr(owner, "editable_for"):
        return bool(owner.editable_for(user))
    return asset.uploader_uid == user.uid


def _get_owned_draft(user: User, session_id: str):
    if not _is_uuid(session_id):
        return None, ({"code": "INVALID_INPUT", "msg": "Invalid draft session id."}, 400)
    session = ImageDraftSession.get(session_id)
    if session is None:
        return None, ({"code": "PAGE_NOT_FOUND", "msg": "Draft session not found."}, 404)
    if session.uid != user.uid and not user.isadmin:
        return None, ({"code": "NO_ACCESS", "msg": "No access to draft session."}, 403)
    if session.is_expired:
        abandon_draft(session)
        return None, ({"code": "DRAFT_EXPIRED", "msg": "Draft session expired."}, 410)
    return session, None


# ----- New draft / asset API -------------------------------------------------


@images_bp.post("/drafts")
@login_required
def drafts_create(user: User):
    data = request.get_json(silent=True) or {}
    purpose = data.get("purpose")
    intended_type = data.get("intendedOwnerType") or data.get("intended_owner_type")
    intended_id = data.get("intendedOwnerId") or data.get("intended_owner_id")
    if intended_type and intended_type not in VALID_OWNER_TYPES:
        return {"code": "INVALID_INPUT", "msg": "Invalid intendedOwnerType."}, 400

    if intended_type and intended_id:
        owner = _owner_post(str(intended_type), str(intended_id))
        if owner is not None and hasattr(owner, "editable_for"):
            if not owner.editable_for(user):
                return {"code": "NO_ACCESS", "msg": "No access to intended owner."}, 403

    session = ImageDraftSession.create(
        user,
        purpose=str(purpose).strip() if purpose else None,
        intended_owner_type=str(intended_type) if intended_type else None,
        intended_owner_id=str(intended_id) if intended_id else None,
    )
    return {"data": session.to_dict()}


@images_bp.delete("/drafts/<session_id>")
@login_required
def drafts_delete(user: User, session_id: str):
    if not _is_uuid(session_id):
        return {"code": "INVALID_INPUT", "msg": "Invalid draft session id."}, 400
    session = ImageDraftSession.get(session_id)
    if session is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Draft session not found."}, 404
    if session.uid != user.uid and not user.isadmin:
        return {"code": "NO_ACCESS", "msg": "No access to draft session."}, 403
    removed = abandon_draft(session)
    return {"msg": "Draft abandoned.", "data": {"removedAssets": removed}}


@images_bp.post("/drafts/<session_id>/files")
@login_required
def drafts_upload(user: User, session_id: str):
    session, error = _get_owned_draft(user, session_id)
    if error:
        return error

    files = request.files.getlist("images")
    if not files:
        return {"code": "UPLOAD_FAILED", "msg": "No image files."}, 400

    saved = []
    for imgfile in files:
        asset, err = ImageAsset.create_from_upload(user, session, imgfile)
        if err:
            return {"code": "UPLOAD_FAILED", "msg": err}, 400
        saved.append(asset)

    return {"data": {"images": [a.to_dict() for a in saved]}}


@images_bp.post("/drafts/<session_id>/commit")
@login_required
def drafts_commit(user: User, session_id: str):
    session, error = _get_owned_draft(user, session_id)
    if error:
        return error

    data = request.get_json(silent=True) or {}
    owner_type = data.get("ownerType") or data.get("owner_type")
    owner_id = data.get("ownerId") or data.get("owner_id")
    markdown = data.get("markdown") or data.get("content") or ""
    if owner_type not in VALID_OWNER_TYPES:
        return {"code": "INVALID_INPUT", "msg": "Invalid ownerType."}, 400
    if not owner_id or not str(owner_id).strip():
        return {"code": "INVALID_INPUT", "msg": "Empty ownerId."}, 400

    owner = _owner_post(str(owner_type), str(owner_id))
    if owner is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Owner not found."}, 404
    if hasattr(owner, "editable_for") and not owner.editable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to bind images."}, 403

    ok, err = commit_draft_to_owner(
        session,
        str(owner_type),
        str(owner_id).strip(),
        markdown,
        uploader_uid=None if user.isadmin else user.uid,
        sync_unreferenced=True,
        commit=True,
    )
    if not ok:
        return {"code": "COMMIT_FAILED", "msg": err or "Commit failed."}, 400

    images = ImageAsset.for_owner(str(owner_type), str(owner_id).strip())
    return {"data": {"images": [a.to_dict() for a in images]}}


@images_bp.get("/")
@login_required
def assets_list(user: User):
    owner_type = request.args.get("ownerType") or request.args.get("owner_type")
    owner_id = request.args.get("ownerId") or request.args.get("owner_id")
    if owner_type not in VALID_OWNER_TYPES:
        return {"code": "INVALID_INPUT", "msg": "Invalid or missing ownerType."}, 400
    if not owner_id or not str(owner_id).strip():
        return {"code": "INVALID_INPUT", "msg": "Missing ownerId."}, 400

    owner = _owner_post(str(owner_type), str(owner_id).strip())
    if owner is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Owner not found."}, 404
    if hasattr(owner, "editable_for") and not owner.editable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to manage images."}, 403

    images = (
        ImageAsset.query.options(joinedload(ImageAsset.uploader))
        .filter_by(owner_type=str(owner_type), owner_id=str(owner_id).strip())
        .order_by(ImageAsset.created_at.asc())
        .all()
    )
    return {"data": {"images": [a.to_dict() for a in images]}}


@images_bp.get("/<image_id>")
@optional_login
def asset_get(user: User | None, image_id: str):
    if not _is_uuid(image_id):
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404

    asset = ImageAsset.get(image_id)
    if asset is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404
    if not _asset_viewable(user, asset):
        return {"code": "NO_ACCESS", "msg": "No access to the image."}, 403

    data = image_storage.get(asset.storage_key)
    if data is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Image file missing."}, 404

    etag = hashlib.md5(data).hexdigest()
    if_none_match = request.headers.get("If-None-Match")
    if if_none_match and if_none_match == etag:
        return "", 304

    response = make_response(data)
    response.headers["Content-Type"] = asset.mime_type or "application/octet-stream"
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "public, max-age=600"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


@images_bp.put("/<image_id>")
@login_required
def asset_replace(user: User, image_id: str):
    if not _is_uuid(image_id):
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404
    asset = ImageAsset.get(image_id)
    if asset is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404
    if not _asset_editable(user, asset):
        return {"code": "NO_ACCESS", "msg": "No access to manage the image."}, 403

    imgfile = request.files.get("image") or request.files.get("imgfile")
    if imgfile is None:
        return {"code": "INVALID_INPUT", "msg": "Missing image file."}, 400
    data = imgfile.read()
    if not data:
        return {"code": "INVALID_INPUT", "msg": "Empty image file."}, 400

    max_bytes = int(current_app.config.get("IMAGE_MAX_BYTES", 10 * 1024 * 1024))
    if len(data) > max_bytes:
        return {"code": "INVALID_INPUT", "msg": "Image exceeds size limit."}, 400

    filename = str(getattr(imgfile, "filename", "") or asset.original_name or "")
    mime = getattr(imgfile, "mimetype", None) or None
    if not mime or mime == "application/octet-stream":
        mime = mimetypes.guess_type(filename)[0] or asset.mime_type
    if filename.lower().endswith(".svg"):
        mime = "image/svg+xml"
    allowed = current_app.config.get("IMAGE_ALLOWED_MIMES") or frozenset()
    if allowed and mime and mime not in allowed:
        return {"code": "INVALID_INPUT", "msg": f"Unsupported image type: {mime}."}, 400

    image_storage.put(asset.storage_key, data)
    asset.size = len(data)
    asset.mime_type = mime or asset.mime_type
    db.session.commit()
    return {"data": {"image": asset.to_dict()}}


@images_bp.delete("/<image_id>")
@login_required
def asset_delete(user: User, image_id: str):
    if not _is_uuid(image_id):
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404
    asset = ImageAsset.get(image_id)
    if asset is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404
    if not _asset_editable(user, asset):
        return {"code": "NO_ACCESS", "msg": "No access to manage the image."}, 403

    image_bind.delete_asset(asset, commit=True)
    return {"msg": "Image deleted."}
