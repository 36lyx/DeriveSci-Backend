"""DeriveSci-Backend/models/article.py
Copyright (c) 2026 Louis Liu  All rights reserved.

专栏文章模型与相关操作。
"""

from __future__ import annotations

from .base import db, _utcnow

__all__ = [
    "Article",
]


class Article(db.Model):
    __tablename__ = "articles"
    id = db.Column(db.Integer, primary_key=True)
    userid = db.Column(db.Integer, db.ForeignKey("users.uid", ondelete="set null"))
    title = db.Column(db.String(128), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
        nullable=False,
    )
    updated_at = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
        onupdate=db.func.utc_timestamp(),
        server_onupdate=db.func.utc_timestamp(),
        nullable=False,
    )
    post_type = 3

    def get_post_ident(self):
        return str(self.id)

    def get_toplevel_comments(self):
        from .comment import Comment

        post_ident = self.get_post_ident()
        return (
            Comment.query.filter(
                Comment.post_type == 3,
                Comment.post_ident == post_ident,
                Comment.replyto_id.is_(None),
            )
            .order_by(Comment.timestamp.desc())
            .all()
        )

    def edit(self, title, content):
        if title is not None and title == "":
            return False, "Empty title."
        if content is not None and content == "":
            return False, "Empty content."
        if title:
            self.title = title
        if content:
            self.content = content
        self.updated_at = _utcnow()
        db.session.commit()
        return True, self

    def viewable_for(self, user):
        return True

    def editable_for(self, user):
        return user is not None and (user == self.user or user.isadmin)

    def __str__(self):
        return f"专栏：{self.title}"

    def __lt__(self, article):
        return self.id < article.id

    @classmethod
    def get(cls, article_id):
        try:
            return db.session.get(cls, int(article_id))
        except (TypeError, ValueError):
            return None

    @classmethod
    def create(cls, user, title, content):
        if not title:
            return False, "Empty title."
        if not content:
            return False, "Empty content."
        article = cls(user=user, title=title, content=content)
        db.session.add(article)
        db.session.commit()
        return True, article
