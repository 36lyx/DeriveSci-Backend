"""DeriveSci-Backend/models/user.py
Copyright (c) 2026 Louis Liu  All rights reserved.

用户模型与注册、查找、注销等操作。
"""

from __future__ import annotations

from werkzeug.security import generate_password_hash, check_password_hash

from .base import db

__all__ = [
    "VALID_GENDERS",
    "User",
]

# 与前端 GenderSelect.vue 一致：1–8 为可选性别；0 表示未设置（库字段默认值）。
VALID_GENDERS = frozenset({1, 2, 3, 4, 5, 6, 7, 8})


def _parse_gender(gender):
    """将 gender 解析为合法整数；失败返回 (False, 错误信息)。"""
    if gender is None or gender == "":
        return True, 0
    try:
        value = int(gender)
    except (TypeError, ValueError):
        return False, "Invalid gender."
    if value == 0:
        return True, 0
    if value not in VALID_GENDERS:
        return False, "Invalid gender."
    return True, value


class User(db.Model):
    __tablename__ = "users"
    columns = "uid", "name", "password"
    uid = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(64), unique=True, nullable=False)
    gender = db.Column(db.Integer, default=0, server_default="0")
    password = db.Column(db.String(256), nullable=False)
    introduction = db.Column(db.Text)
    # 头像二进制在 image_storage；这里只保存 image_assets.id。
    avatar_id = db.Column(
        db.String(36),
        db.ForeignKey("image_assets.id", ondelete="SET NULL"),
        nullable=True,
    )
    avatar_asset = db.relationship("ImageAsset", foreign_keys=[avatar_id])
    submissions = db.relationship("Submission", backref="user", cascade="all, delete")
    uploadedprobs = db.relationship("Prob", backref="source")
    solutions = db.relationship("ProbSolution", backref="user")
    articles = db.relationship("Article", backref="user")
    comments = db.relationship("Comment", backref="user")
    cmtlastvisit = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
    )
    isadmin = db.Column(db.Boolean, default=False, server_default="0")

    def viewable_for(self, user):
        return True

    def editable_for(self, user):
        return user is not None and (user == self or user.isadmin)

    def verify_password(self, password):
        return (
            False
            if self.password is None
            else check_password_hash(self.password, password)
        )

    def edit_profile(
        self,
        name,
        password,
        password_confirmation,
        avatarfile,
        gender,
        introduction=None,
    ):
        if not name:
            return "Empty user name."
        if name != self.name:
            user_exists = db.session.query(
                User.query.filter_by(name=name).exists()
            ).scalar()
            if user_exists:
                return "User name has been used."
        if password or password_confirmation:
            if password != password_confirmation:
                return "Password confirmation failed."
        ok, gender_value = _parse_gender(gender)
        if not ok:
            return gender_value

        if name != self.name:
            self.name = name
        if password and not self.verify_password(password):
            self.password = generate_password_hash(password)

        if avatarfile is not None and getattr(avatarfile, "filename", None):
            err = self.set_avatar_file(avatarfile)
            if err:
                db.session.rollback()
                return err

        if gender_value != self.gender:
            self.gender = gender_value
        if introduction is not None:
            self.introduction = introduction
        db.session.commit()
        return None

    def get_probscores(self):
        probscores = {}
        for submission in self.submissions:
            prob = submission.prob
            if prob not in probscores or probscores[prob] < submission.score:
                probscores[prob] = submission.score
        return probscores

    def get_passedprobs(self):
        return sorted(
            [prob for prob, score in self.get_probscores().items() if score == 100]
        )

    def unread_reply_comments(self):
        from .comment import Comment

        is_mine = Comment.replyto.has(Comment.uid == self.uid)
        return (
            Comment.query.filter(
                is_mine
                if self.cmtlastvisit is None
                else is_mine & (self.cmtlastvisit < Comment.timestamp)
            )
            .order_by(Comment.timestamp.desc())
            .all()
        )

    def unread_comments_on_my_probs(self):
        from .comment import Comment

        probnos = [prob.probno for prob in self.uploadedprobs]
        if not probnos:
            return []
        query = Comment.query.filter(
            Comment.post_type == 0,
            Comment.post_ident.in_(probnos),
            Comment.replyto_id.is_(None),
        )
        if self.cmtlastvisit is not None:
            query = query.filter(Comment.timestamp > self.cmtlastvisit)
        return query.order_by(Comment.timestamp.desc()).all()

    def unread_comments_on_my_solutions(self):
        from .comment import Comment

        sol_ids = [solution.get_post_ident() for solution in self.solutions]
        if not sol_ids:
            return []
        query = Comment.query.filter(
            Comment.post_type == 1,
            Comment.post_ident.in_(sol_ids),
            Comment.replyto_id.is_(None),
        )
        if self.cmtlastvisit is not None:
            query = query.filter(Comment.timestamp > self.cmtlastvisit)
        return query.order_by(Comment.timestamp.desc()).all()

    def unread_comments_count(self):
        from .comment import Comment

        reply_query = Comment.query.filter(Comment.replyto.has(Comment.uid == self.uid))
        probnos = [prob.probno for prob in self.uploadedprobs]
        solution_ids = [solution.get_post_ident() for solution in self.solutions]
        prob_query = (
            Comment.query.filter(
                Comment.post_type == 0,
                Comment.post_ident.in_(probnos),
                Comment.replyto_id.is_(None),
            )
            if probnos
            else None
        )
        sol_query = (
            Comment.query.filter(
                Comment.post_type == 1,
                Comment.post_ident.in_(solution_ids),
                Comment.replyto_id.is_(None),
            )
            if solution_ids
            else None
        )
        if self.cmtlastvisit is not None:
            reply_query = reply_query.filter(Comment.timestamp > self.cmtlastvisit)
            if prob_query is not None:
                prob_query = prob_query.filter(Comment.timestamp > self.cmtlastvisit)
            if sol_query is not None:
                sol_query = sol_query.filter(Comment.timestamp > self.cmtlastvisit)
        total = reply_query.count()
        if prob_query is not None:
            total += prob_query.count()
        if sol_query is not None:
            total += sol_query.count()
        return total

    def unread_comment_sections(self):
        return {
            "replies": self.unread_reply_comments(),
            "prob_comments": self.unread_comments_on_my_probs(),
            "solution_comments": self.unread_comments_on_my_solutions(),
        }

    def update_cmtlastvisit(self):
        self.cmtlastvisit = _utcnow()
        db.session.commit()

    def chat_to(self, uid, msg, draft_session_id=None):
        from .comment import Comment
        from services.image_bind import OWNER_COMMENT, bind_content_images

        content = str(msg).strip() if msg is not None else ""
        if not content:
            return False, "Empty message."
        try:
            target_uid = int(uid)
        except (TypeError, ValueError):
            return False, "Invalid user id."
        if target_uid == self.uid:
            return False, "Cannot chat with yourself."
        if User.get_by(target_uid) is None:
            return False, "User not found."

        message = Comment(
            user=self,
            content=content,
            post_type=2,
            post_ident=str(target_uid),
        )
        db.session.add(message)
        db.session.commit()

        ok, bind_err = bind_content_images(
            owner_type=OWNER_COMMENT,
            owner_id=str(message.cmtid),
            markdown=message.content,
            draft_session_id=draft_session_id,
            user=self,
        )
        if not ok:
            return False, bind_err or "Image bind failed."
        return True, message

    def all_chats(self, from_time=None):
        from .comment import Comment, get_chatlastvisit

        if from_time is None:
            from_time = datetime.datetime.min
        chats_list = (
            Comment.query.filter(
                Comment.post_type == 2,
                Comment.timestamp > from_time,
                (Comment.uid == self.uid) | (Comment.post_ident == str(self.uid)),
            )
            .order_by(Comment.timestamp.asc())
            .all()
        )
        chats, lastvisits = {}, {}
        for chatmsg in chats_list:
            other, othersend = chatmsg.uid, True
            if other == self.uid:
                other, othersend = int(chatmsg.post_ident), False
            if other not in chats:
                chats[other] = {"unread": 0, "messages": []}
            chats[other]["messages"].append(
                {
                    "content": chatmsg.content,
                    "othersend": othersend,
                    "timestamp": chatmsg.timestamp.isoformat(),
                }
            )
            if other not in lastvisits:
                lastvisits[other] = max(
                    get_chatlastvisit(self.uid, other).lastvisit, from_time
                )
            chats[other]["unread"] += (
                othersend and lastvisits[other] < chatmsg.timestamp
            )
        return chats

    def unread_chats_num(self):
        from .comment import Comment, get_chatlastvisit

        chats_list = (
            Comment.query.filter(
                Comment.post_type == 2, Comment.post_ident == str(self.uid)
            )
            .order_by(Comment.timestamp.asc())
            .all()
        )
        unread_num, lastvisits = 0, {}
        for chatmsg in chats_list:
            other = chatmsg.uid
            if other not in lastvisits:
                lastvisits[other] = get_chatlastvisit(self.uid, other).lastvisit
            unread_num += lastvisits[other] < chatmsg.timestamp
        return unread_num

    def set_avatar_file(self, avatarfile):
        """把头像写入 image_storage，并替换当前头像资产。不提交事务。"""
        from services.image_bind import OWNER_AVATAR, delete_asset

        from .image import ImageAsset

        asset, err = ImageAsset.create_owned(
            self, OWNER_AVATAR, str(self.uid), avatarfile
        )
        if err:
            return err
        previous_id = self.avatar_id
        self.avatar_id = asset.id
        if previous_id and previous_id != asset.id:
            previous = ImageAsset.get(previous_id)
            if previous is not None:
                delete_asset(previous, commit=False)
        return None

    def avatar_url(self, anchor=None, **kwargs):
        if self.avatar_asset is not None:
            return self.avatar_asset.url
        return "/favicon-inverted.svg"

    def to_dict(self):
        return {
            "uid": self.uid,
            "userName": self.name,
            "isAdmin": self.isadmin,
            "gender": self.gender,
            "introduction": self.introduction,
            "avatar": self.avatar_url(),
        }

    def unregister(self):
        from services.image_bind import OWNER_AVATAR, OWNER_USER, delete_for_owner

        uid = str(self.uid)
        self.avatar_id = None
        db.session.flush()
        delete_for_owner(OWNER_AVATAR, uid, commit=False)
        delete_for_owner(OWNER_USER, uid, commit=False)
        db.session.delete(self)
        db.session.commit()

    @classmethod
    def get_by(cls, val, key="uid"):
        if not val or key not in cls.columns:
            return None
        if key == "uid":
            return db.session.get(cls, val)
        return cls.query.filter_by(**{key: val}).first()

    @classmethod
    def register(cls, name, gender, password, avatarfile):
        if not name:
            return False, "Empty user name."
        if not password:
            return False, "Empty password."
        ok, gender_value = _parse_gender(gender)
        if not ok:
            return False, gender_value

        user_exists = db.session.query(
            cls.query.filter_by(name=name).exists()
        ).scalar()
        if user_exists:
            return False, "User name has been used."

        user = cls(
            name=name,
            gender=gender_value,
            password=generate_password_hash(password),
        )
        db.session.add(user)
        db.session.flush()
        if avatarfile is not None and getattr(avatarfile, "filename", None):
            err = user.set_avatar_file(avatarfile)
            if err:
                db.session.rollback()
                return False, err
        db.session.commit()
        return True, user
