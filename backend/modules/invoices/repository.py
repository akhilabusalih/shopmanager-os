"""
ShopManager OS — Invoice Repository (MongoDB)

Responsibilities:
  - Insert a fully-built InvoiceDoc (called inside a session transaction).
  - Fetch by _id (with embedded items).
  - Paginated list with date/status/search filters.
  - Cancel an invoice (status update only; stock is handled by the service).
  - Export (unbounded list for CSV generation).

Concurrency & transactions:
  - create_invoice_in_transaction() inserts the document and must be called
    inside an active MongoDB session (passed from InvoiceService).
  - All other methods operate outside transactions (read-only or simple updates).

MongoDB query notes:
  - invoice_date is stored as UTC datetime (midnight); date-range filters use
    $gte / $lte on datetime objects.
  - Text search on invoice_no / customer_name uses $or with $regex (case-insensitive).
    A full-text index is not required for V1 volumes.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Optional

from bson import BSON
from pymongo.asynchronous.database import AsyncDatabase

from backend.modules.invoices.models import InvoiceDoc
from backend.shared.exceptions.app_exceptions import AppException

logger = logging.getLogger(__name__)

COLLECTION = "invoices"


class InvoiceRepository:
    """MongoDB data-access layer for invoices."""

    def __init__(self, db: AsyncDatabase):
        self._col = db[COLLECTION]

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    async def create_invoice_in_transaction(
        self, invoice: InvoiceDoc, session: Any = None
    ) -> InvoiceDoc:
        """
        Insert an InvoiceDoc.

        @param invoice: Fully-built InvoiceDoc (invoice_no already allocated).
        @param session: Active AsyncClientSession (for ACID transactions).
                        Pass None on standalone MongoDB (no replica set).
        @returns InvoiceDoc: The inserted document.
        """
        doc = invoice.to_mongo()
        if invoice.calculation is not None and len(BSON.encode(doc)) > 2 * 1024 * 1024:
            raise AppException("This invoice exceeds the supported storage size.", status_code=413)
        kwargs: dict[str, Any] = {}
        if session is not None:
            kwargs["session"] = session
        await self._col.insert_one(doc, **kwargs)
        logger.info("Invoice document inserted")
        return invoice

    async def cancel_invoice(
        self, invoice_id: str, session: Any = None
    ) -> bool:
        """
        Set status to 'Cancelled' on a single invoice document.

        @returns bool: True if a document was found and updated.
        """
        kwargs: dict[str, Any] = {}
        if session is not None:
            kwargs["session"] = session
        result = await self._col.update_one(
            {"_id": invoice_id, "status": {"$ne": "Cancelled"}},
            {
                "$set": {
                    "status": "Cancelled",
                    "updated_at": datetime.now(timezone.utc),
                }
            },
            **kwargs,
        )
        return result.modified_count > 0

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    async def get_by_id(self, invoice_id: str) -> InvoiceDoc | None:
        doc = await self._col.find_one({"_id": invoice_id})
        return InvoiceDoc.from_mongo(doc)

    async def get_by_invoice_no(self, invoice_no: str) -> InvoiceDoc | None:
        doc = await self._col.find_one({"invoice_no": invoice_no})
        return InvoiceDoc.from_mongo(doc)

    async def get_paginated(
        self,
        page: int = 1,
        per_page: int = 20,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> tuple[list[InvoiceDoc], int]:
        """
        Return a page of invoices plus the total count matching the filters.

        Date strings are accepted as "YYYY-MM-DD" and converted to UTC datetime
        range boundaries for the invoice_date field.

        @returns (items, total_count)
        """
        query = self._build_query(start_date, end_date, status, search)

        total = await self._col.count_documents(query)

        skip = (page - 1) * per_page
        cursor = self._col.find(query).sort(
            [("invoice_date", -1), ("created_at", -1)]
        ).skip(skip).limit(per_page)
        docs = await cursor.to_list(length=per_page)
        return [InvoiceDoc.from_mongo(d) for d in docs], total

    async def get_for_export(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> list[InvoiceDoc]:
        """Return all matching invoices for CSV export (unbounded)."""
        query = self._build_query(start_date, end_date, status, search)
        cursor = self._col.find(query).sort(
            [("invoice_date", -1), ("created_at", -1)]
        )
        docs = await cursor.to_list(length=None)
        return [InvoiceDoc.from_mongo(d) for d in docs]

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _build_query(
        start_date: Optional[str],
        end_date: Optional[str],
        status: Optional[str],
        search: Optional[str],
    ) -> dict:
        query: dict = {}

        if start_date or end_date:
            date_filter: dict = {}
            if start_date:
                try:
                    dt = datetime.strptime(start_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                    date_filter["$gte"] = dt
                except ValueError:
                    pass
            if end_date:
                try:
                    # end of that day
                    from datetime import timedelta
                    dt = datetime.strptime(end_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                    dt = dt.replace(hour=23, minute=59, second=59)
                    date_filter["$lte"] = dt
                except ValueError:
                    pass
            if date_filter:
                query["invoice_date"] = date_filter

        if status:
            query["status"] = status

        if search:
            escaped = re.escape(search)
            query["$or"] = [
                {"invoice_no": {"$regex": escaped, "$options": "i"}},
                {"customer_name": {"$regex": escaped, "$options": "i"}},
            ]

        return query
