"""DeriveSci-Backend/models/problem.py
Copyright (c) 2026 Louis Liu  All rights reserved.

题目、提交、题解与标签模型及相关操作。
"""

from __future__ import annotations

import json

from anschecker import check_answers, testpoints_passedlist

from .base import db, list2csv, datetime2iso, _utcnow
from .user import User

__all__ = [
    "prob_tag",
    "tag_parent",
    "Prob",
    "Submission",
    "ProbSolution",
    "Tag",
    "normalize_answer",
]


def normalize_answer(answer):
    """校验并规范化题目标准答案。

    允许空答案（None / ""）。非空时须为 JSON 列表，且每项为含 ``tps`` 的对象。
    可选字段：``label``、``mode``（exact | antiderivative）、``imag_variables``
    （非实数变量名；默认全部为实数）。
    成功返回 ``(True, 存库用字符串或 None)``，失败返回 ``(False, 错误信息)``。
    """
    if answer is None or answer == "":
        return True, None
    if isinstance(answer, str):
        try:
            parsed = json.loads(answer)
        except json.JSONDecodeError:
            return False, "Invalid answer JSON."
        stored = answer
    elif isinstance(answer, list):
        parsed = answer
        stored = json.dumps(answer)
    else:
        return False, "Answer must be a JSON list."

    if not isinstance(parsed, list):
        return False, "Answer must be a JSON list."
    for i, sub in enumerate(parsed):
        if not isinstance(sub, dict):
            return False, f"Answer item {i} must be an object."
        if "tps" not in sub:
            return False, f"Answer item {i} missing 'tps'."
        tps = sub["tps"]
        if not isinstance(tps, list):
            return False, f"Answer item {i} 'tps' must be a list."
        for j, tp in enumerate(tps):
            if isinstance(tp, str):
                continue
            if not isinstance(tp, list) or len(tp) < 2:
                return (
                    False,
                    f"Answer item {i} testpoint {j} must be "
                    f'[context, gold] or a gold string.',
                )
            if tp[0] is not None and not isinstance(tp[0], dict):
                return (
                    False,
                    f"Answer item {i} testpoint {j} context must be an object.",
                )
        mode = sub.get("mode")
        if mode is not None and mode != "":
            if str(mode).strip().lower() not in ("exact", "antiderivative"):
                return (
                    False,
                    f"Answer item {i} mode must be 'exact' or 'antiderivative'.",
                )
        imag_vars = sub.get("imag_variables")
        if imag_vars is not None:
            if isinstance(imag_vars, str):
                pass
            elif isinstance(imag_vars, list) and all(
                isinstance(v, str) for v in imag_vars
            ):
                pass
            else:
                return (
                    False,
                    f"Answer item {i} imag_variables must be a string list.",
                )
    return True, stored


prob_tag = db.Table(
    "probs_tags",
    db.Column(
        "probno",
        db.String(16, collation="utf8mb4_unicode_ci"),
        db.ForeignKey("probs.probno", ondelete="cascade", onupdate="cascade"),
        primary_key=True,
    ),
    db.Column(
        "tag_id",
        db.Integer,
        db.ForeignKey("tags.id", ondelete="cascade", onupdate="cascade"),
        primary_key=True,
    ),
)

tag_parent = db.Table(
    "tags_parents",
    db.Column(
        "child_tag_id",
        db.Integer,
        db.ForeignKey("tags.id", ondelete="cascade", onupdate="cascade"),
        primary_key=True,
    ),
    db.Column(
        "parent_tag_id",
        db.Integer,
        db.ForeignKey("tags.id", ondelete="cascade", onupdate="cascade"),
        primary_key=True,
    ),
)


