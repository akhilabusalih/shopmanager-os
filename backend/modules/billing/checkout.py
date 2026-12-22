"""Authoritative quote construction for the versioned checkout."""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
from typing import Annotated, Any, Literal
from uuid import UUID

import jwt
from pydantic import Field, model_validator

from backend.config.settings import get_settings
from backend.modules.billing.calculator import CalculatedInvoice, PricedLine, calculate_invoice
from backend.modules.billing.models import (
    BillingConfiguration, BillingValue, Identifier, Percent, PriceOverride, SellingRate, TaxContext,
)
from backend.modules.billing.money_words import inr_words
from backend.modules.billing.pricing import CatalogRate, PriceResolver
from backend.modules.billing.repository import BillingRepository
from backend.modules.customers.models import CustomerDoc
from backend.modules.invoices.dto import InvoiceCreate, InvoiceItemCreate
from backend.modules.invoices.models import InvoiceTransport
from backend.modules.products.models import ProductDoc
from backend.modules.settings.repository import SHOP_SETTINGS_KEY, SettingsRepository
from backend.monitoring.instrumentation import observe
from backend.shared.exceptions.app_exceptions import ConflictException, NotFoundException, ValidationException
from backend.shared.middleware.auth_guard import AuthenticatedUser
from backend.shared.validators.gstin_validator import VALID_STATE_CODES

OWNER_ROLES = {"admin", "administrator", "billing_owner"}


class ManualItem(BillingValue):
    description: Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
    hsn: Annotated[str, Field(min_length=1, max_length=20)]
    unit: Annotated[str, Field(min_length=1, max_length=20)]
    rate: SellingRate
    gst_percent: Percent


class CheckoutItem(BillingValue):
    id: UUID
    product_id: UUID | None = None
    qty: Annotated[int, Field(strict=True, gt=0, le=999999999)]
    manual: ManualItem | None = None
    override: PriceOverride | None = None

    @model_validator(mode="after")
    def require_one_source(self):
        if (self.product_id is None) == (self.manual is None):
            raise ValueError("Select a product or enter a manual item")
        if self.override and self.product_id is None:
            raise ValueError("Overrides apply to catalog items")
        return self


class CheckoutInput(InvoiceTransport, BillingValue):
    checkout_attempt_id: UUID
    cart_revision: Annotated[int, Field(strict=True, ge=0)]
    invoice_date: date
    payment_method: Literal["cash", "upi", "bank", "credit"]
    supply: Literal["store", "customer_delivery"]
    customer_id: UUID | None = None
    walkin_name: Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")] | None = None
    walkin_phone: Annotated[str, Field(max_length=20)] | None = None
    profile_id: Identifier | None = None
    items: list[CheckoutItem] = Field(min_length=1, max_length=500)

    def fingerprint_values(self) -> dict:
        # Preserve idempotency for sales saved before optional transport fields were added.
        return self.model_dump(mode="json", exclude={
            field for field in InvoiceTransport.model_fields if getattr(self, field) is None
        })

    @model_validator(mode="after")
    def validate_customer(self):
        if (self.customer_id is None) == (self.walkin_name is None):
            raise ValueError("Select a saved customer or enter a walk-in name")
        if self.supply == "customer_delivery" and self.customer_id is None:
            raise ValueError("Delivery billing needs a customer with a verified address")
        return self


class SubmitCheckout(BillingValue):
    sale: CheckoutInput
    quote_ref: Annotated[str, Field(min_length=1, max_length=4096)]


