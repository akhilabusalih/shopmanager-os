"""Storage for immutable billing revisions and the active revision pair."""

from typing import Any

from bson import BSON

from backend.modules.billing.models import (
    BillingConfiguration, CalculationRevision, CheckoutAttemptDoc, CheckoutKeyDoc, PricingDraft, PricingRevision,
)
from backend.shared.exceptions.app_exceptions import ValidationException

PRICING_REVISIONS = "billing_pricing_revisions"
CALCULATION_REVISIONS = "billing_calculation_revisions"
BILLING_CONFIGURATION = "billing_configuration"
PRICING_DRAFTS = "billing_pricing_drafts"
CHECKOUT_ATTEMPTS = "billing_checkout_attempts"
CHECKOUT_KEYS = "invoice_checkout_keys"
BILLING_COLLECTIONS = (PRICING_REVISIONS, CALCULATION_REVISIONS, BILLING_CONFIGURATION)
CHECKOUT_COLLECTIONS = (CHECKOUT_ATTEMPTS, CHECKOUT_KEYS)
OPTIONAL_BILLING_COLLECTIONS = (*CHECKOUT_COLLECTIONS, PRICING_DRAFTS)
BILLING_MODELS = {
    PRICING_REVISIONS: PricingRevision,
    CALCULATION_REVISIONS: CalculationRevision,
    BILLING_CONFIGURATION: BillingConfiguration,
    PRICING_DRAFTS: PricingDraft,
}
CHECKOUT_MODELS = {CHECKOUT_ATTEMPTS: CheckoutAttemptDoc, CHECKOUT_KEYS: CheckoutKeyDoc}


class BillingRepository:
    def __init__(self, db: Any):
        self.db = db

    async def insert_revision(self, revision: PricingRevision | CalculationRevision) -> None:
        collection = PRICING_REVISIONS if isinstance(revision, PricingRevision) else CALCULATION_REVISIONS
        document = revision.to_mongo()
        if len(BSON.encode(document)) > 2 * 1024 * 1024:
            raise ValidationException("The billing revision exceeds the supported size.")
        await self.db[collection].insert_one(document)

    async def get_pricing(self, revision_id: str) -> PricingRevision | None:
        return PricingRevision.from_mongo(await self.db[PRICING_REVISIONS].find_one({"_id": revision_id}))

    async def get_calculation(self, revision_id: str) -> CalculationRevision | None:
        return CalculationRevision.from_mongo(await self.db[CALCULATION_REVISIONS].find_one({"_id": revision_id}))

    async def get_active(self) -> BillingConfiguration | None:
        return BillingConfiguration.from_mongo(await self.db[BILLING_CONFIGURATION].find_one({"_id": "active"}))

    async def get_active_pair(
        self, profile_id: str | None, *, product_ids: list[str] | None = None,
    ) -> tuple[BillingConfiguration | None, PricingRevision | None, CalculationRevision | None]:
        selected_profile = {"$filter": {"input": "$profiles", "as": "profile",
                                        "cond": {"$eq": ["$$profile.id", {"$literal": profile_id}]}}}
        if profile_id is not None and product_ids is not None:
            scoped_rates = {"$filter": {"input": "$$profile.rates", "as": "rate",
                                        "cond": {"$in": ["$$rate.product_id", {"$literal": product_ids}]}}}
            selected_profile = {"$map": {"input": selected_profile, "as": "profile", "in": {
                "$mergeObjects": ["$$profile", {"rates": scoped_rates}],
            }}}
        cursor = await self.db[BILLING_CONFIGURATION].aggregate([
            {"$match": {"_id": "active"}},
            {"$lookup": {"from": PRICING_REVISIONS, "localField": "pricing_revision_id", "foreignField": "_id", "as": "pricing",
                         "pipeline": [{"$set": {"profiles": selected_profile}}, {"$unset": "default_profile_id"}]}},
            {"$lookup": {"from": CALCULATION_REVISIONS, "localField": "calculation_revision_id", "foreignField": "_id", "as": "calculation"}},
        ])
        rows = await cursor.to_list(length=1)
        if not rows:
            return None, None, None
        configuration = rows[0]
        pricing = configuration.pop("pricing")
        calculation = configuration.pop("calculation")
        return (BillingConfiguration.from_mongo(configuration), PricingRevision.from_mongo(pricing[0] if pricing else None),
                CalculationRevision.from_mongo(calculation[0] if calculation else None))
