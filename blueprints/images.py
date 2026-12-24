"""DeriveSci-Backend/blueprints/images.py
Copyright (c) 2026 Louis Liu  All rights reserved.
Copyright (c) 2026 Zatursure  All rights reserved.

帖子图片访问路由（路径与旧站一致）：
GET /images/<post_type>/<post_ident>/
POST /images/<post_type>/<post_ident>/
GET /images/<post_type>/<post_ident>/<imagename>
"""

from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import User

from flask import Blueprint, make_response, request

from models import Image, Prob, get_post
from utils import login_required, optional_login

images_bp = Blueprint("images", __name__, url_prefix="/images")


def _can_upload_images(user: User, post_type: int, post_ident: str) -> bool:
    post = get_post(post_type, post_ident)
    if post is not None:
        return bool(post.editable_for(user))
    # Allow pre-create uploads for a problem number that does not exist yet.
    if post_type == 0 and str(post_ident).strip() and Prob.get(post_ident) is None:
        return True
    return False


def _image_item(image: Image):
    return {
        "name": image.name,
        "size": image.size,
        "mimeType": image.mimetype,
        "url": f"/images/{image.post_type}/{image.post_ident}/{image.name}",
    }


@images_bp.get("/<int:post_type>/<post_ident>/")
@optional_login
def images_list(user: User | None, post_type: int, post_ident: str):
    post = get_post(post_type, post_ident)
    if post is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Post not found."}, 404
    if not post.viewable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to the post."}, 403

    images = Image.for_post(post_type, post_ident)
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
def imagefile(post_type: int, post_ident: str, imagename: str):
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
