"""Per-token lock/revocation state. Unlock never creates a new authentication session."""
from datetime import datetime, timezone
from typing import Any
from pymongo.errors import DuplicateKeyError
from backend.shared.exceptions.app_exceptions import InvalidTokenException


class SessionRepository:
    def __init__(self, db: Any):
        self.collection = db['auth_sessions']

    async def set_state(self, session_id: str, state: str, expires_at: int) -> None:
        query = {'_id': session_id}
        if state != 'revoked':
            query['state'] = {'$ne': 'revoked'}
        try:
            await self.collection.update_one(
                query,
                {'$set': {'state': state, 'expires_at': datetime.fromtimestamp(expires_at, timezone.utc)}},
                upsert=True,
            )
        except DuplicateKeyError as exc:
            raise InvalidTokenException() from exc

    async def unlock(self, session_id: str) -> None:
        # A concurrent logout wins: an unlock must never resurrect a revoked token.
        await self.collection.update_one(
            {'_id': session_id, 'state': 'locked'}, {'$set': {'state': 'active'}})
        current = await self.collection.find_one({'_id': session_id})
        if current and current.get('state') == 'revoked':
            raise InvalidTokenException()
