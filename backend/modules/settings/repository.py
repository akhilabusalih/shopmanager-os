"""
ShopManager OS — Settings Repository (MongoDB)
"""

from datetime import datetime, timezone
import logging
from typing import Any

from backend.config.database import get_database

logger = logging.getLogger(__name__)

SHOP_SETTINGS_KEY = "shop_settings"


class SettingsRepository:
    def __init__(self, db: Any = None):
        if db is not None and hasattr(db, "__getitem__"):
            self.db = db
        else:
            self.db = get_database()
        self.collection = self.db["app_settings"]

    async def get_settings(self) -> dict[str, Any] | None:
        """Retrieve the current application settings dictionary."""
        doc = await self.collection.find_one({"_id": SHOP_SETTINGS_KEY})
        if doc is not None:
            return doc.get("value", {})
        return None

    async def save_settings(self, value: dict[str, Any]) -> None:
        """Create or update the application settings record in MongoDB."""
        now = datetime.now(timezone.utc)
        await self.collection.update_one(
            {"_id": SHOP_SETTINGS_KEY},
            {
                "$set": {
                    "key": SHOP_SETTINGS_KEY,
                    "value": value,
                    "description": "Main application configuration (mirrors frontend SettingsData).",
                    "updated_at": now,
                },
                "$setOnInsert": {
                    "created_at": now,
                },
            },
            upsert=True,
        )
        logger.info("Shop settings saved to MongoDB.")

    async def upsert_settings(self, value: dict[str, Any]) -> None:
        await self.save_settings(value)
