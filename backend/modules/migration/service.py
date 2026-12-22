"""
ShopManager OS — LocalStorage Migration Service (MongoDB)
"""

from datetime import datetime, timezone
from decimal import Decimal
import uuid
from typing import Any, Dict, List

from backend.monitoring.instrumentation import observe
from backend.modules.customers.models import CustomerDoc
from backend.modules.invoices.models import InvoiceDoc, InvoiceItemDoc, LINE_AMOUNTS
from backend.modules.migration.dto import MigrationPayload, MigrationReport
from backend.modules.migration.repository import MigrationRepository
from backend.modules.products.models import ProductDoc
from backend.modules.settings.repository import SettingsRepository
from backend.shared.exceptions.app_exceptions import BadRequestException
from backend.shared.utils.gst_service import GSTService


class MigrationService:
    def __init__(self, db: Any):
        self.db = db
        self.repository = MigrationRepository(db)
        self.settings_repo = SettingsRepository(db)

    @observe("business", "migration.import")
    async def run_migration(self, payload: MigrationPayload, force: bool = False) -> MigrationReport:
        is_empty = await self.repository.is_database_empty()
        if not is_empty and not force:
            raise BadRequestException(
                "Migration is only allowed on an empty database. Use ?force=true to overwrite."
            )

        settings_to_import = None

        warnings: List[str] = []
        customer_id_map: Dict[str, str] = {}
        product_id_map: Dict[str, str] = {}

        if payload.settings:
            s = payload.settings
            settings_to_import = {
                "shop": {
                    "businessName": s.business_name or "My Business",
                    "address": s.address or "",
                    "phone": s.phone or "",
                    "email": s.email or "",

                },
                "gst": {"gstin": s.gstin or ""},
                "invoice": {
                    "prefix": s.invoice_prefix or "INV",
                    "default_gst_rate": s.default_gst_rate or 18.0,
                },
            }

        customer_docs: list[dict[str, Any]] = []
        for c_data in payload.customers:
            new_id = str(uuid.uuid4())
            customer_id_map[c_data.id] = new_id
            c_doc = CustomerDoc(
                id=new_id,
                name=c_data.name,
                phone=c_data.phone,
                email=c_data.email,
                address=c_data.address,
                city=c_data.city,
                state=c_data.state,
                state_code=c_data.state_code,
                pincode=c_data.pincode,
                gstin=c_data.gstin,
            )
            customer_docs.append(c_doc.to_mongo())


        product_docs: list[dict[str, Any]] = []
        for p_data in payload.products:
            new_id = str(uuid.uuid4())
            product_id_map[p_data.id] = new_id
            hsn = p_data.hsn or ""
            if not p_data.hsn:
                warnings.append(f"Product '{p_data.name}' missing HSN code. Set to empty.")
            p_doc = ProductDoc(
                id=new_id,
                name=p_data.name,
                hsn=hsn,
                price=Decimal(str(p_data.price)),
                stock=p_data.stock,
                unit=p_data.unit,
                gst_rate=Decimal(str(p_data.gst_rate)) if p_data.gst_rate is not None else None,
            )
            product_docs.append(p_doc.to_mongo())


        invoice_docs: list[dict[str, Any]] = []
        for inv_data in payload.invoices:
            try:
                dt = datetime.strptime(inv_data.invoice_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            except ValueError:
                dt = datetime.now(timezone.utc)
                warnings.append(
                    f"Invoice '{inv_data.invoice_no}' had invalid date format. Defaulted to today."
                )

            mapped_cust_id = customer_id_map.get(inv_data.customer_id) if inv_data.customer_id else None
            embedded_items: list[InvoiceItemDoc] = []
            for item_data in inv_data.items:
                mapped_prod_id = product_id_map.get(item_data.product_id) if item_data.product_id else None
                gst = GSTService.compute_item_totals(
                    qty=item_data.qty,
                    rate=float(item_data.rate),
                    gst_rate=float(item_data.gst_rate or 0.0),
                )
                supplied = {field: getattr(item_data, field) for field in LINE_AMOUNTS if getattr(item_data, field) is not None}
                reconstructed = {field: Decimal(str(getattr(gst, field))) for field in LINE_AMOUNTS if field != "igst_amt"}
                reconstructed["igst_amt"] = Decimal("0")
                embedded_items.append(
                    InvoiceItemDoc(
                        product_id=mapped_prod_id,
                        description=item_data.description,
                        hsn=item_data.hsn or "",
                        qty=item_data.qty,
                        unit=item_data.unit,
                        rate=Decimal(str(item_data.rate)),
                        gst_rate=float(item_data.gst_rate or 0.0),
                        amount_sources={field: "original" if field in supplied else "reconstructed" for field in LINE_AMOUNTS},
                        **{**reconstructed, **supplied},
                    )
                )

            inv_doc = InvoiceDoc(
                invoice_no=inv_data.invoice_no,
                invoice_date=dt,
                status=inv_data.status,
                customer_id=mapped_cust_id,
                customer_name=inv_data.customer_name,
                customer_phone=inv_data.customer_phone,
                customer_address=inv_data.customer_address,
                customer_gstin=inv_data.customer_gstin,
                customer_state=inv_data.customer_state,
                customer_state_code=inv_data.customer_state_code,
                subtotal=Decimal(str(inv_data.subtotal)),
                cgst=Decimal(str(inv_data.cgst)),
                sgst=Decimal(str(inv_data.sgst)),
                igst=Decimal(str(inv_data.igst)),
                total=Decimal(str(inv_data.total)),
                payment_method=inv_data.payment_method,
                items=embedded_items,
            )
            invoice_docs.append(inv_doc.to_mongo())


        from backend.shared.database.transactions import run_transaction
        from backend.modules.settings.service import SettingsService
        from backend.modules.backup.repository import BackupRepository
        import re
        async def import_data(db):
            # Recheck inside the transaction so competing imports cannot silently mix.
            for name in ("customers", "products", "invoices"):
                if not force and await db[name].find_one({}):
                    raise BadRequestException("Database is no longer empty")
            if force:
                await BackupRepository(db).clear_database()
            if settings_to_import:
                await SettingsRepository(db).save_settings(SettingsService(db)._merge_with_defaults(settings_to_import))
            for name, rows in (("customers", customer_docs), ("products", product_docs), ("invoices", invoice_docs)):
                if rows:
                    await db[name].insert_many(rows)
            for row in invoice_docs:
                match = re.fullmatch(r"(.+)-(\d+)", row["invoice_no"])
                if match:
                    await db["counters"].update_one({"_id": match.group(1)}, {"$max": {"seq": int(match.group(2))}}, upsert=True)
        await run_transaction(self.db, import_data)
        return MigrationReport(
            success=True,
            customers_imported=len(customer_docs),
            products_imported=len(product_docs),
            invoices_imported=len(invoice_docs),
            warnings=warnings,
        )
