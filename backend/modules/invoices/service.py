"""
ShopManager OS — Invoice Service (MongoDB, ACID Billing Engine)

Billing transaction design:
  - On a replica-set MongoDB: create_invoice() runs inside a multi-document
    ACID transaction using session.with_transaction(callback).
    Covers the invoice, invoice number, and linked catalog records. Stock writes
    are included when stock tracking is enabled.
  - Standalone MongoDB is rejected before any invoice write.

Retry strategy (approved):
  - with_transaction() internally handles UnknownTransactionCommitResult retries.
  - TransientTransactionError → manual outer retry (max 3 attempts, exponential backoff).
  - For billing operations, we do NOT blindly re-run after an uncertain commit —
    with_transaction() handles that case internally per PyMongo docs.

Invoice cancellation:
  - Sets status → "Cancelled" in a replica-set transaction.
  - Stock is restored only for tracked sales when stock tracking is enabled.
  - invoice_no is NEVER reallocated or decremented.

Hard deletion:
  - Blocked for non-cancelled invoices (raises BadRequestException).
  - Allowed only for already-cancelled invoices (audit trail still visible via inventory_logs).

GST:
  - Per-item GST amounts (taxable_amt, cgst_amt, sgst_amt, igst_amt, total_amt)
    are recomputed from the submitted qty/rate/gst_rate using GSTService.
  - Frontend-submitted subtotal/cgst/sgst/igst/total are VERIFIED against
    the server-recomputed totals (tolerance: ±0.05 INR to handle FE rounding).
  - If the tolerance check fails, we use the server-computed values and log a warning.

Financial precision:
  - All amounts stored as BSON Decimal128 (via InvoiceItemDoc / InvoiceDoc fields).
  - API responses serialise Decimal128 → float (2dp) via BaseMongoModel.
"""

from __future__ import annotations

import asyncio
from collections import Counter
import logging
import math
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID

from pymongo.errors import PyMongoError
from pymongo import ReturnDocument, UpdateOne

from backend.monitoring.instrumentation import observe
from backend.monitoring.events import emit
from backend.config.database import get_mongo_client
from backend.config.settings import get_settings
from backend.modules.invoices.dto import InvoiceCreate, InvoiceResponse
from backend.modules.invoices.models import InvoiceDoc, InvoiceItemDoc, InventoryLogDoc
from backend.modules.invoices.repository import InvoiceRepository
from backend.modules.products.repository import ProductRepository
from backend.modules.settings.repository import SettingsRepository
from backend.shared.exceptions.app_exceptions import (
    BadRequestException,
    InsufficientStockException,
    InvoiceAlreadyCancelledException,
    NotFoundException,
)
from backend.shared.utils.gst_service import GSTService
from backend.shared.utils.invoice_numbering import next_invoice_number, peek_next_invoice_number

logger = logging.getLogger(__name__)
settings = get_settings()

_MAX_RETRIES = 3
_RETRY_BASE_DELAY = 0.05  # seconds


def _decimal(value: float | Decimal) -> Decimal:
    """Convert float to Decimal for safe monetary arithmetic."""
    if isinstance(value, Decimal):
        return value
    return Decimal(str(round(value, 10)))


def _invoice_doc_to_response(doc: InvoiceDoc) -> InvoiceResponse:
    """Serialise InvoiceDoc → InvoiceResponse (Decimal128 → float)."""
    return InvoiceResponse.from_mongo_doc(doc)


