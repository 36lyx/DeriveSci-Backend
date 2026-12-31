"""Markdown image reference extraction and draft commit / owner sync."""

from __future__ import annotations

import re
import uuid

from models import ImageAsset, ImageDraftSession, db
from services import image_storage

# Absolute asset URLs embedded in markdown: /api/images/<uuid>
_IMAGE_URL_RE = re.compile(
    r"/api/images/"
    r"([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})"
    r"(?:/|\b|\"|'|\))"
)

OWNER_PROBLEM = "problem"
OWNER_SOLUTION = "solution"
OWNER_ARTICLE = "article"
OWNER_COMMENT = "comment"
OWNER_MESSAGE = "message"
OWNER_USER = "user"
OWNER_AVATAR = "avatar"

VALID_OWNER_TYPES = frozenset(
    {
        OWNER_PROBLEM,
        OWNER_SOLUTION,
        OWNER_ARTICLE,
        OWNER_COMMENT,
        OWNER_MESSAGE,
        OWNER_USER,
        OWNER_AVATAR,
    }
)


def extract_image_ids(markdown: str | None) -> list[str]:
    if not markdown:
        return []
    seen: set[str] = set()
    ordered: list[str] = []
    for match in _IMAGE_URL_RE.finditer(markdown):
        image_id = match.group(1).lower()
        if image_id not in seen:
            seen.add(image_id)
            ordered.append(image_id)
    return ordered


def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(str(value))
        return True
    except (TypeError, ValueError):
        return False


def delete_asset(asset: ImageAsset, *, commit: bool = False) -> None:
    key = asset.storage_key
    db.session.delete(asset)
    if commit:
        db.session.commit()
    if key:
        image_storage.delete(key)


def delete_for_owner(owner_type: str, owner_id: str, *, commit: bool = True) -> int:
    assets = ImageAsset.for_owner(owner_type, owner_id)
    count = 0
    for asset in assets:
        delete_asset(asset, commit=False)
        count += 1
    if commit:
        db.session.commit()
    return count


def abandon_draft(session: ImageDraftSession, *, commit: bool = True) -> int:
    """Delete all still-pending assets in a draft session, then the session row."""
    deleted = 0
    for asset in list(session.assets):
        if asset.is_pending:
            delete_asset(asset, commit=False)
            deleted += 1
        else:
            # Detach already-bound assets so session delete cannot touch them.
            asset.draft_session_id = None
    db.session.delete(session)
    if commit:
        db.session.commit()
    return deleted


def commit_draft_to_owner(
    session: ImageDraftSession,
    owner_type: str,
    owner_id: str,
    markdown: str | None,
    *,
    uploader_uid: int | None = None,
    sync_unreferenced: bool = True,
    commit: bool = True,
) -> tuple[bool, str | None]:
    """
    Bind images referenced in markdown (and belonging to this draft or already
    on this owner) to (owner_type, owner_id). Optionally remove previously
    bound images that are no longer referenced.
    """
    if owner_type not in VALID_OWNER_TYPES:
        return False, "Invalid owner type."
    owner_id = str(owner_id).strip()
    if not owner_id:
        return False, "Empty owner id."

    referenced = extract_image_ids(markdown)
    referenced_set = set(referenced)

    # Validate each referenced asset.
    for image_id in referenced:
        asset = ImageAsset.get(image_id)
        if asset is None:
            return False, f"Image not found: {image_id}"
        if uploader_uid is not None and asset.uploader_uid not in (None, uploader_uid):
            # Allow admin paths to skip by passing uploader_uid=None
            if asset.owner_type != owner_type or asset.owner_id != owner_id:
                if asset.draft_session_id != session.id:
                    return False, f"No access to image: {image_id}"
        if asset.is_pending:
            if asset.draft_session_id != session.id:
                return False, f"Image belongs to another draft: {image_id}"
        elif asset.owner_type != owner_type or asset.owner_id != owner_id:
            return False, f"Image already bound elsewhere: {image_id}"

    # Bind referenced pending assets from this session.
    for asset in session.assets:
        if asset.id in referenced_set and asset.is_pending:
            asset.bind(owner_type, owner_id)

    # Also re-affirm already-bound referenced assets (no-op bind).
    for image_id in referenced:
        asset = ImageAsset.get(image_id)
        if asset and asset.is_pending and asset.draft_session_id == session.id:
            asset.bind(owner_type, owner_id)

    if sync_unreferenced:
        # Drop pending assets in this session that were never referenced.
        for asset in list(session.assets):
            if asset.is_pending and asset.id not in referenced_set:
                delete_asset(asset, commit=False)

        # Drop previously bound assets for this owner that are no longer referenced.
        for asset in ImageAsset.for_owner(owner_type, owner_id):
            if asset.id not in referenced_set:
                delete_asset(asset, commit=False)

    # Session row can go away once nothing pending remains under it.
    remaining_pending = [a for a in session.assets if a.is_pending]
    if not remaining_pending:
        db.session.delete(session)

    if commit:
        db.session.commit()
    return True, None


