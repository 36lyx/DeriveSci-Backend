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

import json

from anschecker import serialize_check_result
from models import Prob, ProbSolution, Submission, Tag, clear_comments, db
from services.image_bind import (
    OWNER_PROBLEM,
    OWNER_SOLUTION,
    bind_content_images,
    delete_for_owner,
)
from utils import login_required, optional_login

probs_bp = Blueprint("probs", __name__, url_prefix="/api/probs")


def _answer_field_labels(prob: Prob) -> list[str]:
    answers = prob.get_answer()
    labels: list[str] = []
    for index, item in enumerate(answers):
        label = None
        if isinstance(item, dict):
            raw = item.get("label")
            if raw is None or raw == "":
                raw = item.get("tag")
            if isinstance(raw, str):
                label = raw.strip() or None
        if not label:
            label = "提交答案" if len(answers) == 1 else f"小题 {index + 1} 的答案"
        labels.append(label)
    return labels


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


@probs_bp.post("/collections/")
@login_required
def probs_create(user: User):
    data = request.get_json(silent=True) or {}
    probno = (data.get("probNo") or "").strip()
    title = (data.get("title") or "").strip()
    statement = data.get("statement")
    if statement is not None:
        statement = str(statement)
    tags = data.get("tags") or []
    if not isinstance(tags, list):
        return {"code": "INVALID_INPUT", "msg": "tags must be a list."}, 400
    tags = [str(tag).strip() for tag in tags if str(tag).strip()]

    is_official = False
    if user.isadmin:
        raw_official = data.get("isOfficial")
        is_official = True if raw_official is None else bool(raw_official)

    update_answer = "answer" in data
    answer = data.get("answer") if update_answer else None

    kwargs = {
        "probno": probno,
        "probtitle": title,
        "statement": statement,
        "source": user,
        "review_status": 1 if user.isadmin else -1,
        "isofficial": is_official,
        "tags": tags,
    }
    if update_answer:
        kwargs["answer"] = answer

    status, result = Prob.create(**kwargs)
    if not status:
        return {"code": "CREATE_FAILED", "msg": str(result)}, 400

    draft_session_id = data.get("draftSessionId") or data.get("draft_session_id")
    ok, bind_err = bind_content_images(
        owner_type=OWNER_PROBLEM,
        owner_id=result.probno,
        markdown=result.statement,
        draft_session_id=draft_session_id,
        user=user,
    )
    if not ok:
        return {"code": "IMAGE_BIND_FAILED", "msg": str(bind_err)}, 400

    return {"data": result.to_dict(user)}


@probs_bp.get("/tags/")
@optional_login
def probs_tags_list(user: User | None):
    tags = Tag.query.order_by(Tag.tagtitle.asc()).all()
    return {"data": {"tags": [tag.to_ref() for tag in tags]}}


