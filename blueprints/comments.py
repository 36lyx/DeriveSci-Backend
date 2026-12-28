"""DeriveSci-Backend/blueprints/comments.py
Copyright (c) 2026 Louis Liu  All rights reserved.
Copyright (c) 2026 Zatursure  All rights reserved.

帖子讨论区相关路由。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import User

from flask import Blueprint, request
from sqlalchemy.orm import joinedload

from models import Comment, db, get_post
from services.image_bind import OWNER_COMMENT, bind_content_images, delete_for_owner
from utils import login_required, optional_login

comments_bp = Blueprint("comments", __name__, url_prefix="/api/comments")


def _parse_post_args(data: dict | None = None):
    source = data if data is not None else request.args
    post_type = source.get("postType", source.get("post_type"))
    post_ident = source.get("postIdent", source.get("post_ident"))
    if post_type is None or post_ident is None or str(post_ident).strip() == "":
        return None, None, ({"code": "INVALID_INPUT", "msg": "Missing postType or postIdent."}, 400)
    try:
        post_type = int(post_type)
    except (TypeError, ValueError):
        return None, None, ({"code": "INVALID_INPUT", "msg": "Invalid postType."}, 400)
    return post_type, str(post_ident), None


def _ensure_post_viewable(user: User | None, post_type: int, post_ident: str):
    post = get_post(post_type, post_ident)
    if post is None:
        return None, ({"code": "PAGE_NOT_FOUND", "msg": "Post not found."}, 404)
    if not post.viewable_for(user):
        return None, ({"code": "NO_ACCESS", "msg": "No access to the post."}, 403)
    return post, None


@comments_bp.get("/")
@optional_login
def comments_list(user: User | None):
    post_type, post_ident, error = _parse_post_args()
    if error:
        return error

    _, access_error = _ensure_post_viewable(user, post_type, post_ident)
    if access_error:
        return access_error

    comments = (
        Comment.query.options(
            joinedload(Comment.user),
            joinedload(Comment.replies).joinedload(Comment.user),
            joinedload(Comment.replies).joinedload(Comment.replyto).joinedload(Comment.user),
        )
        .filter(
            Comment.post_type == post_type,
            Comment.post_ident == post_ident,
            Comment.replyto_id.is_(None),
        )
        .order_by(Comment.timestamp.desc())
        .all()
    )
    return {
        "data": {
            "comments": [
                comment.to_dict(viewer=user, include_replies=True) for comment in comments
            ]
        }
    }


@comments_bp.post("/")
@login_required
def comments_create(user: User):
    data = request.get_json(silent=True) or {}
    post_type, post_ident, error = _parse_post_args(data)
    if error:
        return error

    _, access_error = _ensure_post_viewable(user, post_type, post_ident)
    if access_error:
        return access_error

    content = (data.get("content") or "").strip()
    if not content:
        return {"code": "INVALID_INPUT", "msg": "Empty comment."}, 400

    replyto_id = data.get("replyToId", data.get("replyto_id"))
    reply_to = None
    if replyto_id is not None and replyto_id != "":
        reply_to = Comment.get(replyto_id)
        if reply_to is None:
            return {"code": "PAGE_NOT_FOUND", "msg": "Reply target not found."}, 404
        if reply_to.post_type != post_type or reply_to.post_ident != post_ident:
            return {"code": "INVALID_INPUT", "msg": "Reply target mismatches the post."}, 400

    comment = Comment(
        user=user,
        content=content,
        post_type=post_type,
        post_ident=post_ident,
        replyto_id=reply_to.cmtid if reply_to else None,
    )
    db.session.add(comment)
    db.session.commit()

    draft_session_id = data.get("draftSessionId") or data.get("draft_session_id")
    ok, bind_err = bind_content_images(
        owner_type=OWNER_COMMENT,
        owner_id=str(comment.cmtid),
        markdown=comment.content,
        draft_session_id=draft_session_id,
        user=user,
    )
    if not ok:
        return {"code": "IMAGE_BIND_FAILED", "msg": str(bind_err)}, 400

    # Reload relationships for serialization.
    comment = Comment.query.options(
        joinedload(Comment.user),
        joinedload(Comment.replyto).joinedload(Comment.user),
    ).get(comment.cmtid)

    return {
        "msg": "Comment posted.",
        "data": {
            "comment": comment.to_dict(viewer=user, include_replies=False),
            "isReply": bool(reply_to),
        },
    }


@comments_bp.delete("/<int:cmtid>")
@login_required
def comments_delete(user: User, cmtid: int):
    comment = Comment.get(cmtid)
    if comment is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Comment not found."}, 404
    if not comment.editable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to delete the comment."}, 403

    for reply in comment.get_all_replies():
        delete_for_owner(OWNER_COMMENT, str(reply.cmtid), commit=False)
    delete_for_owner(OWNER_COMMENT, str(comment.cmtid), commit=False)

    db.session.delete(comment)
    db.session.commit()
    return {"msg": "Comment deleted."}
