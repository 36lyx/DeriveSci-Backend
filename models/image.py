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
    "add_images",
    "get_images_for_post",
    "get_image",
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
        if not imgfiles:
            return "No image files."
        for imgfile in imgfiles:
            filename = getattr(imgfile, "filename", None)
            if not filename or not str(filename).strip():
                return "Empty file name."
            if cls.get(post_type, post_ident, filename) is not None:
                return "File name has been used."
        for imgfile in imgfiles:
            imgdata = imgfile.read()
            if len(imgdata):
                img = cls(
                    post_type=int(post_type),
                    post_ident=str(post_ident),
                    name=imgfile.filename,
                    uid=user.uid,
                    size=len(imgdata),
                    data=imgdata,
                    mimetype=mimetypes.guess_type(imgfile.filename)[0],
                )
                db.session.add(img)
        db.session.commit()
        return None


def add_images(user, post_type, post_ident, imgfiles):
    return Image.add_many(user, post_type, post_ident, imgfiles)


def get_images_for_post(post_type, post_ident):
    return Image.for_post(post_type, post_ident)


def get_image(post_type, post_ident, name):
    return Image.get(post_type, post_ident, name)
