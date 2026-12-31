"""DeriveSci-Backend/blueprints/auth.py
Copyright (c) 2026 Louis Liu  All rights reserved.
Copyright (c) 2026 Zatursure  All rights reserved.

用于用户登录态管理的若干路由。
"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from models import User

from flask import Blueprint, redirect, request, jsonify
from flask_jwt_extended import (
    get_jwt,
    jwt_required,
    set_refresh_cookies,
    unset_jwt_cookies,
)

from blueprints.users import home_payload
from models import User
from services.image_bind import OWNER_USER, bind_content_images
from utils import (
    create_tokens,
    blacklist_access_token,
    validate_refresh_token,
    revoke_refresh_token,
    rotate_refresh_token,
    login_required,
)

auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


@auth_bp.post("/login")
def auth_login():
    data = request.json
    username = data.get("userName")
    password = data.get("password")

    if not username or not password:
        return {"code": "INVALID_INPUT", "msg": "Empty user name or password."}, 400

    user = User.get_by(username, "name")
    if not user or not user.verify_password(password):
        return {
            "code": "INVALID_CREDENTIALS",
            "msg": "Incorrect user name or password.",
        }, 401

    access_token, refresh_token = create_tokens(user)
    response = jsonify(
        {
            "msg": "Login successfully.",
            "data": {
                "token": access_token,
                "user": user.to_dict(),
            },
        }
    )
    set_refresh_cookies(response, refresh_token)
    return response


@auth_bp.post("/register")
def auth_register():
    data = request.form
    username = data.get("userName")
    gender = data.get("gender")
    password = data.get("password")
    avatar = request.files.get("avatar")

    if not username or not password:
        return {"code": "INVALID_INPUT", "msg": "Empty user name or password."}, 400

    try:
        gender = int(gender) if gender else 0
    except (ValueError, TypeError):
        return {"code": "INVALID_INPUT", "msg": "Invalid gender."}, 400

    status, user = User.register(username, gender, password, avatar)
    if not status:
        return {"code": "REGISTRATION_FAILED", "msg": str(user)}, 400

    access_token, refresh_token = create_tokens(user)
    response = jsonify(
        {
            "msg": "Register successfully.",
            "data": {
                "token": access_token,
                "user": user.to_dict(),
            },
        }
    )
    set_refresh_cookies(response, refresh_token)
    return response


@auth_bp.post("/refresh")
@jwt_required(refresh=True, locations=["cookies"])
def auth_refresh():
    refresh_token = request.cookies.get("refresh_token")
    if not refresh_token:
        return {
            "code": "REFRESH_TOKEN_NOT_FOUND",
            "msg": "Refresh token not found.",
        }, 401
    if not validate_refresh_token(refresh_token):
        return {"code": "REFRESH_TOKEN_INVALID", "msg": "Invalid refresh token."}, 401
    new_access_token, new_refresh_token = rotate_refresh_token(refresh_token)
    response = jsonify({"data": {"token": new_access_token}})
    set_refresh_cookies(response, new_refresh_token)
    return response


@auth_bp.post("/logout")
@jwt_required()
def auth_logout():
    blacklist_access_token(get_jwt())
    revoke_refresh_token(request.cookies.get("refresh_token"))
    response = jsonify({"msg": "Logout successfully."})
    unset_jwt_cookies(response)
    return response


@auth_bp.post("/unregister")
@login_required
def auth_unregister(user: User):
    data = request.json or {}
    password = data.get("password")
    if not password:
        return {"code": "INVALID_INPUT", "msg": "Empty password."}, 400
    if not user.verify_password(password):
        return {
            "code": "INVALID_CREDENTIALS",
            "msg": "Incorrect password.",
        }, 401

    try:
        blacklist_access_token(get_jwt())
        revoke_refresh_token(request.cookies.get("refresh_token"))
        user.unregister()
        response = jsonify({"msg": "Unregister successfully."})
        unset_jwt_cookies(response)
        return response
    except Exception as err:
        return {"code": "UNREGISTER_FAILED", "msg": str(err)}, 500


@auth_bp.get("/me")
@login_required
def auth_me(user: User):
    return {"data": user.to_dict()}


@auth_bp.put("/profile")
@login_required
def auth_edit_profile(user: User):
    """更新当前用户资料。头像用 multipart 字段 avatar。"""
    if request.form:
        data = request.form
    else:
        data = request.get_json(silent=True) or {}

    name = str(data.get("userName") or "").strip()
    if not name:
        return {"code": "INVALID_INPUT", "msg": "Empty user name."}, 400

    gender = data.get("gender")
    introduction = data.get("introduction")
    if introduction is None:
        introduction = user.introduction or ""
    else:
        introduction = str(introduction)

    password = str(data.get("password") or "")
    confirmation = str(
        data.get("passwordConfirmation") or data.get("confirmPassword") or ""
    )
    current_password = str(data.get("currentPassword") or "")
    if password or confirmation:
        if not current_password:
            return {"code": "INVALID_INPUT", "msg": "Current password is required."}, 400
        if not user.verify_password(current_password):
            return {"code": "INVALID_CREDENTIALS", "msg": "Incorrect password."}, 401
        if password != confirmation:
            return {"code": "INVALID_INPUT", "msg": "Password confirmation failed."}, 400

    error = user.edit_profile(
        name,
        password,
        confirmation,
        request.files.get("avatar"),
        gender,
        introduction,
    )
    if error == "User name has been used.":
        return {"code": "UPDATE_FAILED", "msg": error}, 400
    if error:
        return {"code": "INVALID_INPUT", "msg": error}, 400

    draft_session_id = data.get("draftSessionId") or data.get("draft_session_id")
    ok, bind_err = bind_content_images(
        owner_type=OWNER_USER,
        owner_id=str(user.uid),
        markdown=user.introduction or "",
        draft_session_id=draft_session_id,
        user=user,
    )
    if not ok:
        return {"code": "IMAGE_BIND_FAILED", "msg": str(bind_err)}, 400
    return {"data": {"user": user.to_dict()}}


@auth_bp.get("/home")
@login_required
def auth_home(user: User):
    """当前用户主页。可见性与 GET /api/users/<uid> 相同，访问者即本人。"""
    return {"data": home_payload(user, user)}


@auth_bp.get("/avatar/<int:uid>")
def avatar(uid: int):
    """兼容旧链接：重定向到 image_storage 中的头像资产。"""
    user = User.get_by(uid)
    if user is None or user.avatar_asset is None:
        return "", 404
    return redirect(user.avatar_asset.url)
