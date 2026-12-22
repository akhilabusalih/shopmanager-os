"""
ShopManager OS — Backend Application Entry Point

Purpose:
    Creates and configures the FastAPI application instance.
    This is the single file that wires everything together.

Responsibilities:
    - Create FastAPI app with metadata
    - Configure CORS middleware for the React frontend
    - Register all module routers under /api prefix
    - Register global exception handlers
    - Handle application lifecycle (startup/shutdown)

Dependencies:
    - FastAPI
    - All module routers
    - backend.config.settings
    - backend.config.database
    - backend.shared.middleware.error_handler

Usage:
    # Start development server:
    uvicorn backend.main:app --reload --port 8000

    # Access API documentation:
    http://localhost:8000/docs        (Swagger UI)
    http://localhost:8000/redoc       (ReDoc)
    http://localhost:8000/api/health  (Health check)

Notes:
    - Run from the project root (d:\\POS Softwrae), not from inside backend/.
    - The CORS configuration allows the Vite dev server (port 5173) to connect.
    - New module routers are added here as phases are completed.
"""

import asyncio
import os
import time
from contextlib import asynccontextmanager, suppress
from functools import partial

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from backend.config.database import (
    DatabaseConnectionError,
    close_database_connection,
    get_database,
    get_mongo_client,
    init_db_indexes,
    verify_database_connection,
)
from backend.config.settings import get_settings
from backend.monitoring.events import emit, enabled, install_safe_logging
from backend.monitoring.instrumentation import RequestMonitoring, backend_heartbeat, flush_metrics
from backend.monitoring.providers.mongo import describe_startup, probe
from backend.shared.middleware.error_handler import register_exception_handlers

# ── Module routers (Phase 1) ──────────────────────────────────────────────────
from backend.modules.auth.routes import router as auth_router
from backend.modules.settings.routes import router as settings_router

from backend.modules.customers.routes import router as customers_router    # Phase 2
from backend.modules.products.routes import router as products_router      # Phase 2
from backend.modules.invoices.routes import router as invoices_router      # Phase 3
from backend.modules.templates.routes import router as templates_router    # Phase 5
from backend.modules.analytics.routes import router as analytics_router    # Phase 6
from backend.modules.reports.routes import router as reports_router        # Phase 8
from backend.modules.backup.routes import router as backup_router          # Phase 9
from backend.modules.migration.routes import router as migration_router    # Phase 10
from backend.modules.diagnostics.routes import router as diagnostics_router

settings = get_settings()

install_safe_logging()


# =============================================================================
# Application Lifecycle
# =============================================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    """
    Application lifecycle manager.

    Startup:
        - Log application start.
        - Verify database connectivity with fast timeout.
        - Benchmark actual startup duration in milliseconds.
    Shutdown:
        - Gracefully close connection pools.
    """
    emit("application", "INFO", __name__, "backend.start", version=settings.APP_VERSION, pid=os.getpid())
    t0 = time.perf_counter()
    heartbeat = None
    stage = "mongodb"
    stage_start = t0

    try:
        # Pre-flight database connectivity verification
        db_status = await verify_database_connection()
        describe_startup(db_status)
        emit("application", "INFO", __name__, "backend.stage", stage=stage,
             duration_ms=(time.perf_counter() - stage_start) * 1000)
        stage, stage_start = "indexes", time.perf_counter()
        await init_db_indexes()
        emit("application", "INFO", __name__, "backend.stage", stage=stage,
             duration_ms=(time.perf_counter() - stage_start) * 1000)
        stage, stage_start = "templates", time.perf_counter()
        from backend.modules.templates.service import InvoiceTemplateService
        template_service = InvoiceTemplateService()
        await template_service.seed_default_templates_if_missing()

        emit("application", "INFO", __name__, "backend.stage", stage=stage,
             duration_ms=(time.perf_counter() - stage_start) * 1000)
        stage = "running"
        emit("application", "INFO", __name__, "backend.ready", duration_ms=(time.perf_counter() - t0) * 1000,
             version=settings.APP_VERSION, mode=settings.ENVIRONMENT, pid=os.getpid())
        if enabled():
            billing_health = None
            if settings.billing_enabled:
                from backend.modules.billing.commit import record_checkout_health

                billing_health = partial(record_checkout_health, get_database())
            heartbeat = asyncio.create_task(backend_heartbeat(partial(probe, get_mongo_client()), billing_health=billing_health))
        yield

    except DatabaseConnectionError as problem:
        emit("crash", "CRITICAL", __name__, "backend.failure", stage=stage, error=problem)
        # Actionable diagnostic banner already printed to stderr
        if "PYTEST_CURRENT_TEST" in os.environ or os.getenv("TESTING", "").lower() in ("1", "true"):
            raise
        raise SystemExit(1)
    except Exception as problem:
        emit("crash", "CRITICAL", __name__, "backend.failure", stage=stage, error=problem)
        raise
    finally:
        if heartbeat:
            heartbeat.cancel()
            with suppress(asyncio.CancelledError):
                await heartbeat
            flush_metrics()
        try:
            await close_database_connection()
        finally:
            emit("application", "INFO", __name__, "backend.stop", planned=stage == "running", stage=stage)


# =============================================================================
# FastAPI Application
# =============================================================================

app = FastAPI(
    title=f"{settings.APP_NAME} API",
    description=(
        "REST API for ShopManager OS — Indian GST Billing and Shop Management System.\n\n"
        "**Authentication:** Most endpoints require a Bearer token. "
        "Use POST /api/auth/login to get a token."
    ),
    version=settings.APP_VERSION,
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)


# =============================================================================
# Middleware
# =============================================================================

# CORS — allows the React frontend to communicate with this API.
# In development, the Vite dev server runs on port 5173.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins_list,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["*"],
    expose_headers=["X-Request-ID"],
)
app.add_middleware(RequestMonitoring)

# Global exception handlers — converts errors into safe HTTP responses.
register_exception_handlers(app)


# =============================================================================
# Routes
# =============================================================================

# Health check — always public, no auth required.
@app.get("/api/health", tags=["Health"], summary="Health check")
async def health_check():
    """
    Returns the current health status of the API.
    Used for monitoring and verifying the server is running.
    """
    return {
        "status": "ok",
        "service": settings.APP_NAME,
        "version": settings.APP_VERSION,
        "environment": settings.ENVIRONMENT,
    }


# Phase 1 — Auth and Settings
app.include_router(auth_router, prefix="/api/auth", tags=["Authentication"])
app.include_router(settings_router, prefix="/api/settings", tags=["Settings"])
app.include_router(diagnostics_router, prefix="/api/settings", tags=["Diagnostics"])

# Phase 2+
app.include_router(customers_router, prefix="/api", tags=["Customers"])
app.include_router(products_router, prefix="/api", tags=["Products"])
app.include_router(invoices_router, prefix="/api", tags=["Invoices"])
from backend.modules.billing.routes import router as billing_router, status_router as billing_status_router

app.include_router(billing_status_router, prefix="/api")
if settings.billing_enabled:
    app.include_router(billing_router, prefix="/api")
app.include_router(templates_router, prefix="/api", tags=["Templates"])
app.include_router(analytics_router, prefix="/api", tags=["Analytics"])
app.include_router(reports_router, prefix="/api", tags=["Reports"])
app.include_router(backup_router, prefix="/api", tags=["Backup"])
app.include_router(migration_router, prefix="/api", tags=["Migration"])
