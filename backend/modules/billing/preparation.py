"""Read-only rehearsal using sample products and the checkout calculator."""

from datetime import datetime, timezone

from pydantic import ValidationError

from backend.modules.billing.models import CalculationRevision, PricingRevision, TaxContext
from backend.modules.billing.profiles import DraftInput, _compare_example
from backend.modules.products.models import ProductDoc
from backend.shared.exceptions.app_exceptions import ValidationException


_REFERENCE = {
    "approval_reference": "calculation-rehearsal",
    "approved_by": "calculation-rehearsal",
    "approved_at": datetime(2026, 1, 1, tzinfo=timezone.utc),
}
_PRICING = PricingRevision(id="sample-pricing", **_REFERENCE)
_CALCULATION = CalculationRevision(id="sample-calculation", **_REFERENCE)
_PRODUCTS = {
    item.id: item for item in (
        ProductDoc(id="sample-tea", name="Sample tea", hsn="0902", price=100, gst_rate=18,
                   price_basis="exclusive", price_revision="sample-exclusive", unit="pcs"),
        ProductDoc(id="sample-coffee", name="Sample coffee", hsn="0901", price=118, gst_rate=18,
                   price_basis="inclusive", price_revision="sample-inclusive", unit="pcs"),
    )
}


def preparation_workspace(actor_id: str) -> dict:
    return {
        "active": {"id": _PRICING.id, "profiles": [], "calculation": {"id": _CALCULATION.id, "line_discount": None}},
        "drafts": [],
        "actor_id": actor_id,
        "products": [{"id": item.id, "name": item.name, "hsn": item.hsn, "unit": item.unit,
                      "price": float(item.price)} for item in _PRODUCTS.values()],
    }


def review_preparation(body: DraftInput, actor, *, preview: bool) -> dict:
    if body.active_revision_id != _PRICING.id or body.active_calculation_id != _CALCULATION.id:
        raise ValidationException("Start a new preparation draft from the sample reference.")
    for profile in body.profiles:
        for rate in profile.rates:
            product = _PRODUCTS.get(rate.product_id)
            if product is None or product.unit != rate.unit:
                raise ValidationException("Choose a sample product and its selling unit in each profile.")
    try:
        proposed = PricingRevision(
            profiles=body.profiles, missing_profile_rate=body.missing_profile_rate or "catalog",
            allow_overrides=body.allow_overrides is not False, default_profile_id=body.default_profile_id, **_REFERENCE,
        )
    except ValidationError as error:
        raise ValidationException(error.errors(include_input=False, include_context=False)[0]["msg"]) from error
    if not preview:
        return {}
    if body.example is None:
        raise ValidationException("Choose a sample product or manual test rate to preview.")
    policy = _CALCULATION.model_copy(update={"line_discount": body.line_discount})
    tax = TaxContext(seller_state="32", place_of_supply="32", source="verified_store")
    return _compare_example(body.example, _PRODUCTS.get(body.example.product_id), _PRICING, proposed,
                            _CALCULATION, policy, tax, actor)
