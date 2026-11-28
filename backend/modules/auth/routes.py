"""
ShopManager OS — Authentication Routes (MongoDB)

Purpose:
    Defines all FastAPI route handlers for the auth module.

Endpoints:
    GET  /api/auth/setup-status          → Check if setup is needed (public)
    POST /api/auth/setup                 → Create initial operator + get recovery key (public, once)
    POST /api/auth/login                 → Login and get JWT (public)
    POST /api/auth/lock                  -> Restrict current session without ending it
    POST /api/auth/unlock                -> Verify passcode and restore current session
    POST /api/auth/logout                → Logout current session (protected)
    GET  /api/auth/validate-session      → Validate current JWT session (protected)
    POST /api/auth/change-password       → Change password (protected; invalidates all sessions)
    POST /api/auth/recovery/request      → Request a reset token via recovery key (public)
    POST /api/auth/recovery/reset        → Reset password using a reset token (public)

Security notes:
    - Public routes do NOT use auth_guard.
    - Protected routes use Depends(get_current_user) which also verifies token_version.
    - /recovery/* endpoints are intentionally public (user is locked out).
    - Recovery responses are generic to prevent user enumeration.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from fastapi.security import HTTPAuthorizationCredentials

from backend.config.database import get_db
from backend.modules.auth.controller import AuthController
from backend.modules.auth.dto import (
    ChangePasswordRequest,
    UnlockRequest,
    BootstrapResponse,
    LoginRequest,
    LoginResponse,
    MessageResponse,
    RecoveryRequestRequest,
    RecoveryResetRequest,
    SessionValidationResponse,
    SetupRequest,
    SetupResponse,
    SetupStatusResponse,
)
from backend.shared.middleware.auth_guard import AuthenticatedUser, get_current_user, get_current_session, bearer_scheme

router = APIRouter()


@router.get("/bootstrap", response_model=BootstrapResponse, summary="Restore startup state in one request")
async def bootstrap(
    db: Annotated[Any, Depends(get_db)],
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer_scheme)],
):
    # The controller performs the same expiry, revocation and lock checks as all auth routes.
    return await AuthController(db).bootstrap(credentials)


# =============================================================================
# Public Routes (No authentication required)
# =============================================================================


@router.get(
    "/setup-status",
    response_model=SetupStatusResponse,
    summary="Check if initial setup is needed",
    description=(
        "Returns whether the application needs initial setup. "
        "If needs_setup=true, the frontend should redirect to the setup screen. "
        "This endpoint is public and does not require authentication."
    ),
)
async def get_setup_status(db: Annotated[Any, Depends(get_db)]):
    controller = AuthController(db)
    return await controller.get_setup_status()


@router.post(
    "/setup",
    response_model=SetupResponse,
    status_code=201,
    summary="Create initial operator account",
    description=(
        "Creates the first operator account. Can only be called once — "
        "when no users exist. Returns a JWT token (auto-login) and a "
        "one-time recovery key. The recovery key is shown ONCE and cannot be retrieved again."
    ),
)
async def setup(
    request: SetupRequest,
    db: Annotated[Any, Depends(get_db)],
):
    controller = AuthController(db)
    return await controller.setup(request)


@router.post(
    "/login",
    response_model=LoginResponse,
    summary="Operator login",
    description=(
        "Authenticates the operator with username and password. "
        "Returns a JWT access token on success. "
        "Include this token as 'Authorization: Bearer <token>' in future requests. "
        "Accounts are locked for 15 minutes after 5 consecutive failures."
    ),
)
async def login(
    request: LoginRequest,
    db: Annotated[Any, Depends(get_db)],
):
    controller = AuthController(db)
    return await controller.login(request)


# =============================================================================
# Recovery Routes (Public — user is locked out when these are needed)
# =============================================================================


@router.post(
    "/recovery/request",
    response_model=MessageResponse,
    summary="Request a password reset token",
    description=(
        "Initiates account recovery using the operator's username and their one-time "
        "recovery key (SM-XXXX-XXXX-XXXX-XXXX format shown at setup). "
        "If valid, returns a single-use reset token. "
        "Rate limited to 5 requests per 15 minutes per username. "
        "Responses are intentionally generic (no user enumeration)."
    ),
)
async def request_recovery(
    request: RecoveryRequestRequest,
    db: Annotated[Any, Depends(get_db)],
):
    controller = AuthController(db)
    return await controller.request_recovery(request)


@router.post(
    "/recovery/reset",
    response_model=MessageResponse,
    summary="Reset password using a recovery token",
    description=(
        "Consumes a single-use reset token (from /recovery/request) and sets a new password. "
        "Tokens expire in 30 minutes and can only be used once. "
        "Invalidates all existing login sessions."
    ),
)
async def reset_password(
    request: RecoveryResetRequest,
    db: Annotated[Any, Depends(get_db)],
):
    controller = AuthController(db)
    return await controller.reset_password(request)


# =============================================================================
# Protected Routes (JWT token required; token_version verified in auth_guard)
# =============================================================================


@router.get(
    "/validate-session",
    response_model=SessionValidationResponse,
    summary="Validate current session",
    description=(
        "Checks if the current JWT token is valid and the user still exists. "
        "Also verifies token_version freshness — sessions invalidated by password "
        "changes or logout return HTTP 401; locked sessions remain valid with locked=true. "
        "The frontend calls this on startup to decide if re-login is needed."
    ),
)
async def validate_session(
    db: Annotated[Any, Depends(get_db)],
    current_user: Annotated[AuthenticatedUser, Depends(get_current_session)],
):
    controller = AuthController(db)
    return await controller.validate_session(current_user)


@router.post(
    "/logout",
    response_model=MessageResponse,
    summary="Logout current session",
    description=(
        "Logs out the current operator. "
        "Revokes the current token server-side and discards it on the client. "
        "To invalidate ALL sessions (e.g., after a security event), "
        "use POST /api/auth/change-password which increments token_version."
    ),
)
async def logout(
    db: Annotated[Any, Depends(get_db)],
    current_user: Annotated[AuthenticatedUser, Depends(get_current_session)],
):
    controller = AuthController(db)
    return await controller.logout(current_user)


@router.post(
    "/change-password",
    response_model=MessageResponse,
    summary="Change operator password",
    description=(
        "Changes the current operator's password. Requires the current password. "
        "Invalidates ALL active sessions by incrementing token_version. "
        "The frontend should redirect to login after this call."
    ),
)
async def change_password(
    request: ChangePasswordRequest,
    db: Annotated[Any, Depends(get_db)],
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
):
    controller = AuthController(db)
    return await controller.change_password(request, current_user)


@router.post("/lock", response_model=MessageResponse)
async def lock_session(
    db: Annotated[Any, Depends(get_db)],
    current_user: Annotated[AuthenticatedUser, Depends(get_current_session)],
):
    return await AuthController(db).lock(current_user)


@router.post("/unlock", response_model=SessionValidationResponse)
async def unlock_session(
    request: UnlockRequest,
    db: Annotated[Any, Depends(get_db)],
    current_user: Annotated[AuthenticatedUser, Depends(get_current_session)],
):
    return await AuthController(db).unlock(current_user, request.password)
