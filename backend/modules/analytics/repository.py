"""
ShopManager OS — Analytics Repository (MongoDB)
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any

from bson.decimal128 import Decimal128


def _to_float(val: Any) -> float:
    if val is None:
        return 0.0
    if isinstance(val, Decimal128):
        return float(val.to_decimal())
    if isinstance(val, Decimal):
        return float(val)
    return float(val)


def _date_bounds(start_date: date, end_date: date) -> tuple[datetime, datetime]:
    start_dt = datetime(start_date.year, start_date.month, start_date.day, 0, 0, 0, tzinfo=timezone.utc)
    end_dt = datetime(end_date.year, end_date.month, end_date.day, 23, 59, 59, 999999, tzinfo=timezone.utc)
    return start_dt, end_dt


class AnalyticsRepository:
    def __init__(self, db: Any):
        self._invoices = db["invoices"]
        self._customers = db["customers"]
        self._products = db["products"]

    async def count_low_stock(self, threshold: int) -> int:
        return await self._products.count_documents({'stock': {'$lte': threshold}})

    async def get_recent_invoices(self, limit: int):
        projection = {'invoice_no': 1, 'invoice_date': 1, 'customer_name': 1, 'total': 1, 'status': 1}
        rows = await self._invoices.find({}, projection).sort([('invoice_date', -1), ('created_at', -1)]).limit(limit).to_list(length=limit)
        return [{**row, 'id': str(row['_id']), 'total': _to_float(row['total'])} for row in rows]

    async def count_customers(self):
        return await self._customers.count_documents({})

    async def get_summary(self, start_date: date, end_date: date, customer_count: int | None = None) -> dict[str, Any]:
        start_dt, end_dt = _date_bounds(start_date, end_date)
        pipeline = [
            {
                "$match": {
                    "status": "Paid",
                    "invoice_date": {"$gte": start_dt, "$lte": end_dt},
                }
            },
            {
                "$group": {
                    "_id": None,
                    "total_revenue": {"$sum": "$total"},
                    "total_invoices": {"$sum": 1},
                    "total_cgst": {"$sum": "$cgst"},
                    "total_sgst": {"$sum": "$sgst"},
                    "total_igst": {"$sum": "$igst"},
                }
            },
        ]
        cursor = await self._invoices.aggregate(pipeline)
        rows = await cursor.to_list(length=1)
        if not rows:
            return {
                "total_revenue": 0.0,
                "total_invoices": 0,
                "customer_count": customer_count if customer_count is not None else await self.count_customers(),
                "average_invoice_value": 0.0,
                "total_gst_collected": 0.0,
            }

        row = rows[0]
        total_revenue = _to_float(row.get("total_revenue"))
        total_invoices = int(row.get("total_invoices", 0))
        total_gst = (
            _to_float(row.get("total_cgst"))
            + _to_float(row.get("total_sgst"))
            + _to_float(row.get("total_igst"))
        )
        return {
            "total_revenue": round(total_revenue, 2),
            "total_invoices": total_invoices,
            "customer_count": customer_count if customer_count is not None else await self.count_customers(),
            "average_invoice_value": round(total_revenue / total_invoices, 2) if total_invoices > 0 else 0.0,
            "total_gst_collected": round(total_gst, 2),
        }

    async def get_sales_trend(self, start_date: date, end_date: date, group_by: str) -> list[dict[str, Any]]:
        start_dt, end_dt = _date_bounds(start_date, end_date)
        date_fmt = "%Y-%m" if group_by == "month" else "%Y-%m-%d"
        pipeline = [
            {
                "$match": {
                    "status": "Paid",
                    "invoice_date": {"$gte": start_dt, "$lte": end_dt},
                }
            },
            {
                "$group": {
                    "_id": {"$dateToString": {"format": date_fmt, "date": "$invoice_date"}},
                    "revenue": {"$sum": "$total"},
                    "invoice_count": {"$sum": 1},
                }
            },
            {"$sort": {"_id": 1}},
        ]
        cursor = await self._invoices.aggregate(pipeline)
        rows = await cursor.to_list(length=None)
        return [
            {
                "date": r["_id"],
                "revenue": round(_to_float(r.get("revenue")), 2),
                "invoice_count": int(r.get("invoice_count", 0)),
            }
            for r in rows
        ]

    async def get_top_products(self, start_date: date, end_date: date, limit: int) -> list[dict[str, Any]]:
        start_dt, end_dt = _date_bounds(start_date, end_date)
        pipeline = [
            {
                "$match": {
                    "status": "Paid",
                    "invoice_date": {"$gte": start_dt, "$lte": end_dt},
                }
            },
            {"$unwind": "$items"},
            {"$set": {
                "original_item_amount": {"$cond": [
                    {"$or": [
                        {"$ne": [{"$ifNull": ["$items.calculation", None]}, None]},
                        {"$eq": ["$items.amount_sources.taxable_amt", "original"]},
                    ]}, "$items.taxable_amt", None,
                ]},
            }},
            {
                "$group": {
                    "_id": "$items.description",
                    "quantity_sold": {"$sum": "$items.qty"},
                    "revenue": {"$sum": {"$ifNull": ["$original_item_amount", {"$multiply": ["$items.qty", "$items.rate"]}]}},
                    "original_taxable": {"$sum": "$original_item_amount"},
                    "estimated_lines": {"$sum": {"$cond": [{"$eq": ["$original_item_amount", None]}, 1, 0]}},
                }
            },
            {"$sort": {"quantity_sold": -1, "revenue": -1}},
            {"$limit": limit},
        ]
        cursor = await self._invoices.aggregate(pipeline)
        rows = await cursor.to_list(length=limit)
        return [
            {
                "product_name": r["_id"],
                "quantity_sold": int(r.get("quantity_sold", 0)),
                "revenue": round(_to_float(r.get("revenue")), 2),
                "original_taxable": round(_to_float(r.get("original_taxable")), 2),
                "estimated_lines": int(r.get("estimated_lines", 0)),
            }
            for r in rows
        ]

    async def get_top_customers(self, start_date: date, end_date: date, limit: int) -> list[dict[str, Any]]:
        start_dt, end_dt = _date_bounds(start_date, end_date)
        pipeline = [
            {
                "$match": {
                    "status": "Paid",
                    "customer_id": {"$ne": None},
                    "invoice_date": {"$gte": start_dt, "$lte": end_dt},
                }
            },
            {
                "$group": {
                    "_id": "$customer_name",
                    "invoice_count": {"$sum": 1},
                    "total_spent": {"$sum": "$total"},
                }
            },
            {"$sort": {"total_spent": -1}},
            {"$limit": limit},
        ]
        cursor = await self._invoices.aggregate(pipeline)
        rows = await cursor.to_list(length=limit)
        return [
            {
                "customer_name": r["_id"],
                "invoice_count": int(r.get("invoice_count", 0)),
                "total_spent": round(_to_float(r.get("total_spent")), 2),
            }
            for r in rows
        ]

    async def get_gst_summary(self, start_date: date, end_date: date) -> dict[str, Any]:
        start_dt, end_dt = _date_bounds(start_date, end_date)
        pipeline = [
            {
                "$match": {
                    "status": "Paid",
                    "invoice_date": {"$gte": start_dt, "$lte": end_dt},
                }
            },
            {
                "$group": {
                    "_id": None,
                    "taxable_value": {"$sum": "$subtotal"},
                    "cgst": {"$sum": "$cgst"},
                    "sgst": {"$sum": "$sgst"},
                    "igst": {"$sum": "$igst"},
                }
            },
        ]
        cursor = await self._invoices.aggregate(pipeline)
        rows = await cursor.to_list(length=1)
        if not rows:
            return {
                "taxable_value": 0.0,
                "cgst": 0.0,
                "sgst": 0.0,
                "igst": 0.0,
                "total_gst": 0.0,
            }
        row = rows[0]
        taxable_value = _to_float(row.get("taxable_value"))
        cgst = _to_float(row.get("cgst"))
        sgst = _to_float(row.get("sgst"))
        igst = _to_float(row.get("igst"))
        return {
            "taxable_value": round(taxable_value, 2),
            "cgst": round(cgst, 2),
            "sgst": round(sgst, 2),
            "igst": round(igst, 2),
            "total_gst": round(cgst + sgst + igst, 2),
        }
