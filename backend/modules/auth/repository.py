"""
ShopManager OS — Authentication Repository (MongoDB)

Purpose:
    Handles all database read/write operations for the auth module.
    Repository is the ONLY layer that talks directly to MongoDB.

Responsibilities:
    - Find user by username_lower (case-insensitive, indexed)
    - Find user by _id
    - Create a new user document
    - Check if any users exist (setup gate)
    - Update password hash
    - Increment token_version (session invalidation)
    - Track failed login attempts and lockout timestamps
    - Update last_login_at on successful login

Dependencies:
    - pymongo AsyncDatabase
    - backend.modules.auth.models (UserDoc)

Notes:
    - All methods accept an AsyncDatabase instance.
    - Repository methods do NOT apply business rules — that's the service's job.
    - username_lower index ensures O(1) login lookups.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from pymongo.asynchronous.database import AsyncDatabase

from backend.modules.auth.models import UserDoc

logger = logging.getLogger(__name__)

COLLECTION = "users"


class AuthRepository:
    """
    MongoDB data-access layer for the auth module.
    """

    def __init__(self, db: AsyncDatabase):
        self._col = db[COLLECTION]

    # ------------------------------------------------------------------
    # Read operations
    # ------------------------------------------------------------------

    async def find_by_username(self, username_lower: str) -> UserDoc | None:
        """
        Find a user by their normalised (lowercased) username.

        Uses the unique index on username_lower for an O(1) lookup.

        @param username_lower: Already-lowercased username string.
        @returns UserDoc or None.
        """
        doc = await self._col.find_one({"username_lower": username_lower})
        return UserDoc.from_mongo(doc)

    async def find_by_id(self, user_id: str) -> UserDoc | None:
        """
        Find a user by their _id (UUID string).

        @param user_id: UUID string as stored in _id.
        @returns UserDoc or None.
        """
        doc = await self._col.find_one({"_id": user_id})
        return UserDoc.from_mongo(doc)

    async def has_any_users(self) -> bool:
        """
        Check if at least one user document exists.

        Uses estimated_document_count() for a non-blocking O(1) check
        against the collection metadata (bypasses full collection scan).

        @returns bool: True if any user exists, False if the collection is empty.
        """
        count = await self._col.estimated_document_count()
        return count > 0

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    async def create(
        self,
        username: str,
        password_hash: str,
        recovery_key_hash: str | None = None,
    ) -> UserDoc:
        """
        Insert a new user document.

        @param username: Display username (original casing preserved).
        @param password_hash: bcrypt hash of the password.
        @param recovery_key_hash: SHA-256 of recovery key (optional at setup).
        @returns UserDoc: The newly created document.
        """
        user = UserDoc(
            username=username,
            username_lower=username.lower(),
            password_hash=password_hash,
            recovery_key_hash=recovery_key_hash,
        )
        doc = user.to_mongo()
        await self._col.insert_one(doc)
        logger.info("Created new user: username=%r, id=%s", username, user.id)
        return user

    async def update_password(
        self,
        user_id: str,
        new_password_hash: str,
    ) -> bool:
        """
        Update the password hash and atomically increment token_version.

        Incrementing token_version invalidates all previously issued JWTs
        (the auth guard rejects tokens whose embedded token_version is stale).

        @param user_id: The user's _id string.
        @param new_password_hash: bcrypt hash of the new password.
        @returns bool: True if a document was updated, False if not found.
        """
        result = await self._col.update_one(
            {"_id": user_id},
            {
                "$set": {
                    "password_hash": new_password_hash,
                    "updated_at": datetime.now(timezone.utc),
                    "lockout_until": None,
                    "failed_login_attempts": 0,
                },
                "$inc": {"token_version": 1},
            },
        )
        updated = result.modified_count > 0
        if updated:
            logger.info("Password updated and token_version incremented for user_id=%s", user_id)
        return updated

    async def increment_token_version(self, user_id: str) -> bool:
        """
        Increment token_version without changing the password.

        Used for explicit logout-all / session-invalidation flows.

        @param user_id: The user's _id string.
        @returns bool: True if updated.
        """
        result = await self._col.update_one(
            {"_id": user_id},
            {
                "$inc": {"token_version": 1},
                "$set": {"updated_at": datetime.now(timezone.utc)},
            },
        )
        return result.modified_count > 0

    async def record_login_success(self, user_id: str) -> None:
        """
        Reset failed_login_attempts, clear lockout, and update last_login_at.

        Called after a successful bcrypt password verification.

        @param user_id: The user's _id string.
        """
        now = datetime.now(timezone.utc)
        await self._col.update_one(
            {"_id": user_id},
            {
                "$set": {
                    "failed_login_attempts": 0,
                    "lockout_until": None,
                    "last_login_at": now,
                    "updated_at": now,
                }
            },
        )

    async def record_failed_login(self, user_id: str, lockout_until: datetime | None) -> int:
        """
        Increment failed_login_attempts and optionally set lockout_until.

        @param user_id: The user's _id string.
        @param lockout_until: UTC datetime to lock the account until, or None.
        @returns int: New failed_login_attempts value after the increment.
        """
        update: dict[str, Any] = {
            "$inc": {"failed_login_attempts": 1},
            "$set": {"updated_at": datetime.now(timezone.utc)},
        }
        if lockout_until is not None:
            update["$set"]["lockout_until"] = lockout_until  # type: ignore[index]

        result = await self._col.find_one_and_update(
            {"_id": user_id},
            update,
            return_document=True,  # Return the AFTER document
        )
        return result.get("failed_login_attempts", 1) if result else 1

    async def update_recovery_key_hash(self, user_id: str, recovery_key_hash: str) -> bool:
        """
        Store a new recovery key hash (replaces any previous key).

        @param user_id: The user's _id string.
        @param recovery_key_hash: SHA-256 hex digest of the new recovery key.
        @returns bool: True if updated.
        """
        result = await self._col.update_one(
            {"_id": user_id},
            {
                "$set": {
                    "recovery_key_hash": recovery_key_hash,
                    "updated_at": datetime.now(timezone.utc),
                }
            },
        )
        return result.modified_count > 0