class Prob(db.Model):
    __tablename__ = "probs"
    probno = db.Column(db.String(16), primary_key=True)
    probtitle = db.Column(db.String(64))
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
    tags = db.relationship(
        "Tag", secondary=prob_tag, back_populates="probs", collection_class=set
    )
    statement = db.Column(db.Text, nullable=False)
    answer = db.Column(db.Text)
    solutions = db.relationship("ProbSolution", backref="prob", cascade="all, delete")
    sourceuid = db.Column(db.Integer, db.ForeignKey("users.uid", ondelete="set null"))
    submissions = db.relationship("Submission", backref="prob", cascade="all, delete")
    review_status = db.Column(db.Integer, default=-1, server_default="-1")
    isofficial = db.Column(db.Boolean, default=False, server_default="0")
    review_comment = db.Column(db.Text)
    post_type = 0

    def get_answer(self):
        if not self.answer:
            return []
        try:
            answer = json.loads(self.answer)
        except json.JSONDecodeError:
            return []
        if not isinstance(answer, list):
            return []
        return answer

    def check_answers(self, userans):
        answers = self.get_answer()
        if not answers:
            return None, []
        return check_answers(answers, userans)

    def add_submission(self, user, answer):
        answer_eval, testpoints = self.check_answers(answer)
        passedlist = []
        for sub in testpoints:
            passedlist.extend(testpoints_passedlist(sub))
        stored_answer = json.dumps(answer) if not isinstance(answer, str) else answer
        submission = Submission(
            user=user,
            answer=stored_answer,
            ispassed=all(passedlist) if passedlist else False,
            score=100 * sum(passedlist) // len(passedlist) if passedlist else 0,
        )
        db.session.add(submission)
        submission.prob = self
        db.session.commit()
        return answer_eval, testpoints, submission

    def get_toplevel_comments(self):
        from .comment import Comment

        return (
            Comment.query.filter(
                Comment.post_type == 0,
                Comment.post_ident == self.probno,
                Comment.replyto_id.is_(None),
            )
            .order_by(Comment.timestamp.desc())
            .all()
        )

    @staticmethod
    def resolve_tag_titles(tags):
        """Resolve a list of tag titles to Tag objects (create missing titles)."""
        if tags is None:
            return True, None
        if not isinstance(tags, list):
            return False, "tags must be a list."
        tag_objs = set()
        for item in tags:
            title = str(item).strip() if item is not None else ""
            if not title:
                continue
            tag = Tag.get(title, create=True)
            if tag is not None:
                tag_objs.add(tag)
        return True, tag_objs

    def edit(self, probtitle, tags, statement, answer=None, *, update_answer=False):
        if update_answer:
            ok, stored_answer = normalize_answer(answer)
            if not ok:
                return False, stored_answer
            self.answer = stored_answer
        if probtitle is not None:
            if not str(probtitle).strip():
                return False, "Empty title."
            self.probtitle = str(probtitle).strip()
        if statement is not None:
            if not str(statement).strip():
                return False, "Empty statement of the problem."
            self.statement = statement
        if tags is not None:
            ok, tag_objs = self.resolve_tag_titles(tags)
            if not ok:
                return False, tag_objs
            self.tags = tag_objs
        self.updated_at = _utcnow()
        db.session.commit()
        return True, self

    def add_tags(self, tagtitles):
        ok, tag_objs = self.resolve_tag_titles(list(tagtitles or []))
        if not ok:
            return False, tag_objs
        for tag in tag_objs or set():
            tag.probs.add(self)
        self.updated_at = _utcnow()
        db.session.commit()
        return True, self

    def viewable_for(self, user: User | None):
        return self.review_status == 1 or (
            user is not None and (user == self.source or user.isadmin)
        )

    def editable_for(self, user: User | None):
        return user is not None and (user == self.source or user.isadmin)

    def get_post_ident(self):
        return self.probno

    def to_list_item(self):
        return {
            "probNo": self.probno,
            "title": self.probtitle,
            "tags": [
                tag.to_ref()
                for tag in sorted(self.tags, key=lambda item: item.tagtitle or "")
            ],
            "isOfficial": self.isofficial,
            "reviewStatus": self.review_status,
            "source": self.source.to_dict() if self.source else None,
        }

    def to_summary(self):
        item = self.to_list_item()
        item["createdAt"] = datetime2iso(self.created_at)
        item["updatedAt"] = datetime2iso(self.updated_at)
        return item

    def to_dict(self, user: User | None = None):
        answers = self.get_answer()
        answer_fields = []
        for index, item in enumerate(answers):
            label = None
            if isinstance(item, dict):
                # Stored answers use "label"; older data may still use "tag".
                raw = item.get("label")
                if raw is None or raw == "":
                    raw = item.get("tag")
                if isinstance(raw, str):
                    label = raw.strip() or None
            if not label:
                label = "提交答案" if len(answers) == 1 else f"小题 {index + 1} 的答案"
            answer_fields.append({"label": label})
        solutions = sorted(self.solutions, key=lambda s: s.solno)
        data = {
            "probNo": self.probno,
            "title": self.probtitle,
            "createdAt": datetime2iso(self.created_at),
            "updatedAt": datetime2iso(self.updated_at),
            "tags": [
                tag.to_ref()
                for tag in sorted(self.tags, key=lambda item: item.tagtitle or "")
            ],
            "statement": self.statement,
            "isOfficial": self.isofficial,
            "reviewStatus": self.review_status,
            "reviewComment": self.review_comment,
            "source": self.source.to_dict() if self.source else None,
            "answerFields": answer_fields,
            "firstSolNo": solutions[0].solno if solutions else None,
        }
        # Gold answers are only exposed to users who may edit the problem.
        if self.editable_for(user):
            data["answer"] = answers
        return data

    def __str__(self):
        return f"问题 {self.probno}"

    def __lt__(self, prob):
        return self.probno < prob.probno

    @classmethod
    def get(cls, probno: str):
        if probno is None or probno == "":
            return None
        return db.session.get(cls, str(probno))

    @classmethod
    def create(cls, **kwargs):
        probno = kwargs.get("probno")
        probtitle = kwargs.get("probtitle")
        statement = kwargs.get("statement")
        if not probno:
            return False, "Empty problem number."
        if not probtitle:
            return False, "Empty title."
        if not statement:
            return False, "Empty statement of the problem."
        if cls.get(probno) is not None:
            return False, f"Problem {probno} already exists."

        ok, stored_answer = normalize_answer(kwargs.get("answer"))
        if not ok:
            return False, stored_answer
        kwargs = dict(kwargs)
        kwargs["answer"] = stored_answer

        tags = kwargs.pop("tags", None)
        if tags is not None:
            ok, tag_objs = cls.resolve_tag_titles(tags)
            if not ok:
                return False, tag_objs
        else:
            tag_objs = None
        prob = cls(**kwargs)
        db.session.add(prob)
        if tag_objs is not None:
            prob.tags = tag_objs
        db.session.commit()
        return True, prob


