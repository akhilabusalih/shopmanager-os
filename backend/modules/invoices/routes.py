"""
ShopManager OS — Invoice Routes (MongoDB)

All endpoints preserved exactly (same paths, methods, response models).
get_db() now yields AsyncDatabase; controllers receive it as Any.
"""

from __future__ import annotations

import csv
import io
from typing import Annotated, Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from backend.config.database import get_db
from backend.config.settings import get_settings
from backend.modules.billing.repository import BillingRepository
from backend.modules.invoices.controller import InvoiceController
from backend.modules.invoices.dto import InvoiceCreate, InvoiceResponse
from backend.modules.templates.custom import PRINT_HEADERS, TemplateKind
from backend.shared.dto.pagination import PaginatedResponse
from backend.shared.exceptions.app_exceptions import ConflictException
from backend.shared.middleware.auth_guard import AuthenticatedUser, get_current_user

router = APIRouter(
    prefix="/invoices",
    tags=["Invoices"],
    dependencies=[Depends(get_current_user)],
)


@router.post(
    "",
    response_model=InvoiceResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new invoice",
)
async def create_invoice(
    data: InvoiceCreate,
    db: Annotated[Any, Depends(get_db)],
    actor: AuthenticatedUser = Depends(get_current_user),
) -> InvoiceResponse:
    if get_settings().billing_enabled or await BillingRepository(db).get_active():
        raise ConflictException("Use the current Billing screen to quote and save this sale.")
    return await InvoiceController.create_invoice(data.model_copy(update={"signatory_name": actor.username}), db)


@router.get(
    "/export",
    response_class=PlainTextResponse,
    summary="Export invoices to CSV",
)
async def export_invoices(
    db: Annotated[Any, Depends(get_db)],
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    status_filter: Optional[str] = Query(default=None, alias="status"),
    search: Optional[str] = None,
) -> PlainTextResponse:
    return await InvoiceController.export_invoices(
        db, start_date=start_date, end_date=end_date,
        status=status_filter, search=search,
    )


@router.get(
    "/next-number",
    summary="Get preview of next invoice number (non-reserving)",
)
async def get_next_invoice_number(
    db: Annotated[Any, Depends(get_db)],
) -> dict:
    return await InvoiceController.get_next_invoice_number(db)


@router.get(
    "",
    response_model=PaginatedResponse[InvoiceResponse],
    summary="Get paginated invoices",
)
async def get_all_invoices(
    db: Annotated[Any, Depends(get_db)],
    page: int = 1,
    per_page: int = 20,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    status_filter: Optional[str] = Query(default=None, alias="status"),
    search: Optional[str] = None,
) -> PaginatedResponse[InvoiceResponse]:
    return await InvoiceController.get_all_invoices(
        db, page=page, per_page=per_page, start_date=start_date,
        end_date=end_date, status=status_filter, search=search,
    )


@router.get(
    "/{invoice_id}/html",
    response_class=HTMLResponse,
    summary="Get invoice as rendered HTML (A4)",
)
async def get_invoice_html(
    invoice_id: UUID,
    db: Annotated[Any, Depends(get_db)],
    template_type: TemplateKind = Query("a4", description="a4 or thermal"),
) -> Response:
    from backend.config.settings import get_settings
    from backend.modules.invoices.service import InvoiceService
    from backend.modules.settings.service import SettingsService
    from backend.modules.templates.service import InvoiceTemplateService
    from backend.modules.templates.rendering_service import TemplateRenderingService
    from backend.modules.templates.craftmypdf import render_a4_invoice

    inv_service = InvoiceService(db)
    invoice = await inv_service.get_invoice(str(invoice_id))

    settings_service = SettingsService(db)
    settings = (await settings_service.get_settings()).settings
    runtime = get_settings()
    if template_type == "a4" and runtime.CRAFTMYPDF_LIVE_A4:
        return await render_a4_invoice(runtime, invoice, settings)

    template_service = InvoiceTemplateService(db)
    template = await template_service.get_default_template(template_type)

    html_content = TemplateRenderingService.render_html(template, invoice, settings)
    return HTMLResponse(content=html_content, headers=PRINT_HEADERS)


@router.get(
    "/{invoice_id}/thermal",
    response_class=HTMLResponse,
    summary="Get invoice as rendered HTML (Thermal)",
)
async def get_invoice_thermal(
    invoice_id: UUID,
    db: Annotated[Any, Depends(get_db)],
) -> HTMLResponse:
    return await get_invoice_html(invoice_id=invoice_id, db=db, template_type="thermal")


@router.get(
    "/{invoice_id}",
    response_model=InvoiceResponse,
    summary="Get an invoice by ID",
)
async def get_invoice(
    invoice_id: UUID,
    db: Annotated[Any, Depends(get_db)],
) -> InvoiceResponse:
    return await InvoiceController.get_invoice(invoice_id, db)


@router.post(
    "/{invoice_id}/cancel",
    response_model=InvoiceResponse,
    summary="Cancel an invoice",
)
async def cancel_invoice(
    invoice_id: UUID,
    db: Annotated[Any, Depends(get_db)],
) -> InvoiceResponse:
    return await InvoiceController.cancel_invoice(invoice_id, db)


@router.delete(
    "/{invoice_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Hard-delete a cancelled invoice",
)
async def delete_invoice(
    invoice_id: UUID,
    db: Annotated[Any, Depends(get_db)],
) -> None:
    await InvoiceController.delete_invoice(invoice_id, db)
