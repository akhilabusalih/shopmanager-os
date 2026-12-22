"""The approved staging calculation with an optional pre-tax line discount."""

from decimal import Decimal, ROUND_HALF_UP, localcontext
from typing import Annotated

from pydantic import Field

from backend.modules.billing.models import (
    BillingValue,
    CalculationRevision,
    Identifier,
    InvoiceCalculation,
    LineCalculation,
    LinePricing,
    MoneyZero,
    Percent,
    PricingRevision,
    SellingRate,
    TaxContext,
)
from backend.modules.invoices.models import InvoiceItemDoc
from backend.shared.exceptions.app_exceptions import ValidationException
from backend.shared.utils.gst_service import round_money, round_split_gst


class PricedLine(BillingValue):
    id: Identifier
    product_id: Identifier | None = None
    description: Annotated[str, Field(min_length=1, max_length=200)]
    hsn: Annotated[str, Field(min_length=1, max_length=20)]
    qty: Annotated[int, Field(strict=True, gt=0, le=999999999)]
    unit: Annotated[str, Field(min_length=1, max_length=20)]
    gst_percent: Percent
    pricing: LinePricing


class CalculatedInvoice(BillingValue):
    items: tuple[InvoiceItemDoc, ...]
    subtotal: Decimal
    cgst: Decimal
    sgst: Decimal
    igst: Decimal
    total: Decimal
    calculation: InvoiceCalculation


def effective_rate(rate: SellingRate, gst_percent: Decimal) -> Decimal:
    if rate.basis == "exclusive":
        return rate.amount
    # Match the previous browser's IEEE-754 division and positive toFixed(4).
    return Decimal.from_float(float(rate.amount) / (1 + float(gst_percent) / 100)).quantize(
        Decimal("0.0001"), rounding=ROUND_HALF_UP,
    )


def calculate_invoice(
    lines: list[PricedLine], pricing: PricingRevision, policy: CalculationRevision, tax: TaxContext,
) -> CalculatedInvoice:
    if not 1 <= len(lines) <= 500 or len({line.id for line in lines}) != len(lines):
        raise ValidationException("An invoice must have between 1 and 500 distinct lines.")

    items = []
    subtotal = cgst = sgst = igst = discount_total = MoneyZero
    percent = policy.line_discount.percent if policy.line_discount else MoneyZero
    interstate = tax.place_of_supply != tax.seller_state
    with localcontext() as context:
        context.prec = 48
        for line in lines:
            if line.pricing.revision_id != pricing.id:
                raise ValidationException("The line was priced using a different pricing revision.")
            rate = effective_rate(line.pricing.rate, line.gst_percent)
            base = rate * line.qty
            if base > Decimal("999999999.99"):
                raise ValidationException("An invoice line exceeds the supported amount.")
            discount = round_money(base * percent / 100)
            if discount > base:
                raise ValidationException("The rounded line discount exceeds its taxable base.")
            taxable, tax_half = round_split_gst(base - discount, line.gst_percent)
            items.append(InvoiceItemDoc(
                id=line.id, product_id=line.product_id, description=line.description, hsn=line.hsn,
                qty=line.qty, unit=line.unit, rate=rate, gst_rate=float(line.gst_percent),
                taxable_amt=taxable, cgst_amt=MoneyZero if interstate else tax_half,
                sgst_amt=MoneyZero if interstate else tax_half, igst_amt=tax_half * 2 if interstate else MoneyZero,
                total_amt=taxable + tax_half * 2,
                calculation=LineCalculation(
                    pricing=line.pricing, effective_rate=rate, gst_percent=line.gst_percent, discount=discount,
                ),
            ))
            subtotal += taxable
            discount_total += discount
            if interstate:
                igst += tax_half * 2
            else:
                cgst += tax_half
                sgst += tax_half

        total = subtotal + cgst + sgst + igst
        if total > Decimal("999999999.99") or discount_total > Decimal("999999999.99"):
            raise ValidationException("The invoice exceeds the supported amount.")
    return CalculatedInvoice(
        items=tuple(items), subtotal=subtotal, cgst=cgst, sgst=sgst, igst=igst, total=total,
        calculation=InvoiceCalculation(
            pricing_revision_id=pricing.id, calculation_revision_id=policy.id,
            calculator_version=policy.calculator_version, tax_context=tax, discount_total=discount_total,
        ),
    )
