"""
ShopManager OS — Diagnostics Repository (MongoDB)

Responsibilities:
    - Persist redacted diagnostic events to 'system_diagnostics_logs'.
    - Query diagnostic logs with category/severity filters and pagination.
    - Provide fast collection estimates via estimated_document_count().
"""

from __future__ import annotations

import logging
from typing import Any, Optional

from pymongo.asynchronous.database import AsyncDatabase

from backend.modules.diagnostics.models import DiagnosticLogDoc
from backend.modules.diagnostics.redaction import redact_sensitive_data

logger = logging.getLogger(__name__)

COLLECTION = "system_diagnostics_logs"


class DiagnosticRepository:
    def __init__(self, db: AsyncDatabase):
        self.db = db
        self._col = db[COLLECTION]

    async def write_log(
        self,
        category: str,
        severity: str,
        module: str,
        message: str,
        details: Optional[dict[str, Any]] = None,
    ) -> DiagnosticLogDoc | None:
        """
        Persist a diagnostic event after redacting any sensitive fields.
        Fails safely (logs warning, never raises) so logging never crashes a request.
        """
        try:
            safe_details = redact_sensitive_data(details) if details else None
            safe_message = redact_sensitive_data(message)
            entry = DiagnosticLogDoc(
                category=category,
                severity=severity.upper(),
                module=module,
                message=str(safe_message),
                details=safe_details,
            )
            await self._col.insert_one(entry.to_mongo())
            return entry
        except Exception as exc:
            logger.warning("Failed to persist diagnostic log: %s", exc)
            return None

    async def get_logs(
        self,
        category: Optional[str] = None,
        severity: Optional[str] = None,
        page: int = 1,
        per_page: int = 50,
    ) -> tuple[list[DiagnosticLogDoc], int]:
        query: dict[str, Any] = {}
        if category:
            query["category"] = category
        if severity:
            query["severity"] = severity.upper()

        total = await self._col.count_documents(query)
        skip = max(0, (page - 1) * per_page)
        cursor = (
            self._col.find(query)
            .sort("timestamp", -1)
            .skip(skip)
            .limit(per_page)
        )
        docs = await cursor.to_list(length=per_page)
        return [DiagnosticLogDoc.from_mongo(d) for d in docs if d], total

    async def get_estimated_collection_counts(
        self, collection_names: list[str]
    ) -> dict[str, int]:
        """
        Return O(1) metadata-based document counts using estimated_document_count().
        Never performs full collection scans (count_documents({})).
        """
        estimates: dict[str, int] = {}
        for name in collection_names:
            try:
                estimates[name] = await self.db[name].estimated_document_count()
            except Exception:
                estimates[name] = 0
        return estimates
