"""
ShopManager OS — Invoice DTOs

Frontend API contract is preserved exactly.
Monetary fields are float on the wire (Decimal128 → float in service layer).
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Any, Optional, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from backend.modules.invoices.models import AmountSource, InvoiceTransport, LINE_AMOUNTS, LineAmount

if TYPE_CHECKING:
    from backend.modules.invoices.models import InvoiceDoc


# =============================================================================
# Request Schemas (Frontend → Backend)
# =============================================================================


class InvoiceItemCreate(BaseModel):
    product_id: Optional[UUID] = Field(default=None)
    description: str = Field(..., min_length=1, max_length=200)
    hsn: str = Field(..., min_length=1, max_length=20)
    qty: int = Field(..., gt=0)
    unit: Optional[str] = Field(default=None, max_length=20)
    rate: Decimal = Field(..., ge=0, allow_inf_nan=False)
    gst_rate: float = Field(..., ge=0, le=100)


class InvoiceCreate(InvoiceTransport):
    invoice_date: date
    status: Literal["Paid", "Credit"] = "Paid"

    customer_id: Optional[UUID] = Field(default=None)
    customer_name: str = Field(..., min_length=1, max_length=100)
    customer_phone: Optional[str] = Field(default=None, max_length=20)
    customer_address: Optional[str] = Field(default=None)
    customer_gstin: Optional[str] = Field(default=None, max_length=15)
    customer_state: Optional[str] = Field(default=None, max_length=50)
    customer_state_code: Optional[str] = Field(default=None, max_length=5)
    buyer_state_code: str | None = Field(default=None, max_length=5)
    signatory_name: str | None = None

    subtotal: float = Field(..., ge=0)
    cgst: float = Field(default=0.0, ge=0)
    sgst: float = Field(default=0.0, ge=0)
    igst: float = Field(default=0.0, ge=0)
    total: float = Field(..., ge=0)

    payment_method: Optional[str] = Field(default=None, max_length=50)
    items: list[InvoiceItemCreate] = Field(..., min_length=1)


class InvoicePreviewInput(InvoiceCreate):
    subtotal: float = 0
    total: float = 0
    items: list[InvoiceItemCreate] = Field(default_factory=list, max_length=500)


# =============================================================================
# Response Schemas (Backend → Frontend)
# =============================================================================


class InvoiceItemResponse(BaseModel):
    """
    Line-item response.
    Fields match the existing frontend contract exactly.
    MongoDB-only fields (taxable_amt etc.) are added as optional extras.
    """

    id: str
    product_id: Optional[str] = None
    description: str
    hsn: str
    qty: int
    unit: Optional[str] = None
    rate: float
    gst_rate: float
    # Extended fields (optional — not present in PG schema; harmless if None)
    taxable_amt: Optional[float] = None
    cgst_amt: Optional[float] = None
    sgst_amt: Optional[float] = None
    igst_amt: Optional[float] = None
    total_amt: Optional[float] = None
    amount_sources: dict[LineAmount, AmountSource] = Field(default_factory=dict)
    applied_rate: str | None = None
    applied_rate_basis: Literal["exclusive", "inclusive"] | None = None
    discount: float | None = None

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_item_doc(cls, item: Any) -> "InvoiceItemResponse":
        def _f(v: Any) -> Optional[float]:
            if v is None:
                return None
            if isinstance(v, Decimal):
                return round(float(v), 2)
            return round(float(v), 2)

        return cls(
            id=str(getattr(item, "id", "")),
            product_id=item.product_id,
            description=item.description,
            hsn=item.hsn,
            qty=item.qty,
            unit=item.unit,
            rate=_f(item.rate),
            gst_rate=float(item.gst_rate),
            taxable_amt=_f(getattr(item, "taxable_amt", None)),
            cgst_amt=_f(getattr(item, "cgst_amt", None)),
            sgst_amt=_f(getattr(item, "sgst_amt", None)),
            igst_amt=_f(getattr(item, "igst_amt", None)),
            total_amt=_f(getattr(item, "total_amt", None)),
            amount_sources={field: item.amount_source(field) for field in LINE_AMOUNTS},
            applied_rate=str(item.calculation.pricing.rate.amount) if item.calculation else str(item.rate),
            applied_rate_basis=item.calculation.pricing.rate.basis if item.calculation else None,
            discount=_f(item.calculation.discount) if item.calculation else None,
        )


class InvoiceResponse(BaseModel):
    """
    Invoice response.  Preserves existing frontend contract (all float amounts).
    """

    id: str
    invoice_no: str
    invoice_date: Any          # date or datetime — serialised as ISO string by FastAPI
    status: str
    customer_id: Optional[str] = None
    customer_name: str
    customer_phone: Optional[str] = None
    customer_address: Optional[str] = None
    customer_gstin: Optional[str] = None
    customer_state: Optional[str] = None
    customer_state_code: Optional[str] = None
    subtotal: float
    cgst: float
    sgst: float
    igst: float
    total: float
    payment_method: Optional[str] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    pricing_revision_id: str | None = None
    calculation_revision_id: str | None = None
    discount_total: float | None = None
    line_reconciliation: Literal["matched", "mismatch", "incomplete"] = "incomplete"

    items: list[InvoiceItemResponse] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_mongo_doc(cls, doc: "InvoiceDoc") -> "InvoiceResponse":
        """Convert an InvoiceDoc (Decimal fields) to a JSON-serialisable response."""

        def _f(v: Any) -> float:
            if isinstance(v, Decimal):
                return round(float(v), 2)
            return round(float(v or 0), 2)

        return cls(
            id=str(doc.id),
            invoice_no=doc.invoice_no,
            invoice_date=doc.invoice_date,
            status=doc.status,
            customer_id=doc.customer_id,
            customer_name=doc.customer_name,
            customer_phone=doc.customer_phone,
            customer_address=doc.customer_address,
            customer_gstin=doc.customer_gstin,
            customer_state=doc.customer_state,
            customer_state_code=doc.customer_state_code,
            subtotal=_f(doc.subtotal),
            cgst=_f(doc.cgst),
            sgst=_f(doc.sgst),
            igst=_f(doc.igst),
            total=_f(doc.total),
            payment_method=doc.payment_method,
            created_at=doc.created_at,
            updated_at=doc.updated_at,
            pricing_revision_id=doc.calculation.pricing_revision_id if doc.calculation else None,
            calculation_revision_id=doc.calculation.calculation_revision_id if doc.calculation else None,
            discount_total=_f(doc.calculation.discount_total) if doc.calculation else None,
            line_reconciliation=doc.line_reconciliation(),
            items=[InvoiceItemResponse.from_item_doc(i) for i in doc.items],
        )
