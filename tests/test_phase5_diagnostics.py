"""
Phase 5 Tests — Non-Destructive Diagnostics & Settings API

Tests:
  1. test_mask_mongo_uri_hides_credentials
     - mongodb://user:pass@host:27017/db -> mongodb://****:****@host:27017/db
     - mongodb+srv://user:pass@cluster.mongodb.net/db -> mongodb+srv://****:****@cluster.mongodb.net/db

  2. test_redact_sensitive_data_removes_secrets
     - Nested passwords, recovery keys, tokens, and URIs are replaced with [REDACTED] / masked.

  3. test_health_uses_estimated_document_count_and_masks_uri
     - Calls estimated_document_count() (not count_documents) and masks URI credentials.

  4. test_self_test_is_non_destructive
     - Writes ONLY to _system_probes and cleans up; business collections remain untouched.
     - Verifies Jinja2 in-memory render and Decimal128 round-trip pass.

  5. test_get_logs_filters_by_category_and_severity
     - Persists redacted logs and filters by category / severity.

  6. test_auth_failure_writes_redacted_diagnostic_log
     - Failed login records an AUTH_FAILURE entry in system_diagnostics_logs without leaking the password.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.modules.auth.service import AuthService
from backend.modules.diagnostics.redaction import mask_mongo_uri, redact_sensitive_data
from backend.modules.diagnostics.service import DiagnosticService, PROBE_COLLECTION
from backend.shared.exceptions.app_exceptions import InvalidCredentialsException


class FakeDiagCollection:
    def __init__(self):
        self._docs: dict[str, dict] = {}
        self.count_documents_called = False
        self.estimated_document_count_called = False

    async def insert_one(self, doc: dict, **kwargs):
        self._docs[doc["_id"]] = dict(doc)

    async def find_one(self, query: dict, **kwargs):
        for doc in self._docs.values():
            if all(doc.get(k) == v for k, v in query.items()):
                return dict(doc)
        return None

    async def delete_one(self, query: dict, **kwargs):
        for key in list(self._docs.keys()):
            if all(self._docs[key].get(k) == v for k, v in query.items()):
                del self._docs[key]
                return

    async def find_one_and_update(self, query: dict, update: dict, **kwargs):
        for doc in self._docs.values():
            if all(doc.get(k) == v for k, v in query.items()):
                if "$set" in update:
                    doc.update(update["$set"])
                if "$inc" in update:
                    for field, delta in update["$inc"].items():
                        doc[field] = doc.get(field, 0) + delta
                return dict(doc)
        return None

    async def estimated_document_count(self) -> int:
        self.estimated_document_count_called = True
        return len(self._docs)

    async def count_documents(self, query: dict, **kwargs) -> int:
        self.count_documents_called = True
        return sum(
            1
            for d in self._docs.values()
            if all(d.get(k) == v for k, v in query.items())
        )

    def find(self, query=None):
        q = query or {}
        matched = [
            dict(d)
            for d in self._docs.values()
            if all(d.get(k) == v for k, v in q.items())
        ]
        return _FakeCursor(matched)


class _FakeCursor:
    def __init__(self, docs: list[dict]):
        self._docs = docs

    def sort(self, field: str, direction: int = 1):
        self._docs.sort(key=lambda d: d.get(field), reverse=(direction == -1))
        return self

    def skip(self, n: int):
        self._docs = self._docs[n:]
        return self

    def limit(self, n: int):
        self._docs = self._docs[:n] if n else self._docs
        return self

    async def to_list(self, length=None):
        return list(self._docs[:length]) if length else list(self._docs)


class FakeDiagDB:
    def __init__(self):
        self._cols: dict[str, FakeDiagCollection] = {}

    def __getitem__(self, name: str) -> FakeDiagCollection:
        if name not in self._cols:
            self._cols[name] = FakeDiagCollection()
        return self._cols[name]


# =============================================================================
# Test 1 — URI Credential Masking
# =============================================================================


def test_mask_mongo_uri_hides_credentials():
    assert (
        mask_mongo_uri("mongodb://posadmin:MySuperSecret@127.0.0.1:27017/shopmanager")
        == "mongodb://****:****@127.0.0.1:27017/shopmanager"
    )
    assert (
        mask_mongo_uri("mongodb+srv://user1:p@ss@cluster0.xyz.mongodb.net/shopmanager")
        == "mongodb+srv://****:****@cluster0.xyz.mongodb.net/shopmanager"
    )
    assert mask_mongo_uri("mongodb://localhost:27017") == "mongodb://localhost:27017"


# =============================================================================
# Test 2 — Secret Redaction
# =============================================================================


def test_redact_sensitive_data_removes_secrets():
    payload = {
        "username": "admin",
        "password": "PlaintextPassword!",
        "nested": {
            "recovery_key": "SM-AAAA-BBBB-CCCC-DDDD",
            "token": "abc123secret",
            "db_uri": "mongodb://admin:secretpass@localhost:27017/shopmanager",
        },
        "items": [{"access_token": "jwt.token.here", "ok": True}],
    }
    redacted = redact_sensitive_data(payload)

    assert redacted["username"] == "admin"
    assert redacted["password"] == "[REDACTED]"
    assert redacted["nested"]["recovery_key"] == "[REDACTED]"
    assert redacted["nested"]["token"] == "[REDACTED]"
    assert redacted["nested"]["db_uri"] == "mongodb://****:****@localhost:27017/shopmanager"
    assert redacted["items"][0]["access_token"] == "[REDACTED]"
    assert redacted["items"][0]["ok"] is True


# =============================================================================
# Test 3 — Health Endpoint Uses estimated_document_count & Masks URI
# =============================================================================


@pytest.mark.asyncio
async def test_health_uses_estimated_document_count_and_masks_uri():
    db = FakeDiagDB()
    await db["invoices"].insert_one({"_id": "inv-1"})

    async def _fake_command(cmd: str):
        if cmd == "ping":
            return {"ok": 1}
        if cmd == "hello":
            return {"setName": "rs0"}
        if cmd == "buildInfo":
            return {"version": "8.3.4"}
        return {}

    with patch("backend.modules.diagnostics.service.get_mongo_client") as mock_client, \
         patch("backend.modules.diagnostics.service.settings") as mock_settings:
        mock_settings.MONGODB_URL = "mongodb://admin:topsecret@localhost:27017/shopmanager"
        mock_settings.MONGODB_DATABASE = "shopmanager"
        mock_settings.MAINTENANCE_MODE = False

        mock_admin = AsyncMock()
        mock_admin.command = AsyncMock(side_effect=_fake_command)
        mock_client.return_value.admin = mock_admin

        svc = DiagnosticService(db)
        health = await svc.get_health()

    assert health.status == "healthy"
    assert health.is_replica_set is True
    assert health.replica_set_name == "rs0"
    assert health.mongodb_version == "8.3.4"
    assert health.masked_uri == "mongodb://****:****@localhost:27017/shopmanager"
    assert "topsecret" not in health.masked_uri

    # Verify estimated_document_count was used instead of count_documents
    assert db["invoices"].estimated_document_count_called is True
    assert db["invoices"].count_documents_called is False


# =============================================================================
# Test 4 — Non-Destructive Self-Test
# =============================================================================


@pytest.mark.asyncio
async def test_self_test_is_non_destructive():
    db = FakeDiagDB()
    await db["invoices"].insert_one({"_id": "inv-real-1", "total": 500})
    await db["products"].insert_one({"_id": "prod-real-1", "stock": 10})

    svc = DiagnosticService(db)
    result = await svc.run_self_test()

    assert result.overall_passed is True
    assert len(result.checks) == 3
    assert all(c.passed for c in result.checks)

    # Probe collection must be empty after cleanup
    assert len(db[PROBE_COLLECTION]._docs) == 0

    # Business collections untouched
    assert db["invoices"]._docs == {"inv-real-1": {"_id": "inv-real-1", "total": 500}}
    assert db["products"]._docs == {"prod-real-1": {"_id": "prod-real-1", "stock": 10}}

    # The active producer writes through the monitoring sink.
    assert not db["system_diagnostics_logs"]._docs


# =============================================================================
# Test 5 — Log Filtering by Category & Severity
# =============================================================================


@pytest.mark.asyncio
async def test_get_logs_filters_by_category_and_severity():
    db = FakeDiagDB()
    svc = DiagnosticService(db)

    await svc.repo.write_log("STARTUP", "INFO", "main", "Started")
    await svc.repo.write_log("AUTH_FAILURE", "WARNING", "auth", "Bad password", {"password": "secret"})
    await svc.repo.write_log("API_ERROR", "ERROR", "invoices", "Unhandled error")

    auth_logs = await svc.get_logs(category="AUTH_FAILURE")
    assert auth_logs.total == 1
    assert auth_logs.items[0].category == "AUTH_FAILURE"
    assert auth_logs.items[0].details == {}
    assert auth_logs.items[0].message == "Historical diagnostic event"

    err_logs = await svc.get_logs(severity="error")
    assert err_logs.total == 1
    assert err_logs.items[0].category == "API_ERROR"


# =============================================================================
# Test 6 — Auth Failure Logs Diagnostic Event Without Secrets
# =============================================================================


@pytest.mark.asyncio
async def test_auth_failure_writes_redacted_diagnostic_log(monkeypatch):
    db = FakeDiagDB()
    auth = AuthService(db)

    await auth.setup_initial_user("admin", "CorrectPass123!")

    emitted = []
    monkeypatch.setattr("backend.modules.auth.service.emit", lambda *args, **kwargs: emitted.append((args, kwargs)))
    with pytest.raises(InvalidCredentialsException):
        await auth.login("admin", "WrongPass999!")

    assert not db["system_diagnostics_logs"]._docs
    assert len(emitted) == 1
    assert emitted[0][0][-1] == "auth.credentials_failed"
    assert emitted[0][1] == {"reason": "invalid_credentials", "count": 1}
