"""Verify what an existing catalog amount represents, without changing that amount."""

from datetime import datetime, timezone
from typing import Annotated, Any
from uuid import uuid4

from pydantic import Field

from backend.modules.billing.calculator import PricedLine, calculate_invoice
from backend.modules.billing.checkout import fingerprint
from backend.modules.billing.commit import CommitUnresolved, checkout_transaction
from backend.modules.billing.models import BillingValue, PriceBasis, SellingRate
from backend.modules.billing.pricing import CatalogRate, PriceResolver
from backend.modules.billing.profiles import _store_tax_context
from backend.modules.billing.repository import BILLING_CONFIGURATION, BillingRepository
from backend.modules.products.models import ProductDoc
from backend.modules.settings.repository import SHOP_SETTINGS_KEY
from backend.monitoring.instrumentation import observe
from backend.shared.database.transactions import SessionDatabase
from backend.shared.exceptions.app_exceptions import AppException, ConflictException, NotFoundException, ValidationException


class VerifyCatalogBasis(BillingValue):
    basis: PriceBasis
    comparison: Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


async def compare_catalog_basis(db: Any, product_id: str) -> dict:
    raw = await db["products"].find_one({"_id": product_id})
    product = ProductDoc.from_mongo(raw)
    if product is None:
        raise NotFoundException("This catalog product is unavailable.")
    if product.gst_rate is None:
        raise ValidationException("Set the product's verified GST rate before confirming its catalog price basis.")
    active, pricing, calculation = await BillingRepository(db).get_active_pair(None)
    if not active or pricing is None or calculation is None:
        raise ConflictException("The active billing configuration is unavailable.")
    tax = await _store_tax_context(db)
    resolver = PriceResolver(pricing)
    cases = {}
    for basis in ("exclusive", "inclusive"):
        catalog = CatalogRate(product.id, product.unit or "pcs", product.price_revision or "catalog-verification",
                              SellingRate(amount=product.price, basis=basis))
        line = PricedLine(id="basis-example", product_id=product.id, description=product.name, hsn=product.hsn,
                         qty=1, unit=catalog.unit, gst_percent=product.gst_rate, pricing=resolver.resolve(catalog))
        result = calculate_invoice([line], pricing, calculation, tax)
        cases[basis] = {"payable": str(result.total), "taxable": str(result.subtotal), "gst": str(result.cgst + result.sgst)}
    report = {"product_id": product.id, "price": str(product.price), "gst_percent": str(product.gst_rate), "basis": product.price_basis,
              "catalog_revision": product.price_revision, "cases": cases, "calculation_revision_id": calculation.id}
    proof = fingerprint({**report, "place_of_supply": tax.place_of_supply, "generation": active.restore_generation})
    return {**report, "comparison": proof}


@observe("business", "billing.catalog_basis_verified")
async def verify_catalog_basis(db: Any, product_id: str, request: VerifyCatalogBasis, actor_id: str) -> dict:
    async def verify(session):
        transaction = SessionDatabase(db, session)
        report = await compare_catalog_basis(transaction, product_id)
        if report["basis"] is not None:
            raise ConflictException("This product already has a verified price basis.")
        if report["comparison"] != request.comparison:
            raise ConflictException("The catalog comparison changed. Review the current amounts before confirming.")
        await transaction["app_settings"].update_one({"_id": SHOP_SETTINGS_KEY}, {"$inc": {"billing_sale_fence": 1}})
        fenced = await transaction[BILLING_CONFIGURATION].update_one(
            {"_id": "active", "calculation_revision_id": report["calculation_revision_id"]}, {"$inc": {"sale_fence": 1}},
        )
        if not fenced.matched_count:
            raise ConflictException("The calculation changed. Review the current amounts before confirming.")
        price_revision = str(uuid4())
        changed = await transaction["products"].update_one({"_id": product_id, "price_basis": None, "price_revision": None},
            {"$set": {"price_basis": request.basis, "price_revision": price_revision,
                      "price_basis_verification": {"actor": actor_id, "comparison": request.comparison,
                                                   "verified_at": datetime.now(timezone.utc)}}})
        if not changed.matched_count:
            raise ConflictException("The product changed. Reload the catalog comparison first.")
        return {"price_basis": request.basis, "price_revision": price_revision}

    try:
        return await checkout_transaction(db.client, verify, stage="catalog_basis")
    except CommitUnresolved as exc:
        raise AppException("The verification result is pending. Reload the product before retrying.", status_code=503) from exc
