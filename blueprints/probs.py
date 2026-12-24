"""DeriveSci-Backend/blueprints/probs.py
Copyright (c) 2026 Louis Liu  All rights reserved.
Copyright (c) 2026 Zatursure  All rights reserved.

题集题目相关的若干路由。
"""

import random
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import User

from flask import Blueprint, request
from sqlalchemy.orm import joinedload, subqueryload

from models import Prob, ProbSolution
from utils import optional_login

probs_bp = Blueprint("probs", __name__, url_prefix="/api/probs")


@probs_bp.get("/collections/")
@optional_login
def probs_collections(user: User | None):
    probs = (
        Prob.query.options(subqueryload(Prob.tags), joinedload(Prob.source))
        .order_by(Prob.probno.asc())
        .all()
    )
    return {
        "data": {
            "probs": [prob.to_list_item() for prob in probs if prob.viewable_for(user)]
        }
    }


@probs_bp.post("/collections/search-content")
@optional_login
def probs_search_content(user: User | None):
    data = request.get_json(silent=True) or {}
    statement = (data.get("statement") or "").strip()
    if not statement:
        return {"data": {"probNos": []}}

    probs = (
        Prob.query.options(joinedload(Prob.source))
        .filter(Prob.statement.like(f"%{statement}%"))
        .order_by(Prob.probno.asc())
        .all()
    )
    return {
        "data": {
            "probNos": [prob.probno for prob in probs if prob.viewable_for(user)]
        }
    }


@probs_bp.get("/collections/<probno>")
@optional_login
def probs_get(user: User | None, probno: str):
    prob = Prob.get(probno)
    if prob is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Problem not found."}, 404
    if not prob.viewable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to the problem."}, 403
    return {"data": prob.to_dict()}


@probs_bp.get("/collections/<probno>/solutions/<int:solno>")
@optional_login
def solutions_get(user: User | None, probno: str, solno: int):
    solution = ProbSolution.get(probno, solno)
    if solution is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Solution not found."}, 404
    if not solution.viewable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to the solution."}, 403
    others = [
        s
        for s in solution.prob.solutions
        if s.solno != solution.solno and s.viewable_for(user)
    ]
    suggested = random.sample(others, min(len(others), 3))
    return {"data": solution.to_dict(suggested=suggested)}
