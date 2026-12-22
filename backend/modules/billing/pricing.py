"""Resolve an explicitly selected alternative rate without changing catalog data."""

from dataclasses import dataclass

from backend.modules.billing.models import (
    LinePricing,
    PriceOverride,
    PricingRevision,
    SellingRate,
)
from backend.shared.exceptions.app_exceptions import ValidationException


@dataclass(frozen=True)
class CatalogRate:
    product_id: str
    unit: str
    revision_id: str
    rate: SellingRate


class MissingProfileRate(ValidationException):
    pass


class PriceResolver:
    def __init__(self, revision: PricingRevision, profile_id: str | None = None, *, administrator: bool = False):
        self.revision = revision
        self.profile = next((p for p in revision.profiles if p.id == profile_id), None)
        if profile_id is not None and (self.profile is None or not self.profile.enabled):
            raise ValidationException("The selected pricing profile is unavailable. Select an active profile.")
        if self.profile and self.profile.available_to == "administrators" and not administrator:
            raise ValidationException("Your account cannot use the selected pricing profile. Select an available profile.")
        self.profile_rates = (
            {(entry.product_id, entry.unit): entry.rate for entry in self.profile.rates}
            if self.profile else {}
        )

    def resolve(
        self,
        catalog: CatalogRate | None,
        *,
        manual_rate: SellingRate | None = None,
        override: PriceOverride | None = None,
        authorized_manual_actor: str | None = None,
        authorized_override_actor: str | None = None,
    ) -> LinePricing:
        if catalog is None:
            if manual_rate is None or override is not None or not authorized_manual_actor:
                raise ValidationException("Enter an authorized rate for the manual item.")
            return LinePricing(
                revision_id=self.revision.id, source="manual", rate=manual_rate,
                manual_by=authorized_manual_actor,
            )
        if manual_rate is not None:
            raise ValidationException("Use the authorized override workflow for a catalog item.")

        matched_rate = self.profile_rates.get((catalog.product_id, catalog.unit))
        if self.profile and matched_rate is None and self.revision.missing_profile_rate == "block":
            raise MissingProfileRate("The selected profile has no rate for this product. Choose Catalog or a profile that covers the item.")
        base = matched_rate or catalog.rate
        source = "profile" if matched_rate else "catalog_fallback" if self.profile else "catalog"
        details = {
            "revision_id": self.revision.id,
            "catalog_revision": catalog.revision_id,
            "profile_id": self.profile.id if self.profile else None,
            "profile_name": self.profile.name if self.profile else None,
        }
        if override is None:
            return LinePricing(**details, source=source, rate=base)
        if not self.revision.allow_overrides or not authorized_override_actor:
            raise ValidationException("An authorized user must approve this rate override.")
        return LinePricing(
            **details, source="override", rate=override.rate, prior_rate=base,
            prior_source=source, override_by=authorized_override_actor, override_reason=override.reason,
        )
