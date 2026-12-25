"""Bootstrap security and bounded dashboard queries against an isolated database."""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import jwt
import pytest
import pytest_asyncio
from fastapi import FastAPI
from pymongo import AsyncMongoClient

from backend.config.database import get_db
from backend.config.settings import get_settings
from backend.modules.auth.routes import router as auth_router
from backend.modules.auth.service import AuthService
from backend.modules.analytics.routes import router as analytics_router
from backend.modules.analytics.service import AnalyticsService
from backend.modules.analytics.dto import AnalyticsSummaryResponse
from backend.modules.invoices.models import InvoiceDoc, InvoiceItemDoc
from backend.modules.settings.repository import SettingsRepository
from backend.modules.settings.service import DEFAULT_SETTINGS
from backend.shared.middleware.error_handler import register_exception_handlers


@pytest_asyncio.fixture
async def startup_client():
    mongo = AsyncMongoClient(get_settings().MONGODB_URL, tz_aware=True, serverSelectionTimeoutMS=2000)
    db = mongo['shopmanager_startup_test_' + uuid4().hex]
    try:
        login = await AuthService(db).setup_initial_user('startup-test', 'passcode')
        await SettingsRepository(db).save_settings(DEFAULT_SETTINGS)
        app = FastAPI()
        register_exception_handlers(app)
        app.include_router(auth_router, prefix='/api/auth')
        app.include_router(analytics_router, prefix='/api')
        async def database():
            yield db
        app.dependency_overrides[get_db] = database
        with patch('backend.config.database.get_database', return_value=db):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://startup',
                                         headers={'Authorization': f'Bearer {login.access_token}'}) as client:
                yield client, db, login
    finally:
        assert db.name.startswith('shopmanager_startup_test_')
        await mongo.drop_database(db.name)
        await mongo.close()


@pytest.mark.asyncio
async def test_bootstrap_restores_valid_session_and_settings_in_one_response(startup_client):
    client, _, _ = startup_client
    result = await client.get('/api/auth/bootstrap')
    assert result.status_code == 200
    body = result.json()
    assert body['valid'] and not body['locked'] and not body['needs_setup']
    assert body['user']['username'] == 'startup-test'
    assert body['settings']['invoice']['prefix'] == 'INV'
    assert 'password_hash' not in result.text


@pytest.mark.asyncio
async def test_anonymous_bootstrap_reveals_no_shop_or_operator_data(startup_client):
    client, _, _ = startup_client
    client.headers.pop('Authorization')
    body = (await client.get('/api/auth/bootstrap')).json()
    assert not body['valid'] and not body['needs_setup']
    assert body['settings'] is None and body['user'] is None
    assert (await client.get('/api/analytics/dashboard')).status_code == 401


@pytest.mark.asyncio
async def test_first_run_reports_setup_without_exposing_data(startup_client):
    client, db, _ = startup_client
    await db['users'].delete_many({})
    body = (await client.get('/api/auth/bootstrap')).json()
    assert body['needs_setup'] and not body['valid']
    assert body['settings'] is None


@pytest.mark.asyncio
async def test_locked_bootstrap_exposes_no_settings_and_dashboard_remains_guarded(startup_client):
    client, _, _ = startup_client
    await client.post('/api/auth/lock')
    result = (await client.get('/api/auth/bootstrap')).json()
    assert result['valid'] and result['locked'] and result['settings'] is None
    assert (await client.get('/api/analytics/dashboard')).status_code == 423


@pytest.mark.asyncio
@pytest.mark.parametrize('state', ['expired', 'revoked'])
async def test_ended_sessions_cannot_bootstrap_protected_state(startup_client, state):
    client, _, login = startup_client
    if state == 'expired':
        payload = jwt.decode(login.access_token, get_settings().SECRET_KEY, algorithms=['HS256'])
        payload['exp'] = datetime.now(timezone.utc) - timedelta(seconds=1)
        client.headers['Authorization'] = 'Bearer ' + jwt.encode(payload, get_settings().SECRET_KEY, algorithm='HS256')
    else:
        await client.post('/api/auth/logout')
    assert (await client.get('/api/auth/bootstrap')).status_code == 401
    assert (await client.get('/api/analytics/dashboard')).status_code == 401


@pytest.mark.asyncio
async def test_dashboard_preserves_paid_metrics_and_returns_bounded_projected_data(startup_client):
    client, db, _ = startup_client
    await db['products'].insert_many([{'_id':str(i), 'stock':stock} for i, stock in enumerate([0,5,20])])
    await db['customers'].insert_many([{'_id':'buyer'}, {'_id':'no-purchases'}])
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    midnight = datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc)
    for index in range(12):
        invoice = InvoiceDoc(invoice_no=f'TEST-{index}', customer_name='Test Buyer',
                             invoice_date=midnight if index < 11 else midnight-timedelta(days=366),
                             customer_id='buyer', status='Credit' if index == 9 else 'Cancelled' if index == 10 else 'Paid',
                             subtotal=Decimal('1000'), cgst=Decimal('90'), sgst=Decimal('90'), total=Decimal('1180'),
                             items=[InvoiceItemDoc(description='Test product', hsn='1234', qty=10, rate=Decimal('100'), gst_rate=18)])
        await db['invoices'].insert_one(invoice.to_mongo())
    response = await client.get('/api/analytics/dashboard')
    assert response.status_code == 200, response.text
    body = response.json()
    assert body['today']['total_invoices'] == 9
    assert body['today']['total_revenue'] == 9*1180
    assert body['all_time']['total_invoices'] == 10
    assert body['all_time']['customer_count'] == 2
    assert body['low_stock_count'] == 0
    assert len(body['recent_invoices']) == 8
    assert all('items' not in invoice for invoice in body['recent_invoices'])
    assert 'products' not in body


@pytest.mark.asyncio
async def test_independent_dashboard_queries_start_together():
    service = AnalyticsService(MagicMock())
    barrier = asyncio.Barrier(3)
    summary = AnalyticsSummaryResponse(total_revenue=0,total_invoices=0,customer_count=2,average_invoice_value=0,total_gst_collected=0)
    async def wait_and_return(value):
        await barrier.wait()
        return value
    async def get_summary(*args):
        return await wait_and_return(summary)
    service.get_summary = get_summary
    async def low(*args): pytest.fail("Dashboard queried stock in catalog-only mode")
    async def recent(*args): return await wait_and_return([])
    service.repository.count_customers = AsyncMock(return_value=2)
    service.repository.count_low_stock = low
    service.repository.get_recent_invoices = recent
    with patch('backend.modules.settings.service.SettingsService.get_settings', AsyncMock(return_value=SimpleNamespace(settings=DEFAULT_SETTINGS))):
        result = await asyncio.wait_for(service.get_dashboard(), timeout=1)
    assert result.low_stock_count == 0
