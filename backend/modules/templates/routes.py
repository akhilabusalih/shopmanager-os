"""
ShopManager OS — Invoice Template Routes
"""

from typing import Annotated, Literal, Sequence
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict

from backend.modules.billing.checkout import OWNER_ROLES
from backend.modules.settings.service import SettingsService
from backend.modules.templates.controller import InvoiceTemplateController, get_template_service
from backend.modules.templates.a4_design import A4_DESIGN
from backend.modules.templates.default_templates import A4_DEFAULT_TEMPLATE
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


@router.get("/manage/{kind}")
async def template_workspace(kind: TemplateKind, service: Service, actor: Actor):
    versions = TemplateVersions(service.repository.db)
    state = await versions.read(kind)
    active = await service.get_default_template(kind)
    admin = actor.role in OWNER_ROLES
    settings = (await SettingsService(service.repository.db).get_settings()).settings
    actor_ids = ({event.actor for event in state.activations} | {row.uploaded_by for row in state.versions}) if state and admin else set()
    users = await service.repository.db["users"].find({"_id": {"$in": list(actor_ids)}}, {"username": 1}).to_list() if actor_ids else []
    return {
        "can_manage": admin, "width": width_for(kind, settings), "active_name": active.name,
        "active_id": active.id if active.managed else None,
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
        active = await service.get_default_template(kind)
        sample = sample_invoice(interstate, uniform_gst=kind == "a4" and active.content in (A4_DESIGN, A4_DEFAULT_TEMPLATE))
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
