"""
ShopManager OS — JWT Authentication Guard

Purpose:
    FastAPI dependency that verifies JWT tokens on protected routes.
    Extends standard JWT validation with token_version freshness checking.

Responsibilities:
    - Extract Bearer token from Authorization header.
    - Verify JWT signature and expiry (PyJWT).
    - Decode payload: sub (user_id), username, tv (token_version).
    - Return AuthenticatedUser with all three fields.
    - Raise HTTP 401 on missing/expired/invalid token.

token_version Design:
    - Every JWT includes `tv` (integer) in its payload.
    - When a password is changed or sessions are explicitly invalidated,
      `users.token_version` is incremented in MongoDB.
    - The service layer's validate_session() compares JWT `tv` against the DB value.
    - auth_guard only decodes the JWT; the actual DB-level version check
      is performed by AuthService.validate_session() on the /validate-session endpoint.
    - For other protected routes, the guard passes `token_version` through to the
      controller/service so they can perform freshness checks when needed.

Notes:
    - V1: token_version freshness is checked on /validate-session (session keep-alive).
      Future V2 can enable per-request DB validation at the cost of one DB read per call.
    - Protected routes automatically return 401 if no valid token is provided.
"""

from __future__ import annotations

import logging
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
    token_version: int = 0  # Default 0 for backwards-compat with tokens without `tv`


async def get_current_user(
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
        logger.warning("Request received without Authorization header.")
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
        )

        user_id: str = payload.get("sub")
        username: str = payload.get("username")
        token_version: int = payload.get("tv", 0)

        if not user_id or not username:
            logger.warning("JWT token missing required claims (sub, username).")
            raise InvalidTokenException()

        from backend.config.database import get_database
        user = await get_database()["users"].find_one({"_id": user_id})
        if not user or user.get("token_version", 0) != token_version:
            raise InvalidTokenException()
        return AuthenticatedUser(
            user_id=user_id,
            username=username,
            token_version=token_version,
        )

    except jwt.ExpiredSignatureError:
        logger.info("Expired JWT token received.")
        raise TokenExpiredException()

    except jwt.InvalidTokenError as exc:
        logger.warning("Invalid JWT token received: %s", exc)
        raise InvalidTokenException()
