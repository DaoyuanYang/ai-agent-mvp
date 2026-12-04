"""JWT issuance/verification for session cookies and OAuth state."""

import secrets
import time
import uuid

import jwt

from app.core.config import get_settings

ALGORITHM = "HS256"
COOKIE_NAME = "xq_at"


class TokenError(Exception):
    pass


def create_access_token(user_id: uuid.UUID, role: str, scope_version: int) -> str:
    settings = get_settings()
    now = int(time.time())
    payload = {
        "sub": str(user_id),
        "role": role,
        "sv": scope_version,
        "type": "access",
        "iat": now,
        "exp": now + settings.jwt_ttl_hours * 3600,
        "jti": secrets.token_hex(8),
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def create_state_token() -> str:
    settings = get_settings()
    now = int(time.time())
    payload = {
        "type": "oauth_state",
        "nonce": secrets.token_urlsafe(24),
        "iat": now,
        "exp": now + 600,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=ALGORITHM)


def decode_token(token: str, expected_type: str = "access") -> dict:
    settings = get_settings()
    try:
        payload = jwt.decode(token, settings.jwt_secret, algorithms=[ALGORITHM])
    except jwt.InvalidTokenError as exc:
        raise TokenError(str(exc)) from exc
    if payload.get("type") != expected_type:
        raise TokenError("wrong token type")
    return payload
