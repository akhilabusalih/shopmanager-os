"""
ShopManager OS — Diagnostics Service

Responsibilities:
    1. get_health():
       - Pings MongoDB, checks replica-set status and server version.
       - Reads collection counts via O(1) estimated_document_count().
       - Masks credentials in MONGODB_URL.
    2. get_logs():
       - Queries system_diagnostics_logs with optional category/severity filters.
    3. run_self_test():
       - Non-destructive verification of DB read/write/delete on `_system_probes` ONLY.
       - In-memory Jinja2 invoice template rendering check.
       - In-memory BSON Decimal128 precision round-trip check.
       - Never touches any business collection.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional

from bson.decimal128 import Decimal128
from jinja2 import BaseLoader, Environment

from backend.config.database import get_database, get_mongo_client
from backend.config.settings import get_settings
from backend.modules.diagnostics.dto import (
    CollectionEstimate,
    DiagnosticHealthResponse,
    DiagnosticLogEntry,
    DiagnosticLogsResponse,
    DiagnosticSelfTestResponse,
    SelfTestCheckResult,
)
from backend.modules.diagnostics.redaction import mask_mongo_uri
from backend.modules.diagnostics.repository import DiagnosticRepository
from backend.shared.database.mongo_model import convert_from_bson_types, convert_to_bson_types

logger = logging.getLogger(__name__)
settings = get_settings()

CORE_COLLECTIONS = [
    "users",
    "customers",
    "products",
    "invoices",
    "inventory_logs",
    "invoice_templates",
    "counters",
    "system_diagnostics_logs",
]

PROBE_COLLECTION = "_system_probes"


class _InMemoryTemplateLoader(BaseLoader):
    def __init__(self, source: str):
        self._source = source

    def get_source(self, environment, template):
        return self._source, template, lambda: True


class DiagnosticService:
    def __init__(self, session_or_db: Any = None):
        from pymongo.asynchronous.database import AsyncDatabase

        is_mongo_db = isinstance(session_or_db, AsyncDatabase) or (
            hasattr(session_or_db, "__getitem__")
            and not hasattr(session_or_db, "execute")
        )
        if is_mongo_db:
            self.db = session_or_db
        else:
            self.db = get_database()

        self.repo = DiagnosticRepository(self.db)

    async def record_event(
        self,
        category: str,
        severity: str,
        module: str,
        message: str,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        await self.repo.write_log(
            category=category,
            severity=severity,
            module=module,
            message=message,
            details=details,
        )

    async def get_health(self) -> DiagnosticHealthResponse:
        masked_uri = mask_mongo_uri(settings.MONGODB_URL)
        ping_ms: Optional[float] = None
        version: Optional[str] = None
        is_replica_set = False
        replica_set_name: Optional[str] = None
        status = "unavailable"

        try:
            client = get_mongo_client()
            t0 = time.perf_counter()
            await client.admin.command("ping")
            ping_ms = round((time.perf_counter() - t0) * 1000, 2)

            hello_doc = await client.admin.command("hello")
            is_replica_set = "setName" in hello_doc
            replica_set_name = hello_doc.get("setName")

            build_info = await client.admin.command("buildInfo")
            version = build_info.get("version", "unknown")

            status = "healthy" if is_replica_set else "degraded"
        except Exception as exc:
            logger.warning("Diagnostics health ping failed: %s", exc)
            status = "unavailable"

        estimates = await self.repo.get_estimated_collection_counts(CORE_COLLECTIONS)
        collections = [
            CollectionEstimate(name=name, estimated_count=count)
            for name, count in estimates.items()
        ]

        return DiagnosticHealthResponse(
            status=status,
            backend="mongodb",
            database_name=settings.MONGODB_DATABASE,
            masked_uri=masked_uri,
            ping_ms=ping_ms,
            mongodb_version=version,
            is_replica_set=is_replica_set,
            replica_set_name=replica_set_name,
            maintenance_mode=settings.MAINTENANCE_MODE,
            collections=collections,
            checked_at=datetime.now(timezone.utc),
        )

    async def get_logs(
        self,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        page: int = 1,
        per_page: int = 50,
    ) -> DiagnosticLogsResponse:
        docs, total = await self.repo.get_logs(
            category=category,
            severity=severity,
            page=page,
            per_page=per_page,
        )
        items = [
            DiagnosticLogEntry(
                id=doc.id,
                timestamp=doc.timestamp,
                category=doc.category,
                severity=doc.severity,
                module=doc.module,
                message=doc.message,
                details=doc.details,
            )
            for doc in docs
        ]
        return DiagnosticLogsResponse(
            items=items,
            total=total,
            page=page,
            per_page=per_page,
        )

    async def run_self_test(self) -> DiagnosticSelfTestResponse:
        """
        Execute non-destructive self-tests:
          1. _system_probes write/read/delete cycle (never touches business data)
          2. In-memory Jinja2 invoice rendering check
          3. In-memory Decimal128 precision round-trip check
        """
        t_start = time.perf_counter()
        checks: list[SelfTestCheckResult] = []

        # 1. Probe collection round-trip
        t0 = time.perf_counter()
        probe_id = f"probe_{uuid.uuid4().hex}"
        try:
            probe_col = self.db[PROBE_COLLECTION]
            probe_doc = {
                "_id": probe_id,
                "probe": True,
                "created_at": datetime.now(timezone.utc),
            }
            await probe_col.insert_one(probe_doc)
            fetched = await probe_col.find_one({"_id": probe_id})
            await probe_col.delete_one({"_id": probe_id})

            passed = fetched is not None and fetched.get("_id") == probe_id
            detail = (
                f"Inserted, read, and cleaned up probe '{probe_id}' in {PROBE_COLLECTION}."
                if passed
                else f"Probe '{probe_id}' verification failed."
            )
        except Exception as exc:
            passed = False
            detail = f"Probe check failed: {type(exc).__name__}: {exc}"
        checks.append(
            SelfTestCheckResult(
                name="database_probe_roundtrip",
                passed=passed,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                detail=detail,
            )
        )

        # 2. In-memory Jinja2 rendering check
        t0 = time.perf_counter()
        try:
            tpl_source = "<div>{{ invoice.invoice_no }} - {{ settings.shop_name }} - {{ invoice.total }}</div>"
            env = Environment(loader=_InMemoryTemplateLoader(tpl_source), autoescape=True)
            tpl = env.get_template("probe_template")
            rendered = tpl.render(
                invoice={"invoice_no": "INV_FY2026_27-00001", "total": "1180.00"},
                settings={"shop_name": "ShopManager Probe"},
            )
            passed = "INV_FY2026_27-00001" in rendered and "ShopManager Probe" in rendered
            detail = "In-memory Jinja2 rendering succeeded." if passed else "Rendered output mismatch."
        except Exception as exc:
            passed = False
            detail = f"Jinja2 rendering failed: {type(exc).__name__}: {exc}"
        checks.append(
            SelfTestCheckResult(
                name="jinja2_in_memory_render",
                passed=passed,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                detail=detail,
            )
        )

        # 3. Decimal128 precision round-trip
        t0 = time.perf_counter()
        try:
            sample = {"amount": Decimal("12345.67"), "tax": Decimal("2222.22")}
            bson_val = convert_to_bson_types(sample)
            restored = convert_from_bson_types(bson_val)
            passed = (
                isinstance(bson_val["amount"], Decimal128)
                and restored["amount"] == Decimal("12345.67")
                and restored["tax"] == Decimal("2222.22")
            )
            detail = "Decimal128 conversion round-trip preserved exact precision." if passed else "Precision mismatch."
        except Exception as exc:
            passed = False
            detail = f"Decimal128 check failed: {type(exc).__name__}: {exc}"
        checks.append(
            SelfTestCheckResult(
                name="decimal128_precision_roundtrip",
                passed=passed,
                duration_ms=round((time.perf_counter() - t0) * 1000, 2),
                detail=detail,
            )
        )

        overall_passed = all(c.passed for c in checks)
        total_ms = round((time.perf_counter() - t_start) * 1000, 2)

        await self.repo.write_log(
            category="SELF_TEST",
            severity="INFO" if overall_passed else "ERROR",
            module="diagnostics",
            message=f"System self-test {'PASSED' if overall_passed else 'FAILED'} in {total_ms}ms",
            details={
                "overall_passed": overall_passed,
                "checks": [c.model_dump() for c in checks],
            },
        )

        return DiagnosticSelfTestResponse(
            overall_passed=overall_passed,
            total_duration_ms=total_ms,
            checks=checks,
            executed_at=datetime.now(timezone.utc),
        )
