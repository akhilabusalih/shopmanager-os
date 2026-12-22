"""
ShopManager OS — Invoice Controller (MongoDB)

Accepts Any db type (AsyncDatabase for MongoDB, AsyncSession for PostgreSQL bridge).
All type annotations use Any to stay compatible with both backends.
"""

from __future__ import annotations

import csv
import io
import math
from typing import Any, Optional
from uuid import UUID

from fastapi.responses import PlainTextResponse

from backend.modules.invoices.dto import InvoiceCreate, InvoiceResponse
from backend.modules.invoices.service import InvoiceService
from backend.shared.dto.pagination import PaginatedResponse


def _make_service(db: Any) -> InvoiceService:
    return InvoiceService(db)


class InvoiceController:

    @staticmethod
    async def create_invoice(data: InvoiceCreate, db: Any) -> InvoiceResponse:
        return await _make_service(db).create_invoice(data)

    @staticmethod
    async def get_all_invoices(
        db: Any,
        page: int = 1,
        per_page: int = 20,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> PaginatedResponse[InvoiceResponse]:
        svc = _make_service(db)
        docs, total = await svc.get_paginated_invoices(
            page=page, per_page=per_page, start_date=start_date,
            end_date=end_date, status=status, search=search,
        )
        items_dto = [InvoiceResponse.from_mongo_doc(d) for d in docs]
        total_pages = math.ceil(total / per_page) if per_page > 0 else 0
        return PaginatedResponse(
            items=items_dto, total=total, page=page,
            per_page=per_page, total_pages=total_pages,
        )

    @staticmethod
    async def export_invoices(
        db: Any,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> PlainTextResponse:
        docs = await _make_service(db).get_for_export(
            start_date=start_date, end_date=end_date, status=status, search=search
        )
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow(["Invoice No", "Date", "Customer Name", "Phone", "Status",
                         "Subtotal", "CGST", "SGST", "IGST", "Total", "Pre-tax Discount", "Line Reconciliation"])
        for inv in docs:
            resp = InvoiceResponse.from_mongo_doc(inv)
            writer.writerow([
                resp.invoice_no,
                resp.invoice_date,
                resp.customer_name,
                resp.customer_phone or "",
                resp.status,
                f"{resp.subtotal:.2f}",
                f"{resp.cgst:.2f}",
                f"{resp.sgst:.2f}",
                f"{resp.igst:.2f}",
                f"{resp.total:.2f}",
                f"{resp.discount_total:.2f}" if resp.discount_total is not None else "",
                resp.line_reconciliation,
            ])
        return PlainTextResponse(
            content=output.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": "attachment; filename=invoices_export.csv"},
        )

    @staticmethod
    async def get_next_invoice_number(db: Any) -> dict:
        next_num = await _make_service(db).get_next_invoice_number()
        return {"next_invoice_number": next_num}

    @staticmethod
    async def get_invoice(invoice_id: UUID, db: Any) -> InvoiceResponse:
        doc = await _make_service(db).get_invoice(str(invoice_id))
        return InvoiceResponse.from_mongo_doc(doc)

    @staticmethod
    async def cancel_invoice(invoice_id: UUID, db: Any) -> InvoiceResponse:
        doc = await _make_service(db).cancel_invoice(str(invoice_id))
        return InvoiceResponse.from_mongo_doc(doc)

    @staticmethod
    async def delete_invoice(invoice_id: UUID, db: Any) -> None:
        await _make_service(db).delete_invoice(str(invoice_id))
