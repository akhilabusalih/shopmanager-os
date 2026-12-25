"""
ShopManager OS — Invoice, InvoiceItem & InventoryLog Document Models (MongoDB)
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field, StringConstraints, model_validator

from backend.modules.billing.models import InvoiceCalculation, LineCalculation, MoneyZero
from backend.shared.database.mongo_model import (
    BaseMongoModel,
    convert_from_bson_types,
    convert_to_bson_types,
)

LineAmount = Literal["taxable_amt", "cgst_amt", "sgst_amt", "igst_amt", "total_amt"]
AmountSource = Literal["original", "stored_unverified", "reconstructed", "unavailable"]
LINE_AMOUNTS: tuple[LineAmount, ...] = ("taxable_amt", "cgst_amt", "sgst_amt", "igst_amt", "total_amt")
INVOICE_AMOUNTS = ("subtotal", "cgst", "sgst", "igst", "total")


class InvoiceItemDoc(BaseMongoModel):
    """Embedded line-item inside an InvoiceDoc."""

    id: str = Field(default_factory=lambda: str(uuid.uuid4()), description="Item UUID.")
    product_id: Optional[str] = Field(default=None, description="Product _id if linked.")
    description: str = Field(..., description="Product name snapshot at billing time.")
    hsn: str = Field(..., description="HSN code snapshot.")
    qty: int = Field(..., gt=0, description="Quantity sold.")
    unit: Optional[str] = Field(default=None, description="Unit of measure.")
    rate: Decimal = Field(..., description="Unit price (ex-GST) in INR.")
    gst_rate: float = Field(..., description="GST rate percentage (e.g. 18.0).")
    taxable_amt: Decimal = Field(default=Decimal("0"), description="qty × rate.")
    cgst_amt: Decimal = Field(default=Decimal("0"), description="CGST component.")
    sgst_amt: Decimal = Field(default=Decimal("0"), description="SGST component.")
    igst_amt: Decimal = Field(default=Decimal("0"), description="IGST component (inter-state).")
    total_amt: Decimal = Field(default=Decimal("0"), description="Total including GST.")
    calculation: LineCalculation | None = None
    amount_sources: dict[LineAmount, AmountSource] = Field(default_factory=dict)

    def amount_source(self, field: LineAmount) -> AmountSource:
        if self.calculation is not None:
            return "original"
        if field not in self.model_fields_set:
            return "unavailable"
        return self.amount_sources.get(field, "stored_unverified")

    def to_mongo(self) -> dict:
        excluded = set()
        if self.calculation is None:
            excluded.add("calculation")
            excluded.update(set(LINE_AMOUNTS) - self.model_fields_set)
        if not self.amount_sources:
            excluded.add("amount_sources")
        data = self.model_dump(by_alias=False, exclude=excluded)
        return convert_to_bson_types(data)


class InvoiceTransport(BaseModel):
    transportation_mode: Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None = None
    vehicle_number: Annotated[str, StringConstraints(strip_whitespace=True, max_length=32)] | None = None
    supply_datetime: datetime | None = None


class InvoiceDoc(BaseMongoModel, InvoiceTransport):
    """MongoDB document model for the 'invoices' collection."""

    invoice_no: str = Field(..., description="Atomic sequential number e.g. INV_FY2026_27-00001.")
    invoice_date: datetime = Field(..., description="Billing date (UTC midnight).")
    status: str = Field(default="Paid", description="Paid | Credit | Cancelled.")

    customer_id: Optional[str] = Field(default=None)
    customer_name: str = Field(..., description="Customer name at billing time.")
    customer_phone: Optional[str] = Field(default=None)
    customer_address: Optional[str] = Field(default=None)
    customer_gstin: Optional[str] = Field(default=None)
    customer_state: Optional[str] = Field(default=None)
    customer_state_code: Optional[str] = Field(default=None)
    buyer_state_code: str | None = None
    signatory_name: str | None = None
    stock_tracked: bool | None = None

    subtotal: Decimal = Field(default=Decimal("0"))
    cgst: Decimal = Field(default=Decimal("0"))
    sgst: Decimal = Field(default=Decimal("0"))
    igst: Decimal = Field(default=Decimal("0"))
    total: Decimal = Field(default=Decimal("0"))

    payment_method: Optional[str] = Field(default=None)
    items: list[InvoiceItemDoc] = Field(default_factory=list)
    calculation: InvoiceCalculation | None = None
    checkout_attempt_id: str | None = None

    def line_reconciliation(self) -> Literal["matched", "mismatch", "incomplete"]:
        unverified = False
        for header, line in zip(INVOICE_AMOUNTS, LINE_AMOUNTS):
            if header not in self.model_fields_set or not self.items or any(item.amount_source(line) == "unavailable" for item in self.items):
                unverified = True
            elif getattr(self, header) != sum((getattr(item, line) for item in self.items), MoneyZero):
                return "mismatch"
        return "incomplete" if unverified else "matched"

    @model_validator(mode="after")
    def verify_calculation_snapshot(self):
        snapshot = self.calculation
        if snapshot is None:
            if any(item.calculation is not None for item in self.items):
                raise ValueError("Line calculations require an invoice calculation snapshot")
            return self

        if not self.items or len({item.id for item in self.items}) != len(self.items):
            raise ValueError("Invoice calculation requires distinct line IDs")
        if not set(INVOICE_AMOUNTS).issubset(self.model_fields_set):
            raise ValueError("The invoice calculation requires all saved invoice amounts")
        discounts = MoneyZero
        interstate = snapshot.tax_context.seller_state != snapshot.tax_context.place_of_supply
        for item in self.items:
            line = item.calculation
            if line is None or line.pricing.revision_id != snapshot.pricing_revision_id:
                raise ValueError("Line pricing revision does not match the invoice")
            if not set(LINE_AMOUNTS).issubset(item.model_fields_set):
                raise ValueError("The invoice calculation requires all saved line amounts")
            amounts = (getattr(item, field) for field in LINE_AMOUNTS)
            if any(not amount.is_finite() or amount < 0 or amount > Decimal("999999999.99")
                   or amount.quantize(MoneyZero) != amount for amount in amounts):
                raise ValueError("Saved line amounts must be nonnegative whole paise")
            if item.rate != line.effective_rate or Decimal(str(item.gst_rate)) != line.gst_percent:
                raise ValueError("Line rate and tax must match the calculation snapshot")
            if item.total_amt != item.taxable_amt + item.cgst_amt + item.sgst_amt + item.igst_amt:
                raise ValueError("Line calculation does not add up")
            if (interstate and (item.cgst_amt or item.sgst_amt)) or (not interstate and item.igst_amt):
                raise ValueError("Line tax components do not match the invoice place of supply")
            discounts += line.discount
        for header, line_field in zip(INVOICE_AMOUNTS, LINE_AMOUNTS):
            if getattr(self, header) != sum((getattr(item, line_field) for item in self.items), MoneyZero):
                raise ValueError("Invoice totals do not match the saved line calculations")
        if snapshot.discount_total != discounts:
            raise ValueError("Invoice discount does not match the saved line calculations")
        return self

    def to_mongo(self) -> dict:
        data = super().to_mongo()
        if self.calculation is None:
            data.pop("calculation", None)
        if self.checkout_attempt_id is None:
            data.pop("checkout_attempt_id", None)
        data["items"] = [item.to_mongo() for item in self.items]
        return data

    @classmethod
    def from_mongo(cls, data: dict | None) -> "InvoiceDoc | None":
        if not data:
            return None
        doc = dict(data)
        if "_id" in doc:
            doc["id"] = str(doc.pop("_id"))
        return cls.model_validate(convert_from_bson_types(doc))


class InventoryLogDoc(BaseMongoModel):
    """MongoDB document model for the 'inventory_logs' collection."""

    product_id: str = Field(..., description="Product _id.")
    invoice_id: Optional[str] = Field(default=None, description="Invoice _id if triggered by billing.")
    change_type: str = Field(..., description="INVOICE_CREATED | INVOICE_CANCELLED | MANUAL_ADJUSTMENT.")
    qty_before: int = Field(..., description="Stock before this change.")
    qty_change: int = Field(..., description="Delta (negative = reduction, positive = addition).")
    qty_after: int = Field(..., description="Stock after this change.")
    note: Optional[str] = Field(default=None, description="Human-readable context.")


Invoice = InvoiceDoc
InvoiceItem = InvoiceItemDoc
