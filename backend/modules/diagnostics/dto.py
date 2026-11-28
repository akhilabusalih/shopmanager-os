"""
ShopManager OS — Diagnostics DTOs
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class DiagnosticLogEntry(BaseModel):
    id: str
    timestamp: datetime
    category: str
    severity: str
    module: str
    message: str
    details: Optional[dict[str, Any]] = None


class DiagnosticLogsResponse(BaseModel):
    items: list[DiagnosticLogEntry]
    total: int
    page: int
    per_page: int


class CollectionEstimate(BaseModel):
    name: str
    estimated_count: int


class DiagnosticHealthResponse(BaseModel):
    status: str = Field(..., description="healthy | degraded | unavailable")
    backend: str
    database_name: str
    masked_uri: str
    ping_ms: Optional[float] = None
    mongodb_version: Optional[str] = None
    is_replica_set: bool = False
    replica_set_name: Optional[str] = None
    maintenance_mode: bool = False
    collections: list[CollectionEstimate] = Field(default_factory=list)
    checked_at: datetime


class SelfTestCheckResult(BaseModel):
    name: str
    passed: bool
    duration_ms: float
    detail: str


class DiagnosticSelfTestResponse(BaseModel):
    overall_passed: bool
    total_duration_ms: float
    checks: list[SelfTestCheckResult]
    executed_at: datetime
