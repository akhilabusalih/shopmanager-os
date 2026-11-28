"""
ShopManager OS — Authentication DTOs (Data Transfer Objects)

Purpose:
    Pydantic schemas for all authentication request and response bodies.
    These schemas validate all incoming data and shape all outgoing responses.

Endpoints covered:
    POST /api/auth/login            → LoginRequest / LoginResponse
    POST /api/auth/setup            → SetupRequest / SetupResponse (includes recovery_key)
    GET  /api/auth/setup-status     → SetupStatusResponse
    GET  /api/auth/validate-session → SessionValidationResponse
    POST /api/auth/change-password  → ChangePasswordRequest / MessageResponse
    POST /api/auth/logout           → MessageResponse
    POST /api/auth/recovery/request → RecoveryRequestRequest / MessageResponse
    POST /api/auth/recovery/reset   → RecoveryResetRequest / MessageResponse

Security Notes:
    - Passwords are NEVER included in response schemas.
    - Recovery keys are shown ONCE in SetupResponse and never again.
    - All recovery error responses are intentionally generic (no user enumeration).
"""

from __future__ import annotations

import uuid
from typing import Optional

from pydantic import BaseModel, Field, field_validator


# =============================================================================
# Request Schemas (Frontend → Backend)
# =============================================================================


class LoginRequest(BaseModel):
    """Request body for POST /api/auth/login."""

    username: str = Field(
        ...,
        min_length=1,
        max_length=50,
        description="Operator's login username",
        examples=["admin"],
    )
    password: str = Field(
        ...,
        min_length=1,
        max_length=100,
        description="Operator's password (plain text — hashed on backend)",
        examples=["securepassword123"],
    )

    @field_validator("username", mode="before")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        """Strip whitespace and lowercase for consistent lookup."""
        return value.strip().lower()


class SetupRequest(BaseModel):
    """
    Request body for POST /api/auth/setup.

    Used ONCE during initial setup to create the first operator account.
    This endpoint is disabled after the first user is created.
    """

    username: str = Field(
        ...,
        min_length=3,
        max_length=50,
        description="Username for the operator account",
        examples=["admin"],
    )
    password: str = Field(
        ...,
        min_length=4,
        max_length=100,
        description="Password for the operator account",
        examples=["securepassword123"],
    )

    @field_validator("username", mode="before")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("password")
    @classmethod
    def validate_password_strength(cls, value: str) -> str:
        if len(value) < 4:
            raise ValueError("Password must be at least 4 characters long.")
        return value


class ChangePasswordRequest(BaseModel):
    """Request body for POST /api/auth/change-password."""

    current_password: str = Field(..., description="The current password")
    new_password: str = Field(..., min_length=4, max_length=100, description="The new password")

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        if len(value) < 4:
            raise ValueError("New password must be at least 4 characters long.")
        return value


class RecoveryRequestRequest(BaseModel):
    """
    Request body for POST /api/auth/recovery/request.

    Initiates an account recovery flow using the operator's username and
    their one-time recovery key (SM-XXXX-XXXX-XXXX-XXXX format).

    The response is intentionally generic regardless of whether the username
    or recovery key is correct, to prevent user enumeration.
    """

    username: str = Field(
        ...,
        min_length=1,
        max_length=50,
        description="Operator username",
    )
    recovery_key: str = Field(
        ...,
        min_length=1,
        description="The recovery key shown at setup (SM-XXXX-XXXX-XXXX-XXXX)",
    )

    @field_validator("username", mode="before")
    @classmethod
    def normalize_username(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("recovery_key", mode="before")
    @classmethod
    def normalize_recovery_key(cls, value: str) -> str:
        return value.strip().upper()


class RecoveryResetRequest(BaseModel):
    """
    Request body for POST /api/auth/recovery/reset.

    Consumes a single-use recovery token (issued by /recovery/request)
    and sets a new password.
    """

    token: str = Field(
        ...,
        min_length=1,
        description="Single-use reset token from /recovery/request",
    )
    new_password: str = Field(
        ...,
        min_length=4,
        max_length=100,
        description="New password to set",
    )

    @field_validator("new_password")
    @classmethod
    def validate_new_password(cls, value: str) -> str:
        if len(value) < 4:
            raise ValueError("New password must be at least 4 characters long.")
        return value


# =============================================================================
# Response Schemas (Backend → Frontend)
# =============================================================================


class UserResponse(BaseModel):
    """
    User information returned to the frontend.
    Password hash and sensitive fields are NEVER included.
    """

    id: str
    username: str

    model_config = {"from_attributes": True}


class LoginResponse(BaseModel):
    """
    Response for a successful POST /api/auth/login.

    The frontend should store the access_token and include it in all
    subsequent requests as: Authorization: Bearer <access_token>
    """

    access_token: str = Field(
        description="JWT Bearer token. Include in Authorization header for protected routes.",
    )
    token_type: str = Field(
        default="bearer",
        description="Always 'bearer' for JWT authentication.",
    )
    user: UserResponse = Field(
        description="Basic information about the authenticated operator.",
    )


class SetupResponse(BaseModel):
    """
    Response for a successful POST /api/auth/setup.

    Extends LoginResponse with the one-time recovery key.
    The recovery key is ONLY returned here and is never retrievable again.
    The frontend MUST display it prominently and prompt the user to save it.
    """

    access_token: str = Field(
        description="JWT Bearer token. Include in Authorization header for protected routes.",
    )
    token_type: str = Field(default="bearer")
    user: UserResponse
    recovery_key: str = Field(
        description=(
            "One-time recovery key in SM-XXXX-XXXX-XXXX-XXXX format. "
            "SHOWN ONCE. Store it safely. Cannot be retrieved again."
        ),
    )
    recovery_key_warning: str = Field(
        default=(
            "IMPORTANT: Save this recovery key now. "
            "It will NOT be shown again. "
            "You will need it if you forget your password."
        ),
    )


class SessionValidationResponse(BaseModel):
    """Response for GET /api/auth/validate-session."""

    locked: bool = False
    valid: bool = Field(description="True if the session token is still valid.")
    user: Optional[UserResponse] = Field(
        default=None,
        description="User info if session is valid, null if invalid.",
    )


class SetupStatusResponse(BaseModel):
    """
    Response for GET /api/auth/setup-status.

    Tells the frontend whether initial setup has been completed.
    """

    needs_setup: bool = Field(
        description="True if no operator accounts exist and initial setup is required.",
    )


class MessageResponse(BaseModel):
    """Generic response for operations that return a simple message."""

    message: str


class UnlockRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=100)


class BootstrapResponse(BaseModel):
    needs_setup: bool = False
    valid: bool = False
    locked: bool = False
    user: UserResponse | None = None
    settings: dict | None = None
