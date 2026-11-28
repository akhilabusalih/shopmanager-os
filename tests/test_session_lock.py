"""HTTP-level session lifecycle tests exercise real auth guards and password checks."""
import copy
from types import SimpleNamespace
from uuid import uuid4
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import httpx
import jwt
import pytest
import pytest_asyncio
from fastapi import Depends, FastAPI
from pymongo.errors import DuplicateKeyError

from backend.config.database import get_db
from backend.config.settings import get_settings
from backend.modules.auth.routes import router
from backend.modules.auth.service import AuthService
from backend.shared.middleware.auth_guard import get_current_user
from backend.shared.middleware.auth_guard import get_current_session
from backend.shared.exceptions.app_exceptions import InvalidTokenException
from backend.shared.middleware.error_handler import register_exception_handlers


class Collection:
    def __init__(self):
        self.docs = {}

    @staticmethod
    def matches(doc, query):
        for key, value in query.items():
            if isinstance(value, dict):
                if '$ne' in value and doc.get(key) == value['$ne']:
                    return False
            elif doc.get(key) != value:
                return False
        return True

    async def find_one(self, query):
        return next((copy.deepcopy(d) for d in self.docs.values() if self.matches(d, query)), None)

    async def insert_one(self, doc):
        if doc['_id'] in self.docs:
            raise DuplicateKeyError('Duplicate id')
        self.docs[doc['_id']] = copy.deepcopy(doc)

    async def estimated_document_count(self):
        return len(self.docs)

    async def update_one(self, query, update, upsert=False):
        doc = next((d for d in self.docs.values() if self.matches(d, query)), None)
        if doc is None and upsert:
            if query['_id'] in self.docs:
                raise DuplicateKeyError('Duplicate id')
            doc = {'_id': query['_id'], **update.get('$setOnInsert', {})}
            self.docs[doc['_id']] = doc
        if doc is not None:
            doc.update(update.get('$set', {}))
            for key, amount in update.get('$inc', {}).items():
                doc[key] = doc.get(key, 0) + amount
        return SimpleNamespace(modified_count=int(doc is not None))

    async def find_one_and_update(self, query, update, return_document=False):
        before = await self.find_one(query)
        await self.update_one(query, update)
        return await self.find_one(query) if return_document else before


class Database:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, Collection())


@pytest_asyncio.fixture(params=['memory', 'mongodb'])
async def session_client(request):
    mongo = None
    if request.param == 'mongodb':
        from pymongo import AsyncMongoClient
        from pymongo.errors import PyMongoError
        mongo = AsyncMongoClient(get_settings().MONGODB_URL, tz_aware=True, serverSelectionTimeoutMS=2000)
        try:
            await mongo.admin.command('ping')
        except PyMongoError:
            await mongo.close()
            pytest.skip('Local MongoDB is unavailable for isolated session persistence tests')
        db = mongo['shopmanager_lock_test_' + uuid4().hex]
    else:
        db = Database()
    result = await AuthService(db).setup_initial_user('grandpa', 'passcode')
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(router, prefix='/api/auth')

    @app.get('/api/protected', dependencies=[Depends(get_current_user)])
    async def protected():
        return {'ok': True}

    async def database():
        yield db

    app.dependency_overrides[get_db] = database
    try:
        with patch('backend.config.database.get_database', return_value=db):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://test',
                                         headers={'Authorization': f'Bearer {result.access_token}'}) as client:
                yield client, db, result
    finally:
        if mongo is not None:
            assert db.name.startswith('shopmanager_lock_test_')
            await mongo.drop_database(db.name)
            await mongo.close()


@pytest.mark.asyncio
async def test_valid_unlock_restores_same_session_without_extending_expiry(session_client):
    client, db, login = session_client
    original = jwt.decode(login.access_token, get_settings().SECRET_KEY, algorithms=['HS256'])
    assert (await client.get('/api/protected')).status_code == 200
    assert (await client.post('/api/auth/lock')).status_code == 200
    assert (await client.get('/api/protected')).status_code == 423
    validation = (await client.get('/api/auth/validate-session')).json()
    assert validation['valid'] and validation['locked']
    response = await client.post('/api/auth/unlock', json={'password': 'passcode'})
    assert response.status_code == 200, response.text
    assert response.json()['locked'] is False
    assert 'access_token' not in response.json()
    assert (await client.get('/api/protected')).status_code == 200
    assert jwt.decode(login.access_token, get_settings().SECRET_KEY, algorithms=['HS256'])['exp'] == original['exp']


