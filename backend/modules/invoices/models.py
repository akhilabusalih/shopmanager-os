"""
ShopManager OS — Invoice, InvoiceItem & InventoryLog Document Models (MongoDB)
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Optional

from pydantic import Field

from backend.shared.database.mongo_model import (
    BaseMongoModel,
    convert_from_bson_types,
    convert_to_bson_types,
)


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

    def to_mongo(self) -> dict:
        data = self.model_dump(by_alias=False)
        return convert_to_bson_types(data)


class InvoiceDoc(BaseMongoModel):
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

    subtotal: Decimal = Field(default=Decimal("0"))
    cgst: Decimal = Field(default=Decimal("0"))
    sgst: Decimal = Field(default=Decimal("0"))
    igst: Decimal = Field(default=Decimal("0"))
    total: Decimal = Field(default=Decimal("0"))

    payment_method: Optional[str] = Field(default=None)
    items: list[InvoiceItemDoc] = Field(default_factory=list)

    def to_mongo(self) -> dict:
        data = super().to_mongo()
        data["items"] = [item.to_mongo() for item in self.items]
        return data

    @classmethod
    def from_mongo(cls, data: dict | None) -> "InvoiceDoc | None":
        if not data:
            return None
        doc = dict(data)
        if "_id" in doc:
            doc["id"] = str(doc.pop("_id"))
        doc = convert_from_bson_types(doc)
        raw_items = doc.pop("items", [])
        invoice = cls.model_validate(doc)
        invoice.items = [
            InvoiceItemDoc.model_validate(convert_from_bson_types(i))
            for i in raw_items
        ]
        return invoice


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
