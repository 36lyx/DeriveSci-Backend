"""DeriveSci-Backend/blueprints/users.py
Copyright (c) 2026 Louis Liu  All rights reserved.
Copyright (c) 2026 Zatursure  All rights reserved.

用户公开主页。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import User

from flask import Blueprint

from models import User
from utils import optional_login

users_bp = Blueprint("users", __name__, url_prefix="/api/users")


def home_payload(profile: User, viewer: User | None):
    """主页数据。通过题、上传题、上传题解都按访问者的可见性过滤。"""
    passed = [
        prob.probno
        for prob in profile.get_passedprobs()
        if prob is not None and prob.viewable_for(viewer)
    ]
    uploaded_probs = sorted(
        (prob for prob in profile.uploadedprobs if prob.viewable_for(viewer)),
        key=lambda prob: prob.probno or "",
    )
    uploaded_sols = sorted(
        (
            sol
            for sol in profile.solutions
            if sol.prob is not None and sol.viewable_for(viewer)
        ),
        key=lambda sol: (sol.probno or "", sol.solno or 0),
    )
    return {
        "user": profile.to_dict(),
        "passedProbNos": passed,
        "uploadedProbs": [prob.to_list_item() for prob in uploaded_probs],
        "uploadedSolutions": [sol.to_list_item() for sol in uploaded_sols],
    }


@users_bp.get("/<int:uid>")
@optional_login
def users_home(viewer: User | None, uid: int):
    profile = User.get_by(uid)
    if profile is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "User not found."}, 404
    return {"data": home_payload(profile, viewer)}
