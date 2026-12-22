"""Validate JWT expiry, account revocation and per-token lock state on every request.

Session-management routes may inspect a locked session; business routes require an
unlocked session. Database state, never browser flags, enforces this boundary.
"""

from __future__ import annotations

import logging
from backend.monitoring.events import emit
import hashlib
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel

from backend.config.settings import get_settings
from backend.shared.exceptions.app_exceptions import (
    InvalidTokenException,
    TokenExpiredException,
)

logger = logging.getLogger(__name__)
settings = get_settings()

# HTTPBearer extracts the token from "Authorization: Bearer <token>" header.
# auto_error=False means we handle missing tokens manually with a clearer message.
bearer_scheme = HTTPBearer(auto_error=False)


class AuthenticatedUser(BaseModel):
    """
    Represents the authenticated user payload extracted from a JWT token.

    Fields:
        user_id       → `sub` claim (UUID string)
        username      → `username` claim (operator display name)
        token_version → `tv` claim (integer; used for session freshness validation)
    """

    user_id: str
    username: str
    session_id: str = ""
    expires_at: int = 0
    locked: bool = False
    token_version: int = 0  # Default 0 for backwards-compat with tokens without `tv`
    role: str = "operator"


async def get_current_session(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
) -> AuthenticatedUser:
    """
    FastAPI dependency that validates a JWT Bearer token.

    Extracts and validates the JWT from the Authorization header.
    Returns an AuthenticatedUser with the token payload (including token_version).
    Raises HTTP 401 if the token is missing, expired, or invalid.

    @param credentials: HTTP Bearer credentials extracted by FastAPI.
    @returns AuthenticatedUser: The authenticated user data from the token.
    @raises HTTPException: 401 if token is missing, expired, or invalid.
    """
    if credentials is None:
        emit("security", "WARNING", __name__, "auth.denied", reason="missing")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required. Please log in.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token = credentials.credentials

    try:
        # Decode and verify the JWT. PyJWT automatically validates the exp claim.
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=["HS256"],
            options={"require": ["sub", "exp"]},
        )

        user_id: str = payload.get("sub")
        username: str = payload.get("username")
        token_version: int = payload.get("tv", 0)

        if not user_id or not username:
            logger.warning("JWT token missing required claims (sub, username).")
            raise InvalidTokenException()

        from backend.config.database import get_database
        user = await get_database()["users"].find_one({"_id": user_id})
        if not user or not user.get("is_active", True) or user.get("token_version", 0) != token_version:
            raise InvalidTokenException()
        session_id = hashlib.sha256(token.encode()).hexdigest()
        session = await get_database()["auth_sessions"].find_one({"_id": session_id})
        if session and session.get("state") == "revoked":
            raise InvalidTokenException()
        return AuthenticatedUser(
            session_id=session_id,
            expires_at=int(payload["exp"]),
            locked=bool(session and session.get("state") == "locked"),
            user_id=user_id,
            username=username,
            token_version=token_version,
            role=user["role"] if user.get("role") in ("admin", "administrator", "billing_owner") else "operator",
        )

    except jwt.ExpiredSignatureError:
        emit("security", "WARNING", __name__, "auth.denied", reason="expired")
        raise TokenExpiredException()

    except jwt.InvalidTokenError:
        emit("security", "WARNING", __name__, "auth.denied", reason="invalid")
        raise InvalidTokenException()


async def get_current_user(
    current_user: Annotated[AuthenticatedUser, Depends(get_current_session)],
) -> AuthenticatedUser:
    if current_user.locked:
        emit("security", "WARNING", __name__, "auth.denied", reason="locked")
        raise HTTPException(status_code=423, detail="Session is locked. Enter your passcode to continue.")
    return current_user