def fingerprint(values: dict) -> str:
    canonical = json.dumps(values, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return sha256(canonical.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class PreparedCheckout:
    configuration: BillingConfiguration
    invoice: InvoiceCreate
    result: CalculatedInvoice
    numbering: dict
    products: dict[str, ProductDoc]

    def public_breakdown(self) -> dict:
        data = self.result.model_dump(mode="json", exclude={"items": {"__all__": {
            "created_at": True, "updated_at": True,
            "calculation": {"pricing": {"override_by", "override_reason", "manual_by"}},
        }}})
        return {**data, "amount_in_words": inr_words(self.result.total)}

    def digest(self, data: CheckoutInput, *, legacy: bool = False) -> str:
        excluded = {*InvoiceTransport.model_fields, "buyer_state_code", "signatory_name"} if legacy else set()
        return fingerprint({
            "sale": data.fingerprint_values(),
            "invoice": self.invoice.model_dump(mode="json", exclude=excluded),
            "result": self.result.model_dump(mode="json", exclude={"items": {"__all__": {"created_at", "updated_at"}}}),
            "numbering": self.numbering,
            "restore": self.configuration.restore_generation,
        })


async def fence_checkout_inputs(db: Any, data: CheckoutInput) -> None:
    # MongoDB snapshot reads alone cannot detect a later write to a read-only document.
    # Stock writes already fence the product rows. Force a write on the other sources
    # so concurrent settings/customer updates participate in the same conflict check.
    await db["app_settings"].update_one({"_id": SHOP_SETTINGS_KEY}, {"$inc": {"billing_sale_fence": 1}})
    if data.customer_id is not None:
        await db["customers"].update_one({"_id": str(data.customer_id)}, {"$inc": {"billing_sale_fence": 1}})


@observe("business", "billing.quote_prepare", metrics_only_success=True)
async def prepare_checkout(db: Any, data: CheckoutInput, actor: AuthenticatedUser) -> PreparedCheckout:
    product_ids = sorted({str(item.product_id) for item in data.items if item.product_id is not None})
    repository = BillingRepository(db)
    configuration, pricing, calculation = await repository.get_active_pair(data.profile_id, product_ids=product_ids)
    if configuration is None:
        raise NotFoundException("Versioned checkout is not active for this shop.")
    if not pricing or not calculation:
        raise ConflictException("The active billing configuration is incomplete. Ask the owner to check it.")

    settings = await SettingsRepository(db).get_settings() or {}
    seller = settings.get("gst", {}).get("stateCode")
    customer = None
    if data.customer_id is not None:
        customer = CustomerDoc.from_mongo(await db["customers"].find_one({"_id": str(data.customer_id)}))
        if customer is None:
            raise ValidationException("The selected customer is no longer available.")
    delivered = data.supply == "customer_delivery"
    if delivered and (customer is None or not customer.address.strip()):
        raise ValidationException("Record and verify the customer's delivery address before quoting GST.")
    destination = customer.state_code if delivered and customer else seller
    if not all(isinstance(code, str) and code in VALID_STATE_CODES for code in (seller, destination)):
        raise ValidationException("Verify the seller state and place of supply before quoting GST.")
    tax = TaxContext(seller_state=seller, place_of_supply=destination,
                     source="verified_destination" if delivered else "verified_store")

    product_rows = await db["products"].find({"_id": {"$in": product_ids}}).to_list(length=len(product_ids)) if product_ids else []
    products = {row["_id"]: ProductDoc.from_mongo(row) for row in product_rows}
    owner = actor.user_id if actor.role in OWNER_ROLES else None
    resolver = PriceResolver(pricing, data.profile_id, administrator=bool(owner))
    lines = []
    for item in data.items:
        if item.manual is not None:
            manual = item.manual
            lines.append(PricedLine(
                id=str(item.id), description=manual.description, hsn=manual.hsn, qty=item.qty,
                unit=manual.unit, gst_percent=manual.gst_percent,
                pricing=resolver.resolve(None, manual_rate=manual.rate, authorized_manual_actor=owner),
            ))
            continue
        product = products.get(str(item.product_id))
        if product is None:
            raise ValidationException("A selected product is no longer available.")
        if not product.price_revision or product.price_basis is None or product.gst_rate is None:
            raise ValidationException(f"Verify the price basis and GST rate for {product.name} before checkout.")
        unit = product.unit or "pcs"
        catalog = CatalogRate(product.id, unit, product.price_revision,
                              SellingRate(amount=product.price, basis=product.price_basis))
        lines.append(PricedLine(
            id=str(item.id), product_id=product.id, description=product.name, hsn=product.hsn,
            qty=item.qty, unit=unit, gst_percent=product.gst_rate,
            pricing=resolver.resolve(catalog, override=item.override, authorized_override_actor=owner),
        ))
    result = calculate_invoice(lines, pricing, calculation, tax)
    for item in result.items:
        product = products.get(item.product_id)
        if product and product.maximum_unit_payable is not None and item.total_amt > product.maximum_unit_payable * item.qty:
            raise ValidationException(f"The selected price exceeds the verified price cap for {product.name}.")

    invoice = InvoiceCreate(
        invoice_date=data.invoice_date, status="Credit" if data.payment_method == "credit" else "Paid",
        payment_method=data.payment_method, customer_id=data.customer_id,
        customer_name=customer.name if customer else data.walkin_name,
        customer_phone=customer.phone if customer else data.walkin_phone,
        customer_address=customer.address if customer else None, customer_gstin=customer.gstin if customer else None,
        customer_state=customer.state if customer else None, customer_state_code=tax.place_of_supply,
        buyer_state_code=customer.state_code if customer else None, signatory_name=actor.username,
        transportation_mode=data.transportation_mode, vehicle_number=data.vehicle_number,
        supply_datetime=data.supply_datetime,
        subtotal=float(result.subtotal), cgst=float(result.cgst), sgst=float(result.sgst),
        igst=float(result.igst), total=float(result.total),
        items=[InvoiceItemCreate(
            product_id=item.product_id, description=item.description, hsn=item.hsn, qty=item.qty,
            unit=item.unit, rate=item.rate, gst_rate=item.gst_rate,
        ) for item in result.items],
    )
    return PreparedCheckout(configuration, invoice, result, settings.get("invoice", {}), products)


def sign_quote(data: CheckoutInput, prepared: PreparedCheckout, actor: AuthenticatedUser, expires_at: datetime) -> str:
    return jwt.encode({
        "aud": "billing-quote", "sub": actor.user_id, "digest": prepared.digest(data),
        "exp": expires_at,
    }, get_settings().SECRET_KEY, algorithm="HS256")


def verify_quote(token: str, data: CheckoutInput, prepared: PreparedCheckout, actor: AuthenticatedUser) -> None:
    try:
        claims = jwt.decode(token, get_settings().SECRET_KEY, algorithms=["HS256"],
                            audience="billing-quote", options={"require": ["exp", "sub", "digest"]})
    except jwt.InvalidTokenError as exc:
        raise ConflictException("This quote expired or is no longer valid. Get a fresh quote.") from exc
    digests = {prepared.digest(data)}
    if all(getattr(data, field) is None for field in InvoiceTransport.model_fields):
        digests.add(prepared.digest(data, legacy=True))
    if claims["sub"] != actor.user_id or claims["digest"] not in digests:
        raise ConflictException("The sale or its pricing changed. Review a new quote before saving.")
