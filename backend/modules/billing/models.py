"""Versioned pricing rules and exact invoice snapshots."""

from decimal import Decimal
from typing import Annotated, Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from backend.shared.database.mongo_model import BaseMongoModel

PriceBasis = Literal["exclusive", "inclusive"]
Price = Annotated[Decimal, Field(ge=0, max_digits=17, decimal_places=8, allow_inf_nan=False)]
Percent = Annotated[Decimal, Field(ge=0, le=100, decimal_places=4, allow_inf_nan=False)]
Amount = Annotated[Decimal, Field(ge=0, le=Decimal("999999999.99"), decimal_places=2, allow_inf_nan=False)]
Identifier = Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
StateCode = Annotated[str, Field(pattern=r"^[0-9]{2}$")]
MissingProfileRatePolicy = Literal["catalog", "block"]
MoneyZero = Decimal("0.00")


class BillingValue(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class SellingRate(BillingValue):
    amount: Price
    basis: PriceBasis


class ProfileRate(BillingValue):
    product_id: Identifier
    unit: Annotated[str, Field(min_length=1, max_length=20)]
    rate: SellingRate


class PricingProfile(BillingValue):
    id: Identifier
    name: Annotated[str, Field(min_length=1, max_length=100, pattern=r"\S")]
    enabled: bool = True
    available_to: Literal["cashiers", "administrators"] = "cashiers"
    rates: tuple[ProfileRate, ...] = Field(max_length=5000)

    @model_validator(mode="after")
    def validate_unique_rates(self):
        keys = {(entry.product_id, entry.unit) for entry in self.rates}
        if len(keys) != len(self.rates):
            raise ValueError("A profile needs at most one rate per product and selling unit")
        return self


class ApprovedRevision(BaseMongoModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: Literal[1] = 1
    approval_reference: Identifier
    approved_by: Identifier
    approved_at: AwareDatetime


class PricingRevision(ApprovedRevision):
    missing_profile_rate: MissingProfileRatePolicy = "catalog"
    allow_overrides: bool = True
    default_profile_id: Identifier | None = None
    profiles: tuple[PricingProfile, ...] = Field(default=(), max_length=100)

    @model_validator(mode="after")
    def validate_unique_profiles(self):
        if len({profile.id for profile in self.profiles}) != len(self.profiles):
            raise ValueError("Profile IDs must be unique within a revision")
        if len({profile.name.strip().casefold() for profile in self.profiles}) != len(self.profiles):
            raise ValueError("Profile names must be unique within a revision")
        if self.default_profile_id and not any(
            profile.id == self.default_profile_id and profile.enabled and profile.available_to == "cashiers"
            for profile in self.profiles
        ):
            raise ValueError("The default profile must be enabled for all cashiers.")
        return self


class LineDiscountStage(BillingValue):
    method: Literal["pre_tax_percentage"] = "pre_tax_percentage"
    percent: Percent


class CalculationRevision(ApprovedRevision):
    calculator_version: Literal["saved-compatibility-1"] = "saved-compatibility-1"
    line_discount: LineDiscountStage | None = None


class BillingConfiguration(BaseMongoModel):
    model_config = ConfigDict(extra="forbid")

    id: Literal["active"] = "active"
    schema_version: Literal[1] = 1
    pricing_revision_id: Identifier
    calculation_revision_id: Identifier
    restore_generation: Identifier
    pricing_generation: int = Field(default=0, ge=0)
    sale_fence: int = Field(default=0, ge=0)


class ReviewManualRate(BillingValue):
    description: Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]
    rate: SellingRate
    gst_percent: Percent


class ReviewExample(BillingValue):
    product_id: Identifier | None = None
    manual: ReviewManualRate | None = None
    qty: Annotated[int, Field(strict=True, ge=1, le=10000000)]
    profile_id: Identifier | None = None
    place_of_supply: StateCode | None = None

    @model_validator(mode="after")
    def check_source(self):
        if (self.product_id is None) == (self.manual is None):
            raise ValueError("Select a catalog product or enter a manual test rate")
        if self.manual and self.profile_id:
            raise ValueError("A manual test rate does not use a named catalog profile")
        return self


class PricingDraft(BaseMongoModel):
    model_config = ConfigDict(extra="forbid")

    profiles: tuple[PricingProfile, ...] = Field(max_length=100)
    base_pricing_id: Identifier
    base_calculation_id: Identifier
    edited_by: Identifier
    missing_profile_rate: MissingProfileRatePolicy = "catalog"
    allow_overrides: bool = True
    default_profile_id: Identifier | None = None
    line_discount: LineDiscountStage | None = None
    example: ReviewExample | None = None
    revision: int = Field(default=1, ge=1)
    review_digest: str | None = None
    review_report: dict[str, Any] | None = None
    approved_by: Identifier | None = None
    approved_at: AwareDatetime | None = None
    activated_revision_id: Identifier | None = None
    activated_calculation_id: Identifier | None = None
    activated_by: Identifier | None = None
    activated_at: AwareDatetime | None = None


class CheckoutAttemptDoc(BillingValue):
    actor: Identifier
    revision: int = Field(ge=0)
    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    claim: int = Field(gt=0)
    status: Literal["processing", "committed", "rejected", "abandoned", "review"]
    lease_until: AwareDatetime | None = None
    updated_at: AwareDatetime
    sale_started_at: AwareDatetime | None = None
    acknowledged_at: AwareDatetime | None = None
    request: dict[str, Any] | None = None
    message: str | None = None
    invoice_id: Identifier | None = None


class CheckoutKeyDoc(BillingValue):
    attempt_id: Identifier
    fingerprint: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    actor: Identifier


class TaxContext(BillingValue):
    seller_state: StateCode
    place_of_supply: StateCode
    source: Literal["verified_store", "verified_destination"]


class PriceOverride(BillingValue):
    rate: SellingRate
    reason: Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]


class LinePricing(BillingValue):
    revision_id: Identifier
    source: Literal["catalog", "profile", "catalog_fallback", "manual", "override"]
    rate: SellingRate
    catalog_revision: Identifier | None = None
    profile_id: Identifier | None = None
    profile_name: str | None = None
    prior_rate: SellingRate | None = None
    prior_source: Literal["catalog", "profile", "catalog_fallback"] | None = None
    override_by: Identifier | None = None
    override_reason: str | None = None
    manual_by: Identifier | None = None

    @model_validator(mode="after")
    def validate_source(self):
        if (self.profile_id is None) != (self.profile_name is None):
            raise ValueError("A profile price requires its ID and original label")
        if self.source in ("profile", "catalog_fallback") and self.profile_id is None:
            raise ValueError("A profile selection is required for this price source")
        override_fields = (self.prior_rate, self.prior_source, self.override_by, self.override_reason)
        if self.source == "override" and any(value is None for value in override_fields):
            raise ValueError("An override requires the previous rate, approver and reason")
        if self.source != "override" and any(value is not None for value in override_fields):
            raise ValueError("Override details are only valid for a price override")
        if (self.source == "manual") != (self.manual_by is not None):
            raise ValueError("A manual selling rate requires its authorized operator")
        return self


class LineCalculation(BillingValue):
    pricing: LinePricing
    effective_rate: Price
    gst_percent: Percent
    discount: Amount


class InvoiceCalculation(BillingValue):
    schema_version: Literal[1] = 1
    currency: Literal["INR"] = "INR"
    pricing_revision_id: Identifier
    calculation_revision_id: Identifier
    calculator_version: Literal["saved-compatibility-1"] = "saved-compatibility-1"
    tax_context: TaxContext
    discount_total: Amount
