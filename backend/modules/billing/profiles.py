"""Draft, review, approve and activate named pricing profiles and calculation settings."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Annotated, Any
from uuid import uuid4

from bson import BSON
from pydantic import Field, ValidationError
from pymongo.errors import DuplicateKeyError

from backend.modules.billing.calculator import PricedLine, calculate_invoice
from backend.modules.billing.checkout import OWNER_ROLES, fingerprint
from backend.modules.billing.commit import CommitUnresolved, checkout_transaction
from backend.modules.billing.models import (
    BillingValue, CalculationRevision, Identifier, LineDiscountStage, MissingProfileRatePolicy, PricingDraft, PricingProfile,
    PricingRevision, ReviewExample, SellingRate, TaxContext,
)
from backend.modules.billing.pricing import CatalogRate, MissingProfileRate, PriceResolver
from backend.modules.billing.repository import BILLING_CONFIGURATION, PRICING_DRAFTS, BillingRepository
from backend.modules.products.models import ProductDoc
from backend.modules.settings.repository import SHOP_SETTINGS_KEY, SettingsRepository
from backend.monitoring.events import emit
from backend.monitoring.instrumentation import observe
from backend.shared.database.transactions import SessionDatabase
from backend.shared.exceptions.app_exceptions import AppException, ConflictException, NotFoundException, ValidationException
from backend.shared.middleware.auth_guard import AuthenticatedUser
from backend.shared.validators.gstin_validator import VALID_STATE_CODES


class DraftInput(BillingValue):
    active_revision_id: Identifier
    active_calculation_id: Identifier | None = None
    profiles: tuple[PricingProfile, ...] = Field(max_length=100)
    missing_profile_rate: MissingProfileRatePolicy | None = None
    allow_overrides: bool | None = None
    default_profile_id: Identifier | None = None
    revision: Annotated[int, Field(strict=True, ge=1)] | None = None
    line_discount: LineDiscountStage | None = None
    example: ReviewExample | None = None


class ReviewInput(BillingValue):
    revision: Annotated[int, Field(strict=True, ge=1)]
    digest: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


def require_pricing_owner(actor: AuthenticatedUser) -> None:
    if actor.role not in OWNER_ROLES:
        emit("security", "WARNING", __name__, "billing.policy_denied", stage="pricing_profiles")
        raise AppException("Pricing configuration requires an authorized owner or delegate.", status_code=403)


def _candidate(draft: PricingDraft, actor: AuthenticatedUser) -> PricingRevision:
    return PricingRevision(id=draft.id, profiles=draft.profiles, approval_reference=draft.id,
                           missing_profile_rate=draft.missing_profile_rate, allow_overrides=draft.allow_overrides,
                           default_profile_id=draft.default_profile_id,
                           approved_at=draft.approved_at or draft.updated_at,
                           approved_by=draft.approved_by or actor.user_id)


async def profile_workspace(db: Any) -> dict:
    repository = BillingRepository(db)
    active, pricing, calculation = await repository.get_active_pair(None)
    if not active:
        raise NotFoundException("Initialize the baseline billing configuration before editing it.")
    if not pricing or not calculation:
        raise ConflictException("The active pricing revision could not be loaded.")
    # The workspace needs all named profiles. Checkout reads only the selected profile.
    pricing = await repository.get_pricing(active.pricing_revision_id)
    if not pricing:
        raise ConflictException("The active pricing revision could not be loaded.")
    drafts = await db[PRICING_DRAFTS].find({}).sort("updated_at", -1).limit(50).to_list(length=50)
    first_activation = await db[PRICING_DRAFTS].find_one({"activated_at": {"$type": "date"}}, sort=[("activated_at", 1)])
    baseline = None
    if first_activation:
        initial_pricing = await repository.get_pricing(first_activation["base_pricing_id"])
        initial_calculation = await repository.get_calculation(first_activation["base_calculation_id"])
        if initial_pricing and initial_calculation:
            baseline = {**initial_pricing.model_dump(mode="json"), "line_discount":
                        initial_calculation.line_discount.model_dump(mode="json") if initial_calculation.line_discount else None}
    actor_ids = {row[key] for row in drafts for key in ("approved_by", "activated_by") if row.get(key)}
    identities = await db["users"].find({"_id": {"$in": list(actor_ids)}}, {"username": 1}).to_list() if actor_ids else []
    return {"active": {**pricing.model_dump(mode="json"), "calculation": calculation.model_dump(mode="json")},
            "drafts": [PricingDraft.from_mongo(row).model_dump(mode="json") for row in drafts], "baseline": baseline,
            "actors": {person["_id"]: person["username"] for person in identities if person.get("username")}}


async def get_draft(db: Any, draft_id: str) -> PricingDraft:
    draft = PricingDraft.from_mongo(await db[PRICING_DRAFTS].find_one({"_id": draft_id}))
    if not draft:
        raise NotFoundException("This pricing draft was not found.")
    return draft


@observe("business", "billing.sandbox", metrics_only_success=True)
async def preview_example(db: Any, body: DraftInput, actor: AuthenticatedUser) -> dict:
    if body.example is None:
        raise ValidationException("Select a product and quantity for the test invoice.")
    repository = BillingRepository(db)
    active, pricing, calculation = await repository.get_active_pair(body.example.profile_id)
    if (not active or not pricing or not calculation or active.pricing_revision_id != body.active_revision_id
        or (body.active_calculation_id and active.calculation_revision_id != body.active_calculation_id)):
        raise ConflictException("The active rules changed. Reload the configuration before comparing it.")
    preview = PricingDraft(profiles=body.profiles, base_pricing_id=pricing.id, base_calculation_id=calculation.id,
                           missing_profile_rate=body.missing_profile_rate or pricing.missing_profile_rate,
                           allow_overrides=pricing.allow_overrides if body.allow_overrides is None else body.allow_overrides,
                           default_profile_id=body.default_profile_id,
                           edited_by=actor.user_id, line_discount=body.line_discount, example=body.example)
    try:
        candidate = _candidate(preview, actor)
    except ValidationError as exc:
        raise ValidationException(exc.errors(include_input=False, include_context=False)[0]["msg"]) from exc
    product = ProductDoc.from_mongo(await db["products"].find_one({"_id": body.example.product_id})) if body.example.product_id else None
    tax = await _store_tax_context(db)
    proposed = calculation.model_copy(update={"line_discount": body.line_discount})
    return _compare_example(body.example, product, pricing, candidate, calculation, proposed, tax, actor)


@observe("business", "billing.pricing_draft_save")
async def save_draft(db: Any, draft_id: str, body: DraftInput, actor: AuthenticatedUser) -> PricingDraft:
    repository = BillingRepository(db)
    active = await repository.get_active()
    if (not active or active.pricing_revision_id != body.active_revision_id
        or (body.active_calculation_id and active.calculation_revision_id != body.active_calculation_id)):
        raise ConflictException("Pricing changed. Reload the active configuration and start a new draft.")
    previous = await db[PRICING_DRAFTS].find_one({"_id": draft_id})
    if previous and (previous.get("activated_revision_id") or previous["revision"] != body.revision):
        raise ConflictException("This draft changed in another session. Reload it before editing.")
    if previous and previous["base_calculation_id"] != active.calculation_revision_id:
        raise ConflictException("The active calculation changed. Duplicate the current configuration again.")
    if previous is None and body.revision is not None:
        raise NotFoundException("This pricing draft was not found.")
    now = datetime.now(timezone.utc)
    current_calculation = await repository.get_calculation(active.calculation_revision_id)
    current_pricing = await repository.get_pricing(active.pricing_revision_id)
    if not current_calculation or not current_pricing:
        raise ConflictException("The active billing revisions are unavailable.")
    stage = body.line_discount if "line_discount" in body.model_fields_set else current_calculation.line_discount
    draft = PricingDraft(id=draft_id, profiles=body.profiles, edited_by=actor.user_id,
                         missing_profile_rate=body.missing_profile_rate or current_pricing.missing_profile_rate,
                         allow_overrides=current_pricing.allow_overrides if body.allow_overrides is None else body.allow_overrides,
                         default_profile_id=(body.default_profile_id if "default_profile_id" in body.model_fields_set
                                             else current_pricing.default_profile_id),
                         line_discount=stage, example=body.example,
                         base_pricing_id=active.pricing_revision_id, base_calculation_id=active.calculation_revision_id,
                         revision=previous["revision"] + 1 if previous else 1, updated_at=now,
                         created_at=previous["created_at"] if previous else now)
    try:
        _candidate(draft, actor)
    except ValidationError as exc:
        raise ValidationException(exc.errors(include_input=False, include_context=False)[0]["msg"]) from exc
    document = draft.to_mongo()
    if len(BSON.encode(document)) > 2 * 1024 * 1024:
        raise ValidationException("The pricing revision exceeds the supported size.")
    if previous:
        result = await db[PRICING_DRAFTS].replace_one({"_id": draft_id, "revision": body.revision, "activated_revision_id": None}, document)
        if not result.modified_count:
            raise ConflictException("This draft changed in another session. Reload it before editing.")
    else:
        try:
            await db[PRICING_DRAFTS].insert_one(document)
        except DuplicateKeyError as exc:
            raise ConflictException("This pricing draft already exists. Reload it before editing.") from exc
    return draft


def _entries(revision: PricingRevision) -> dict:
    return {(profile.id, rate.product_id, rate.unit): (profile.name, profile.enabled, profile.available_to, rate)
            for profile in revision.profiles for rate in profile.rates}


async def _store_tax_context(db: Any) -> TaxContext:
    settings = await SettingsRepository(db).get_settings() or {}
    seller = settings.get("gst", {}).get("stateCode")
    if not isinstance(seller, str) or seller not in VALID_STATE_CODES:
        raise ValidationException("Verify the seller state before comparing billing amounts.")
    return TaxContext(seller_state=seller, place_of_supply=seller, source="verified_store")


def _amounts(item, rules, policy, tax) -> dict:
    result = calculate_invoice([item], rules, policy, tax)
    return {"rate": item.pricing.rate.model_dump(mode="json"), "source": item.pricing.source,
            "taxable": str(result.subtotal), "cgst": str(result.cgst), "sgst": str(result.sgst), "igst": str(result.igst),
            "discount": str(result.calculation.discount_total), "total": str(result.total)}


def _compare_example(example: ReviewExample, product: ProductDoc | None, current: PricingRevision, candidate: PricingRevision,
                     current_calculation: CalculationRevision, candidate_calculation: CalculationRevision,
                     tax: TaxContext, actor: AuthenticatedUser) -> dict:
    if example.place_of_supply:
        if example.place_of_supply not in VALID_STATE_CODES:
            raise ValidationException("Enter a valid GST state code for the example place of supply.")
        tax = TaxContext(seller_state=tax.seller_state, place_of_supply=example.place_of_supply, source="verified_destination")
    if example.manual:
        manual = example.manual
        examples = {}
        for label, rules, policy in (("current", current, current_calculation), ("proposed", candidate, candidate_calculation)):
            priced = PriceResolver(rules).resolve(None, manual_rate=manual.rate, authorized_manual_actor=actor.user_id)
            line = PricedLine(id="example", description=manual.description, hsn="0000", qty=example.qty, unit="pcs",
                              pricing=priced, gst_percent=manual.gst_percent)
            examples[label] = _amounts(line, rules, policy, tax)
        comparison = {"product": manual.description, "quantity": example.qty, "profile_id": None,
                      "product_id": None, "payable_difference": str(Decimal(examples["proposed"]["total"])
                                                                    - Decimal(examples["current"]["total"])), **examples}
    else:
        if product is None or (example.profile_id and not any(profile.id == example.profile_id for profile in candidate.profiles)):
            raise ValidationException("Select an available product and profile for the test invoice.")
        comparison = _compare_product(product, example.profile_id, example.qty, current, candidate,
                                      current_calculation, candidate_calculation, tax)
    return {**comparison, "seller_state": tax.seller_state, "place_of_supply": tax.place_of_supply}


def _compare_product(product: ProductDoc, profile_id: str | None, qty: int, current: PricingRevision,
                     candidate: PricingRevision, current_calculation: CalculationRevision,
                     candidate_calculation: CalculationRevision, tax: TaxContext) -> dict:
    if not product.price_basis or not product.price_revision or product.gst_rate is None:
        raise ValidationException("A comparison needs a product with a verified price basis and GST rate.")
    catalog_rate = CatalogRate(product.id, product.unit or "pcs", product.price_revision,
                               SellingRate(amount=product.price, basis=product.price_basis))
    examples = {}
    for label, rules, policy in (("current", current, current_calculation), ("proposed", candidate, candidate_calculation)):
        selected = next((profile for profile in rules.profiles if profile.id == profile_id), None)
        if label == "proposed" and selected and any(entry.product_id == product.id and entry.unit != catalog_rate.unit for entry in selected.rates):
            raise ValidationException(f"Select the current selling unit for {product.name}.")
        if selected and not selected.enabled:
            examples[label] = {"blocked": "This pricing profile is inactive."}
            continue
        try:
            resolved = PriceResolver(rules, selected.id if selected else None, administrator=True).resolve(catalog_rate)
        except MissingProfileRate as exc:
            examples[label] = {"blocked": str(exc)}
            continue
        item = PricedLine(id="example", product_id=product.id, description=product.name, hsn=product.hsn,
                          qty=qty, unit=catalog_rate.unit, pricing=resolved, gst_percent=product.gst_rate)
        amounts = _amounts(item, rules, policy, tax)
        if label == "proposed" and product.maximum_unit_payable is not None and Decimal(amounts["total"]) > product.maximum_unit_payable * qty:
            raise ValidationException(f"The proposed price exceeds the verified price cap for {product.name}.")
        examples[label] = amounts
    difference = (str(Decimal(examples["proposed"]["total"]) - Decimal(examples["current"]["total"]))
                  if all("total" in example for example in examples.values()) else None)
    return {"product_id": product.id, "profile_id": profile_id, "product": product.name,
            "price_revision": product.price_revision, "unit": catalog_rate.unit, "quantity": qty,
            "payable_difference": difference, **examples}


@observe("business", "billing.pricing_review")
async def review_draft(db: Any, draft: PricingDraft, actor: AuthenticatedUser) -> dict:
    repository = BillingRepository(db)
    active = await repository.get_active()
    if not active or (draft.base_pricing_id, draft.base_calculation_id) != (active.pricing_revision_id, active.calculation_revision_id):
        raise ConflictException("The active billing policy changed. Start a new review from the current policy.")
    pricing = await repository.get_pricing(active.pricing_revision_id)
    calculation = await repository.get_calculation(active.calculation_revision_id)
    if pricing is None or calculation is None:
        raise ConflictException("The current billing revisions are unavailable.")
    candidate = _candidate(draft, actor)
    stage = draft.line_discount if "line_discount" in draft.model_fields_set else calculation.line_discount
    proposed_calculation = calculation.model_copy(update={"line_discount": stage})
    calculation_changes = proposed_calculation.line_discount != calculation.line_discount
    if calculation_changes and draft.example is None:
        raise ValidationException("Enter a test invoice to review when changing the calculation stage.")
    original, proposed = _entries(pricing), _entries(candidate)
    affected = sorted({(profile_id, product_id) for profile_id, product_id, unit in original.keys() | proposed.keys()
                       if original.get((profile_id, product_id, unit)) != proposed.get((profile_id, product_id, unit))})
    remaining = {(profile_id, product_id) for profile_id, product_id, _ in proposed}
    if len(affected) > 250:
        raise ValidationException("Review changes to at most 250 profile rates at once.")
    sample_id = draft.example.product_id if draft.example else None
    catalog_ids = sorted({product_id for _, product_id in affected} | ({sample_id} if sample_id else set()))
    rows = await db["products"].find({"_id": {"$in": catalog_ids}}).to_list(length=len(catalog_ids)) if catalog_ids else []
    catalog = {row["_id"]: ProductDoc.from_mongo(row) for row in rows}
    context = await _store_tax_context(db)
    comparisons = []
    for profile_id, product_id in affected:
        product = catalog.get(product_id)
        if product is None and (profile_id, product_id) not in remaining:
            comparisons.append({"product_id": product_id, "profile_id": profile_id, "removed_missing_product": True})
            continue
        if not product:
            raise ValidationException("A selected product is no longer available.")
        comparisons.append(_compare_product(product, profile_id, 1, pricing, candidate, calculation, proposed_calculation, context))
    sandbox = None
    if draft.example:
        sandbox = _compare_example(draft.example, catalog.get(sample_id), pricing, candidate, calculation,
                                   proposed_calculation, context, actor)
    controls = {"current_fallback": pricing.missing_profile_rate, "proposed_fallback": candidate.missing_profile_rate,
                "current_overrides": pricing.allow_overrides, "proposed_overrides": candidate.allow_overrides}
    if pricing.default_profile_id or candidate.default_profile_id:
        controls.update(current_default=pricing.default_profile_id, proposed_default=candidate.default_profile_id)
    before = {profile.id: profile.model_dump(mode="json", exclude={"rates"}) for profile in pricing.profiles}
    after = {profile.id: profile.model_dump(mode="json", exclude={"rates"}) for profile in candidate.profiles}
    profile_changes = [{"current": before.get(profile_id), "proposed": after.get(profile_id)}
                       for profile_id in sorted(before.keys() | after.keys()) if before.get(profile_id) != after.get(profile_id)]
    pricing_changes = (pricing.profiles != candidate.profiles or pricing.missing_profile_rate != candidate.missing_profile_rate
                       or pricing.allow_overrides != candidate.allow_overrides
                       or pricing.default_profile_id != candidate.default_profile_id)
    report = {"revision": draft.revision, "scope": "one unit collected in store", "seller_state": context.seller_state,
              "comparisons": comparisons, "sandbox": sandbox, "calculation_revision_id": calculation.id,
              "calculation_changes": calculation_changes, "pricing_changes": pricing_changes, "controls": controls,
              "profile_changes": profile_changes,
              "current_discount": str(calculation.line_discount.percent) if calculation.line_discount else None,
              "proposed_discount": str(stage.percent) if stage else None}
    digest = fingerprint({**report, "draft_id": draft.id, "base_pricing_id": pricing.id,
                          "profiles": [profile.model_dump(mode="json") for profile in draft.profiles],
                          "restore_generation": active.restore_generation})
    return {**report, "digest": digest}


@observe("business", "billing.pricing_approve")
async def approve_draft(db: Any, draft_id: str, review: ReviewInput, actor: AuthenticatedUser) -> PricingDraft:
    draft = await get_draft(db, draft_id)
    if draft.activated_revision_id or draft.revision != review.revision:
        raise ConflictException("This review is stale. Review the current draft before approving it.")
    report = await review_draft(db, draft, actor)
    if report["digest"] != review.digest:
        raise ConflictException("This comparison changed. Review the current results before approving it.")
    if not (report["calculation_changes"] or report["pricing_changes"]):
        raise ValidationException("Change a pricing rule or calculation stage before approving a revision.")
    now = datetime.now(timezone.utc)
    result = await db[PRICING_DRAFTS].update_one({"_id": draft_id, "revision": draft.revision, "activated_revision_id": None},
        {"$set": {"review_digest": review.digest, "review_report": report, "approved_by": actor.user_id,
                  "approved_at": now, "updated_at": now}})
    if not result.matched_count:
        raise ConflictException("This draft changed before approval. Reload it and retry.")
    return await get_draft(db, draft_id)


@observe("business", "billing.pricing_activate")
async def activate_draft(db: Any, draft_id: str, review: ReviewInput, actor: AuthenticatedUser) -> dict:
    new_revision_id = str(uuid4())
    new_calculation_id = str(uuid4())

    async def activate(session):
        transaction = SessionDatabase(db, session)
        draft = await get_draft(transaction, draft_id)
        if draft.activated_revision_id and draft.review_digest == review.digest:
            return {"pricing_revision_id": draft.activated_revision_id, "calculation_revision_id": draft.activated_calculation_id}
        if not draft.approved_by or draft.revision != review.revision or draft.review_digest != review.digest:
            raise ConflictException("Approve this exact draft before activating it.")
        report = await review_draft(transaction, draft, actor)
        if report["digest"] != review.digest:
            raise ConflictException("The comparison changed. Review the new results and approve again.")
        repository = BillingRepository(transaction)
        pricing_id = draft.base_pricing_id
        await transaction["app_settings"].update_one({"_id": SHOP_SETTINGS_KEY}, {"$inc": {"billing_sale_fence": 1}})
        reviewed = [*report["comparisons"], *([report["sandbox"]] if report["sandbox"] else [])]
        product_ids = sorted({row["product_id"] for row in reviewed if row["product_id"] and not row.get("removed_missing_product")})
        if product_ids:
            await transaction["products"].update_many({"_id": {"$in": product_ids}}, {"$inc": {"billing_policy_fence": 1}})
        if report["pricing_changes"]:
            pricing = _candidate(draft, actor).model_copy(update={"id": new_revision_id})
            await repository.insert_revision(pricing)
            pricing_id = pricing.id
        calculation_id = draft.base_calculation_id
        if report["calculation_changes"]:
            calculation = CalculationRevision(id=new_calculation_id, approval_reference=draft.id, approved_by=draft.approved_by,
                                              approved_at=draft.approved_at, line_discount=draft.line_discount)
            await repository.insert_revision(calculation)
            calculation_id = calculation.id
        updated = await transaction[BILLING_CONFIGURATION].update_one({"_id": "active", "pricing_revision_id": draft.base_pricing_id,
                "calculation_revision_id": draft.base_calculation_id},
            {"$set": {"pricing_revision_id": pricing_id, "calculation_revision_id": calculation_id}, "$inc": {"pricing_generation": 1}})
        if not updated.matched_count:
            raise ConflictException("Another billing policy was activated. Reload and review again.")
        await transaction[PRICING_DRAFTS].update_one({"_id": draft_id, "review_digest": review.digest}, {"$set": {
            "activated_revision_id": pricing_id, "activated_calculation_id": calculation_id,
            "activated_by": actor.user_id, "activated_at": datetime.now(timezone.utc),
        }})
        return {"pricing_revision_id": pricing_id, "calculation_revision_id": calculation_id}

    try:
        return await checkout_transaction(db.client, activate, stage="pricing_activation")
    except CommitUnresolved as exc:
        raise AppException("Activation result is pending. Reload pricing history before retrying.", status_code=503) from exc
