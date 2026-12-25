"""Versioned billing endpoints. Existing invoice endpoints retain their contract."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, TypeVar
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Request
from fastapi.responses import JSONResponse
from pydantic import ValidationError

from backend.config.database import get_db
from backend.config.settings import get_settings
from backend.modules.billing.catalog_basis import VerifyCatalogBasis, compare_catalog_basis, verify_catalog_basis
from backend.modules.billing.checkout import OWNER_ROLES, CheckoutInput, SubmitCheckout, prepare_checkout, sign_quote
from backend.modules.billing.commit import CheckoutCommit
from backend.modules.billing.models import BillingValue
from backend.modules.billing.preparation import preparation_workspace, review_preparation
from backend.modules.billing.profiles import (
    DraftInput, ReviewInput, activate_draft, approve_draft, get_draft, preview_example, profile_workspace,
    require_pricing_owner, review_draft, save_draft,
)
from backend.modules.billing.repository import BillingRepository
from backend.modules.invoices.dto import InvoiceResponse
from backend.modules.invoices.service import InvoiceService
from backend.modules.settings.repository import SettingsRepository
from backend.shared.exceptions.app_exceptions import AppException, ValidationException
from backend.shared.middleware.auth_guard import AuthenticatedUser, get_current_user
from backend.shared.validators.gstin_validator import VALID_STATE_CODES

router = APIRouter(prefix="/v2", tags=["Billing"])
status_router = APIRouter(prefix="/v2", tags=["Billing"])
Actor = Annotated[AuthenticatedUser, Depends(get_current_user)]
Database = Annotated[Any, Depends(get_db)]
Payload = TypeVar("Payload", bound=BillingValue)


def _checkout_writer(request: Request, db: Any) -> CheckoutCommit:
    state = request.app.state
    if not hasattr(state, "billing_sale_gate"):
        state.billing_sale_gate = asyncio.Lock()
    return CheckoutCommit(db, sale_gate=state.billing_sale_gate)


async def read_input(request: Request, model: type[Payload]) -> Payload:
    if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
        raise AppException("Send a JSON billing request.", status_code=415)
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > 1024 * 1024:
            raise AppException("This invoice exceeds the supported request size.", status_code=413)
        body.extend(chunk)
    try:
        return model.model_validate_json(body)
    except ValidationError as exc:
        error = exc.errors(include_input=False, include_context=False)[0]
        field = ".".join(str(part) for part in error["loc"])
        raise ValidationException(f"{field}: {error['msg']}" if field else error["msg"]) from exc


@status_router.get("/billing/status")
async def billing_status(db: Database, actor: Actor, readiness: bool = False):
    repository = BillingRepository(db)
    enabled = get_settings().billing_enabled
    active, pricing, calculation = await repository.get_active_pair(None)
    owner = actor.role in OWNER_ROLES
    issues = []
    if not enabled:
        issues.append("release_disabled")
    if active is None:
        issues.append("policy_missing")
    elif pricing is None or calculation is None:
        issues.append("policy_incomplete")
    hello = await db.command("hello")
    if not hello.get("setName"):
        issues.append("replica_set_required")
    elif not hello.get("isWritablePrimary"):
        issues.append("primary_required")
    transactions_ready = not any(issue in issues for issue in ("replica_set_required", "primary_required"))
    unverified_products = None
    if readiness:
        shop = await SettingsRepository(db).get_settings() or {}
        seller = shop.get("gst", {}).get("stateCode")
        if not isinstance(seller, str) or seller not in VALID_STATE_CODES:
            issues.append("seller_state_required")
        if not owner:
            issues.append("owner_required")
        unverified_products = await db["products"].count_documents({"$or": [
            {"price_basis": {"$nin": ["inclusive", "exclusive"]}},
            {"price_revision": {"$in": [None, ""]}}, {"gst_rate": None},
        ]})
    available = bool(enabled and active and pricing and calculation and transactions_ready)
    profiles = await repository.get_pricing(active.pricing_revision_id) if available else None
    return {"active": available,
            "checkout_blocked": not transactions_ready or ((enabled or active is not None) and not available),
            "default_profile_id": profiles.default_profile_id if profiles else None,
            "profiles": [{"id": profile.id, "name": profile.name} for profile in profiles.profiles
                         if profile.enabled and (owner or profile.available_to == "cashiers")] if profiles else [],
            "can_configure": available and owner, "can_override": bool(profiles and owner and profiles.allow_overrides),
            "can_enter_manual_rate": available and owner,
            "issues": issues, "unverified_products": unverified_products}


@router.post("/invoice-quotes")
async def invoice_quote(request: Request, db: Database, actor: Actor):
    payload = await read_input(request, CheckoutInput)
    quote = await prepare_checkout(db, payload, actor)
    expires_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(minutes=10)
    return {"quote_ref": sign_quote(payload, quote, actor, expires_at), "expires_at": expires_at, "breakdown": quote.public_breakdown()}


@router.post("/invoices")
async def submit_invoice(request: Request, db: Database, actor: Actor, idempotency_key: Annotated[UUID, Header()]):
    payload = await read_input(request, SubmitCheckout)
    status, body = await _checkout_writer(request, db).submit(payload, str(idempotency_key), actor)
    return JSONResponse(status_code=status, content=body)


@router.get("/invoices/{invoice_id}")
async def saved_invoice(invoice_id: UUID, db: Database, actor: Actor):
    invoice = await InvoiceService(db).get_invoice(str(invoice_id))
    if invoice.calculation is None:
        return InvoiceResponse.from_mongo_doc(invoice)
    return invoice.model_dump(mode="json", exclude={"items": {"__all__": {
        "calculation": {"pricing": {"override_by", "override_reason", "manual_by"}},
    }}})


@router.get("/checkout-attempts/{attempt_id}")
async def checkout_status(attempt_id: UUID, db: Database, actor: Actor):
    return await CheckoutCommit(db).status(str(attempt_id), actor)


@router.get("/checkout-attempts")
async def unresolved_checkouts(db: Database, actor: Actor):
    return await CheckoutCommit(db).unresolved(actor)


@router.post("/checkout-attempts/{attempt_id}/resume")
async def resume_checkout(attempt_id: UUID, request: Request, db: Database, actor: Actor):
    status, body = await _checkout_writer(request, db).resume(str(attempt_id), actor)
    return JSONResponse(status_code=status, content=body)


@router.post("/checkout-attempts/{attempt_id}/acknowledge", status_code=204)
async def acknowledge_checkout(attempt_id: UUID, db: Database, actor: Actor) -> None:
    await CheckoutCommit(db).acknowledge(str(attempt_id), actor)


@router.post("/checkout-attempts/{attempt_id}/abandon")
async def abandon_checkout(attempt_id: UUID, db: Database, actor: Actor):
    status, body = await CheckoutCommit(db).abandon(str(attempt_id), actor)
    return JSONResponse(status_code=status, content=body)


@router.get("/billing/pricing")
async def pricing_workspace(db: Database, actor: Actor):
    require_pricing_owner(actor)
    return await profile_workspace(db)


@status_router.get("/billing/pricing/preparation")
async def pricing_preparation(actor: Actor):
    return preparation_workspace(actor.user_id)


@status_router.post("/billing/pricing/preparation/validate")
async def validate_pricing_preparation(request: Request, actor: Actor):
    return review_preparation(await read_input(request, DraftInput), actor, preview=False)


@status_router.post("/billing/pricing/preparation/sandbox")
async def preview_pricing_preparation(request: Request, actor: Actor):
    return review_preparation(await read_input(request, DraftInput), actor, preview=True)


@router.post("/billing/pricing/sandbox")
async def pricing_sandbox(request: Request, db: Database, actor: Actor):
    require_pricing_owner(actor)
    return await preview_example(db, await read_input(request, DraftInput), actor)


@router.get("/billing/catalog/{product_id}/price-basis")
async def catalog_price_basis(product_id: UUID, db: Database, actor: Actor):
    require_pricing_owner(actor)
    return await compare_catalog_basis(db, str(product_id))


@router.post("/billing/catalog/{product_id}/price-basis")
async def approve_catalog_price_basis(product_id: UUID, request: Request, db: Database, actor: Actor):
    require_pricing_owner(actor)
    return await verify_catalog_basis(db, str(product_id), await read_input(request, VerifyCatalogBasis), actor.user_id)


@router.put("/billing/pricing/drafts/{draft_id}")
async def save_pricing_draft(draft_id: UUID, request: Request, db: Database, actor: Actor):
    require_pricing_owner(actor)
    return await save_draft(db, str(draft_id), await read_input(request, DraftInput), actor)


@router.get("/billing/pricing/drafts/{draft_id}/review")
async def review_pricing_draft(draft_id: UUID, db: Database, actor: Actor):
    require_pricing_owner(actor)
    return await review_draft(db, await get_draft(db, str(draft_id)), actor)


@router.post("/billing/pricing/drafts/{draft_id}/approval")
async def approve_pricing_draft(draft_id: UUID, request: Request, db: Database, actor: Actor):
    require_pricing_owner(actor)
    return await approve_draft(db, str(draft_id), await read_input(request, ReviewInput), actor)


@router.post("/billing/pricing/drafts/{draft_id}/activation")
async def activate_pricing_draft(draft_id: UUID, request: Request, db: Database, actor: Actor):
    require_pricing_owner(actor)
    return await activate_draft(db, str(draft_id), await read_input(request, ReviewInput), actor)
