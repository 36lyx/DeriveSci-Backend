"""DeriveSci-Backend/models/base.py
Copyright (c) 2026 Louis Liu  All rights reserved.

数据库基础配置与通用工具函数。
"""

from __future__ import annotations

import io
import csv
import datetime
import functools

from flask_sqlalchemy import SQLAlchemy
from flask_migrate import Migrate
from sqlalchemy import MetaData

__all__ = [
    "db",
    "migrate",
    "init_app",
    "csv2list",
    "list2csv",
    "utcfromnow",
    "datetime2iso",
    "_utcnow",
]

convention = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}
metadata = MetaData(naming_convention=convention)
db = SQLAlchemy(metadata=metadata)
migrate = Migrate(db=db, compare_type=True)


def init_app(app):
    db.init_app(app)
    migrate.init_app(app)


def csv2list(csvstr):
    return next(csv.reader((csvstr,), skipinitialspace=True))


def list2csv(ls):
    csvstr = io.StringIO()
    writer = csv.writer(csvstr)
    writer.writerow(list(ls))
    return csvstr.getvalue().splitlines()[0]


_utcnow = functools.partial(datetime.datetime.now, datetime.UTC)


def utcfromnow(timestamp):
    return _utcnow() - timestamp.astimezone(datetime.UTC)


def datetime2iso(timestamp: datetime.datetime):
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=datetime.UTC)
    else:
        timestamp = timestamp.astimezone(datetime.UTC)
    return timestamp.isoformat(timespec="seconds").replace("+00:00", "Z")
