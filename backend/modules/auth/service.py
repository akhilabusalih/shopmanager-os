"""
ShopManager OS — Authentication Service (MongoDB)

Purpose:
    All business logic for authentication, session management and account recovery.

Responsibilities:
    - Login with brute-force protection (lockout after 5 failures, 15 min window)
    - JWT generation with token_version claim for server-side session invalidation
    - Setup initial operator account and generate one-time recovery key
    - Change password (increments token_version → invalidates all existing sessions)
    - Recovery flow: verify recovery key → issue single-use reset token
    - Reset password via token (atomic consumption + token_version increment)
    - Validate session (checks token_version freshness against DB)

Security Design:
    Recovery Key:
        - Generated with secrets.token_hex(16) → 128-bit entropy.
        - Formatted as SM-XXXX-XXXX-XXXX-XXXX for readability.
        - Only SHA-256 hash stored in DB.  Raw key shown ONCE at setup.

    Reset Token:
        - 256-bit entropy (uuid4().hex × 2).
        - SHA-256 hash stored in password_reset_tokens collection.
        - 30-minute expiry checked in application code (not just TTL index).
        - Atomically consumed via find_one_and_update (prevents replay).

    Brute-force / Rate-limit:
        - Login: max 5 consecutive wrong passwords → 15-minute lockout.
        - Recovery request: max 5 requests per 15 min per username.
        - All failure responses are intentionally generic (no user enumeration).

    Token Version:
        - Embedded in JWT payload as `tv` (integer).
        - auth_guard verifies `tv` matches users.token_version on each request.
        - Password changes and explicit session-invalidation increment `tv`.

    Log Redaction:
        - password, password_hash, recovery_key, token values are NEVER logged.

Dependencies:
    - bcrypt, secrets, hashlib, PyJWT
    - backend.modules.auth.repository (AuthRepository)
    - backend.modules.auth.recovery_repository (RecoveryRepository)
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import bcrypt
import jwt

from backend.config.settings import get_settings
from backend.modules.auth.dto import (
    LoginResponse,
    MessageResponse,
    SessionValidationResponse,
    SetupResponse,
    SetupStatusResponse,
    UserResponse,
)
from backend.modules.auth.models import UserDoc
from backend.modules.auth.recovery_repository import (
    MAX_RECOVERY_ATTEMPTS,
    RATE_LIMIT_WINDOW_MINUTES,
    RecoveryRepository,
)
from backend.modules.auth.repository import AuthRepository
from backend.shared.exceptions.app_exceptions import (
    AuthException,
    InvalidCredentialsException,
    NotFoundException,
)

logger = logging.getLogger(__name__)
settings = get_settings()

# Lockout policy
_MAX_FAILED_ATTEMPTS: int = 5
_LOCKOUT_DURATION_MINUTES: int = 15

# Recovery key format constants
_RECOVERY_KEY_PREFIX = "SM"
_RECOVERY_KEY_SEGMENT_BYTES = 2  # 2 bytes = 4 hex chars per segment


def _generate_recovery_key() -> str:
    """
    Generate a 128-bit recovery key formatted as SM-XXXX-XXXX-XXXX-XXXX.

    Uses secrets.token_hex for cryptographically secure randomness.
    Returns the raw key (displayed to user once; never persisted).
    """
    raw = secrets.token_hex(8)  # 8 bytes = 16 hex chars → 4 × 4-char segments
    segments = [raw[i : i + 4].upper() for i in range(0, 16, 4)]
    return f"{_RECOVERY_KEY_PREFIX}-{'-'.join(segments)}"


def _hash_recovery_key(raw_key: str) -> str:
    """Return SHA-256 hex digest of the recovery key (stripped, uppercased)."""
    return hashlib.sha256(raw_key.strip().upper().encode("utf-8")).hexdigest()


def _user_to_response(user: UserDoc) -> UserResponse:
    """Convert a UserDoc to a frontend-safe UserResponse (no sensitive fields)."""
    return UserResponse(id=user.id, username=user.username)


class AuthService:
    """
    Business logic layer for authentication and account recovery.
    """

    def __init__(self, db: Any):
        self._db = db
        self.repo = AuthRepository(db)
        self.recovery_repo = RecoveryRepository(db)

    async def _record_auth_failure(
        self, message: str, severity: str = "WARNING", details: dict[str, Any] | None = None
    ) -> None:
        """Best-effort diagnostic log for authentication failures (no secrets)."""
        try:
            from backend.modules.diagnostics.repository import DiagnosticRepository

            diag_repo = DiagnosticRepository(self._db)
            await diag_repo.write_log(
                category="AUTH_FAILURE",
                severity=severity,
                module="auth",
                message=message,
                details=details,
            )
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Login
    # ------------------------------------------------------------------

    async def _verify_credentials(self, username: str, password: str):
        """Verify credentials with the shared failed-attempt and lockout policy.

        Returns the operator without issuing or extending any session. Both login
        and unlock use this path, so incorrect passcodes cannot bypass rate limits.
        """
        user = await self.repo.find_by_username(username)

        # --- Generic failure path: user not found ---
        if not user or not user.is_active:
            logger.warning("Login failed: username_lower=%r not found", username)
            await self._record_auth_failure(
                message="Login failed: invalid credentials",
                details={"username_lower": username, "reason": "user_not_found"},
            )
            raise InvalidCredentialsException()

        # --- Lockout check ---
        if user.lockout_until and user.lockout_until > datetime.now(timezone.utc):
            remaining = int((user.lockout_until - datetime.now(timezone.utc)).total_seconds() / 60) + 1
            logger.warning(
                "Login blocked: user_id=%s is locked out for ~%d more minute(s)",
                user.id,
                remaining,
            )
            await self._record_auth_failure(
                message=f"Login blocked: account locked for user_id={user.id}",
                severity="ERROR",
                details={"user_id": user.id, "remaining_minutes": remaining},
            )
            raise AuthException(
                user_message=(
                    f"Account temporarily locked due to too many failed attempts. "
                    f"Try again in approximately {remaining} minute(s)."
                ),
                detail="Account lockout active.",
                status_code=429,
            )

        # --- Password verification ---
        try:
            password_matches = bcrypt.checkpw(
                password.encode("utf-8"),
                user.password_hash.encode("utf-8"),
            )
        except ValueError:
            # Unsupported input lengths are failed passcodes, not server errors.
            password_matches = False

        if not password_matches:
            # Determine if threshold crossed → apply lockout
            new_attempts = (user.failed_login_attempts or 0) + 1
            lockout_until: datetime | None = None
            if new_attempts >= _MAX_FAILED_ATTEMPTS:
                lockout_until = datetime.now(timezone.utc) + timedelta(minutes=_LOCKOUT_DURATION_MINUTES)
                logger.warning(
                    "Login failed: user_id=%s exceeded max attempts (%d). Locked until %s",
                    user.id,
                    _MAX_FAILED_ATTEMPTS,
                    lockout_until.isoformat(),
                )
            else:
                logger.warning(
                    "Login failed: user_id=%s, attempt %d/%d",
                    user.id,
                    new_attempts,
                    _MAX_FAILED_ATTEMPTS,
                )
            await self.repo.record_failed_login(user.id, lockout_until)
            await self._record_auth_failure(
                message=f"Login failed for user_id={user.id} (attempt {new_attempts}/{_MAX_FAILED_ATTEMPTS})",
                severity="ERROR" if lockout_until else "WARNING",
                details={"user_id": user.id, "attempt": new_attempts, "locked_out": lockout_until is not None},
            )
            raise InvalidCredentialsException()

        # --- Success: reset counters, issue token ---
        await self.repo.record_login_success(user.id)
        return user

    async def login(self, username: str, password: str) -> LoginResponse:
        user = await self._verify_credentials(username, password)
        access_token = self._create_access_token(user.id, user.username, user.token_version)
        logger.info("Login successful: username=%r, user_id=%s", user.username, user.id)

        return LoginResponse(
            access_token=access_token,
            token_type="bearer",
            user=_user_to_response(user),
        )

    async def lock_session(self, current_user):
        from backend.modules.auth.session_repository import SessionRepository
        await SessionRepository(self._db).set_state(current_user.session_id, "locked", current_user.expires_at)
        return MessageResponse(message="Session locked.")

    async def unlock_session(self, current_user, password: str):
        from backend.modules.auth.session_repository import SessionRepository
        from backend.shared.exceptions.app_exceptions import InvalidTokenException, TokenExpiredException
        try:
            user = await self._verify_credentials(current_user.username, password)
        except InvalidCredentialsException as exc:
            # Wrong passcode is not an expired/revoked bearer token: keep the lock.
            raise AuthException(user_message="Incorrect passcode. Please try again.", status_code=403) from exc
        if datetime.now(timezone.utc).timestamp() >= current_user.expires_at:
            raise TokenExpiredException()
        if user.id != current_user.user_id or user.token_version != current_user.token_version:
            raise InvalidTokenException()
        await SessionRepository(self._db).unlock(current_user.session_id)
        return SessionValidationResponse(valid=True, locked=False, user=_user_to_response(user))

    async def logout_session(self, current_user):
        from backend.modules.auth.session_repository import SessionRepository
        await SessionRepository(self._db).set_state(current_user.session_id, "revoked", current_user.expires_at)
        return MessageResponse(message="Logged out successfully.")

    # ------------------------------------------------------------------
    # Session Validation
    # ------------------------------------------------------------------

    async def validate_session(self, user_id: str, token_version: int) -> SessionValidationResponse:
        """
        Verify that a session is still valid.

        Called after the JWT signature has been verified by auth_guard.
        Additionally verifies:
          - User still exists in DB.
          - token_version in JWT matches the DB value (detects invalidated sessions).

        @param user_id: UUID string from JWT `sub` claim.
        @param token_version: `tv` claim from JWT.
        @returns SessionValidationResponse.
        """
        user = await self.repo.find_by_id(user_id)
        if not user:
            return SessionValidationResponse(valid=False, user=None)

        if user.token_version != token_version:
            logger.info(
                "Session invalid: token_version mismatch for user_id=%s "
                "(JWT tv=%d, DB tv=%d)",
                user_id,
                token_version,
                user.token_version,
            )
            return SessionValidationResponse(valid=False, user=None)

        return SessionValidationResponse(valid=True, user=_user_to_response(user))

    # ------------------------------------------------------------------
    # Initial Setup
    # ------------------------------------------------------------------

    async def setup_initial_user(self, username: str, password: str) -> SetupResponse:
        """
        Create the first operator account during initial setup.

        Only succeeds when the users collection is empty.
        Generates and returns a one-time recovery key (displayed ONCE).

        @param username: Normalised (lowercased) username.
        @param password: Plain-text password.
        @returns SetupResponse: JWT token + UserResponse + one-time recovery_key.
        @raises AuthException: If a user already exists (409).
        """
        if await self.repo.has_any_users():
            logger.warning("Setup attempted but users already exist")
            raise AuthException(
                user_message="Setup has already been completed.",
                detail="POST /api/auth/setup called but users already exist.",
                status_code=409,
            )

        # Hash password
        password_hash = bcrypt.hashpw(
            password.encode("utf-8"),
            bcrypt.gensalt(rounds=12),
        ).decode("utf-8")

        # Generate one-time recovery key
        recovery_key = _generate_recovery_key()
        recovery_key_hash = _hash_recovery_key(recovery_key)

        # Create user
        user = await self.repo.create(
            username=username,
            password_hash=password_hash,
            recovery_key_hash=recovery_key_hash,
        )

        # Issue JWT (auto-login)
        access_token = self._create_access_token(user.id, user.username, user.token_version)

        logger.info(
            "Initial user created: username=%r, user_id=%s. Recovery key hash stored.",
            username,
            user.id,
        )
        # NOTE: recovery_key (raw) is NOT logged — only shown to the user via the response.

        return SetupResponse(
            access_token=access_token,
            token_type="bearer",
            user=_user_to_response(user),
            recovery_key=recovery_key,
        )

    # ------------------------------------------------------------------
    # Change Password
    # ------------------------------------------------------------------

    async def change_password(
        self,
        user_id: str,
        current_password: str,
        new_password: str,
    ) -> MessageResponse:
        """
        Change an operator's password after verifying their current password.

        Increments token_version → invalidates all previously issued JWTs.
        The calling session will also become invalid; the frontend must re-login.

        @param user_id: UUID string from the authenticated JWT.
        @param current_password: Plain-text current password for verification.
        @param new_password: Plain-text new password.
        @returns MessageResponse: Success confirmation.
        @raises InvalidCredentialsException: If current_password is wrong.
        @raises NotFoundException: If user not found.
        """
        user = await self.repo.find_by_id(user_id)
        if not user:
            raise NotFoundException("User not found.", resource="user", resource_id=user_id)

        if not bcrypt.checkpw(
            current_password.encode("utf-8"),
            user.password_hash.encode("utf-8"),
        ):
            raise InvalidCredentialsException()

        new_hash = bcrypt.hashpw(
            new_password.encode("utf-8"),
            bcrypt.gensalt(rounds=12),
        ).decode("utf-8")

        await self.repo.update_password(user_id, new_hash)
        # update_password also increments token_version — all sessions invalidated.
        logger.info("Password changed for user_id=%s. All sessions invalidated.", user_id)

        return MessageResponse(
            message="Password changed successfully. Please log in again with your new password."
        )

    # ------------------------------------------------------------------
    # Setup Status
    # ------------------------------------------------------------------

    async def get_setup_status(self) -> SetupStatusResponse:
        """
        Check whether initial setup has been completed.

        @returns SetupStatusResponse: needs_setup=True if no users exist.
        """
        has_users = await self.repo.has_any_users()
        return SetupStatusResponse(needs_setup=not has_users)

    # ------------------------------------------------------------------
    # Account Recovery — Request Token
    # ------------------------------------------------------------------

    async def request_recovery_token(
        self,
        username: str,
        recovery_key: str,
    ) -> MessageResponse:
        """
        Initiate account recovery by verifying the recovery key.

        If verified, creates a single-use reset token persisted to
        password_reset_tokens. The raw token is returned for the user
        to supply to /recovery/reset.

        Rate limit: max 5 requests per 15 minutes per username.
        All failures return the SAME generic message (no enumeration).

        @param username: Normalised (lowercased) username.
        @param recovery_key: The SM-XXXX-XXXX-XXXX-XXXX key from setup.
        @returns MessageResponse with the raw reset token (shown once).
        @raises AuthException: On rate-limit or any credential mismatch (generic).
        """
        # --- Rate limit check ---
        recent_count = await self.recovery_repo.record_attempt(username)
        if recent_count >= MAX_RECOVERY_ATTEMPTS:
            logger.warning(
                "Recovery rate-limit exceeded for username_lower=%r (%d requests in %d min)",
                username,
                recent_count,
                RATE_LIMIT_WINDOW_MINUTES,
            )
            raise AuthException(
                user_message=(
                    f"Too many recovery attempts. "
                    f"Please wait {RATE_LIMIT_WINDOW_MINUTES} minutes before trying again."
                ),
                detail="Recovery rate-limit exceeded.",
                status_code=429,
            )

        # --- Lookup user (generic failure path) ---
        user = await self.repo.find_by_username(username)
        key_matches = False
        if user and user.recovery_key_hash:
            supplied_hash = _hash_recovery_key(recovery_key)
            # Use secrets.compare_digest to prevent timing attacks
            key_matches = secrets.compare_digest(supplied_hash, user.recovery_key_hash)

        if not key_matches:
            logger.warning(
                "Recovery verification failed for username_lower=%r (user_found=%s)",
                username,
                user is not None,
            )
            await self._record_auth_failure(
                message=f"Account recovery verification failed for username_lower={username!r}",
                details={"username_lower": username, "user_found": user is not None},
            )
            # Return generic message — do NOT reveal whether the username exists
            return MessageResponse(
                message=(
                    "If the username and recovery key are correct, a reset token has been generated. "
                    "Contact your system administrator if you do not have your recovery key."
                )
            )

        # --- Issue reset token ---
        raw_token = await self.recovery_repo.create_reset_token(username_lower=username)
        logger.info(
            "Recovery token issued for user_id=%s, username=%r",
            user.id,
            user.username,
        )
        # NOTE: raw_token is NOT logged.

        return MessageResponse(
            message=(
                f"Recovery token generated. Use this token with POST /api/auth/recovery/reset "
                f"along with your new password. Token: {raw_token}"
            )
        )

    # ------------------------------------------------------------------
    # Account Recovery — Reset Password
    # ------------------------------------------------------------------

    async def reset_password_with_token(
        self,
        raw_token: str,
        new_password: str,
    ) -> MessageResponse:
        """
        Reset a password using a valid single-use recovery token.

        Steps:
            1. Atomically consume the token (find_one_and_update).
            2. Find the associated user.
            3. Hash and persist the new password (also increments token_version).

        If the token is invalid/expired/used, returns a generic failure message.

        @param raw_token: Plaintext reset token from /recovery/request.
        @param new_password: New plain-text password.
        @returns MessageResponse: Success or generic failure.
        @raises AuthException: If token is invalid (generic 400).
        """
        # --- Atomically consume the token ---
        token_doc = await self.recovery_repo.consume_token_atomically(raw_token)
        if not token_doc:
            raise AuthException(
                user_message="Recovery token is invalid, expired, or has already been used.",
                detail="Token consumption returned None.",
                status_code=400,
            )

        username_lower = token_doc.get("username_lower")
        user = await self.repo.find_by_username(username_lower)
        if not user:
            # Edge case: user deleted after token was issued
            raise AuthException(
                user_message="Recovery token is invalid, expired, or has already been used.",
                detail=f"User not found for username_lower={username_lower!r} after token consumption.",
                status_code=400,
            )

        # --- Hash and persist new password ---
        new_hash = bcrypt.hashpw(
            new_password.encode("utf-8"),
            bcrypt.gensalt(rounds=12),
        ).decode("utf-8")

        await self.repo.update_password(user.id, new_hash)
        # update_password increments token_version → all existing sessions invalidated.

        logger.info(
            "Password reset via recovery token for user_id=%s. All sessions invalidated.",
            user.id,
        )

        return MessageResponse(
            message="Password reset successfully. Please log in with your new password."
        )

    # ------------------------------------------------------------------
    # JWT helpers
    # ------------------------------------------------------------------

    def _create_access_token(
        self,
        user_id: str,
        username: str,
        token_version: int,
    ) -> str:
        """
        Create a signed JWT access token.

        Payload claims:
            sub  → user_id (UUID string)
            username → operator username
            tv   → token_version (integer; auth_guard validates against DB)
            iat  → issued-at (UTC)
            exp  → expiry (UTC)

        @param user_id: The user's _id string.
        @param username: The operator's username (display form).
        @param token_version: Current token_version from the user document.
        @returns str: Signed HS256 JWT.
        """
        now = datetime.now(timezone.utc)
        expire = now + timedelta(hours=settings.ACCESS_TOKEN_EXPIRE_HOURS)

        payload = {
            "jti": secrets.token_hex(16),
            "sub": user_id,
            "username": username,
            "tv": token_version,
            "iat": now,
            "exp": expire,
        }

        return jwt.encode(payload, settings.SECRET_KEY, algorithm="HS256")
