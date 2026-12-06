"""
ShopManager OS — Diagnostics Routes

Endpoints (all protected by get_current_user):
    GET  /api/settings/diagnostics/health
    GET  /api/settings/diagnostics/logs
    POST /api/settings/diagnostics/self-test
"""

from __future__ import annotations

from typing import Annotated, Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query

from backend.config.database import get_db
from backend.modules.diagnostics.dto import (
    DiagnosticHealthResponse,
    DiagnosticLogsResponse,
    DiagnosticSelfTestResponse,
)
from backend.modules.diagnostics.service import DiagnosticService
from backend.monitoring.events import emit
from backend.shared.middleware.auth_guard import AuthenticatedUser, get_current_user

async def require_legacy_admin(user: Annotated[AuthenticatedUser, Depends(get_current_user)]):
    if user.role not in ("administrator", "admin"):
        emit("security", "WARNING", __name__, "diagnostics.legacy_denied")
        raise HTTPException(403, "Administrator access is required")
    emit("security", "INFO", __name__, "diagnostics.legacy_access")
    return user


router = APIRouter(
    prefix="/diagnostics",
    tags=["Diagnostics"],
    dependencies=[Depends(require_legacy_admin)],
)


@router.get(
    "/health",
    response_model=DiagnosticHealthResponse,
    summary="Get database & system diagnostics health",
)
async def get_diagnostics_health(
    db: Annotated[Any, Depends(get_db)],
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> DiagnosticHealthResponse:
    service = DiagnosticService(db)
    return await service.get_health()


@router.get(
    "/logs",
    response_model=DiagnosticLogsResponse,
    summary="List system diagnostic logs",
)
async def get_diagnostics_logs(
    db: Annotated[Any, Depends(get_db)],
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
    category: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=50, ge=1, le=200),
) -> DiagnosticLogsResponse:
    service = DiagnosticService(db)
    return await service.get_logs(
        category=category,
        severity=severity,
        page=page,
        per_page=per_page,
    )


@router.post(
    "/self-test",
    response_model=DiagnosticSelfTestResponse,
    summary="Run non-destructive system self-test",
)
async def run_diagnostics_self_test(
    db: Annotated[Any, Depends(get_db)],
    current_user: Annotated[AuthenticatedUser, Depends(get_current_user)],
) -> DiagnosticSelfTestResponse:
    service = DiagnosticService(db)
    return await service.run_self_test()
