"""
ShopManager OS — Backup Service (MongoDB)
"""

import json
from datetime import datetime, timezone
from decimal import DecimalException
from typing import Any, Dict
from uuid import uuid4

from backend.monitoring.instrumentation import observe
from backend.modules.backup.repository import BackupRepository
from backend.modules.billing.repository import (
    BILLING_COLLECTIONS,
    BILLING_CONFIGURATION,
    BILLING_MODELS,
    CALCULATION_REVISIONS,
    CHECKOUT_ATTEMPTS,
    CHECKOUT_KEYS,
    CHECKOUT_MODELS,
    OPTIONAL_BILLING_COLLECTIONS,
    PRICING_DRAFTS,
    PRICING_REVISIONS,
)
from backend.shared.exceptions.app_exceptions import AppException, BadRequestException, ConflictException
from backend.shared.database.transactions import SessionDatabase


class BackupService:
    def __init__(self, db: Any):
        self.db = db
        self.repository = BackupRepository(db)

    @observe("business", "backup.generate")
    async def create_backup(self) -> Dict[str, Any]:
        """Generates a complete JSON backup of the MongoDB database."""
        topology = await self.db.client.admin.command("hello")
        if topology.get("setName"):
            async with self.db.client.start_session(snapshot=True) as session:
                data = await BackupRepository(SessionDatabase(self.db, session)).get_all_data()
        else:
            data = await self.repository.get_all_data()
        backup_dict: Dict[str, Any] = {
            "metadata": {
                "application": "ShopManager OS",
                "backup_version": "3.0" if BILLING_CONFIGURATION in data else "2.0",
                "backend": "mongodb",
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
        }
        backup_dict.update(data)
        return backup_dict

    @observe("business", "backup.restore")
    async def restore_backup(self, backup_json_str: str, *, allow_versioned: bool = True, allow_legacy_replacement: bool = True) -> None:
        """Restores a database from a JSON backup."""
        try:
            data = json.loads(backup_json_str)
        except json.JSONDecodeError:
            raise BadRequestException("Invalid backup file: Not valid JSON")

        if not isinstance(data, dict):
            raise BadRequestException("Backup must be an object")
        metadata = data.get("metadata")
        if not isinstance(metadata, dict):
            raise BadRequestException("Invalid backup file: Missing metadata section")

        if metadata.get("application") != "ShopManager OS":
            raise BadRequestException("Invalid backup file: Not a ShopManager OS backup")

        version = metadata.get("backup_version")
        if version not in ("1.0", "2.0", "3.0"):
            raise BadRequestException(f"Unsupported backup version: {version}")
        if version == "3.0" and not allow_versioned:
            raise AppException("A billing administrator must restore backups containing billing revisions.", status_code=403)

        required = ("settings", "invoice_templates", "customers", "products", "invoices")
        if version == "3.0":
            required += BILLING_COLLECTIONS
        for key in required:
            if key not in data:
                raise BadRequestException(f"Invalid backup file: Missing section '{key}'")
            if not isinstance(data[key], list) or any(not isinstance(row, dict) for row in data[key]):
                raise BadRequestException(f"Invalid backup file: Invalid section '{key}'")
        if version != "3.0" and (
            any(name in data for name in (*BILLING_COLLECTIONS, *OPTIONAL_BILLING_COLLECTIONS))
            or any(row.get("calculation") is not None for row in data["invoices"])
            or any(row.get("price_basis") is not None for row in data["products"])
        ):
            raise BadRequestException("Versioned billing records require backup format 3.0")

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
        from backend.modules.templates.versions import STATE_IDS, TemplateState, verify_version
        from backend.modules.settings.service import DEFAULT_SETTINGS
        import re

        collections = {"app_settings": data["settings"], "invoice_templates": data["invoice_templates"],
                       "customers": data["customers"], "products": data["products"], "invoices": invoices,
                       "inventory_logs": data.get("inventory_logs", data.get("inventory_log", [])),
                       "counters": data.get("counters", [])}
        models = {"customers": CustomerDoc, "products": ProductDoc, "invoices": InvoiceDoc,
                  "inventory_logs": InventoryLogDoc, "invoice_templates": InvoiceTemplateDoc}
        if version == "3.0":
            collections.update({name: data[name] for name in BILLING_COLLECTIONS})
            collections.update({name: data.get(name, []) for name in OPTIONAL_BILLING_COLLECTIONS})
            models.update(BILLING_MODELS)
        try:
            loaded: dict[str, dict[str, Any]] = {}
            for name, rows in collections.items():
                if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                    raise ValueError(f"Invalid collection: {name}")
                identifiers = [str(row.get("_id", row.get("id", row.get("key", "")))) for row in rows]
                if any(not key for key in identifiers) or len(set(identifiers)) != len(identifiers):
                    raise ValueError(f"Missing or duplicate identifiers in {name}")
                if name in models:
                    loaded[name] = {
                        identifier: models[name].from_mongo(_deserialize_doc(row))
                        for identifier, row in zip(identifiers, rows)
                    }
                if name in CHECKOUT_MODELS:
                    loaded[name] = {
                        identifier: CHECKOUT_MODELS[name].model_validate({k: v for k, v in row.items() if k != "_id"})
                        for identifier, row in zip(identifiers, rows)
                    }
            codes = [product.code for product in loaded["products"].values() if product.code is not None]
            if len(set(codes)) != len(codes):
                raise ValueError("Duplicate product codes")
            numbers = [row["invoice_no"] for row in invoices]
            if len(set(numbers)) != len(numbers):
                raise ValueError("Duplicate invoice numbers")
            state_keys = {identifier: kind for kind, identifier in STATE_IDS.items()}
            for row in collections["app_settings"]:
                kind = state_keys.get(row.get("_id"))
                if kind:
                    if not allow_versioned:
                        raise AppException("An administrator must restore backups containing custom templates.", status_code=403)
                    state = TemplateState.model_validate(row.get("value"))
                    for version_row in state.versions:
                        verify_version(kind, version_row, DEFAULT_SETTINGS)
                    row["value"] = state.model_copy(update={"revision": uuid4()}).model_dump(mode="json")
            if version == "3.0":
                self._validate_billing_references(loaded)
                collections[CHECKOUT_ATTEMPTS] = [
                    {**row, "status": "review", "lease_until": None, "request": None}
                    if row["status"] == "processing" else row
                    for row in collections[CHECKOUT_ATTEMPTS]
                ]
                collections[BILLING_CONFIGURATION] = [
                    {**row, "restore_generation": uuid4().hex} for row in collections[BILLING_CONFIGURATION]
                ]
        except DecimalException as exc:
            raise BadRequestException("Invalid backup: a stored amount is invalid") from exc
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
            if not allow_versioned:
                managed = await db["app_settings"].find_one({"_id": {"$in": list(STATE_IDS.values())}}, {"_id": 1})
                fields = {"_id": 1, "content": 1, "name": 1, "template_type": 1, "is_default": 1, "managed": 1}
                existing = await db["invoice_templates"].find({}, fields).to_list(length=None)
                def template_snapshot(rows):
                    return {str(row.get("_id", row.get("id"))):
                            (row.get("content"), row.get("name"), row.get("template_type"),
                             row.get("is_default", False), row.get("managed", False)) for row in rows}
                if managed or template_snapshot(existing) != template_snapshot(collections["invoice_templates"]):
                    raise AppException("An administrator must restore backups that change invoice templates.", status_code=403)
            if not allow_versioned or not allow_legacy_replacement:
                active = await db[BILLING_CONFIGURATION].find_one({"_id": "active"}, {"_id": 1})
                if active and not allow_versioned:
                    raise AppException("A billing administrator must restore a database with an active billing policy.", status_code=403)
                if active and not allow_legacy_replacement and not collections.get(BILLING_CONFIGURATION):
                    raise ConflictException("Restore backups without an active billing policy to a separate recovery database.")
            repository = BackupRepository(db)
            await repository.clear_database()
            for name, rows in collections.items():
                await repository.insert_data(name, rows)
        await run_transaction(self.db, restore)

    @staticmethod
    def _validate_billing_references(loaded: dict[str, dict[str, Any]]) -> None:
        pricing = loaded[PRICING_REVISIONS]
        calculations = loaded[CALCULATION_REVISIONS]
        for configuration in loaded[BILLING_CONFIGURATION].values():
            if configuration.pricing_revision_id not in pricing or configuration.calculation_revision_id not in calculations:
                raise ValueError("Active billing configuration refers to a missing revision")
        for draft in loaded[PRICING_DRAFTS].values():
            if (draft.base_pricing_id not in pricing or draft.base_calculation_id not in calculations
                or (draft.activated_revision_id and draft.activated_revision_id not in pricing)
                or (draft.activated_calculation_id and draft.activated_calculation_id not in calculations)):
                raise ValueError("A pricing draft refers to a missing revision")
        for invoice in loaded["invoices"].values():
            snapshot = invoice.calculation
            if snapshot is None:
                continue
            rules = pricing.get(snapshot.pricing_revision_id)
            policy = calculations.get(snapshot.calculation_revision_id)
            if rules is None or policy is None or policy.calculator_version != snapshot.calculator_version:
                raise ValueError("Invoice calculation refers to a missing or incompatible billing revision")
            profiles = {profile.id: profile.name for profile in rules.profiles}
            for item in invoice.items:
                choice = item.calculation.pricing
                if choice.profile_id is not None and profiles.get(choice.profile_id) != choice.profile_name:
                    raise ValueError("An invoice line refers to a missing pricing profile")
        attempts = loaded[CHECKOUT_ATTEMPTS]
        for key in loaded[CHECKOUT_KEYS].values():
            attempt = attempts.get(key.attempt_id)
            if attempt is None or attempt.actor != key.actor:
                raise ValueError("A checkout key refers to an invalid attempt")
        for invoice_id, invoice in loaded["invoices"].items():
            if invoice.checkout_attempt_id:
                attempt = attempts.get(invoice.checkout_attempt_id)
                if attempt is None or attempt.invoice_id != invoice_id or attempt.status != "committed":
                    raise ValueError("An invoice refers to an invalid checkout attempt")
