"""
Phase 4 Tests — ACID Billing Engine & Atomic Invoice Sequences

Tests:
  1. test_financial_year_key_april_cutoff
     - April 1 belongs to the new FY; March 31 belongs to the previous FY.

  2. test_next_invoice_number_increments_atomically
     - Two sequential calls produce consecutive numbers (mocked counter collection).

  3. test_peek_does_not_increment_counter
     - peek_next_invoice_number() does not advance the counter.

  4. test_billing_creates_invoice_and_deducts_stock
     - Full create_invoice() flow: invoice inserted, stock decremented, inv_log created.

  5. test_billing_raises_on_insufficient_stock
     - InsufficientStockException raised before any writes when stock is too low.

  6. test_cancel_restores_stock_and_logs
     - cancel_invoice() sets status=Cancelled, restores stock, writes INVOICE_CANCELLED log.

  7. test_cancel_already_cancelled_raises
     - Cancelling an already-cancelled invoice raises InvoiceAlreadyCancelledException.

  8. test_delete_non_cancelled_blocked
     - Hard-deleting a non-cancelled invoice raises BadRequestException.

  9. test_gst_amounts_embedded_in_items
     - taxable_amt, cgst_amt, sgst_amt, total_amt are pre-computed and stored on each item.

  10. test_financial_precision_decimal128_roundtrip
      - Monetary fields survive a to_mongo() → from_mongo() round-trip as Decimal.

All tests use the same FakeDB / FakeCollection infrastructure from Phase 3
(no network required; no real MongoDB).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.config.settings import get_settings
from backend.modules.invoices.dto import InvoiceCreate, InvoiceItemCreate, InvoiceResponse
from backend.modules.invoices.models import InvoiceDoc, InvoiceItemDoc, InventoryLogDoc
from backend.modules.invoices.service import InvoiceService, _decimal
from backend.modules.products.models import ProductDoc
from backend.shared.exceptions.app_exceptions import (
    BadRequestException,
    InsufficientStockException,
    InvoiceAlreadyCancelledException,
)
from backend.shared.utils.invoice_numbering import (
    _financial_year_key,
    next_invoice_number,
    peek_next_invoice_number,
)


# =============================================================================
# FakeDB / FakeCollection (re-used pattern from Phase 3)
# =============================================================================


class FakeCollection:
    def __init__(self):
        self._docs: dict[str, dict] = {}

    async def insert_one(self, doc: dict, **kwargs):
        self._docs[doc["_id"]] = dict(doc)

    async def insert_many(self, docs: list[dict], **kwargs):
        for doc in docs:
            self._docs[doc["_id"]] = dict(doc)

    async def find_one(self, query: dict, **kwargs) -> dict | None:
        for doc in self._docs.values():
            if _matches(doc, query):
                return dict(doc)
        return None

    async def find_one_and_update(self, query: dict, update: dict,
                                   upsert=False, return_document=None, **kwargs) -> dict | None:
        from pymongo import ReturnDocument
        for key, doc in self._docs.items():
            if _matches(doc, query):
                before = dict(doc)
                _apply_update(doc, update)
                return dict(doc) if return_document == ReturnDocument.AFTER else before

        # Upsert
        if upsert:
            new_id = query.get("_id", str(uuid.uuid4()))
            new_doc = {"_id": new_id}
            _apply_update(new_doc, update)
            self._docs[new_id] = new_doc
            if return_document == ReturnDocument.BEFORE:
                return None
            return dict(new_doc)
        return None

    async def update_one(self, query: dict, update: dict, **kwargs):
        for doc in self._docs.values():
            if _matches(doc, query):
                _apply_update(doc, update)
                r = MagicMock()
                r.modified_count = 1
                return r
        r = MagicMock()
        r.modified_count = 0
        return r

    async def delete_one(self, query: dict, **kwargs):
        for key in list(self._docs.keys()):
            if _matches(self._docs[key], query):
                del self._docs[key]
                return

    async def count_documents(self, query: dict, **kwargs) -> int:
        return sum(1 for d in self._docs.values() if _matches(d, query))

    def find(self, query=None):
        return _FakeCursor(self._docs, query or {})


class _FakeCursor:
    def __init__(self, docs: dict, query: dict):
        self._docs = [d for d in docs.values() if _matches(d, query)]

    def sort(self, *args, **kwargs):
        return self

    def skip(self, n):
        self._docs = self._docs[n:]
        return self

    def limit(self, n):
        self._docs = self._docs[:n] if n else self._docs
        return self

    async def to_list(self, length=None):
        return list(self._docs[:length]) if length else list(self._docs)


class FakeDB:
    def __init__(self):
        self._cols: dict[str, FakeCollection] = {}

    def __getitem__(self, name: str) -> FakeCollection:
        if name not in self._cols:
            self._cols[name] = FakeCollection()
        return self._cols[name]


def _matches(doc: dict, query: dict) -> bool:
    for field, condition in query.items():
        val = doc.get(field)
        if isinstance(condition, dict):
            for op, expected in condition.items():
                if op == "$gte" and not (val is not None and val >= expected):
                    return False
                elif op == "$gt" and not (val is not None and val > expected):
                    return False
                elif op == "$ne" and val == expected:
                    return False
        else:
            if val != condition:
                return False
    return True


def _apply_update(doc: dict, update: dict) -> None:
    if "$set" in update:
        doc.update(update["$set"])
    if "$inc" in update:
        for field, delta in update["$inc"].items():
            doc[field] = doc.get(field, 0) + delta


# =============================================================================
# Helpers
# =============================================================================


async def _make_product(fake_db: FakeDB, stock: int = 10) -> ProductDoc:
    pid = str(uuid.uuid4())
    product = ProductDoc(
        id=pid,
        name="Test Widget",
        hsn="1234",
        price=Decimal("100.00"),
        stock=stock,
        unit="pcs",
        gst_rate=18.0,
    )
    await fake_db["products"].insert_one(product.to_mongo())
    return product


def _make_invoice_create(product_id: str | None = None, qty: int = 2) -> InvoiceCreate:
    return InvoiceCreate(
        invoice_date=date(2026, 7, 15),
        status="Paid",
        customer_name="Test Customer",
        subtotal=200.0,
        cgst=18.0,
        sgst=18.0,
        igst=0.0,
        total=236.0,
        payment_method="Cash",
        items=[
            InvoiceItemCreate(
                product_id=uuid.UUID(product_id) if product_id else None,
                description="Test Widget",
                hsn="1234",
                qty=qty,
                unit="pcs",
                rate=100.0,
                gst_rate=18.0,
            )
        ],
    )


# Patch replica-set detection to always return False (standalone mode for tests)
async def _standalone_hello(*args, **kwargs):
    return {}


# =============================================================================
# Test 1 — Financial year key April cutoff
# =============================================================================


def test_financial_year_key_april_cutoff():
    # March 31, 2026 → FY2025_26
    march = datetime(2026, 3, 31, tzinfo=timezone.utc)
    key = _financial_year_key("INV", march)
    assert key == "INV_FY2025_26"

    # April 1, 2026 → FY2026_27
    april = datetime(2026, 4, 1, tzinfo=timezone.utc)
    key2 = _financial_year_key("INV", april)
    assert key2 == "INV_FY2026_27"


# =============================================================================
# Test 2 — Counter increments atomically
# =============================================================================


@pytest.mark.asyncio
async def test_next_invoice_number_increments_atomically():
    db = FakeDB()
    ref = datetime(2026, 7, 1, tzinfo=timezone.utc)

    n1 = await next_invoice_number(db, prefix="INV", reset_policy="financial_year", dt=ref)
    n2 = await next_invoice_number(db, prefix="INV", reset_policy="financial_year", dt=ref)
    n3 = await next_invoice_number(db, prefix="INV", reset_policy="financial_year", dt=ref)

    assert n1.endswith("-00001"), f"Expected -00001, got {n1}"
    assert n2.endswith("-00002"), f"Expected -00002, got {n2}"
    assert n3.endswith("-00003"), f"Expected -00003, got {n3}"

    # All share the same FY prefix
    assert n1.startswith("INV_FY2026_27")


# =============================================================================
# Test 3 — Peek does not increment counter
# =============================================================================


@pytest.mark.asyncio
async def test_peek_does_not_increment_counter():
    db = FakeDB()
    ref = datetime(2026, 7, 1, tzinfo=timezone.utc)

    preview1 = await peek_next_invoice_number(db, prefix="INV", reset_policy="financial_year", dt=ref)
    preview2 = await peek_next_invoice_number(db, prefix="INV", reset_policy="financial_year", dt=ref)

    # Both peeks should predict the same number (counter not advanced)
    assert preview1 == preview2
    assert preview1.endswith("-00001")

    # Now actually allocate
    actual = await next_invoice_number(db, prefix="INV", reset_policy="financial_year", dt=ref)
    assert actual.endswith("-00001"), "First real allocation should still be -00001"


# =============================================================================
# Shared patch context for all billing tests
# =============================================================================

from contextlib import asynccontextmanager
from unittest.mock import patch, AsyncMock


@asynccontextmanager
async def billing_context(db):
    """
    Patches:
      1. get_mongo_client() admin.command → standalone (no setName).
      2. backend.config.database.get_database → returns FakeDB.
      3. SettingsRepository.get_settings → returns {} (default prefix/policy).
    """
    with patch("backend.modules.invoices.service.get_mongo_client") as mock_client, \
         patch("backend.config.database.get_database", return_value=db), \
         patch("backend.modules.settings.repository.SettingsRepository.get_settings",
               new_callable=AsyncMock, return_value={}):
        mock_admin = AsyncMock()
        mock_admin.command = AsyncMock(return_value={"setName": "rs0"})
        mock_client.return_value.admin = mock_admin
        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self, *args): pass
            async def with_transaction(self, callback): return await callback(self)
        mock_client.return_value.start_session.return_value = Session()
        yield


# =============================================================================
# Test 4 — Billing creates invoice and deducts stock
# =============================================================================


@pytest.mark.asyncio
async def test_billing_creates_invoice_and_deducts_stock(monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    db = FakeDB()
    product = await _make_product(db, stock=10)

    async with billing_context(db):
        svc = InvoiceService(db)
        data = _make_invoice_create(product_id=product.id, qty=3)
        resp = await svc.create_invoice(data)

    assert resp.invoice_no.startswith("INV_FY2026_27")
    assert resp.status == "Paid"
    assert resp.customer_name == "Test Customer"

    # Stock should be 10 - 3 = 7
    prod_doc = db["products"]._docs[product.id]
    assert prod_doc["stock"] == 7

    # InventoryLog should have one entry
    assert len(db["inventory_logs"]._docs) == 1
    log = list(db["inventory_logs"]._docs.values())[0]
    assert log["change_type"] == "INVOICE_CREATED"
    assert log["qty_change"] == -3
    assert log["qty_after"] == 7


# =============================================================================
# Test 5 — Billing raises InsufficientStockException
# =============================================================================


@pytest.mark.asyncio
async def test_billing_raises_on_insufficient_stock(monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    db = FakeDB()
    product = await _make_product(db, stock=1)  # Only 1 in stock

    async with billing_context(db):
        svc = InvoiceService(db)
        data = _make_invoice_create(product_id=product.id, qty=5)  # Need 5

        with pytest.raises(InsufficientStockException):
            await svc.create_invoice(data)

    # No invoice should have been created
    assert len(db["invoices"]._docs) == 0
    # Stock unchanged
    assert db["products"]._docs[product.id]["stock"] == 1


# =============================================================================
# Test 6 — Cancel restores stock and logs INVOICE_CANCELLED
# =============================================================================


@pytest.mark.asyncio
async def test_cancel_restores_stock_and_logs(monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    db = FakeDB()
    product = await _make_product(db, stock=10)

    async with billing_context(db):
        svc = InvoiceService(db)
        data = _make_invoice_create(product_id=product.id, qty=3)
        created = await svc.create_invoice(data)

        # Stock is now 7
        assert db["products"]._docs[product.id]["stock"] == 7

        # Cancel the invoice
        cancelled = await svc.cancel_invoice(created.id)

    assert cancelled.status == "Cancelled"

    # Stock restored to 10
    assert db["products"]._docs[product.id]["stock"] == 10

    # Two inventory log entries: INVOICE_CREATED + INVOICE_CANCELLED
    logs = list(db["inventory_logs"]._docs.values())
    assert len(logs) == 2
    change_types = {log["change_type"] for log in logs}
    assert "INVOICE_CREATED" in change_types
    assert "INVOICE_CANCELLED" in change_types


# =============================================================================
# Test 7 — Cancel already-cancelled invoice raises
# =============================================================================


@pytest.mark.asyncio
async def test_cancel_already_cancelled_raises():
    db = FakeDB()

    async with billing_context(db):
        svc = InvoiceService(db)
        data = _make_invoice_create(qty=1)
        created = await svc.create_invoice(data)
        await svc.cancel_invoice(created.id)  # First cancel

        with pytest.raises(InvoiceAlreadyCancelledException):
            await svc.cancel_invoice(created.id)  # Second cancel


# =============================================================================
# Test 8 — Hard-delete non-cancelled invoice blocked
# =============================================================================


@pytest.mark.asyncio
async def test_delete_non_cancelled_blocked():
    db = FakeDB()

    async with billing_context(db):
        svc = InvoiceService(db)
        data = _make_invoice_create(qty=1)
        created = await svc.create_invoice(data)

        with pytest.raises(BadRequestException):
            await svc.delete_invoice(created.id)


# =============================================================================
# Test 9 — GST amounts embedded in items
# =============================================================================


@pytest.mark.asyncio
async def test_gst_amounts_embedded_in_items():
    db = FakeDB()

    async with billing_context(db):
        svc = InvoiceService(db)
        # qty=2, rate=500, gst=18 → taxable=1000, cgst=90, sgst=90, total=1180
        data = InvoiceCreate(
            invoice_date=date(2026, 7, 15),
            status="Paid",
            customer_name="GST Tester",
            subtotal=1000.0,
            cgst=90.0,
            sgst=90.0,
            igst=0.0,
            total=1180.0,
            items=[InvoiceItemCreate(
                description="Premium Widget",
                hsn="8471",
                qty=2,
                rate=500.0,
                gst_rate=18.0,
            )],
        )
        resp = await svc.create_invoice(data)

    assert len(resp.items) == 1
    item = resp.items[0]
    assert item.taxable_amt == 1000.0
    assert item.cgst_amt == 90.0
    assert item.sgst_amt == 90.0
    assert item.total_amt == 1180.0


# =============================================================================
# Test 10 — Decimal128 round-trip precision
# =============================================================================


def test_financial_precision_decimal128_roundtrip():
    """
    InvoiceDoc with Decimal amounts → to_mongo() → from_mongo() must
    preserve Decimal precision (not lose precision through float).
    """
    from bson.decimal128 import Decimal128

    item = InvoiceItemDoc(
        description="Precision Test",
        hsn="9999",
        qty=1,
        unit="pcs",
        rate=Decimal("99.99"),
        gst_rate=18.0,
        taxable_amt=Decimal("99.99"),
        cgst_amt=Decimal("8.9991"),
        sgst_amt=Decimal("8.9991"),
        igst_amt=Decimal("0"),
        total_amt=Decimal("117.9882"),
    )

    bson_dict = item.to_mongo()

    # Decimal128 in BSON
    assert isinstance(bson_dict["rate"], Decimal128)
    assert isinstance(bson_dict["taxable_amt"], Decimal128)

    # Round-trip
    from backend.shared.database.mongo_model import convert_from_bson_types
    restored = convert_from_bson_types(bson_dict)
    # After round-trip, rate is Decimal (not float)
    assert isinstance(restored["rate"], Decimal)
    assert restored["rate"] == Decimal("99.99")
    assert restored["cgst_amt"] == Decimal("8.9991")


# =============================================================================
# Test 11 — Concurrent invoice numbering produces unique gapless sequence
# =============================================================================


@pytest.mark.asyncio
async def test_concurrent_invoice_numbering_no_duplicates():
    import asyncio
    db = FakeDB()
    ref = datetime(2026, 7, 1, tzinfo=timezone.utc)

    results = await asyncio.gather(
        *[
            next_invoice_number(db, prefix="INV", reset_policy="financial_year", dt=ref)
            for _ in range(20)
        ]
    )

    assert len(set(results)) == 20, "Concurrent allocations must produce 20 unique numbers"
    expected = {f"INV_FY2026_27-{i:05d}" for i in range(1, 21)}
    assert set(results) == expected


# =============================================================================
# Test 12 — Replica-set transaction retry on TransientTransactionError
# =============================================================================


@pytest.mark.asyncio
async def test_replica_set_transaction_retry_on_transient_error(monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    from pymongo.errors import PyMongoError

    db = FakeDB()
    product = await _make_product(db, stock=10)

    class TransientErr(PyMongoError):
        def has_error_label(self, label: str) -> bool:
            return label == "TransientTransactionError"

    attempts = 0

    class FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def with_transaction(self, callback):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise TransientErr("Simulated transient write conflict")
            return await callback(self)

    with patch("backend.modules.invoices.service.get_mongo_client") as mock_client, \
         patch("backend.config.database.get_database", return_value=db), \
         patch("backend.modules.settings.repository.SettingsRepository.get_settings",
               new_callable=AsyncMock, return_value={}):
        mock_admin = AsyncMock()
        mock_admin.command = AsyncMock(return_value={"setName": "rs0"})
        mock_client.return_value.admin = mock_admin
        mock_client.return_value.start_session = MagicMock(side_effect=lambda: FakeSession())

        svc = InvoiceService(db)
        data = _make_invoice_create(product_id=product.id, qty=2)
        resp = await svc.create_invoice(data)

    assert attempts == 2, f"Expected 2 attempts (1 transient retry), got {attempts}"
    assert resp.invoice_no.startswith("INV_FY2026_27")
    assert db["products"]._docs[product.id]["stock"] == 8
