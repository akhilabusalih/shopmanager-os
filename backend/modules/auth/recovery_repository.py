"""
ShopManager OS — Password Reset Token Repository

Purpose:
    CRUD operations for the 'password_reset_tokens' collection.
    This collection stores single-use, expiring tokens for account recovery.

Collection schema:
    _id          → str (UUID v4)         — document id
    username_lower → str                 — which user this token belongs to
    token_hash   → str                   — SHA-256(raw_token); indexed, unique
    expires_at   → datetime (UTC)        — application-level expiry (never rely on TTL alone)
    used         → bool                  — True after consumption; prevents replay
    used_at      → datetime | None       — when the token was consumed
    created_at   → datetime (UTC)
    created_from_ip → str | None         — optional: the IP that requested the token

Security Design:
    - Raw token is NEVER persisted. Only SHA-256(raw_token) is stored.
    - Atomic consumption via find_one_and_update:
        filter = {token_hash, used=False, expires_at > now}
        update = {$set: {used=True, used_at=now}}
        return_document = BEFORE (before update — confirms match)
    - If the returned document is None, the token is invalid/expired/already-used.
    - TTL index on expires_at is an advisory cleanup helper.
      Application code ALWAYS validates expires_at > now explicitly.

Rate limiting (per username_lower + 15-minute window):
    - count_recent_requests() counts tokens issued in the last 15 minutes.
    - Service layer blocks request if count >= MAX_RECOVERY_ATTEMPTS (5).
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import datetime, timedelta, timezone

from pymongo.asynchronous.database import AsyncDatabase
from pymongo import ReturnDocument

logger = logging.getLogger(__name__)

COLLECTION = "password_reset_tokens"
TOKEN_TTL_MINUTES = 30
MAX_RECOVERY_ATTEMPTS = 5
RATE_LIMIT_WINDOW_MINUTES = 15


class RecoveryRepository:
    """
    Data-access layer for password reset / account recovery tokens.
    """

    def __init__(self, db: AsyncDatabase):
        self._col = db[COLLECTION]

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _hash_token(raw_token: str) -> str:
        """Return the SHA-256 hex digest of a raw token string."""
        return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()

    # ------------------------------------------------------------------
    # Write operations
    # ------------------------------------------------------------------

    async def record_attempt(self, username_lower: str) -> int:
        # A fixed window and atomic increment limit both successful and failed attempts.
        now = datetime.now(timezone.utc)
        bucket = int(now.timestamp()) // (RATE_LIMIT_WINDOW_MINUTES * 60)
        key = hashlib.sha256(f"{username_lower}:{bucket}".encode()).hexdigest()
        doc = await self._col.find_one_and_update(
            {"_id": "attempt:" + key},
            {"$inc": {"attempts": 1}, "$setOnInsert": {"expires_at": now + timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES * 2)}},
            upsert=True, return_document=ReturnDocument.AFTER)
        return doc["attempts"] - 1

    async def create_reset_token(
        self,
        username_lower: str,
        created_from_ip: str | None = None,
    ) -> str:
        """
        Create a new single-use recovery token and persist its hash.

        @param username_lower: Normalised username for this token.
        @param created_from_ip: Optional IP address (informational only).
        @returns str: The raw plaintext token (shown to user ONCE; never stored).
        """
        raw_token = uuid.uuid4().hex + uuid.uuid4().hex  # 256-bit entropy
        token_hash = self._hash_token(raw_token)
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(minutes=TOKEN_TTL_MINUTES)

        doc = {
            "_id": str(uuid.uuid4()),
            "username_lower": username_lower,
            "token_hash": token_hash,
            "expires_at": expires_at,
            "used": False,
            "used_at": None,
            "created_at": now,
            "created_from_ip": created_from_ip,
        }
        await self._col.insert_one(doc)
        logger.info(
            "Recovery token created for username_lower=%r, expires_at=%s",
            username_lower,
            expires_at.isoformat(),
        )
        return raw_token

    async def consume_token_atomically(self, raw_token: str) -> dict | None:
        """
        Atomically validate and consume a recovery token.

        Performs a single find_one_and_update that:
          1. Finds a document matching token_hash, used=False, expires_at > now
          2. Sets used=True, used_at=now in one atomic operation
          3. Returns the BEFORE document (pre-update state)

        If the token is not found (expired / already-used / invalid):
            Returns None.

        @param raw_token: The plaintext token from the user.
        @returns dict | None: The matched token document (before consumption), or None.
        """
        token_hash = self._hash_token(raw_token)
        now = datetime.now(timezone.utc)

        matched = await self._col.find_one_and_update(
            {
                "token_hash": token_hash,
                "used": False,
                "expires_at": {"$gt": now},
            },
            {
                "$set": {
                    "used": True,
                    "used_at": now,
                }
            },
            return_document=ReturnDocument.BEFORE,
        )
        if matched:
            logger.info(
                "Recovery token consumed for username_lower=%r",
                matched.get("username_lower"),
            )
        else:
            logger.warning("Recovery token consumption failed: token invalid/expired/used")
        return matched

    # ------------------------------------------------------------------
    # Read operations (rate-limiting)
    # ------------------------------------------------------------------

    async def count_recent_requests(self, username_lower: str) -> int:
        """
        Count how many recovery tokens have been created for this username
        in the last RATE_LIMIT_WINDOW_MINUTES minutes.

        Used to enforce the max-5-attempts-per-15-minutes rate limit.

        @param username_lower: Normalised username.
        @returns int: Number of tokens created in the window.
        """
        window_start = datetime.now(timezone.utc) - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
        count = await self._col.count_documents(
            {
                "username_lower": username_lower,
                "created_at": {"$gte": window_start},
            }
        )
        return count