@pytest.mark.asyncio
async def test_wrong_passcode_keeps_session_locked_and_can_retry(session_client):
    client, _, _ = session_client
    await client.post('/api/auth/lock')
    response = await client.post('/api/auth/unlock', json={'password': 'wrong'})
    assert response.status_code == 403
    assert 'Incorrect passcode' in response.text
    assert (await client.get('/api/protected')).status_code == 423
    assert (await client.post('/api/auth/unlock', json={'password': 'passcode'})).status_code == 200


@pytest.mark.asyncio
async def test_long_unicode_passcode_is_an_error_without_ending_session(session_client):
    client, _, _ = session_client
    await client.post('/api/auth/lock')
    response = await client.post('/api/auth/unlock', json={'password': '🔒' * 24})
    assert response.status_code == 403
    assert (await client.get('/api/protected')).status_code == 423


@pytest.mark.asyncio
async def test_expired_session_cannot_unlock_with_correct_password(session_client):
    client, _, login = session_client
    await client.post('/api/auth/lock')
    payload = jwt.decode(login.access_token, get_settings().SECRET_KEY, algorithms=['HS256'])
    payload['exp'] = datetime.now(timezone.utc) - timedelta(seconds=1)
    client.headers['Authorization'] = 'Bearer ' + jwt.encode(payload, get_settings().SECRET_KEY, algorithm='HS256')
    assert (await client.post('/api/auth/unlock', json={'password': 'passcode'})).status_code == 401


@pytest.mark.asyncio
async def test_repeated_lock_unlock_and_direct_business_access(session_client):
    client, _, _ = session_client
    for _ in range(3):
        assert (await client.post('/api/auth/lock')).status_code == 200
        assert (await client.get('/api/protected')).status_code == 423
        assert (await client.post('/api/auth/unlock', json={'password': 'passcode'})).status_code == 200
        assert (await client.get('/api/protected')).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize('locked', [False, True])
async def test_explicit_logout_revokes_token_and_prevents_relocking_or_unlocking(session_client, locked):
    client, _, _ = session_client
    if locked:
        await client.post('/api/auth/lock')
    assert (await client.post('/api/auth/logout')).status_code == 200
    for path in ['/api/auth/unlock', '/api/auth/lock']:
        assert (await client.post(path, json={'password': 'passcode'})).status_code == 401
    assert (await client.get('/api/protected')).status_code == 401


@pytest.mark.asyncio
async def test_password_change_revokes_locked_session(session_client):
    client, db, login = session_client
    await client.post('/api/auth/lock')
    await AuthService(db).change_password(login.user.id, 'passcode', 'newpasscode')
    assert (await client.post('/api/auth/unlock', json={'password': 'newpasscode'})).status_code == 401


@pytest.mark.asyncio
async def test_unlock_retains_account_lockout_policy(session_client):
    client, _, _ = session_client
    await client.post('/api/auth/lock')
    for _ in range(5):
        assert (await client.post('/api/auth/unlock', json={'password': 'wrong'})).status_code == 403
    assert (await client.post('/api/auth/unlock', json={'password': 'passcode'})).status_code == 429
    assert (await client.get('/api/protected')).status_code == 423


@pytest.mark.asyncio
async def test_revocation_wins_over_requests_already_authorized_before_logout(session_client):
    from fastapi.security import HTTPAuthorizationCredentials
    client, db, login = session_client
    await client.post('/api/auth/lock')
    authorized = await get_current_session(HTTPAuthorizationCredentials(scheme='Bearer', credentials=login.access_token))
    assert (await client.post('/api/auth/logout')).status_code == 200
    service = AuthService(db)
    with pytest.raises(InvalidTokenException):
        await service.lock_session(authorized)
    with pytest.raises(InvalidTokenException):
        await service.unlock_session(authorized, 'passcode')
    assert (await client.get('/api/protected')).status_code == 401
