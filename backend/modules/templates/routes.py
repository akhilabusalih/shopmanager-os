"""
ShopManager OS — Invoice Template Routes
"""

from datetime import datetime, timezone
from typing import Annotated, Literal, Sequence
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, model_validator

from backend.config.settings import get_settings
from backend.modules.billing.checkout import OWNER_ROLES, SubmitCheckout, prepare_checkout, verify_quote
from backend.modules.billing.models import BillingValue
from backend.modules.billing.routes import read_input
from backend.modules.invoices.dto import InvoicePreviewInput
from backend.modules.invoices.models import InvoiceDoc, LINE_AMOUNTS
from backend.modules.invoices.service import InvoiceService
from backend.modules.settings.service import SettingsService
from backend.modules.templates.controller import InvoiceTemplateController, get_template_service
from backend.modules.templates.craftmypdf import pdf_response, render_a4_invoice, render_a4_sample
from backend.modules.templates.a4_design import is_builtin_a4
from backend.modules.templates.custom import MAX_SOURCE, TemplateKind, width_for
from backend.modules.templates.dto import InvoiceTemplateResponse
from backend.modules.templates.rendering_service import TemplateRenderingService
from backend.modules.templates.service import InvoiceTemplateService
from backend.modules.templates.starter import starter_template
from backend.modules.templates.versions import TemplateVersions, sample_invoice
from backend.monitoring.events import emit
from backend.shared.exceptions.app_exceptions import AppException, ValidationException
from backend.shared.middleware.auth_guard import AuthenticatedUser, get_current_user


router = APIRouter(
    prefix="/templates",
    tags=["Templates"],
    dependencies=[Depends(get_current_user)]
)

Actor = Annotated[AuthenticatedUser, Depends(get_current_user)]
Service = Annotated[InvoiceTemplateService, Depends(get_template_service)]


def require_manager(actor):
    if actor.role not in OWNER_ROLES:
        raise AppException("Template management requires an authorized administrator.", status_code=403)


class ChangeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: UUID | None
    version_id: UUID | None


class BillingPreviewRequest(BillingValue):
    invoice_no: str = "Draft"
    draft: InvoicePreviewInput | None = None
    quote: SubmitCheckout | None = None

    @model_validator(mode="after")
    def check_source(self):
        if (self.draft is None) == (self.quote is None) or len(self.invoice_no) > 100:
            raise ValueError("Provide one draft or reviewed quote for the preview.")
        return self


@router.post("/billing/preview")
async def billing_preview(request: Request, service: Service, actor: Actor, template_type: TemplateKind = "a4"):
    payload = await read_input(request, BillingPreviewRequest)
    db = service.repository.db
    settings = (await SettingsService(db).get_settings()).settings
    if payload.quote:
        if not get_settings().billing_enabled:
            raise ValidationException("Versioned billing is unavailable.")
        sale = payload.quote.sale
        prepared = await prepare_checkout(db, sale, actor)
        verify_quote(payload.quote.quote_ref, sale, prepared, actor)
        data = prepared.invoice
        result = prepared.result
        items = list(result.items)
        calculation = result.calculation
        totals = {field: getattr(result, field) for field in ("subtotal", "cgst", "sgst", "igst", "total")}
    else:
        data = payload.draft
        items, totals = InvoiceService.legacy_invoice_amounts(data, settings.get("gst", {}).get("stateCode", "32"))
        for item in items:
            item.amount_sources = dict.fromkeys(LINE_AMOUNTS, "original")
        calculation = None
    values = data.model_dump(exclude={"invoice_date", "invoice_no", "items", "subtotal", "cgst", "sgst", "igst",
                                      "total", "signatory_name", "customer_id"})
    invoice = InvoiceDoc(
        **values, **totals, invoice_no=payload.invoice_no, signatory_name=actor.username,
        invoice_date=datetime.combine(data.invoice_date, datetime.min.time(), tzinfo=timezone.utc),
        items=items, calculation=calculation,
    )
    runtime = get_settings()
    if template_type == "a4" and runtime.CRAFTMYPDF_LIVE_A4:
        return await render_a4_invoice(runtime, invoice, settings, draft=True)
    template = await service.get_default_template(template_type)
    return {"html": TemplateRenderingService.render_html(template, invoice, settings)}


@router.post("/manage/a4/craftmypdf-sample")
async def craftmypdf_sample(actor: Actor):
    require_manager(actor)
    pdf = await render_a4_sample(get_settings())
    return pdf_response(pdf)


