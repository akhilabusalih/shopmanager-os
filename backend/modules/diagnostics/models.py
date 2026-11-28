"""
ShopManager OS — Diagnostics Document Model

Collection: system_diagnostics_logs
Indexes (initialized in backend/config/database.py):
    - timestamp DESC with expireAfterSeconds=2592000 (30 days TTL)
    - (category ASC, severity ASC)
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional

from pydantic import Field

from backend.shared.database.mongo_model import BaseMongoModel


class DiagnosticLogDoc(BaseMongoModel):
    """
    MongoDB document model for 'system_diagnostics_logs'.
    """

    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc),
        description="UTC timestamp used by the 30-day TTL index.",
    )
    category: str = Field(
        ...,
        description="STARTUP | DATABASE_ERROR | API_ERROR | AUTH_FAILURE | SELF_TEST",
    )
    severity: str = Field(
        default="INFO",
        description="INFO | WARNING | ERROR | CRITICAL",
    )
    module: str = Field(default="system", description="Originating backend module.")
    message: str = Field(..., description="Human-readable diagnostic summary.")
    details: Optional[dict[str, Any]] = Field(
        default=None,
        description="Structured context (secrets automatically redacted).",
    )
