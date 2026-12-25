import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from pypdf import PdfReader
from reportlab.pdfgen.canvas import Canvas

from backend.config.settings import Settings
from backend.modules.invoices import routes as invoice_routes
from backend.modules.invoices.models import InvoiceDoc
from backend.modules.invoices.service import InvoiceService
from backend.modules.templates import craftmypdf, routes
from backend.modules.templates.service import InvoiceTemplateService
from backend.shared.middleware.auth_guard import AuthenticatedUser, get_current_user
from backend.shared.middleware.error_handler import register_exception_handlers


@pytest.mark.asyncio
async def test_craftmypdf_preview_sends_only_fixed_sample_data(monkeypatch):
    settings = Settings(CRAFTMYPDF_API_KEY="test-key")
    monkeypatch.setattr(routes, "get_settings", lambda: settings)
    sent = []
    pdf = b"%PDF-1.7\nfixture"

    def provider(request):
        sent.append(request)
        return httpx.Response(200, headers={"Content-Type": "application/pdf"}, content=pdf)

    client_type = httpx.AsyncClient
    monkeypatch.setattr(craftmypdf.httpx, "AsyncClient", lambda **kwargs: client_type(
        transport=httpx.MockTransport(provider), **kwargs))
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(routes.router)
    role = "operator"
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        user_id="fixture", username="fixture", token_version=0, role=role,
    )
    async with client_type(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        path = "/templates/manage/a4/craftmypdf-sample"
        assert (await client.post(path)).status_code == 403
        assert sent == []
        role = "admin"
        settings.CRAFTMYPDF_API_KEY = None
        assert (await client.post(path)).status_code == 503
        assert sent == []
        settings = Settings(CRAFTMYPDF_API_KEY="test-key")
        response = await client.post(path, json={"invoice_number": "UNRELATED", "buyer_name": "DO NOT FORWARD"})

    assert response.status_code == 200 and response.content == pdf
    assert response.headers["Cache-Control"] == "no-store"
    assert len(sent) == 1
    assert sent[0].url == "https://api.craftmypdf.com/v1/create"
    assert sent[0].headers["X-API-KEY"] == "test-key"
    payload = json.loads(sent[0].content)
    assert payload["template_id"] == "5cc77b231c1878f8"
    assert payload["export_type"] == "file"
    assert payload["data"]["invoice_number"] == "SAMPLE-2026-0042"
    assert payload["data"]["buyer_name"] == "Sample buyer"
    assert len(payload["data"]["items"]) == 2


@pytest.mark.asyncio
async def test_live_a4_routes_share_exact_provider_template_and_mark_drafts(monkeypatch):
    runtime = Settings(CRAFTMYPDF_API_KEY="test-key", CRAFTMYPDF_LIVE_A4=True)
    monkeypatch.setattr(routes, "get_settings", lambda: runtime)
    monkeypatch.setattr("backend.config.settings.get_settings", lambda: runtime)
    store = InvoiceTemplateService(object())
    monkeypatch.setattr(InvoiceTemplateService, "get_default_template", AsyncMock(side_effect=AssertionError("HTML fallback")))
    monkeypatch.setattr(routes.SettingsService, "get_settings", AsyncMock(return_value=SimpleNamespace(settings={
        "gst": {"gstin": "32ABCDE1234F1Z5", "stateCode": "32"},
    })))
    source = BytesIO()
    canvas = Canvas(source)
    for _ in range(2):
        canvas.drawString(40, 40, "Registered design fixture")
        canvas.showPage()
    canvas.save()
    sent = []

    def provider(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, content=source.getvalue(), headers={"Content-Type": "application/pdf"})

    client_type = httpx.AsyncClient
    monkeypatch.setattr(craftmypdf.httpx, "AsyncClient", lambda **kwargs: client_type(
        transport=httpx.MockTransport(provider), **kwargs))
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(routes.router)
    app.include_router(invoice_routes.router)
    app.dependency_overrides[routes.get_template_service] = lambda: store
    app.dependency_overrides[invoice_routes.get_db] = lambda: store.repository.db
    app.dependency_overrides[get_current_user] = lambda: AuthenticatedUser(
        user_id="fixture", username="Cashier", token_version=0, role="operator",
    )
    invoice_no = "INV-TEST-42"
    draft = {
        "invoice_date": "2026-12-24", "customer_name": "Fixture Buyer",
        "customer_address": "Fixture Address", "customer_phone": "5555555555",
        "customer_state_code": "32",
        "items": [{"description": "Paper pouch", "hsn": "4819", "qty": 5000, "rate": "1.20", "gst_rate": 18}],
    }
    items, totals = InvoiceService.legacy_invoice_amounts(routes.InvoicePreviewInput(**draft), "32")
    invoice = InvoiceDoc(**{key: value for key, value in draft.items() if key not in ("items", "invoice_date")},
                         **totals, invoice_no=invoice_no, invoice_date="2026-12-24T00:00:00Z",
                         signatory_name="Cashier", items=items)
    monkeypatch.setattr(InvoiceService, "get_invoice", AsyncMock(return_value=invoice))
    async with client_type(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        preview = await client.post("/templates/billing/preview?template_type=a4", json={"draft": draft})
        saved = await client.get(f"/invoices/{uuid4()}/html?template_type=a4")
        rejected = await client.post("/templates/billing/preview?template_type=a4",
                                     json={"draft": {**draft, "customer_state_code": "33"}})
        sample = await client.get("/templates/manage/a4/preview")

    assert preview.status_code == saved.status_code == sample.status_code == 200
    assert all(r.headers["Content-Type"] == "application/pdf" for r in (preview, saved, sample))
    assert all("DRAFT - NOT A TAX INVOICE" in page.extract_text() for page in PdfReader(BytesIO(preview.content)).pages)
    assert saved.content == source.getvalue()
    assert rejected.status_code == 422
    assert len(sent) == 3
    assert all(request["template_id"] == "5cc77b231c1878f8" for request in sent)
    assert [request["data"]["invoice_number"] for request in sent] == ["DRAFT", invoice_no, craftmypdf.SAMPLE_INVOICE_NO]
    saved_data = sent[1]["data"]
    assert saved_data["invoice_amount"] == "7080.00"
    assert saved_data["cgst_rate"] == "9"
    assert saved_data["items"][0]["rate_per_1000"] == "1200.00"
    assert saved_data["items"][0]["amount"] == "6000.00"
    assert saved_data["signatory_name"] == "Cashier"
    assert saved_data["vehicle_number"] == ""
    assert "5555555555" not in json.dumps(saved_data)
