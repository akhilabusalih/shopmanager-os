"""
ShopManager OS — App Settings Document Model (MongoDB)
"""

from typing import Any

from pydantic import BaseModel, Field


class AppSettings(BaseModel):
    """
    Application configuration stored in MongoDB collection 'app_settings'.
    """

    key: str = Field(default="shop_settings")
    value: dict[str, Any] = Field(default_factory=dict)
    description: str | None = None
