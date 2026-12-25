"""Bindings for the bundled A4 layout supplied with ShopManager."""

from hashlib import sha256
from pathlib import Path

from jinja2 import StrictUndefined
from jinja2.sandbox import ImmutableSandboxedEnvironment

from backend.modules.templates.custom import print_context
from backend.shared.validators.gstin_validator import STATE_CODE_NAMES


A4_DESIGN = Path(__file__).with_name("a4_invoice.html").read_text(encoding="utf-8")
_TEMPLATE = ImmutableSandboxedEnvironment(autoescape=True, undefined=StrictUndefined).from_string(A4_DESIGN)


def is_builtin_a4(content: str) -> bool:
    # Recognize existing database copies of the retired starter layout.
    return content == A4_DESIGN or sha256(content.encode()).hexdigest() == (
        "bcc5093fad096b3a44fb21cab915c2471ea21b595e6c8eedca07e5d55668d94b"
    )


def render_a4_design(invoice, settings):
    context = print_context(invoice, settings, "a4")
    shop, saved = context["shop"], context["invoice"]
    tax_context = invoice.calculation.tax_context if invoice.calculation else None
    supply = tax_context.place_of_supply if tax_context else None
    supply_name = STATE_CODE_NAMES.get(supply)
    rates = {item.gst_rate for item in invoice.items if item.gst_rate}
    gst_rate = next(iter(rates)) if len(rates) == 1 else None
    component_rate = f"{gst_rate / 2:g}" if gst_rate is not None else ""
    tax_amounts = {tax["label"]: tax["amount"] for tax in saved["tax_lines"]}

    return _TEMPLATE.render(
        shop_name=shop["name"], shop_address=shop["address"], shop_gstin=shop["gstin"],
        shop_phone=shop["phone"], shop_alt_phone=settings.get("shop", {}).get("altPhone", ""),
        invoice_number=saved["invoice_no"], invoice_date=invoice.invoice_date.strftime("%d/%m/%Y"),
        place_of_supply=f"{supply_name} ({supply})" if supply_name else supply or "",
        transportation_mode=invoice.transportation_mode or "", vehicle_number=invoice.vehicle_number or "",
        supply_datetime=invoice.supply_datetime.strftime("%d/%m/%Y %H:%M") if invoice.supply_datetime else "",
        buyer_name=saved["customer_name"], buyer_address=saved["customer_address"],
        buyer_state=saved["customer_state"],
        buyer_state_code=invoice.buyer_state_code or (invoice.customer_state_code if not tax_context else "") or "",
        buyer_gstin=saved["customer_gstin"], signatory_name=invoice.signatory_name or "",
        invoice_amount=saved["total"], invoice_amount_in_words=saved["amount_in_words"],
        cgst_rate=component_rate if "CGST" in tax_amounts else "",
        sgst_rate=component_rate if "SGST" in tax_amounts else "",
        igst_rate=f"{gst_rate:g}" if gst_rate is not None else "",
        cgst_amount=tax_amounts.get("CGST", ""), sgst_amount=tax_amounts.get("SGST", ""),
        igst_amount=tax_amounts.get("IGST", ""), items=[
            {"sl_no": index, "description": item["description"], "hsn_code": item["hsn"],
             "quantity": item["qty"], "unit_rate": item["rate"],
             "taxable_value": item["taxable_amt"], "amount": item["total_amt"]}
            for index, item in enumerate(saved["items"], start=1)
        ],
    )
