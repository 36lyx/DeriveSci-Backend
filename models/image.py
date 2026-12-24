"""DeriveSci-Backend/models/image.py
Copyright (c) 2026 Louis Liu  All rights reserved.

帖子图片模型与上传、查询操作。
"""

from __future__ import annotations

import mimetypes

from sqlalchemy.dialects.mysql import MEDIUMBLOB

from .base import db

__all__ = [
    "Image",
]


class Image(db.Model):
    __tablename__ = "images"
    post_type = db.Column(db.Integer, primary_key=True)
    post_ident = db.Column(db.String(64), primary_key=True)
    name = db.Column(db.String(64), primary_key=True)
    uid = db.Column(db.Integer, db.ForeignKey("users.uid", ondelete="set null"))
    size = db.Column(db.Integer)
    mimetype = db.Column(db.String(64))
    data = db.Column(MEDIUMBLOB())
    timestamp = db.Column(
        db.DateTime,
        default=db.func.utc_timestamp(),
        server_default=db.func.utc_timestamp(),
    )
    uploader = db.relationship("User", backref="uploaded_images")

    @classmethod
    def get(cls, post_type, post_ident, name):
        return db.session.get(cls, (int(post_type), str(post_ident), str(name)))

    @classmethod
    def for_post(cls, post_type, post_ident):
        return (
            cls.query.filter_by(post_type=int(post_type), post_ident=str(post_ident))
            .order_by(cls.name.asc())
            .all()
        )

    @classmethod
    def add_many(cls, user, post_type, post_ident, imgfiles):
        files = [
            imgfile
            for imgfile in (imgfiles or [])
            if getattr(imgfile, "filename", None) and str(imgfile.filename).strip()
        ]
        if not files:
            return "No image files.", []
        for imgfile in files:
            filename = str(imgfile.filename).strip()
            if cls.get(post_type, post_ident, filename) is not None:
                return "File name has been used.", []
        saved = []
        for imgfile in files:
            filename = str(imgfile.filename).strip()
            imgdata = imgfile.read()
            if not len(imgdata):
                continue
            img = cls(
                post_type=int(post_type),
                post_ident=str(post_ident),
                name=filename,
                uid=user.uid,
                size=len(imgdata),
                data=imgdata,
                mimetype=mimetypes.guess_type(filename)[0],
            )
            db.session.add(img)
            saved.append(img)
        if not saved:
            return "No image files.", []
        db.session.commit()
        return None, saved
