"""DeriveSci-Backend/models/message.py
Copyright (c) 2026 Louis Liu  All rights reserved.

用户私信与会话最近阅读记录。
"""

from __future__ import annotations

import datetime

from sqlalchemy import and_, or_

from .base import db, _utcnow, datetime2iso

__all__ = [
    "DmLastVisit",
    "PrivateMessage",
    "get_dm_last_visit",
    "update_dm_last_visit",
]


class DmLastVisit(db.Model):
    """当前用户对某一对话方的最近阅读时间。"""

    __tablename__ = "dm_last_visits"

    user_uid = db.Column(
        db.Integer,
        db.ForeignKey("users.uid", ondelete="cascade"),
        primary_key=True,
    )
    peer_uid = db.Column(
        db.Integer,
        db.ForeignKey("users.uid", ondelete="cascade"),
        primary_key=True,
    )
    last_visit = db.Column(
        db.DateTime,
        default=datetime.datetime(1000, 1, 1).replace(tzinfo=datetime.UTC),
        server_default=db.text("'1000-01-01 00:00:00'"),
        nullable=False,
    )


def get_dm_last_visit(user_uid: int, peer_uid: int) -> DmLastVisit:
    row = db.session.get(DmLastVisit, (user_uid, peer_uid))
    if row is None:
        row = DmLastVisit(user_uid=user_uid, peer_uid=peer_uid)
        db.session.add(row)
        db.session.commit()
    return row


def update_dm_last_visit(user_uid: int, peer_uid: int) -> DmLastVisit:
    row = get_dm_last_visit(user_uid, peer_uid)
    row.last_visit = _utcnow()
    db.session.commit()
    return row


class PrivateMessage(db.Model):
    __tablename__ = "private_messages"

    msg_id = db.Column(db.Integer, primary_key=True)
    sender_uid = db.Column(
        db.Integer, db.ForeignKey("users.uid", ondelete="set null"), index=True
    )
    receiver_uid = db.Column(
        db.Integer, db.ForeignKey("users.uid", ondelete="cascade"), index=True
    )
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
        nullable=False,
        index=True,
    )

    sender = db.relationship(
        "User",
        foreign_keys=[sender_uid],
        backref=db.backref("sent_messages", lazy="dynamic"),
    )
    receiver = db.relationship(
        "User",
        foreign_keys=[receiver_uid],
        backref=db.backref("received_messages", lazy="dynamic"),
    )

    def viewable_for(self, user) -> bool:
        if user is None:
            return False
        return bool(user.isadmin or user.uid in (self.sender_uid, self.receiver_uid))

    # 发送后仅短暂窗口内可删除（与前端展示一致）。
    DELETE_WINDOW = datetime.timedelta(minutes=3)

    def editable_for(self, user) -> bool:
        """发送者可绑定/管理本条消息图片；管理员亦可。"""
        return user is not None and (user == self.sender or user.isadmin)

    def deletable_for(self, user) -> bool:
        """发送者或管理员，且消息创建未超过 DELETE_WINDOW。"""
        if not self.editable_for(user):
            return False
        created = self.created_at
        if created is None:
            return False
        if created.tzinfo is None:
            created = created.replace(tzinfo=datetime.UTC)
        else:
            created = created.astimezone(datetime.UTC)
        return (_utcnow() - created) <= self.DELETE_WINDOW

    def to_dict(self, viewer=None):
        from_me = bool(viewer is not None and self.sender_uid == viewer.uid)
        return {
            "msgId": self.msg_id,
            "content": self.content or "",
            "createdAt": datetime2iso(self.created_at),
            "fromMe": from_me,
            "sender": self.sender.to_dict() if self.sender else None,
            "receiver": self.receiver.to_dict() if self.receiver else None,
            "canDelete": self.deletable_for(viewer),
        }

    @classmethod
    def get(cls, msg_id):
        try:
            return db.session.get(cls, int(msg_id))
        except (TypeError, ValueError):
            return None

    @classmethod
    def thread_between(cls, uid_a: int, uid_b: int):
        return (
            cls.query.filter(
                or_(
                    and_(cls.sender_uid == uid_a, cls.receiver_uid == uid_b),
                    and_(cls.sender_uid == uid_b, cls.receiver_uid == uid_a),
                )
            )
            .order_by(cls.created_at.asc(), cls.msg_id.asc())
        )

    @classmethod
    def unread_count_for(cls, user_uid: int) -> int:
        """统计发给当前用户、且晚于其对发送方 last_visit 的消息数。"""
        visits = {
            row.peer_uid: row.last_visit
            for row in DmLastVisit.query.filter_by(user_uid=user_uid).all()
        }
        incoming = cls.query.filter(cls.receiver_uid == user_uid).all()
        epoch = datetime.datetime(1000, 1, 1)
        total = 0
        for msg in incoming:
            peer = msg.sender_uid
            if peer is None:
                continue
            last = visits.get(peer, epoch)
            if msg.created_at is not None and last < msg.created_at:
                total += 1
        return total
