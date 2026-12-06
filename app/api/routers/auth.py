"""Authentication routes: Feishu OAuth, dev fallback, session, profile."""

import uuid

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.deps import get_current_user
from app.auth.feishu import FeishuError, FeishuOAuth
from app.core.config import get_settings
from app.core.security import (
    COOKIE_NAME,
    TokenError,
    create_access_token,
    create_state_token,
    decode_token,
)
from app.db.models.agent import User
from app.db.models.biz import Customer
from app.db.session import get_db
from app.services.audit import write_audit
from app.services.masking import build_masker
from app.services.scope import visible_customer_ids
from app.services.users import upsert_user

log = structlog.get_logger(__name__)
router = APIRouter(prefix="/auth", tags=["auth"])
me_router = APIRouter(tags=["auth"])

ALLOWED_ROLES = {"admin", "manager", "member"}


class DevLoginIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    open_id: str | None = Field(default=None, max_length=128)
    role: str = "admin"


def _set_session_cookie(response: Response, token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=settings.jwt_ttl_hours * 3600,
        httponly=True,
        secure=settings.cookie_secure,
        samesite="lax",
        path="/",
    )


def _user_payload(user: User) -> dict:
    return {
        "id": str(user.id),
        "name": user.name,
        "email": user.email,
        "avatar_url": user.avatar_url,
        "role": user.role,
    }


@router.get("/feishu/login")
async def feishu_login() -> Response:
    oauth = FeishuOAuth()
    if not oauth.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "feishu oauth not configured")
    state = create_state_token()
    return RedirectResponse(oauth.authorize_url(state), status_code=302)


@router.get("/feishu/callback")
async def feishu_callback(
    code: str, state: str, request: Request, db: AsyncSession = Depends(get_db)
) -> Response:
    oauth = FeishuOAuth()
    if not oauth.configured:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "feishu oauth not configured")
    try:
        decode_token(state, expected_type="oauth_state")
    except TokenError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid oauth state") from exc

    try:
        access_token = await oauth.exchange_code(code)
        feishu_user = await oauth.get_user(access_token)
    except FeishuError as exc:
        log.warning("feishu_oauth_failed", error=str(exc))
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "feishu oauth failed") from exc

    user = await upsert_user(
        db,
        feishu_open_id=feishu_user.open_id,
        name=feishu_user.name,
        email=feishu_user.email,
        avatar_url=feishu_user.avatar_url,
        union_id=feishu_user.union_id,
    )
    await write_audit(db, actor_id=user.id, action="login", detail={"method": "feishu"}, request=request)
    await db.commit()

    response = RedirectResponse(get_settings().post_login_redirect, status_code=302)
    _set_session_cookie(response, create_access_token(user.id, user.role, user.scope_version))
    return response


@router.post("/dev-login")
async def dev_login(
    body: DevLoginIn, request: Request, db: AsyncSession = Depends(get_db)
) -> JSONResponse:
    """Local-only login for development. Disabled outside dev/test."""
    settings = get_settings()
    if settings.app_env == "production":
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if body.role not in ALLOWED_ROLES:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "invalid role")
    open_id = body.open_id or f"dev:{body.name}"
    user = await upsert_user(
        db,
        feishu_open_id=open_id,
        name=body.name,
        default_role=body.role,
    )
    # Explicitly apply the requested role for local testing.
    if user.role != body.role:
        user.role = body.role
    await write_audit(db, actor_id=user.id, action="login", detail={"method": "dev"}, request=request)
    await db.commit()
    await db.refresh(user)

    response = JSONResponse(_user_payload(user))
    _set_session_cookie(response, create_access_token(user.id, user.role, user.scope_version))
    return response


@router.post("/logout")
async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_db)) -> dict:
    token = request.cookies.get(COOKIE_NAME)
    if token:
        try:
            payload = decode_token(token)
            await write_audit(
                db,
                actor_id=uuid.UUID(payload["sub"]),
                action="logout",
                request=request,
            )
            await db.commit()
        except (TokenError, ValueError):
            pass
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@me_router.get("/me")
async def me(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    scope = await visible_customer_ids(db, user)
    if scope is None:
        total = (await db.execute(select(func.count()).select_from(Customer))).scalar_one()
        scope_info = {"all": True, "customer_count": int(total)}
    else:
        scope_info = {"all": False, "customer_count": len(scope)}
    return {"user": _user_payload(user), "scope": scope_info}


@me_router.get("/me/customers")
async def my_customers(
    user: User = Depends(get_current_user), db: AsyncSession = Depends(get_db)
) -> dict:
    scope = await visible_customer_ids(db, user)
    stmt = select(Customer.id, Customer.customer_name).order_by(Customer.customer_name).limit(500)
    if scope is not None:
        stmt = stmt.where(Customer.id.in_(scope))
    rows = (await db.execute(stmt)).all()
    masker = await build_masker(db, scope)
    return {
        "customers": [
            {"id": str(r.id), "name": masker.mask_text(r.customer_name)} for r in rows
        ]
    }