class InvoiceService:
    """
    Orchestrates invoice creation, retrieval, cancellation and deletion.

    Accepts an AsyncDatabase instance (MongoDB backend).
    """

    def __init__(self, session_or_db: Any):
        from pymongo.asynchronous.database import AsyncDatabase
        # Accept real AsyncDatabase OR any duck-typed DB (has __getitem__, no execute)
        is_mongo_db = isinstance(session_or_db, AsyncDatabase) or (
            hasattr(session_or_db, "__getitem__")
            and not hasattr(session_or_db, "execute")
        )
        if is_mongo_db:
            self.db = session_or_db
        else:
            from backend.config.database import get_database
            self.db = get_database()

        self.repo = InvoiceRepository(self.db)
        self.product_repo = ProductRepository(self.db)
        self.settings_repo = SettingsRepository(self.db)

    # ------------------------------------------------------------------
    # Invoice prefix helper
    # ------------------------------------------------------------------

    async def _get_prefix(self) -> str:
        try:
            s = await self.settings_repo.get_settings()
            if s and isinstance(s, dict):
                return s.get("invoice", {}).get("prefix", "INV") or "INV"
        except Exception:
            pass
        return "INV"

    async def _get_reset_policy(self) -> str:
        try:
            s = await self.settings_repo.get_settings()
            if s and isinstance(s, dict):
                return s.get("invoice", {}).get("numbering_reset", "financial_year") or "financial_year"
        except Exception:
            pass
        return "financial_year"

    # ------------------------------------------------------------------
    # Stock pre-flight
    # ------------------------------------------------------------------

    @observe("database", "invoice.stock_check")
    async def _check_stock(
        self, data: InvoiceCreate
    ) -> dict[str, Any]:
        """
        Verify stock availability for all product-linked items before billing starts.

        @returns dict mapping product_id str → ProductDoc (cached for reuse in callback).
        @raises InsufficientStockException on the first item with insufficient stock.
        """
        # Aggregate requested quantities per product_id
        required: dict[str, int] = {}
        for item in data.items:
            if item.product_id:
                pid = str(item.product_id)
                required[pid] = required.get(pid, 0) + item.qty

        track_stock = get_settings().STOCK_TRACKING_ENABLED
        cached: dict[str, Any] = {}
        for pid, qty_needed in required.items():
            product = await self.product_repo.get_by_id(pid)
            if not product:
                raise NotFoundException("Linked product no longer exists")
            if track_stock and product.stock < qty_needed:
                raise InsufficientStockException(
                    product_name=product.name,
                    requested=qty_needed,
                    available=product.stock,
                )
            cached[pid] = product
        return cached

    # ------------------------------------------------------------------
    # GST recomputation and verification
    # ------------------------------------------------------------------

    @staticmethod
    def _build_items_with_gst(data: InvoiceCreate) -> list[InvoiceItemDoc]:
        """
        Build InvoiceItemDoc list with server-recomputed GST amounts.
        Logs a warning if the frontend totals deviate more than ±0.05 INR.
        """
        items: list[InvoiceItemDoc] = []
        for raw in data.items:
            gst = GSTService.compute_item_totals(
                qty=raw.qty,
                rate=raw.rate,
                gst_rate=raw.gst_rate,
            )
            items.append(
                InvoiceItemDoc(
                    product_id=str(raw.product_id) if raw.product_id else None,
                    description=raw.description,
                    hsn=raw.hsn,
                    qty=raw.qty,
                    unit=raw.unit,
                    rate=_decimal(raw.rate),
                    gst_rate=raw.gst_rate,
                    taxable_amt=_decimal(gst.taxable_amt),
                    cgst_amt=_decimal(gst.cgst_amt),
                    sgst_amt=_decimal(gst.sgst_amt),
                    igst_amt=_decimal(0),
                    total_amt=_decimal(gst.total_amt),
                )
            )
        return items

    @staticmethod
    def _compute_invoice_totals(items: list[InvoiceItemDoc]) -> dict[str, Decimal]:
        subtotal = sum(i.taxable_amt for i in items)
        cgst = sum(i.cgst_amt for i in items)
        sgst = sum(i.sgst_amt for i in items)
        igst = sum(i.igst_amt for i in items)
        total = subtotal + cgst + sgst + igst
        return {
            "subtotal": _decimal(subtotal),
            "cgst": _decimal(cgst),
            "sgst": _decimal(sgst),
            "igst": _decimal(igst),
            "total": _decimal(total),
        }

    @classmethod
    def legacy_invoice_amounts(cls, data: InvoiceCreate, seller_state: str):
        """Calculate the legacy invoice identically for draft preview and Save."""
        items = cls._build_items_with_gst(data)
        if data.customer_state_code and data.customer_state_code != seller_state:
            for item in items:
                item.igst_amt = item.cgst_amt + item.sgst_amt
                item.cgst_amt = item.sgst_amt = Decimal("0")
        return items, cls._compute_invoice_totals(items)

    @staticmethod
    def _verify_totals(data: InvoiceCreate, server: dict[str, Decimal]) -> None:
        """Log a warning if frontend totals differ from server-computed values."""
        tol = Decimal("0.05")
        mismatches = []
        for field in ("subtotal", "cgst", "sgst", "igst", "total"):
            fe_val = _decimal(getattr(data, field))
            sv_val = server[field]
            if abs(fe_val - sv_val) > tol:
                mismatches.append(field)
        if mismatches:
            emit("business", "WARNING", __name__, "billing.legacy_totals_mismatch", count=len(mismatches), reason="server_totals_used")

    # ------------------------------------------------------------------
    # Core billing (with transaction retry wrapper)
    # ------------------------------------------------------------------

    @observe("business", "invoice.create")
    async def create_invoice(self, data: InvoiceCreate) -> InvoiceResponse:
        """
        Create a new invoice in a replica-set transaction.

        Steps:
            1. Pre-flight stock check (outside transaction — read-only).
            2. Determine prefix and reset policy from settings.
            3. Run billing transaction (counter + invoice + stock + logs).
            4. Return InvoiceResponse.
        """
        # 1. Stock pre-flight (read-only, safe to run outside transaction)
        cached_products = await self._check_stock(data)

        # 2. Build items with server-recomputed GST
        shop_settings = await self.settings_repo.get_settings() or {}
        seller_state = shop_settings.get("gst", {}).get("stateCode", "32")
        items_with_gst, server_totals = self.legacy_invoice_amounts(data, seller_state)
        self._verify_totals(data, server_totals)

        # 3. Settings
        prefix = await self._get_prefix()
        reset_policy = await self._get_reset_policy()

        # 4. Run the ACID billing transaction
        invoice = await self._run_billing_transaction(
            data=data,
            items_with_gst=items_with_gst,
            server_totals=server_totals,
            cached_products=cached_products,
            prefix=prefix,
            reset_policy=reset_policy,
        )
        return InvoiceResponse.from_mongo_doc(invoice)

    @observe("database", "invoice.transaction")
    async def _run_billing_transaction(
        self,
        data: InvoiceCreate,
        items_with_gst: list[InvoiceItemDoc],
        server_totals: dict[str, Decimal],
        cached_products: dict[str, Any],
        prefix: str,
        reset_policy: str,
    ) -> InvoiceDoc:
        """
        Execute the billing transaction with TransientTransactionError retry.

        A writable replica set is required for session.with_transaction(callback).
        """
        # Detect replica set availability
        client = get_mongo_client()
        try:
            hello = await client.admin.command("hello")
        except PyMongoError as exc:
            raise BadRequestException("Could not check MongoDB for invoice saving. No invoice was written.") from exc

        if not hello.get("setName"):
            raise BadRequestException("Invoice saving requires MongoDB configured as a replica set. No invoice was written.")
        if hello.get("isWritablePrimary") is False:
            raise BadRequestException("MongoDB has no writable primary for invoice saving. No invoice was written.")
        return await self._billing_with_transaction(
            client, data, items_with_gst, server_totals, cached_products, prefix, reset_policy,
        )

    async def _billing_with_transaction(
        self,
        client: Any,
        data: InvoiceCreate,
        items_with_gst: list[InvoiceItemDoc],
        server_totals: dict[str, Decimal],
        cached_products: dict[str, Any],
        prefix: str,
        reset_policy: str,
    ) -> InvoiceDoc:
        """
        Run billing inside a session.with_transaction() callback.
        with_transaction() internally retries UnknownTransactionCommitResult.
        We externally retry TransientTransactionError (up to _MAX_RETRIES).
        """
        result_holder: list[InvoiceDoc] = []

        async def _callback(session: Any) -> None:
            invoice = await self._do_billing_writes(
                data, items_with_gst, server_totals,
                cached_products, prefix, reset_policy, session=session,
            )
            result_holder.append(invoice)

        for attempt in range(_MAX_RETRIES):
            async with client.start_session() as session:
                try:
                    await session.with_transaction(_callback)
                    return result_holder[-1]
                except PyMongoError as exc:
                    if exc.has_error_label("TransientTransactionError") and attempt < _MAX_RETRIES - 1:
                        delay = _RETRY_BASE_DELAY * (2 ** attempt)
                        logger.warning(
                            "TransientTransactionError on billing attempt %d/%d; retrying in %.2fs",
                            attempt + 1, _MAX_RETRIES, delay,
                        )
                        result_holder.clear()
                        await asyncio.sleep(delay)
                        continue
                    raise

        raise RuntimeError("Billing transaction failed after all retries.")  # unreachable

    async def _do_billing_writes(
        self,
        data: InvoiceCreate,
        items_with_gst: list[InvoiceItemDoc],
        server_totals: dict[str, Decimal],
        cached_products: dict[str, Any],
        prefix: str,
        reset_policy: str,
        session: Any,
        *,
        calculation=None,
        invoice_settings: dict | None = None,
        checkout_attempt_id: str | None = None,
    ) -> InvoiceDoc:
        """
        The actual write operations executed inside (or outside) a transaction:
          1. Allocate invoice number (atomic counter $inc).
          2. Insert invoice document.
          3. For each linked product: decrement stock, insert InventoryLog.
        """
        track_stock = get_settings().STOCK_TRACKING_ENABLED
        stock_changes = {}
        if track_stock and calculation is not None:
            stock_changes = await self._update_versioned_stock(items_with_gst, cached_products, session)
        elif not track_stock:
            product_ids = sorted({item.product_id for item in items_with_gst if item.product_id})
            if product_ids:
                # Keep linked products in the transaction's conflict checks even without stock writes.
                result = await self.db["products"].update_many(
                    {"_id": {"$in": product_ids}}, {"$inc": {"billing_sale_fence": 1}}, session=session,
                )
                if result.matched_count != len(product_ids):
                    raise BadRequestException("A product in this invoice is no longer available.")

        # Allocate the invoice number in the same transaction as the stock changes.
        if invoice_settings is None:
            invoice_settings = (await self.settings_repo.get_settings() or {}).get("invoice", {})
        invoice_no = await next_invoice_number(
            db=self.db,
            prefix=prefix,
            reset_policy=reset_policy,
            dt=datetime.combine(data.invoice_date, datetime.min.time()),
            session=session,
            starting_number=int(invoice_settings.get("startingNumber", 1)),
        )

        # 2. Build invoice date (normalize to UTC midnight)
        invoice_date_dt = datetime(
            data.invoice_date.year,
            data.invoice_date.month,
            data.invoice_date.day,
            tzinfo=timezone.utc,
        )

        # 3. Build InvoiceDoc
        invoice = InvoiceDoc(
            invoice_no=invoice_no,
            invoice_date=invoice_date_dt,
            status=data.status,
            customer_id=str(data.customer_id) if data.customer_id else None,
            customer_name=data.customer_name,
            customer_phone=data.customer_phone,
            customer_address=data.customer_address,
            customer_gstin=data.customer_gstin,
            customer_state=data.customer_state,
            customer_state_code=data.customer_state_code,
            buyer_state_code=data.buyer_state_code or (data.customer_state_code if calculation is None else None),
            signatory_name=data.signatory_name,
            stock_tracked=track_stock,
            transportation_mode=data.transportation_mode or None,
            vehicle_number=data.vehicle_number or None,
            supply_datetime=data.supply_datetime,
            subtotal=server_totals["subtotal"],
            cgst=server_totals["cgst"],
            sgst=server_totals["sgst"],
            igst=server_totals["igst"],
            total=server_totals["total"],
            payment_method=data.payment_method,
            items=items_with_gst,
            calculation=calculation,
            checkout_attempt_id=checkout_attempt_id,
        )

        # 4. Insert invoice
        await self.repo.create_invoice_in_transaction(invoice, session=session)
        if not track_stock:
            return invoice

        # 5. Stock deduction + inventory log per product
        col_products = self.db["products"]
        col_inv_logs = self.db["inventory_logs"]
        inv_log_docs = []

        for item in items_with_gst if calculation is None else ():
            if not item.product_id:
                continue

            pid = item.product_id
            cached = cached_products.get(pid)
            qty_before = cached.stock if cached else 0

            # Atomic stock decrement (safe on standalone too)
            kwargs: dict[str, Any] = {}
            if session is not None:
                kwargs["session"] = session
            before = await col_products.find_one_and_update(
                {"_id": pid, "stock": {"$gte": item.qty}},
                {
                    "$inc": {"stock": -item.qty},
                    "$set": {"updated_at": datetime.now(timezone.utc)},
                },
                **kwargs,
            )
            if not before:
                raise BadRequestException("Product missing or insufficient stock; invoice rolled back.")
            qty_before = before["stock"]
            qty_after = qty_before - item.qty

            log = InventoryLogDoc(
                product_id=pid,
                invoice_id=invoice.id,
                change_type="INVOICE_CREATED",
                qty_before=qty_before,
                qty_change=-item.qty,
                qty_after=qty_after,
                note=f"Created on invoice {invoice.invoice_no}",
            )
            inv_log_docs.append(log.to_mongo())

        for product_id, (before, quantity) in stock_changes.items():
            inv_log_docs.append(InventoryLogDoc(
                product_id=product_id, invoice_id=invoice.id, change_type="INVOICE_CREATED", qty_before=before,
                qty_change=-quantity, qty_after=before - quantity, note=f"Created on invoice {invoice.invoice_no}",
            ).to_mongo())

        if inv_log_docs:
            kwargs_logs: dict[str, Any] = {}
            if session is not None:
                kwargs_logs["session"] = session
            await col_inv_logs.insert_many(inv_log_docs, **kwargs_logs)

        return invoice

    async def _update_versioned_stock(self, items: list[InvoiceItemDoc], products: dict, session: Any) -> dict:
        quantities: Counter[str] = Counter()
        for item in items:
            if item.product_id:
                quantities[item.product_id] += item.qty
        stock_changes = {}
        increments = []
        now = datetime.now(timezone.utc)
        for product_id, qty in sorted(quantities.items()):
            product = products.get(product_id)
            if product is None:
                raise BadRequestException("A product in this invoice is no longer available.")
            if product.stock < qty:
                raise InsufficientStockException(product.name, requested=qty, available=product.stock)
            increments.append(UpdateOne({"_id": product_id, "stock": product.stock},
                {"$inc": {"stock": -qty}, "$set": {"updated_at": now}}))
            stock_changes[product_id] = (product.stock, qty)
        if increments:
            result = await self.db["products"].bulk_write(increments, session=session)
            if result.matched_count != len(increments):
                raise BadRequestException("Stock changed while saving. Review the items and try again.")
        return stock_changes

    # ------------------------------------------------------------------
    # Paginated list / export
    # ------------------------------------------------------------------

    async def get_paginated_invoices(
        self,
        page: int = 1,
        per_page: int = 20,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> tuple[list[InvoiceDoc], int]:
        return await self.repo.get_paginated(
            page=page,
            per_page=per_page,
            start_date=start_date,
            end_date=end_date,
            status=status,
            search=search,
        )

    @observe("business", "invoice.export")
    async def get_for_export(
        self,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        status: Optional[str] = None,
        search: Optional[str] = None,
    ) -> list[InvoiceDoc]:
        return await self.repo.get_for_export(
            start_date=start_date,
            end_date=end_date,
            status=status,
            search=search,
        )

    # ------------------------------------------------------------------
    # Get single invoice
    # ------------------------------------------------------------------

    async def get_invoice(self, invoice_id: str | UUID) -> InvoiceDoc:
        invoice = await self.repo.get_by_id(str(invoice_id))
        if not invoice:
            raise NotFoundException("Invoice not found.", resource="invoice", resource_id=str(invoice_id))
        return invoice

    # ------------------------------------------------------------------
    # Preview next invoice number (non-reserving)
    # ------------------------------------------------------------------

    async def get_next_invoice_number(self) -> str:
        prefix = await self._get_prefix()
        reset_policy = await self._get_reset_policy()
        invoice_settings = (await self.settings_repo.get_settings() or {}).get("invoice", {})
        return await peek_next_invoice_number(
            db=self.db,
            prefix=prefix,
            reset_policy=reset_policy,
            starting_number=int(invoice_settings.get("startingNumber", 1)),
        )

    # ------------------------------------------------------------------
    # Cancel invoice
    # ------------------------------------------------------------------

    @observe("business", "invoice.cancel")
    async def cancel_invoice(self, invoice_id: str | UUID) -> InvoiceDoc:
        """
        Cancel an invoice:
          1. Verify it exists and is not already cancelled.
          2. Restore stock for all product-linked items.
          3. Write InventoryLog entries (INVOICE_CANCELLED).
          4. Update invoice status to 'Cancelled'.

        Runs with ACID transaction on replica set; sequential on standalone.
        """
        invoice = await self.get_invoice(invoice_id)
        if invoice.status == "Cancelled":
            raise InvoiceAlreadyCancelledException(invoice.invoice_no)

        client = get_mongo_client()
        try:
            hello = await client.admin.command("hello")
            is_replica_set = "setName" in hello
        except Exception:
            is_replica_set = False

        if is_replica_set:
            result_holder: list[InvoiceDoc] = []

            async def _cancel_callback(session: Any) -> None:
                updated = await self._do_cancel_writes(invoice, session=session)
                result_holder.append(updated)

            for attempt in range(_MAX_RETRIES):
                async with client.start_session() as session:
                    try:
                        await session.with_transaction(_cancel_callback)
                        return result_holder[-1]
                    except PyMongoError as exc:
                        if exc.has_error_label("TransientTransactionError") and attempt < _MAX_RETRIES - 1:
                            delay = _RETRY_BASE_DELAY * (2 ** attempt)
                            logger.warning("TransientTransactionError on cancel attempt %d; retrying in %.2fs", attempt + 1, delay)
                            result_holder.clear()
                            await asyncio.sleep(delay)
                            continue
                        raise
        else:
            raise BadRequestException("Cancellation requires MongoDB replica set rs0; no data was written.")

    async def _do_cancel_writes(self, invoice: InvoiceDoc, session: Any) -> InvoiceDoc:
        if not await self.repo.cancel_invoice(invoice.id, session=session):
            raise InvoiceAlreadyCancelledException(invoice.invoice_no)
        col_products = self.db["products"]
        col_inv_logs = self.db["inventory_logs"]
        inv_log_docs = []

        for item in invoice.items if get_settings().STOCK_TRACKING_ENABLED and invoice.stock_tracked is not False else ():
            if not item.product_id:
                continue
            pid = item.product_id
            product = await self.product_repo.get_by_id(pid)
            qty_before = product.stock if product else 0

            kwargs: dict[str, Any] = {}
            if session is not None:
                kwargs["session"] = session
            before = await col_products.find_one_and_update(
                {"_id": pid},
                {
                    "$inc": {"stock": item.qty},
                    "$set": {"updated_at": datetime.now(timezone.utc)},
                },
                **kwargs,
            )
            if not before:
                continue  # Deleted products retain invoice snapshots but have no stock to restore.
            qty_before = before["stock"]
            qty_after = qty_before + item.qty

            log = InventoryLogDoc(
                product_id=pid,
                invoice_id=invoice.id,
                change_type="INVOICE_CANCELLED",
                qty_before=qty_before,
                qty_change=item.qty,
                qty_after=qty_after,
                note=f"Cancelled invoice {invoice.invoice_no}",
            )
            inv_log_docs.append(log.to_mongo())

        if inv_log_docs:
            kwargs_logs: dict[str, Any] = {}
            if session is not None:
                kwargs_logs["session"] = session
            await col_inv_logs.insert_many(inv_log_docs, **kwargs_logs)

        # Update invoice status
        kwargs_inv: dict[str, Any] = {}
        if session is not None:
            kwargs_inv["session"] = session
        invoice.status = "Cancelled"
        return invoice

    # ------------------------------------------------------------------
    # Delete invoice
    # ------------------------------------------------------------------

    @observe("business", "invoice.delete")
    async def delete_invoice(self, invoice_id: str | UUID) -> None:
        """
        Hard-delete an invoice.

        Policy: only allowed if already Cancelled (to prevent accidental loss
        of audit trail for issued invoices). The counter is never decremented.
        """
        invoice = await self.get_invoice(invoice_id)
        if invoice.status != "Cancelled":
            raise BadRequestException(
                user_message=(
                    "Only cancelled invoices can be permanently deleted. "
                    "Cancel the invoice first, then delete it."
                ),
                detail=f"Attempted to hard-delete non-cancelled invoice {invoice.invoice_no}",
            )
        await self.db["invoices"].delete_one({"_id": invoice.id})
        emit("business", "INFO", __name__, "billing.cancelled_invoice_deleted", outcome="completed")
