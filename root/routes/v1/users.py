"""The current user's own profile and preferences, plus helpers the other user
route modules share."""

import json

from fastapi import APIRouter, Form, HTTPException, status
from sqlalchemy import Text, cast, func, update
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, joinedload

from root.dependencies import RootDB
from root.schemas.users import (
    AccentRequest,
    ResourceViewRequest,
    RunNotificationRequest,
    TableColumnsRequest,
    UserDetailResponse,
)
from root.services.user_rename import rename_user
from shared.models.User import User
from shared.observability.logging import get_logger
from shared.security.auth import CurrentUser

logger = get_logger(__name__)
router = APIRouter(prefix="/api/v1/users", tags=["users"])


# Resource tables whose column selection may be persisted. An allowlist, not a
# free-form key: the preference blob is written straight from request input, so
# without it a crafted client could grow the JSON with arbitrary keys.
TABLE_COLUMN_RESOURCES = frozenset(
    {
        "hosts",
        "runs",
        "plays",
        "projects",
        "inventories",
        "credentials",
        "users",
        "roles",
        "invitations",
        "connected-networks",
    }
)


# Dependencies


def _user_payload(user: User) -> dict:
    """Serialise a user for the `{"data": ...}` responses on this router."""
    return {
        "id": user.id,
        "name": user.name,
        "email": user.email,
        "namespaces": [ns.name for ns in user.namespaces],
        "has_local_password": user.has_local_password,
        "ui_preferences": user.ui_preferences or {},
    }


@router.get("/me", response_model=UserDetailResponse)
def get_current_user_info(user: CurrentUser):
    """Get current authenticated user."""
    return {"data": _user_payload(user)}


@router.patch("/me", response_model=UserDetailResponse)
def update_current_user_profile(
    user: CurrentUser,
    db: RootDB,
    name: str | None = Form(None),
):
    """Update the authenticated user's mutable profile fields."""
    if name is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No fields provided to update",
        )

    name = name.strip()
    if len(name) < 2 or len(name) > 64:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Name must be between 2 and 64 characters",
        )

    db_user = db.query(User).options(joinedload(User.namespaces)).filter_by(id=user.id).first()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    rename_user(db, db_user, name)
    db.refresh(db_user)
    return {"data": _user_payload(db_user)}


@router.put(
    "/me/preferences/table-columns/{entity_group}",
    response_model=UserDetailResponse,
)
def set_table_columns_preference(
    entity_group: str,
    payload: TableColumnsRequest,
    user: CurrentUser,
    db: RootDB,
):
    """Persist which table columns the user wants displayed for one resource."""
    if entity_group not in TABLE_COLUMN_RESOURCES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unknown resource",
        )

    db_user = db.query(User).options(joinedload(User.namespaces)).filter_by(id=user.id).first()
    if not db_user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    # Reassigned rather than mutated in place: a plain JSON column is not
    # tracked for in-place mutation, so a nested dict edit would never flush.
    preferences = dict(db_user.ui_preferences or {})
    table_columns = dict(preferences.get("tableColumns") or {})
    table_columns[entity_group] = payload.columns
    preferences["tableColumns"] = table_columns
    db_user.ui_preferences = preferences

    try:
        db.commit()
        db.refresh(db_user)
    except Exception as e:
        db.rollback()
        logger.error(
            "user.table_columns_save_failed", user_id=user.id, resource=entity_group, error=str(e)
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save column preferences",
        ) from e

    return {"data": _user_payload(db_user)}


def _merge_preference(db: Session, key: str, value: str):
    """SQL expression setting one top-level ui_preferences key in place.

    Evaluated by the database inside the UPDATE, so concurrent writes of other
    keys (e.g. tableColumns) are never lost to a read-modify-write race.
    """
    if db.get_bind().dialect.name == "postgresql":
        # jsonb_build_object takes VARIADIC "any": untyped bind parameters fail
        # ("could not determine data type"), hence the casts.
        return User.ui_preferences.op("||")(
            func.jsonb_build_object(cast(key, Text), cast(value, Text))
        )
    return func.json_set(User.ui_preferences, f"$.{key}", value)


def _merge_json_preference(db: Session, key: str, value: list | dict):
    """``_merge_preference`` for a JSON value (list or object), same atomic update."""
    encoded = json.dumps(value)
    if db.get_bind().dialect.name == "postgresql":
        return User.ui_preferences.op("||")(
            func.jsonb_build_object(cast(key, Text), cast(encoded, JSONB))
        )
    return func.json_set(User.ui_preferences, f"$.{key}", func.json(encoded))


@router.put("/me/preferences/accent", response_model=UserDetailResponse)
def set_accent_preference(payload: AccentRequest, user: CurrentUser, db: RootDB):
    """Persist the user's accent colour theme (customer app, Appearance)."""
    try:
        updated_id = db.execute(
            update(User)
            .where(User.id == user.id)
            .values(ui_preferences=_merge_preference(db, "accentTheme", payload.accent))
            .returning(User.id)
        ).scalar_one_or_none()
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(
            "user.accent_save_failed", user_id=user.id, accent=payload.accent, error=str(e)
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save accent preference",
        ) from e
    if updated_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    db_user = db.query(User).options(joinedload(User.namespaces)).filter_by(id=user.id).one()
    logger.info("user.accent_saved", user_id=user.id, accent=payload.accent)
    return {"data": _user_payload(db_user)}


@router.put("/me/preferences/resource-view", response_model=UserDetailResponse)
def set_resource_view_preference(payload: ResourceViewRequest, user: CurrentUser, db: RootDB):
    """Persist the view resources open in: form or visual (customer app, account)."""
    try:
        updated_id = db.execute(
            update(User)
            .where(User.id == user.id)
            .values(ui_preferences=_merge_preference(db, "resourceView", payload.view))
            .returning(User.id)
        ).scalar_one_or_none()
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error(
            "user.resource_view_save_failed", user_id=user.id, view=payload.view, error=str(e)
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save resource view preference",
        ) from e
    if updated_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    db_user = db.query(User).options(joinedload(User.namespaces)).filter_by(id=user.id).one()
    logger.info("user.resource_view_saved", user_id=user.id, view=payload.view)
    return {"data": _user_payload(db_user)}


@router.put("/me/preferences/notifications", response_model=UserDetailResponse)
def set_notification_preference(payload: RunNotificationRequest, user: CurrentUser, db: RootDB):
    """Which outcomes of the runs this user starts get emailed to them."""
    outcomes = sorted(set(payload.run_outcomes))
    try:
        updated_id = db.execute(
            update(User)
            .where(User.id == user.id)
            .values(ui_preferences=_merge_json_preference(db, "notifyMyRuns", outcomes))
            .returning(User.id)
        ).scalar_one_or_none()
        db.commit()
    except Exception as e:
        db.rollback()
        logger.error("user.notification_preference_save_failed", user_id=user.id, error=str(e))
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to save notification preferences",
        ) from e
    if updated_id is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    db_user = db.query(User).options(joinedload(User.namespaces)).filter_by(id=user.id).one()
    logger.info("user.notification_preference_saved", user_id=user.id, outcomes=outcomes)
    return {"data": _user_payload(db_user)}
