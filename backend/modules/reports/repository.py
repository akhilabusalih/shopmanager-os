"""
ShopManager OS — Reports Repository (MongoDB)
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Sequence

from bson.decimal128 import Decimal128

from backend.shared.validators.gstin_validator import STATE_CODE_NAMES


def _to_float(val: Any) -> float:
    if val is None:
        return 0.0
    if isinstance(val, Decimal128):
        return float(val.to_decimal())
    if isinstance(val, Decimal):
        return float(val)
    return float(val)


def _build_date_query(start_date: date | None, end_date: date | None) -> dict[str, Any]:
    query: dict[str, Any] = {"status": "Paid"}
    if start_date or end_date:
        date_filter: dict[str, datetime] = {}
        if start_date:
            date_filter["$gte"] = datetime(
                start_date.year, start_date.month, start_date.day, 0, 0, 0, tzinfo=timezone.utc
            )
        if end_date:
            date_filter["$lte"] = datetime(
                end_date.year, end_date.month, end_date.day, 23, 59, 59, 999999, tzinfo=timezone.utc
            )
        query["invoice_date"] = date_filter
    return query


class ReportsRepository:
    def __init__(self, db: Any):
        self._invoices = db["invoices"]

    async def get_gst_report(
        self,
        start_date: date | None,
        end_date: date | None,
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[dict]:
        query = _build_date_query(start_date, end_date)
        cursor = self._invoices.find(query).sort([("invoice_date", -1), ("invoice_no", -1)])
        if offset is not None and offset > 0:
            cursor = cursor.skip(offset)
        if limit is not None:
            cursor = cursor.limit(limit)

        docs = await cursor.to_list(length=limit)
        results: list[dict] = []
        for doc in docs:
            inv_dt = doc.get("invoice_date")
            inv_date_val = inv_dt.date() if isinstance(inv_dt, datetime) else inv_dt
            state_code = (doc.get("calculation") or {}).get("tax_context", {}).get("place_of_supply")
            results.append({
                "invoice_number": doc.get("invoice_no", ""),
                "invoice_date": inv_date_val,
                "customer_name": doc.get("customer_name", ""),
                "customer_gstin": doc.get("customer_gstin") or "",
                "place_of_supply": (STATE_CODE_NAMES.get(state_code, state_code) if state_code else doc.get("customer_state")) or "",
                "taxable_amount": round(_to_float(doc.get("subtotal")), 2),
                "cgst_amount": round(_to_float(doc.get("cgst")), 2),
                "sgst_amount": round(_to_float(doc.get("sgst")), 2),
                "igst_amount": round(_to_float(doc.get("igst")), 2),
                "grand_total": round(_to_float(doc.get("total")), 2),
            })
        return results

    async def get_gst_report_count(self, start_date: date | None, end_date: date | None) -> int:
        query = _build_date_query(start_date, end_date)
        return await self._invoices.count_documents(query)