class Submission(db.Model):
    __tablename__ = "submissions"
    submitid = db.Column(db.Integer, primary_key=True)
    probno = db.Column(
        db.String(16), db.ForeignKey("probs.probno", ondelete="cascade"), nullable=False
    )
    userid = db.Column(db.Integer, db.ForeignKey("users.uid", ondelete="cascade"))
    answer = db.Column(db.Text, nullable=False)
    ispassed = db.Column(db.Boolean)
    score = db.Column(db.Integer)
    timestamp = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
    )

    def viewable_for(self, user: User | None) -> bool:
        """管理员可见全部；题目作者可见该题全部提交；提交者可见自己的提交。"""
        if user is None:
            return False
        if user.isadmin:
            return True
        if self.userid is not None and self.userid == user.uid:
            return True
        # Prefer relationship; fall back to sourceuid if prob is not loaded.
        prob = self.prob
        if prob is not None:
            if prob.source is not None and prob.source == user:
                return True
            if prob.sourceuid is not None and prob.sourceuid == user.uid:
                return True
        return False

    def __lt__(self, sub):
        return self.probno < sub.probno


class ProbSolution(db.Model):
    __tablename__ = "solutions"
    probno = db.Column(
        db.String(16),
        db.ForeignKey("probs.probno", ondelete="cascade"),
        primary_key=True,
    )
    solno = db.Column(db.Integer, primary_key=True)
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
    post_type = 1

    def get_post_ident(self):
        return list2csv([self.probno, self.solno])

    def to_list_item(self):
        return {
            "probNo": self.probno,
            "solNo": self.solno,
            "title": self.title,
            "source": self.user.to_dict() if self.user else None,
        }

    def to_dict(self, suggested=None):
        return {
            "probNo": self.probno,
            "solNo": self.solno,
            "title": self.title,
            "content": self.content,
            "createdAt": datetime2iso(self.created_at),
            "updatedAt": datetime2iso(self.updated_at),
            "source": self.user.to_dict() if self.user else None,
            "prob": self.prob.to_summary() if self.prob else None,
            "suggested": [s.to_list_item() for s in (suggested or [])],
        }

    def get_toplevel_comments(self):
        from .comment import Comment

        post_ident = self.get_post_ident()
        return (
            Comment.query.filter(
                Comment.post_type == 1,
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
        return self.prob.viewable_for(user) or (
            user is not None and user == self.user
        )

    def editable_for(self, user):
        return user is not None and (user == self.user or user.isadmin)

    def __str__(self):
        return f"问题 {self.probno} 的题解：{self.title}"

    def __lt__(self, solution):
        return self.probno < solution.probno

    @classmethod
    def get(cls, probno, solno):
        try:
            return db.session.get(cls, (str(probno), int(solno)))
        except (TypeError, ValueError):
            return None

    @classmethod
    def create(cls, user, probno, title, content):
        if not title:
            return False, "Empty title."
        if not content:
            return False, "Empty content."
        prob = Prob.get(probno)
        if not prob:
            return False, "Problem not found."
        existing = [s.solno for s in prob.solutions]
        solno = max(existing) + 1 if existing else 0
        solution = cls(
            prob=prob,
            solno=solno,
            user=user,
            title=title,
            content=content,
        )
        db.session.add(solution)
        db.session.commit()
        return True, solution


class Tag(db.Model):
    __tablename__ = "tags"
    id = db.Column(db.Integer, primary_key=True)
    tagtitle = db.Column(
        db.String(16, collation="utf8mb4_unicode_ci"),
        unique=True,
        nullable=False,
    )
    description = db.Column(db.Text)
    probs = db.relationship(
        "Prob", secondary=prob_tag, back_populates="tags", collection_class=set
    )
    parents = db.relationship(
        "Tag",
        secondary=tag_parent,
        primaryjoin=id == tag_parent.c.child_tag_id,
        secondaryjoin=id == tag_parent.c.parent_tag_id,
        back_populates="children",
        collection_class=set,
    )
    children = db.relationship(
        "Tag",
        secondary=tag_parent,
        primaryjoin=id == tag_parent.c.parent_tag_id,
        secondaryjoin=id == tag_parent.c.child_tag_id,
        back_populates="parents",
        collection_class=set,
    )

    def rename(self, new_title):
        if new_title is None or not str(new_title).strip():
            return False, "Empty tag title."
        new_title = str(new_title).strip()
        if new_title == self.tagtitle:
            return True, self
        target_tag = Tag.get(new_title)
        if target_tag is not None:
            return self.merge_with(target_tag)
        self.tagtitle = new_title
        db.session.commit()
        return True, self

    def merge_with(self, target_tag):
        if not isinstance(target_tag, Tag):
            return False, "Target tag not found."
        if target_tag is self or target_tag.id == self.id:
            return True, self
        for prob in list(self.probs):
            prob.tags.remove(self)
            prob.tags.add(target_tag)
        for parent in list(self.parents):
            self.parents.remove(parent)
            if parent is not target_tag:
                target_tag.parents.add(parent)
        for child in list(self.children):
            self.children.remove(child)
            if child is not target_tag:
                target_tag.children.add(child)
        if not target_tag.description and self.description:
            target_tag.description = self.description
        db.session.delete(self)
        db.session.commit()
        return True, target_tag

    def add_parent(self, parent_tag):
        if not isinstance(parent_tag, Tag):
            return False, "Parent tag not found."
        if parent_tag is self or parent_tag.id == self.id:
            return False, "A tag cannot be its own parent."
        self.parents.add(parent_tag)
        db.session.commit()
        return True, self

    def remove_parent(self, parent_tag):
        if not isinstance(parent_tag, Tag):
            return False, "Parent tag not found."
        self.parents.discard(parent_tag)
        db.session.commit()
        return True, self

    def to_ref(self):
        return {"id": self.id, "title": self.tagtitle}

    def to_dict(self):
        return {
            "id": self.id,
            "title": self.tagtitle,
            "description": self.description or "",
            "parents": [
                parent.to_ref()
                for parent in sorted(self.parents, key=lambda item: item.tagtitle or "")
            ],
            "children": [
                child.to_ref()
                for child in sorted(self.children, key=lambda item: item.tagtitle or "")
            ],
        }

    @classmethod
    def get_by_id(cls, tag_id):
        try:
            return db.session.get(cls, int(tag_id))
        except (TypeError, ValueError):
            return None

    @classmethod
    def get(cls, tagtitle, create=False):
        if tagtitle is None:
            return None
        title = str(tagtitle).strip()
        if not title:
            return None
        tag = cls.query.filter_by(tagtitle=title).first()
        if create and tag is None:
            tag = cls(tagtitle=title)
            db.session.add(tag)
            db.session.commit()
        return tag
