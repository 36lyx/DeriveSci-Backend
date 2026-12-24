"""DeriveSci-Backend/models/comment.py
Copyright (c) 2026 Louis Liu  All rights reserved.

评论、私信与聊天最近访问记录。
"""

from __future__ import annotations

import datetime

from .base import db, csv2list, _utcnow, datetime2iso

__all__ = [
    "user_chat",
    "get_chatlastvisit",
    "update_chatlastvisit",
    "Comment",
    "clear_comments",
    "get_post",
]


user_chat = db.Table(
    "user_chats",
    db.Column(
        "uid_receiver",
        db.Integer,
        db.ForeignKey("users.uid", ondelete="cascade"),
        primary_key=True,
    ),
    db.Column(
        "uid_sender",
        db.Integer,
        db.ForeignKey("users.uid", ondelete="cascade"),
        primary_key=True,
    ),
    db.Column(
        "lastvisit",
        db.DateTime,
        default=datetime.datetime(1000, 1, 1).replace(tzinfo=datetime.UTC),
        server_default=db.text("'1000-01-01 00:00:00'"),
    ),
)


def get_chatlastvisit(uid_receiver, uid_sender):
    result = db.session.execute(
        user_chat.select().where(
            user_chat.c.uid_receiver == uid_receiver,
            user_chat.c.uid_sender == uid_sender,
        )
    ).first()
    if result is None:
        db.session.execute(
            user_chat.insert().values(uid_receiver=uid_receiver, uid_sender=uid_sender)
        )
        result = db.session.execute(
            user_chat.select().where(
                user_chat.c.uid_receiver == uid_receiver,
                user_chat.c.uid_sender == uid_sender,
            )
        ).first()
        db.session.commit()
    return result


def update_chatlastvisit(uid_receiver, uid_sender):
    # get_chatlastvisit 在缺失时会插入默认行，此处只需更新 lastvisit。
    get_chatlastvisit(uid_receiver, uid_sender)
    db.session.execute(
        user_chat.update()
        .where(
            user_chat.c.uid_receiver == uid_receiver,
            user_chat.c.uid_sender == uid_sender,
        )
        .values(lastvisit=_utcnow())
    )
    db.session.commit()


class Comment(db.Model):
    __tablename__ = "comments"
    cmtid = db.Column(db.Integer, primary_key=True)
    uid = db.Column(db.Integer, db.ForeignKey("users.uid", ondelete="set null"))
    content = db.Column(db.Text)
    timestamp = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
    )
    replyto_id = db.Column(
        db.Integer, db.ForeignKey("comments.cmtid", ondelete="set null")
    )
    # 帖子类型为0，帖子为题目，标识符为题目编号
    # 帖子类型为1，帖子为题解，标识符为CSV格式的题目编号与题解编号的组合
    # 帖子类型为2，帖子为私信，标识符为信息接收用户ID，不使用replyto、replies字段
    # 帖子类型为3，帖子为专栏，标识符为专栏ID
    post_type = db.Column(db.Integer, nullable=False)  # 帖子类型
    post_ident = db.Column(db.String(64), nullable=False)  # 帖子标识符
    replyto = db.relationship("Comment", back_populates="replies", remote_side=[cmtid])
    replies = db.relationship(
        "Comment", back_populates="replyto", cascade="all, delete"
    )

    def get_all_replies(self):
        return sorted(
            sum(
                [comment.get_all_replies() for comment in self.replies],
                start=self.replies.copy(),
            )
        )

    def get_post(self):
        return get_post(self.post_type, self.post_ident)

    def editable_for(self, user):
        return user is not None and (user == self.user or user.isadmin)

    def to_dict(self, viewer=None, include_replies=False):
        reply_to_user = None
        if self.replyto is not None and self.replyto.user is not None:
            reply_to_user = self.replyto.user.to_dict()
        data = {
            "cmtId": self.cmtid,
            "content": self.content or "",
            "createdAt": datetime2iso(self.timestamp),
            "postType": self.post_type,
            "postIdent": self.post_ident,
            "replyToId": self.replyto_id,
            "user": self.user.to_dict() if self.user else None,
            "replyToUser": reply_to_user,
            "canDelete": self.editable_for(viewer),
        }
        if include_replies:
            # Flattened reply tree in chronological order, matching old get_all_replies().
            data["replies"] = [
                reply.to_dict(viewer=viewer, include_replies=False)
                for reply in self.get_all_replies()
            ]
        return data

    def __lt__(self, comment):
        return self.timestamp < comment.timestamp

    @classmethod
    def get(cls, commentid):
        try:
            return db.session.get(cls, int(commentid))
        except (TypeError, ValueError):
            return None


def get_post(post_type, post_ident):
    from .problem import Prob, ProbSolution
    from .article import Article

    try:
        post_type = int(post_type)
    except (TypeError, ValueError):
        return None

    if post_type == 0:
        return Prob.get(post_ident)
    if post_type == 1:
        try:
            probno, solno = csv2list(post_ident)
            return ProbSolution.get(probno, int(solno))
        except Exception:
            return None
    if post_type == 3:
        return Article.get(post_ident)
    return None


def clear_comments(post):
    for comment in post.get_toplevel_comments():
        db.session.delete(comment)
    db.session.commit()
