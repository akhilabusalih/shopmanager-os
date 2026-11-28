"""
ShopManager OS — User Document Model (MongoDB)
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from pydantic import Field

from backend.shared.database.mongo_model import BaseMongoModel


class UserDoc(BaseMongoModel):
    """
    MongoDB document model for the 'users' collection.
    """

    username: str = Field(..., description="Display username.")
    username_lower: str = Field(..., description="Lowercased username for unique index lookups.")
    password_hash: str = Field(..., description="bcrypt hash of the password.")
    role: str = Field(default="operator", description="User role; reserved for RBAC.")
    is_active: bool = Field(default=True, description="False = soft-disabled account.")
    token_version: int = Field(
        default=0,
        description="Incremented on password change/logout-all; invalidates outstanding JWTs.",
    )
    recovery_key_hash: Optional[str] = Field(
        default=None,
        description="SHA-256 of the one-time recovery key shown at setup. Never the raw key.",
    )
    failed_login_attempts: int = Field(
        default=0,
        description="Counter reset to 0 on successful login.",
    )
    lockout_until: Optional[datetime] = Field(
        default=None,
        description="UTC datetime; account is locked until this time elapses.",
    )
    last_login_at: Optional[datetime] = Field(
        default=None,
        description="UTC datetime of the last successful login.",
    )


User = UserDoc