@router.get("/manage/{kind}")
async def template_workspace(kind: TemplateKind, service: Service, actor: Actor):
    versions = TemplateVersions(service.repository.db)
    state = await versions.read(kind)
    active = await service.get_default_template(kind)
    admin = actor.role in OWNER_ROLES
    runtime = get_settings()
    craftmypdf_active = kind == "a4" and runtime.CRAFTMYPDF_LIVE_A4
    settings = (await SettingsService(service.repository.db).get_settings()).settings
    actor_ids = ({event.actor for event in state.activations} | {row.uploaded_by for row in state.versions}) if state and admin else set()
    users = await service.repository.db["users"].find({"_id": {"$in": list(actor_ids)}}, {"username": 1}).to_list() if actor_ids else []
    return {
        "can_manage": admin, "width": width_for(kind, settings),
        "active_name": "CraftMyPDF" if craftmypdf_active else active.name,
        "craftmypdf_active": craftmypdf_active,
        "craftmypdf_sample_ready": kind == "a4" and admin and bool(
            get_settings().CRAFTMYPDF_API_KEY and get_settings().CRAFTMYPDF_TEMPLATE_ID
        ),
        "active_id": active.id if active.managed and not craftmypdf_active else None,
        "revision": state.revision if state and admin else None,
        "activations": list(reversed(state.activations)) if state and admin else [],
        "versions": [row.model_dump(exclude={"content"}) for row in reversed(state.versions)] if state and admin else [],
        "actors": {row["_id"]: row.get("username", row["_id"]) for row in users},
    }


@router.post("/manage/{kind}/upload", status_code=201)
async def upload_template(kind: TemplateKind, request: Request, service: Service, actor: Actor,
                          filename: str = Query(min_length=1, max_length=100)):
    require_manager(actor)
    if request.headers.get("content-type") != "application/octet-stream":
        raise AppException("Send the template file as application/octet-stream.", status_code=415)
    try:
        source = bytearray()
        async for chunk in request.stream():
            if len(source) + len(chunk) > MAX_SOURCE:
                raise ValidationException("The template exceeds the 64 KB limit.")
            source.extend(chunk)
        settings = (await SettingsService(service.repository.db).get_settings()).settings
        row = await TemplateVersions(service.repository.db).upload(
            kind, filename, bytes(source), actor.user_id, settings)
    except ValidationException:
        emit("application", "WARNING", __name__, "template.upload_validation", kind=kind, outcome="rejected",
             actor_id=actor.user_id)
        raise
    emit("application", "INFO", __name__, "template.upload_validation", kind=kind, outcome="success",
         actor_id=actor.user_id, version_id=str(row.id))
    return row.model_dump(exclude={"content"})


@router.get("/manage/{kind}/preview")
async def preview_template(kind: TemplateKind, service: Service, actor: Actor,
                           version_id: UUID | None = None, interstate: bool = False):
    if version_id:
        require_manager(actor)
    settings = (await SettingsService(service.repository.db).get_settings()).settings
    try:
        if version_id:
            return await TemplateVersions(service.repository.db).preview(kind, version_id, settings, interstate)
        runtime = get_settings()
        if kind == "a4" and runtime.CRAFTMYPDF_LIVE_A4:
            return pdf_response(await render_a4_sample(runtime))
        active = await service.get_default_template(kind)
        sample = sample_invoice(interstate, uniform_gst=kind == "a4" and is_builtin_a4(active.content))
        return {"html": TemplateRenderingService.render_html(active, sample, settings),
                "width": width_for(kind, settings)}
    except ValidationException:
        emit("application", "WARNING", __name__, "template.preview_failed", kind=kind, actor_id=actor.user_id)
        raise


@router.get("/manage/{kind}/starter")
async def starter(kind: TemplateKind):
    return {"source": starter_template(kind), "filename": f"shopmanager-{kind}.html"}


@router.post("/manage/{kind}/{operation}", status_code=204)
async def update_template(kind: TemplateKind, operation: Literal["activate", "restore", "previewed", "delete"],
                          body: ChangeRequest, service: Service, actor: Actor):
    require_manager(actor)
    if kind == "a4" and get_settings().CRAFTMYPDF_LIVE_A4 and operation in ("activate", "restore"):
        raise ValidationException("A4 output is managed by the configured CraftMyPDF template.")
    if (operation == "restore") != (body.version_id is None):
        raise ValidationException("Select the corresponding template version or restore the built-in layout.")
    settings = (await SettingsService(service.repository.db).get_settings()).settings
    await TemplateVersions(service.repository.db).change(kind, body.revision, body.version_id, actor.user_id, settings, operation)

@router.get(
    "",
    response_model=Sequence[InvoiceTemplateResponse],
    summary="Get all templates"
)
async def get_all_templates(
    template_type: str | None = Query(None, description="Filter by 'a4' or 'thermal'"),
    response: Sequence[InvoiceTemplateResponse] = Depends(InvoiceTemplateController.get_all_templates)
) -> Sequence[InvoiceTemplateResponse]:
    return response

@router.get(
    "/{template_id}",
    response_model=InvoiceTemplateResponse,
    summary="Get a template by ID"
)
async def get_template(
    template_id: UUID,
    response: InvoiceTemplateResponse = Depends(InvoiceTemplateController.get_template)
) -> InvoiceTemplateResponse:
    return response