@probs_bp.get("/tags/<int:tag_id>")
@optional_login
def probs_tag_detail(user: User | None, tag_id: int):
    tag = (
        Tag.query.options(
            subqueryload(Tag.parents),
            subqueryload(Tag.children),
            subqueryload(Tag.probs).subqueryload(Prob.tags),
            subqueryload(Tag.probs).joinedload(Prob.source),
        )
        .filter_by(id=tag_id)
        .first()
    )
    if tag is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Tag not found."}, 404

    probs = sorted(
        (prob for prob in tag.probs if prob.viewable_for(user)),
        key=lambda item: item.probno or "",
    )
    return {
        "data": {
            "tag": tag.to_dict(),
            "probs": [prob.to_list_item() for prob in probs],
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
    return {"data": prob.to_dict(user)}


@probs_bp.put("/collections/<probno>")
@login_required
def probs_edit(user: User, probno: str):
    prob = Prob.get(probno)
    if prob is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Problem not found."}, 404
    if not prob.editable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to edit the problem."}, 403

    data = request.get_json(silent=True) or {}
    title = data.get("title")
    statement = data.get("statement")
    tags = data.get("tags")
    if tags is not None and not isinstance(tags, list):
        return {"code": "INVALID_INPUT", "msg": "tags must be a list."}, 400
    if tags is not None:
        tags = [str(tag).strip() for tag in tags if str(tag).strip()]

    update_answer = "answer" in data
    answer = data.get("answer") if update_answer else None

    status, result = prob.edit(
        None if title is None else str(title).strip(),
        tags,
        statement,
        answer,
        update_answer=update_answer,
    )
    if not status:
        return {"code": "EDIT_FAILED", "msg": str(result)}, 400

    draft_session_id = data.get("draftSessionId") or data.get("draft_session_id")
    # Re-sync image bindings whenever statement or a draft session is present.
    if statement is not None or draft_session_id:
        ok, bind_err = bind_content_images(
            owner_type=OWNER_PROBLEM,
            owner_id=result.probno,
            markdown=result.statement,
            draft_session_id=draft_session_id,
            user=user,
        )
        if not ok:
            return {"code": "IMAGE_BIND_FAILED", "msg": str(bind_err)}, 400

    return {"data": result.to_dict(user)}


@probs_bp.delete("/collections/<probno>")
@login_required
def probs_delete(user: User, probno: str):
    prob = Prob.get(probno)
    if prob is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Problem not found."}, 404
    if not prob.editable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to delete the problem."}, 403

    data = request.get_json(silent=True) or {}
    confirm_probno = str(data.get("probNo") or data.get("probno") or "").strip()
    if not confirm_probno:
        return {"code": "INVALID_INPUT", "msg": "Empty problem number."}, 400
    if confirm_probno != prob.probno:
        return {
            "code": "INVALID_INPUT",
            "msg": "Problem number confirmation mismatch.",
        }, 400

    delete_for_owner(OWNER_PROBLEM, prob.probno, commit=False)

    for solution in list(prob.solutions):
        sol_ident = solution.get_post_ident()
        delete_for_owner(OWNER_SOLUTION, sol_ident, commit=False)
        # Comments on the solution: assets bound to comment ids.
        for comment in solution.get_toplevel_comments():
            for reply in comment.get_all_replies():
                delete_for_owner("comment", str(reply.cmtid), commit=False)
            delete_for_owner("comment", str(comment.cmtid), commit=False)

    for comment in prob.get_toplevel_comments():
        for reply in comment.get_all_replies():
            delete_for_owner("comment", str(reply.cmtid), commit=False)
        delete_for_owner("comment", str(comment.cmtid), commit=False)

    prob.tags.clear()
    clear_comments(prob)
    db.session.delete(prob)
    db.session.commit()
    return {"msg": "Problem deleted."}


@probs_bp.post("/collections/<probno>/set-official")
@login_required
def probs_set_official(user: User, probno: str):
    if not user.isadmin:
        return {"code": "NO_ACCESS", "msg": "Admin required."}, 403

    prob = Prob.get(probno)
    if prob is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Problem not found."}, 404

    data = request.get_json(silent=True) or {}
    if "isOfficial" in data:
        prob.isofficial = bool(data.get("isOfficial"))
    else:
        # Toggle when the target value is omitted, matching the legacy API.
        prob.isofficial = not bool(prob.isofficial)
    db.session.commit()
    return {"data": {"isOfficial": bool(prob.isofficial)}}


@probs_bp.post("/collections/<probno>/submit")
@login_required
def probs_submit(user: User, probno: str):
    """提交题目答案：判题、落库，返回解析结果与测试点状态。"""
    prob = Prob.get(probno)
    if prob is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Problem not found."}, 404
    if not prob.viewable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to the problem."}, 403

    data = request.get_json(silent=True) or {}
    if "answer" not in data:
        return {"code": "INVALID_INPUT", "msg": "Missing answer."}, 400

    answer = data.get("answer")
    if answer is None:
        return {"code": "INVALID_INPUT", "msg": "Empty answer."}, 400
    if isinstance(answer, list):
        if not all(isinstance(item, (str, int, float)) or item is None for item in answer):
            return {
                "code": "INVALID_INPUT",
                "msg": "answer list items must be strings.",
            }, 400
        answer = ["" if item is None else str(item) for item in answer]
    elif isinstance(answer, (str, int, float)):
        answer = str(answer)
    else:
        return {
            "code": "INVALID_INPUT",
            "msg": "answer must be a string or a list of strings.",
        }, 400

    if not prob.get_answer():
        return {
            "code": "NO_ANSWER",
            "msg": "Problem has no standard answer configured.",
        }, 400

    answer_eval, testpoints, submission = prob.add_submission(user, answer)
    payload = serialize_check_result(answer_eval, testpoints)
    payload["submitId"] = submission.submitid
    payload["probNo"] = prob.probno
    payload["answerFields"] = _answer_field_labels(prob)
    payload["submitter"] = user.to_dict()
    if isinstance(answer, list):
        payload["rawAnswers"] = answer
    else:
        payload["rawAnswers"] = [answer]
    return {"data": payload}


def _submission_payload(submission: Submission, user: User):
    if not submission.viewable_for(user):
        return None, ({"code": "NO_ACCESS", "msg": "No access to the submission."}, 403)

    prob = submission.prob
    if prob is None:
        return None, ({"code": "PAGE_NOT_FOUND", "msg": "Problem not found."}, 404)

    stored = submission.answer or ""
    try:
        parsed_raw = json.loads(stored)
    except json.JSONDecodeError:
        parsed_raw = stored
    if isinstance(parsed_raw, list):
        answer = ["" if item is None else str(item) for item in parsed_raw]
    else:
        answer = str(parsed_raw)

    answer_eval, testpoints = prob.check_answers(answer)
    if answer_eval is None and not testpoints:
        return None, (
            {"code": "NO_ANSWER", "msg": "Problem has no standard answer configured."},
            400,
        )

    payload = serialize_check_result(answer_eval, testpoints)
    payload["submitId"] = submission.submitid
    payload["probNo"] = prob.probno
    payload["isPassed"] = bool(submission.ispassed)
    payload["score"] = int(submission.score or 0)
    payload["answerFields"] = _answer_field_labels(prob)
    payload["submitter"] = submission.user.to_dict() if submission.user else None
    if isinstance(answer, list):
        payload["rawAnswers"] = answer
    else:
        payload["rawAnswers"] = [answer]
    return payload, None


@probs_bp.get("/submissions/<int:submit_id>")
@login_required
def submission_get(user: User, submit_id: int):
    submission = db.session.get(Submission, submit_id)
    if submission is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Submission not found."}, 404
    payload, error = _submission_payload(submission, user)
    if error:
        return error
    return {"data": payload}


@probs_bp.post("/collections/<probno>/solutions/")
@login_required
def solutions_create(user: User, probno: str):
    prob = Prob.get(probno)
    if prob is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Problem not found."}, 404
    if not prob.viewable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to the problem."}, 403

    data = request.get_json(silent=True) or {}
    title = (data.get("title") or "").strip()
    content = data.get("content")
    if content is not None:
        content = str(content)

    status, result = ProbSolution.create(user, prob.probno, title, content)
    if not status:
        return {"code": "CREATE_FAILED", "msg": str(result)}, 400

    draft_session_id = data.get("draftSessionId") or data.get("draft_session_id")
    ok, bind_err = bind_content_images(
        owner_type=OWNER_SOLUTION,
        owner_id=result.get_post_ident(),
        markdown=result.content,
        draft_session_id=draft_session_id,
        user=user,
    )
    if not ok:
        return {"code": "IMAGE_BIND_FAILED", "msg": str(bind_err)}, 400

    return {"data": result.to_dict()}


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


@probs_bp.put("/collections/<probno>/solutions/<int:solno>")
@login_required
def solutions_edit(user: User, probno: str, solno: int):
    solution = ProbSolution.get(probno, solno)
    if solution is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Solution not found."}, 404
    if not solution.editable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to edit the solution."}, 403

    data = request.get_json(silent=True) or {}
    title = data.get("title")
    content = data.get("content")
    if title is not None:
        title = str(title).strip()
    if content is not None:
        content = str(content)

    status, result = solution.edit(title, content)
    if not status:
        return {"code": "EDIT_FAILED", "msg": str(result)}, 400

    draft_session_id = data.get("draftSessionId") or data.get("draft_session_id")
    if content is not None or draft_session_id:
        ok, bind_err = bind_content_images(
            owner_type=OWNER_SOLUTION,
            owner_id=result.get_post_ident(),
            markdown=result.content,
            draft_session_id=draft_session_id,
            user=user,
        )
        if not ok:
            return {"code": "IMAGE_BIND_FAILED", "msg": str(bind_err)}, 400

    return {"data": result.to_dict()}


@probs_bp.delete("/collections/<probno>/solutions/<int:solno>")
@login_required
def solutions_delete(user: User, probno: str, solno: int):
    solution = ProbSolution.get(probno, solno)
    if solution is None:
        return {"code": "PAGE_NOT_FOUND", "msg": "Solution not found."}, 404
    if not solution.editable_for(user):
        return {"code": "NO_ACCESS", "msg": "No access to delete the solution."}, 403

    data = request.get_json(silent=True) or {}
    confirm_title = str(data.get("title") or "").strip()
    if not confirm_title:
        return {"code": "INVALID_INPUT", "msg": "Empty solution title."}, 400
    if confirm_title != solution.title:
        return {
            "code": "INVALID_INPUT",
            "msg": "Solution title confirmation mismatch.",
        }, 400

    sol_ident = solution.get_post_ident()
    delete_for_owner(OWNER_SOLUTION, sol_ident, commit=False)
    for comment in solution.get_toplevel_comments():
        for reply in comment.get_all_replies():
            delete_for_owner("comment", str(reply.cmtid), commit=False)
        delete_for_owner("comment", str(comment.cmtid), commit=False)

    clear_comments(solution)
    db.session.delete(solution)
    db.session.commit()
    return {"msg": "Solution deleted."}
