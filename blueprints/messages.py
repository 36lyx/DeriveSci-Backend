"""DeriveSci-Backend/blueprints/messages.py
Copyright (c) 2026 Louis Liu  All rights reserved.
Copyright (c) 2026 Zatursure  All rights reserved.

私信路由：
GET    /api/messages/
GET    /api/messages/unread-count
GET    /api/messages/<peer_uid>
POST   /api/messages/<peer_uid>
DELETE /api/messages/items/<msg_id>
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import User

from flask import Blueprint, request
from sqlalchemy import case, func, or_
from sqlalchemy.orm import joinedload

from models import PrivateMessage, User, db, update_dm_last_visit
from models.message import DmLastVisit
from services.image_bind import OWNER_MESSAGE, bind_content_images, delete_for_owner
from utils import login_required

messages_bp = Blueprint("messages", __name__, url_prefix="/api/messages")


def _preview(content: str | None, limit: int = 80) -> str:
    text = " ".join((content or "").split())
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


@messages_bp.get("/")
@login_required
def messages_conversations(user: User):
    """会话列表：每个对话方一条，按最近消息时间倒序。"""
    uid = user.uid
    peer_case = case(
        (PrivateMessage.sender_uid == uid, PrivateMessage.receiver_uid),
        else_=PrivateMessage.sender_uid,
    )
    latest_subq = (
        db.session.query(
            peer_case.label("peer_uid"),
            func.max(PrivateMessage.msg_id).label("last_msg_id"),
        )
        .filter(
            or_(
                PrivateMessage.sender_uid == uid,
                PrivateMessage.receiver_uid == uid,
            )
        )
        .group_by(peer_case)
        .subquery()
    )

    rows = (
        db.session.query(PrivateMessage, User)
        .join(latest_subq, PrivateMessage.msg_id == latest_subq.c.last_msg_id)
        .join(User, User.uid == latest_subq.c.peer_uid)
        .options(
            joinedload(PrivateMessage.sender),
            joinedload(PrivateMessage.receiver),
        )
        .order_by(PrivateMessage.created_at.desc(), PrivateMessage.msg_id.desc())
        .all()
    )

    visits = {
        row.peer_uid: row.last_visit
        for row in DmLastVisit.query.filter_by(user_uid=uid).all()
    }
    epoch = __import__("datetime").datetime(1000, 1, 1)

    conversations = []
    for last_msg, peer in rows:
        last_visit = visits.get(peer.uid, epoch)
        unread = (
            PrivateMessage.query.filter(
                PrivateMessage.sender_uid == peer.uid,
                PrivateMessage.receiver_uid == uid,
                PrivateMessage.created_at > last_visit,
            ).count()
        )
        conversations.append(
            {
                "peer": peer.to_dict(),
                "lastMessage": {
                    "msgId": last_msg.msg_id,
                    "content": _preview(last_msg.content),
                    "createdAt": last_msg.to_dict(viewer=user)["createdAt"],
                    "fromMe": last_msg.sender_uid == uid,
                },
                "unreadCount": unread,
            }
        )

    return {"data": {"conversations": conversations}}


@messages_bp.get("/unread-count")
@login_required
def messages_unread_count(user: User):
    return {"data": {"unreadCount": PrivateMessage.unread_count_for(user.uid)}}


@messages_bp.get("/<int:peer_uid>")
@login_required
def messages_thread(user: User, peer_uid: int):
    if peer_uid == user.uid:
        return {"code": "INVALID_INPUT", "msg": "Cannot open a chat with yourself."}, 400

    peer = User.get_by(peer_uid)
    if peer is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "User not found."}, 404

    messages = (
        PrivateMessage.thread_between(user.uid, peer_uid)
        .options(
            joinedload(PrivateMessage.sender),
            joinedload(PrivateMessage.receiver),
        )
        .all()
    )

    # Opening / refreshing a thread marks it read.
    update_dm_last_visit(user.uid, peer_uid)

    return {
        "data": {
            "peer": peer.to_dict(),
            "messages": [msg.to_dict(viewer=user) for msg in messages],
        }
    }


@messages_bp.post("/<int:peer_uid>")
@login_required
def messages_send(user: User, peer_uid: int):
    if peer_uid == user.uid:
        return {"code": "INVALID_INPUT", "msg": "Cannot chat with yourself."}, 400

    peer = User.get_by(peer_uid)
    if peer is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "User not found."}, 404

    data = request.get_json(silent=True) or {}
    content = (data.get("content") or "").strip()
    if not content:
        return {"code": "INVALID_INPUT", "msg": "Empty message."}, 400

    message = PrivateMessage(
        sender_uid=user.uid,
        receiver_uid=peer_uid,
        content=content,
    )
    db.session.add(message)
    db.session.commit()

    draft_session_id = data.get("draftSessionId") or data.get("draft_session_id")
    ok, bind_err = bind_content_images(
        owner_type=OWNER_MESSAGE,
        owner_id=str(message.msg_id),
        markdown=message.content,
        draft_session_id=draft_session_id,
        user=user,
    )
    if not ok:
        delete_for_owner(OWNER_MESSAGE, str(message.msg_id), commit=False)
        db.session.delete(message)
        db.session.commit()
        return {"code": "IMAGE_BIND_FAILED", "msg": str(bind_err)}, 400

    # Sender has effectively "seen" their own thread up to now.
    update_dm_last_visit(user.uid, peer_uid)

    message = (
        PrivateMessage.query.options(
            joinedload(PrivateMessage.sender),
            joinedload(PrivateMessage.receiver),
        ).get(message.msg_id)
    )
    return {
        "msg": "Message sent.",
        "data": {"message": message.to_dict(viewer=user)},
    }


@messages_bp.delete("/items/<int:msg_id>")
@login_required
def messages_delete(user: User, msg_id: int):
    message = PrivateMessage.get(msg_id)
    if message is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Message not found."}, 404
    if not message.deletable_for(user):
        if message.editable_for(user):
            return {
                "code": "NO_ACCESS",
                "msg": "Message can only be deleted within 3 minutes of sending.",
            }, 403
        return {"code": "NO_ACCESS", "msg": "No access to delete the message."}, 403

    delete_for_owner(OWNER_MESSAGE, str(message.msg_id), commit=False)
    db.session.delete(message)
    db.session.commit()
    return {"msg": "Message deleted."}
