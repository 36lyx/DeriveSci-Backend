"""DeriveSci-Backend/blueprints/images.py
Copyright (c) 2026 Louis Liu  All rights reserved.
Copyright (c) 2026 Zatursure  All rights reserved.

帖子图片路由：
GET    /api/images/<post_type>/<post_ident>/
POST   /api/images/<post_type>/<post_ident>/
GET    /api/images/<post_type>/<post_ident>/<imagename>
PUT    /api/images/<post_type>/<post_ident>/<imagename>
DELETE /api/images/<post_type>/<post_ident>/<imagename>
"""

from __future__ import annotations

import hashlib
import mimetypes
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import User

from flask import Blueprint, make_response, request
from sqlalchemy.orm import joinedload

from models import Image, Prob, db, get_post
from utils import login_required, optional_login

images_bp = Blueprint("images", __name__, url_prefix="/api/images")


def _can_upload_images(user: User, post_type: int, post_ident: str) -> bool:
    post = get_post(post_type, post_ident)
    if post is not None:
        return bool(post.editable_for(user))
    # Allow pre-create uploads for a problem number that does not exist yet.
    if post_type == 0 and str(post_ident).strip() and Prob.get(post_ident) is None:
        return True
    return False


def _can_manage_post(user: User | None, post_type: int, post_ident: str):
    post = get_post(post_type, post_ident)
    if post is None:
        return None, ({"code": "PAGE_NOT_FOUND", "msg": "Post not found."}, 404)
    if user is None or not post.editable_for(user):
        return None, ({"code": "NO_ACCESS", "msg": "No access to manage images."}, 403)
    return post, None


def _image_item(image: Image):
    return {
        "name": image.name,
        "size": image.size or 0,
        "mimeType": image.mimetype,
        "url": f"/api/images/{image.post_type}/{image.post_ident}/{image.name}",
        "uploader": image.uploader.to_dict() if image.uploader else None,
    }


@images_bp.get("/<int:post_type>/<post_ident>/")
@login_required
def images_list(user: User, post_type: int, post_ident: str):
    _, error = _can_manage_post(user, post_type, post_ident)
    if error:
        return error

    images = (
        Image.query.options(joinedload(Image.uploader))
        .filter_by(post_type=int(post_type), post_ident=str(post_ident))
        .order_by(Image.name.asc())
        .all()
    )
    return {"data": {"images": [_image_item(image) for image in images]}}


@images_bp.post("/<int:post_type>/<post_ident>/")
@login_required
def images_upload(user: User, post_type: int, post_ident: str):
    post_ident = str(post_ident).strip()
    if not post_ident:
        return {"code": "INVALID_INPUT", "msg": "Empty post identifier."}, 400
    if not _can_upload_images(user, post_type, post_ident):
        return {"code": "NO_ACCESS", "msg": "No access to upload images."}, 403

    files = request.files.getlist("images")
    error, saved = Image.add_many(user, post_type, post_ident, files)
    if error:
        return {"code": "UPLOAD_FAILED", "msg": error}, 400
    return {"data": {"images": [_image_item(image) for image in saved]}}


@images_bp.get("/<int:post_type>/<post_ident>/<path:imagename>")
@optional_login
def imagefile(user: User | None, post_type: int, post_ident: str, imagename: str):
    post = get_post(post_type, post_ident)
    if post is not None and not post.viewable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to the post."}, 403

    image = Image.get(post_type, post_ident, imagename)
    if image is None or not image.data:
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404

    etag = hashlib.md5(image.data).hexdigest()
    if_none_match = request.headers.get("If-None-Match")
    if if_none_match and if_none_match == etag:
        return "", 304

    response = make_response(image.data)
    response.headers["Content-Type"] = image.mimetype or "application/octet-stream"
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = "public, max-age=600"
    return response


@images_bp.put("/<int:post_type>/<post_ident>/<path:imagename>")
@login_required
def images_reupload(user: User, post_type: int, post_ident: str, imagename: str):
    _, error = _can_manage_post(user, post_type, post_ident)
    if error:
        return error

    image = Image.get(post_type, post_ident, imagename)
    if image is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404

    imgfile = request.files.get("image") or request.files.get("imgfile")
    if imgfile is None:
        return {"code": "INVALID_INPUT", "msg": "Missing image file."}, 400

    data = imgfile.read()
    if not data:
        return {"code": "INVALID_INPUT", "msg": "Empty image file."}, 400

    # Keep the original filename; only replace binary content.
    image.data = data
    image.size = len(data)
    guessed = mimetypes.guess_type(image.name)[0]
    image.mimetype = (
        getattr(imgfile, "mimetype", None) or guessed or image.mimetype
    )
    db.session.commit()
    return {"data": {"image": _image_item(image)}}


@images_bp.delete("/<int:post_type>/<post_ident>/<path:imagename>")
@login_required
def images_delete(user: User, post_type: int, post_ident: str, imagename: str):
    _, error = _can_manage_post(user, post_type, post_ident)
    if error:
        return error

    image = Image.get(post_type, post_ident, imagename)
    if image is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Image not found."}, 404

    db.session.delete(image)
    db.session.commit()
    return {"msg": "Image deleted."}
