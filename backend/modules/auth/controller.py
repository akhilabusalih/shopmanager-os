"""
ShopManager OS — Authentication Controller (MongoDB)

Purpose:
    Coordinates HTTP request/response logic between routes and AuthService.

Notes:
    - Controllers do NOT contain business logic. They only coordinate.
    - `session` parameter is typed as Any to support both MongoDB (AsyncDatabase)
      and the PostgreSQL compatibility bridge (AsyncSession) during migration.
"""

from __future__ import annotations

import logging
from typing import Any

from backend.modules.auth.dto import (
    ChangePasswordRequest,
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
from backend.modules.auth.service import AuthService
from backend.shared.middleware.auth_guard import AuthenticatedUser

logger = logging.getLogger(__name__)


class AuthController:
    """Coordinates auth HTTP requests with the AuthService."""

    def __init__(self, session: Any):
        self.service = AuthService(session)

    async def login(self, request: LoginRequest) -> LoginResponse:
        return await self.service.login(
            username=request.username,
            password=request.password,
        )

    async def validate_session(self, current_user: AuthenticatedUser) -> SessionValidationResponse:
        return await self.service.validate_session(
            user_id=current_user.user_id,
            token_version=current_user.token_version,
        )

    async def setup(self, request: SetupRequest) -> SetupResponse:
        return await self.service.setup_initial_user(
            username=request.username,
            password=request.password,
        )

    async def get_setup_status(self) -> SetupStatusResponse:
        return await self.service.get_setup_status()

    async def change_password(
        self,
        request: ChangePasswordRequest,
        current_user: AuthenticatedUser,
    ) -> MessageResponse:
        return await self.service.change_password(
            user_id=current_user.user_id,
            current_password=request.current_password,
            new_password=request.new_password,
        )

    async def logout(self) -> MessageResponse:
        """
        Stateless JWT logout — the client discards the token.

        Note: For 'logout from all devices', call service.invalidate_all_sessions()
        (which increments token_version). This endpoint performs a standard
        stateless logout suitable for V1 single-device usage.
        """
        return MessageResponse(message="Logged out successfully.")

    async def request_recovery(self, request: RecoveryRequestRequest) -> MessageResponse:
        return await self.service.request_recovery_token(
            username=request.username,
            recovery_key=request.recovery_key,
        )

    async def reset_password(self, request: RecoveryResetRequest) -> MessageResponse:
        return await self.service.reset_password_with_token(
            raw_token=request.token,
            new_password=request.new_password,
        )