def bind_content_images(
    *,
    owner_type: str,
    owner_id: str,
    markdown: str | None,
    draft_session_id: str | None,
    user,
    commit: bool = True,
) -> tuple[bool, str | None]:
    """
    High-level helper for content create/update endpoints.
    If draft_session_id is provided, commit that draft; otherwise only sync
    already-bound assets against markdown references.
    """
    if owner_type not in VALID_OWNER_TYPES:
        return False, "Invalid owner type."
    owner_id = str(owner_id).strip()
    if not owner_id:
        return False, "Empty owner id."

    referenced = extract_image_ids(markdown)
    referenced_set = set(referenced)
    session = None

    if draft_session_id:
        if not _is_uuid(draft_session_id):
            return False, "Invalid draft session id."
        session = ImageDraftSession.get(draft_session_id)
        if session is None:
            return False, "Draft session not found."
        if session.uid != user.uid and not getattr(user, "isadmin", False):
            return False, "No access to draft session."
        if session.is_expired:
            abandon_draft(session, commit=commit)
            return False, "Draft session expired."

        ok, err = commit_draft_to_owner(
            session,
            owner_type,
            owner_id,
            markdown,
            uploader_uid=None if user.isadmin else user.uid,
            sync_unreferenced=True,
            commit=False,
        )
        if not ok:
            return False, err
    else:
        # No draft: validate referenced images are already on this owner (or
        # pending owned by this user — reject pending without a session).
        for image_id in referenced:
            asset = ImageAsset.get(image_id)
            if asset is None:
                return False, f"Image not found: {image_id}"
            if asset.is_pending:
                return False, f"Unbound image requires draftSessionId: {image_id}"
            if asset.owner_type != owner_type or asset.owner_id != owner_id:
                return False, f"Image already bound elsewhere: {image_id}"

        for asset in ImageAsset.for_owner(owner_type, owner_id):
            if asset.id not in referenced_set:
                delete_asset(asset, commit=False)

    if commit:
        db.session.commit()
    return True, None


def gc_expired_drafts() -> dict:
    """Delete expired pending assets and empty/expired draft sessions."""
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).replace(tzinfo=None)
    removed_assets = 0
    removed_sessions = 0

    pending = (
        ImageAsset.query.filter(
            ImageAsset.owner_type.is_(None),
            ImageAsset.expires_at.isnot(None),
            ImageAsset.expires_at < now,
        )
        .all()
    )
    for asset in pending:
        delete_asset(asset, commit=False)
        removed_assets += 1

    sessions = ImageDraftSession.query.filter(ImageDraftSession.expires_at < now).all()
    for session in sessions:
        for asset in list(session.assets):
            if asset.is_pending:
                delete_asset(asset, commit=False)
                removed_assets += 1
        db.session.delete(session)
        removed_sessions += 1

    db.session.commit()
    return {"removedAssets": removed_assets, "removedSessions": removed_sessions}
