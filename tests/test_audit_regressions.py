"""Regression coverage for the audit's failing integration and integrity paths."""
from datetime import date
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, patch
from backend.config.settings import get_settings
from uuid import uuid4

import pytest
from pydantic import ValidationError

from backend.modules.customers.dto import CustomerUpdate
from backend.modules.products.dto import ProductUpdate
from backend.modules.invoices.dto import InvoiceCreate, InvoiceItemCreate
from backend.modules.invoices.models import InvoiceDoc
from backend.modules.invoices.routes import get_invoice_html
from backend.modules.invoices.service import InvoiceService
from backend.modules.settings.dto import UpdateSettingsRequest
from backend.modules.settings.service import SettingsService
from backend.modules.backup.service import BackupService
from backend.shared.exceptions.app_exceptions import BadRequestException, InvalidTokenException
from backend.shared.middleware.auth_guard import get_current_session
from backend.shared.utils.gst_service import GSTService
from test_phase4_billing_acid import FakeDB, billing_context, _make_product, _make_invoice_create
from test_phase3_auth_hardened import FakeDB as AuthDB
from backend.modules.auth.service import AuthService


@pytest.mark.parametrize('model,field', [(ProductUpdate, 'name'), (ProductUpdate, 'price'), (CustomerUpdate, 'phone'), (CustomerUpdate, 'state')])
def test_required_patch_fields_reject_null(model, field):
    with pytest.raises(ValidationError):
        model(**{field: None})


def test_cancelled_invoice_cannot_be_created():
    data = _make_invoice_create().model_dump()
    data['status'] = 'Cancelled'
    with pytest.raises(ValidationError):
        InvoiceCreate(**data)


@pytest.mark.parametrize('rate', [0.5, 1.99, 99.95, 100.05])
def test_component_rounding_matches_line_total(rate):
    result = GSTService.compute_item_totals(1, rate, 18)
    assert Decimal(str(result.total_amt)).quantize(Decimal('.01')) == (
        Decimal(str(result.taxable_amt)) + Decimal(str(result.cgst_amt)) + Decimal(str(result.sgst_amt))
    ).quantize(Decimal('.01'))


@pytest.mark.asyncio
async def test_settings_save_uses_repository_without_sqlalchemy():
    service = SettingsService(FakeDB())
    service.repo.save_settings = AsyncMock()
    await service.update_settings(UpdateSettingsRequest(settings={'shop': {'businessName': 'Grandpa Shop'}}))
    saved = service.repo.save_settings.call_args.args[0]
    assert saved['shop']['businessName'] == 'Grandpa Shop'
    assert saved['invoice']['prefix'] == 'INV'


@pytest.mark.asyncio
async def test_invoice_html_renders_real_shop_identity():
    invoice = InvoiceDoc(invoice_no='INV-1', invoice_date='2026-11-28T00:00:00Z', customer_name='Buyer')
    with patch.object(InvoiceService, 'get_invoice', AsyncMock(return_value=invoice)), \
         patch.object(SettingsService, 'get_settings', AsyncMock(return_value=MagicMock(settings={'shop': {'businessName': 'Grandpa Shop'}, 'gst': {'gstin': 'TEST'}}))), \
         patch('backend.modules.templates.service.InvoiceTemplateService.get_default_template', AsyncMock(return_value=MagicMock(content='<h1>{{ settings.shop.businessName }}</h1>'))):
        response = await get_invoice_html(uuid4(), FakeDB(), 'a4')
    assert 'Grandpa Shop' in response.body.decode()


@pytest.mark.asyncio
async def test_standalone_billing_writes_nothing():
    db = FakeDB()
    with patch('backend.modules.invoices.service.get_mongo_client') as client:
        client.return_value.admin.command = AsyncMock(return_value={})
        with pytest.raises(BadRequestException):
            await InvoiceService(db).create_invoice(_make_invoice_create())
    assert not db['invoices']._docs
    assert not db['counters']._docs


@pytest.mark.asyncio
async def test_duplicate_product_lines_have_chained_inventory_logs(monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    db = FakeDB()
    product = await _make_product(db, 10)
    request = _make_invoice_create(product.id, 2)
    request.items.append(request.items[0].model_copy())
    async with billing_context(db):
        await InvoiceService(db).create_invoice(request)
    logs = list(db['inventory_logs']._docs.values())
    assert [(r['qty_before'], r['qty_after']) for r in logs] == [(10, 8), (8, 6)]


@pytest.mark.asyncio
async def test_insufficient_stock_at_write_is_rejected(monkeypatch):
    monkeypatch.setattr(get_settings(), "STOCK_TRACKING_ENABLED", True)
    db = FakeDB()
    product = await _make_product(db, 10)
    service = InvoiceService(db)
    request = _make_invoice_create(product.id, 2)
    cached = await service._check_stock(request)
    db['products']._docs[product.id]['stock'] = 1
    with pytest.raises(BadRequestException):
        await service._do_billing_writes(request, service._build_items_with_gst(request),
                                        {'subtotal': Decimal(200), 'cgst': Decimal(18), 'sgst': Decimal(18), 'igst': Decimal(0), 'total': Decimal(236)},
                                        cached, 'INV', 'financial_year', None)
    assert db['products']._docs[product.id]['stock'] == 1


@pytest.mark.asyncio
async def test_interstate_invoice_uses_igst():
    db = FakeDB()
    request = _make_invoice_create()
    request.customer_state_code = '27'
    async with billing_context(db):
        response = await InvoiceService(db).create_invoice(request)
    assert response.igst == 36
    assert response.cgst == response.sgst == 0


@pytest.mark.asyncio
async def test_bad_backup_is_rejected_before_any_deletion():
    db = FakeDB()
    db['products']._docs['existing'] = {'_id': 'existing', 'stock': 5}
    service = BackupService(db)
    with pytest.raises(BadRequestException):
        await service.restore_backup('{"metadata":{"application":"ShopManager OS","backup_version":"2.0"},"settings":[],"invoice_templates":[],"customers":[],"products":[{}],"invoices":[]}')
    assert db['products']._docs['existing']['stock'] == 5


@pytest.mark.asyncio
async def test_wrong_recovery_attempts_are_limited():
    service = AuthService(AuthDB())
    for _ in range(5):
        await service.request_recovery_token('missing', 'wrong')
    with pytest.raises(Exception) as error:
        await service.request_recovery_token('missing', 'wrong')
    assert error.value.status_code == 429


@pytest.mark.asyncio
async def test_revoked_token_is_rejected_on_business_guard():
    import jwt
    from fastapi.security import HTTPAuthorizationCredentials
    token = jwt.encode({'sub': 'operator', 'username': 'admin', 'tv': 0, 'exp': 4102444800}, get_settings().SECRET_KEY, algorithm='HS256')
    db = MagicMock()
    db.__getitem__.return_value.find_one = AsyncMock(return_value={'token_version': 1})
    with patch('backend.config.database.get_database', return_value=db), pytest.raises(InvalidTokenException):
        await get_current_session(HTTPAuthorizationCredentials(scheme='Bearer', credentials=token))
