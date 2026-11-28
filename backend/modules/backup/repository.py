"""
ShopManager OS — Backup Repository (MongoDB)
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List

from bson.decimal128 import Decimal128


def _serialize_doc(doc: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in doc.items():
        if isinstance(v, Decimal128):
            out[k] = str(v.to_decimal())
        elif isinstance(v, Decimal):
            out[k] = str(v)
        elif isinstance(v, datetime):
            out[k] = v.isoformat()
        elif isinstance(v, list):
            out[k] = [_serialize_doc(i) if isinstance(i, dict) else i for i in v]
        elif isinstance(v, dict):
            out[k] = _serialize_doc(v)
        else:
            out[k] = v
    return out


def _deserialize_value(key: str, val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, list):
        return [_deserialize_value(key, i) if not isinstance(i, dict) else _deserialize_doc(i) for i in val]
    if isinstance(val, dict):
        return _deserialize_doc(val)
    if key in {"price", "gst_rate", "rate", "subtotal", "cgst", "sgst", "igst", "total",
               "taxable_amt", "cgst_amt", "sgst_amt", "igst_amt", "total_amt"}:
        if key == "gst_rate" and isinstance(val, (int, float)):
            return float(val)
        return Decimal128(Decimal(str(val)))
    if key in {"created_at", "updated_at", "invoice_date", "timestamp"} and isinstance(val, str):
        try:
            dt = datetime.fromisoformat(val)
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            return val
    return val


def _deserialize_doc(doc: dict[str, Any]) -> dict[str, Any]:
    return {k: _deserialize_value(k, v) for k, v in doc.items()}


class BackupRepository:
    def __init__(self, db: Any):
        self.db = db

    async def _dump_collection(self, collection_name: str) -> List[Dict[str, Any]]:
        docs = await self.db[collection_name].find({}).to_list(length=None)
        return [_serialize_doc(d) for d in docs]

    async def get_all_data(self) -> Dict[str, List[Dict[str, Any]]]:
        return {
            "settings": await self._dump_collection("app_settings"),
            "invoice_templates": await self._dump_collection("invoice_templates"),
            "customers": await self._dump_collection("customers"),
            "products": await self._dump_collection("products"),
            "invoices": await self._dump_collection("invoices"),
            "inventory_logs": await self._dump_collection("inventory_logs"),
            "counters": await self._dump_collection("counters"),
        }

    async def clear_database(self) -> None:
        """Clears all business collections (preserves users & diagnostics)."""
        for col in (
            "inventory_logs",
            "invoices",
            "products",
            "customers",
            "invoice_templates",
            "app_settings",
            "counters",
        ):
            await self.db[col].delete_many({})

    async def insert_data(self, collection_name: str, rows: List[Dict[str, Any]]) -> None:
        if not rows:
            return
        col_map = {
            "settings": "app_settings",
            "app_settings": "app_settings",
            "invoice_templates": "invoice_templates",
            "customers": "customers",
            "products": "products",
            "invoices": "invoices",
            "inventory_log": "inventory_logs",
            "inventory_logs": "inventory_logs",
            "counters": "counters",
        }
        target = col_map.get(collection_name)
        if not target:
            raise ValueError(f"Unknown collection: {collection_name}")

        docs = [_deserialize_doc(dict(r)) for r in rows]
        for doc in docs:
            if "_id" not in doc and "id" in doc:
                doc["_id"] = str(doc.pop("id"))
            elif "_id" not in doc and "key" in doc and target == "app_settings":
                doc["_id"] = str(doc["key"])
        await self.db[target].insert_many(docs)
