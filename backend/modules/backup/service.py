"""
ShopManager OS — Backup Service (MongoDB)
"""

import json
from datetime import datetime, timezone
from typing import Any, Dict

from backend.monitoring.instrumentation import observe
from backend.modules.backup.repository import BackupRepository
from backend.shared.exceptions.app_exceptions import BadRequestException


class BackupService:
    def __init__(self, db: Any):
        self.db = db
        self.repository = BackupRepository(db)

    @observe("business", "backup.generate")
    async def create_backup(self) -> Dict[str, Any]:
        """Generates a complete JSON backup of the MongoDB database."""
        data = await self.repository.get_all_data()
        backup_dict: Dict[str, Any] = {
            "metadata": {
                "application": "ShopManager OS",
                "backup_version": "2.0",
                "backend": "mongodb",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        }
        backup_dict.update(data)
        return backup_dict

    @observe("business", "backup.restore")
    async def restore_backup(self, backup_json_str: str) -> None:
        """Restores a database from a JSON backup."""
        try:
            data = json.loads(backup_json_str)
        except json.JSONDecodeError:
            raise BadRequestException("Invalid backup file: Not valid JSON")

        if not isinstance(data, dict):
            raise BadRequestException("Backup must be an object")
        metadata = data.get("metadata")
        if not metadata:
            raise BadRequestException("Invalid backup file: Missing metadata section")

        if metadata.get("application") != "ShopManager OS":
            raise BadRequestException("Invalid backup file: Not a ShopManager OS backup")

        version = metadata.get("backup_version")
        if version not in ("1.0", "2.0"):
            raise BadRequestException(f"Unsupported backup version: {version}")

        for key in ("settings", "invoice_templates", "customers", "products", "invoices"):
            if key not in data:
                raise BadRequestException(f"Invalid backup file: Missing section '{key}'")

        # Support legacy v1.0 backup where invoice_items was separate
        invoices = list(data["invoices"])
        if version == "1.0" and "invoice_items" in data:
            items_by_inv: dict[str, list[dict[str, Any]]] = {}
            for item in data["invoice_items"]:
                inv_id = str(item.get("invoice_id", ""))
                items_by_inv.setdefault(inv_id, []).append(item)
            for inv in invoices:
                inv_id = str(inv.get("_id") or inv.get("id") or "")
                if "items" not in inv:
                    inv["items"] = items_by_inv.get(inv_id, [])

        from backend.shared.database.transactions import run_transaction
        from backend.modules.backup.repository import _deserialize_doc
        from backend.modules.customers.models import CustomerDoc
        from backend.modules.products.models import ProductDoc
        from backend.modules.invoices.models import InvoiceDoc, InventoryLogDoc
        from backend.modules.templates.models import InvoiceTemplateDoc
        import re

        collections = {"app_settings": data["settings"], "invoice_templates": data["invoice_templates"],
                       "customers": data["customers"], "products": data["products"], "invoices": invoices,
                       "inventory_logs": data.get("inventory_logs", data.get("inventory_log", [])),
                       "counters": data.get("counters", [])}
        models = {"customers": CustomerDoc, "products": ProductDoc, "invoices": InvoiceDoc,
                  "inventory_logs": InventoryLogDoc, "invoice_templates": InvoiceTemplateDoc}
        try:
            for name, rows in collections.items():
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise ValueError(f"Invalid collection: {name}")
                identifiers = [str(row.get("_id", row.get("id", row.get("key", "")))) for row in rows]
                if any(not key for key in identifiers) or len(set(identifiers)) != len(identifiers):
                    raise ValueError(f"Missing or duplicate identifiers in {name}")
                if name in models:
                    for row in rows:
                        models[name].from_mongo(_deserialize_doc(row))
            numbers = [row["invoice_no"] for row in invoices]
            if len(set(numbers)) != len(numbers):
                raise ValueError("Duplicate invoice numbers")
        except (ValueError, KeyError, TypeError) as exc:
            raise BadRequestException(f"Invalid backup: {exc}") from exc
        # Rebuild missing/lagging counters for legacy backups before replacing data.
        counters = {row["_id"]: dict(row) for row in collections["counters"]}
        for row in invoices:
            match = re.fullmatch(r"(.+)-(\d+)", row["invoice_no"])
            if match:
                key, sequence = match.group(1), int(match.group(2))
                counters[key] = {"_id": key, "seq": max(sequence, counters.get(key, {}).get("seq", 0))}
        collections["counters"] = list(counters.values())
        async def restore(db):
            repository = BackupRepository(db)
            await repository.clear_database()
            for name, rows in collections.items():
                await repository.insert_data(name, rows)
        await run_transaction(self.db, restore)
