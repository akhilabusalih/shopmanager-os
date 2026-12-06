import concurrent.futures
import json
import os
import secrets
import socket
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.monitoring import events
from backend.monitoring.access import password_digest
from backend.monitoring.app import API, make_app
from backend.monitoring.config import atomic_json
from backend.monitoring.events import EventSink, LocalLock
from backend.monitoring.inspector import Inspector
from backend.monitoring.instrumentation import RequestMonitoring
from backend.monitoring.store import Store
from backend.monitoring.supervisor import Supervisor
from backend.shared.middleware.error_handler import register_exception_handlers

ORIGIN = "http://127.0.0.1:8765"
PASSWORD = "isolated-test-passphrase"


@pytest.fixture
def monitoring(tmp_path, monkeypatch):
    monkeypatch.setenv("SHOP_MONITOR_HOME", str(tmp_path))
    monkeypatch.setattr(events, "_sinks", {})
    yield tmp_path
    for sink in events._sinks.values():
        sink.close()


def credential(root, generation="one"):
    salt = secrets.token_hex(24)
    atomic_json(root / "state" / "administrator.json",
                {"salt": salt, "hash": password_digest(PASSWORD, salt), "generation": generation})


def test_offline_dashboard_auth_csrf_telemetry_and_masking(monitoring, monkeypatch):
    credential(monitoring)
    monkeypatch.setenv("SHOP_MONITOR_MONGO_URI", "mongodb://127.0.0.1:29997")
    monkeypatch.setenv("SHOP_MONITOR_MONGO_DATABASE", "shopmanager_isolated")
    monkeypatch.setenv("SHOP_MONITOR_BACKEND_PORT", "29998")
    with TestClient(make_app(monitoring), base_url=ORIGIN) as client:
        assert client.get("/monitor/").status_code == 200
        assert client.get("/monitor/assets/monitor.js").status_code == 200
        assert client.get(API + "/overview").status_code == 401
        assert client.get(API + "/overview", headers={"Host": "outside.invalid"}).status_code == 421
        assert client.post(API + "/login", json={"password": PASSWORD}).status_code == 403
        login = client.post(API + "/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN})
        assert login.status_code == 200
        cookie = login.headers["set-cookie"]
        assert all(flag in cookie for flag in ("HttpOnly", "Path=/monitor/", "SameSite=strict"))
        assert client.get(API + "/overview").status_code == 200
        assert client.get(API + "/database").json()["state"] == "unavailable"
        assert client.get(API + "/database/customers").status_code == 403
        assert client.post(API + "/export", headers={"Origin": ORIGIN}, json={"format": "report"}).status_code == 403
        protected = {"Origin": ORIGIN, "X-Monitor-CSRF": login.json()["csrf"]}
        assert client.post(API + "/debug", headers=protected, json={"minutes": 31, "module": "backend.api"}).status_code == 400
        assert client.post(API + "/debug", headers=protected, json={"minutes": 1, "module": "backend.api"}).status_code == 200
        event = {"events": [{"name":"frontend.runtime_error", "reason":"test_user@example.com", "secret":"sentinel"}]}
        assert client.post("/__shop_telemetry", headers={"Origin": "http://wrong.invalid"}, json=event).status_code == 403
        assert client.post("/__shop_telemetry", headers={"Origin": "http://127.0.0.1:5173"}, json=event).status_code == 204
        assert client.post("/__shop_telemetry", headers={"Origin": "http://127.0.0.1:5173"},
                           json={"events": [{"name": "component.failed"}]}).status_code == 400
        assert client.post("/__shop_telemetry", headers={"Origin": "http://127.0.0.1:5173"},
                           json={"events": [{"name": "frontend.runtime_error", "extra": "x"*5000}]}).status_code == 413
        limit = time.monotonic() + 5
        while time.monotonic() < limit:
            logs = client.get(API + "/logs?kind=frontend.runtime_error")
            if logs.is_success and logs.json()["items"]:
                break
            time.sleep(0.1)
        assert logs.json()["items"]
        report = client.post(API + "/export", headers=protected, json={"format": "jsonl"})
        assert report.status_code == 200
        assert "sentinel" not in report.text and "test_user@example.com" not in report.text
        assert (client.get(API + "/logs?limit=300").status_code == 422)
        credential(monitoring, generation="two")
        assert client.get(API + "/overview").status_code == 401


def test_endpoint_correlation_and_fail_open_error_reporting(monitoring, monkeypatch):
    app = FastAPI()
    app.add_middleware(RequestMonitoring)
    register_exception_handlers(app)

    @app.get("/api/invoices/{reference}")
    def route(reference: str):
        if reference == "unhandled":
            raise RuntimeError("sentinel-token-personal-health-value")
        return {"ok": True}

    operation = "a" * 32
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/invoices/redact-me?email=sentinel@example.com",
                              headers={"X-Shop-Operation-ID": operation})
        assert response.status_code == 200 and len(response.headers["X-Request-ID"]) == 32
        error = client.get("/api/invoices/unhandled", headers={"X-Shop-Operation-ID": operation})
        assert error.status_code == 500 and len(error.headers["X-Request-ID"]) == 32
        monkeypatch.setattr(events, "sink", lambda role: (_ for _ in ()).throw(OSError("injected sink failure")))
        assert client.get("/api/invoices/ordinary").status_code == 200
    events._sinks["backend"].close()
    store = Store(monitoring, free_floor=0)
    try:
        store.ingest()
        rows = store.query(trace=operation)
        raw = json.dumps(rows)
        assert any(row["details"].get("route") == "/api/invoices/{reference}" for row in rows)
        assert any(row["event"] == "api.request" and row["details"]["status"] == 500 for row in rows)
        assert "redact-me" not in raw and "sentinel" not in raw
    finally:
        store.close()


def test_corruption_replays_recent_metrics_and_keeps_expired_history(monitoring):
    writer = EventSink(monitoring, "backend", free_floor=0)
    writer.emit("crash", "CRITICAL", "backend.main", "backend.failure", component="backend")
    writer.emit("performance", "INFO", "backend.metrics", "api.metric", route="/api/invoices",
                count=3, errors=1, bins=[0, 1, 1, 1]+[0]*6)
    writer.close()
    store = Store(monitoring, free_floor=0)
    store.ingest()
    store.checkpoint()
    store.checkpoint()
    newest = max(store.history.glob("history-*.gz"))
    newest.write_bytes(b"bad compressed checkpoint")
    for filename in store.segments().values():
        filename.unlink()
    store.close()
    store.path.write_bytes(b"corrupt index")
    later = EventSink(monitoring, "backend", free_floor=0)
    later.emit("performance", "INFO", "backend.metrics", "api.metric", route="/api/invoices",
               count=2, errors=0, bins=[0, 1, 1]+[0]*7)
    later.close()
    recovered = Store(monitoring, free_floor=0)
    try:
        assert recovered.restored_at and recovered.missing >= 1
        assert recovered.history_overview()["incidents"][0]["kind"] == "backend.failure"
        assert sum(metric["count"] for metric in recovered.performance()) == 5
        recovered.ingest()
        assert sum(metric["count"] for metric in recovered.performance()) == 5
    finally:
        recovered.close()


def test_rotation_compression_and_concurrent_writes(monitoring):
    writer = EventSink(monitoring, "backend", free_floor=0, segment_bytes=4000)
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as workers:
        list(workers.map(lambda n: writer.emit("business", "INFO", "backend.sales", "sale.completed", count=n),
                         range(220)))
    writer.close()
    assert writer.snapshot()["counts"]["written"] == 220
    store = Store(monitoring, free_floor=0)
    try:
        assert len(store.segments()) > 3
        store.ingest()
        store.compress_one(age=0)
        assert any(filename.suffix == ".gz" for filename in store.segments().values())
        store.ingest()
        assert len(store.query(limit=230)) == 220
    finally:
        store.close()


def test_writer_queue_pressure_and_unavailable_storage(monitoring):
    writer = EventSink(monitoring, "backend", free_floor=10**15)
    try:
        for number in range(1600):
            writer.emit("business", "INFO", "backend.sales", "sale.finished", count=number)
        writer.emit("crash", "CRITICAL", "backend.sales", "sale.exception")
    finally:
        writer.close()
    counts = writer.snapshot()["counts"]
    assert counts["write_errors"] > 0 and counts["drop_info"] > 0 and counts["fallback"] > 0
    assert not list(monitoring.rglob("*.jsonl"))


@pytest.mark.asyncio
async def test_inspector_scope_and_presentation(monkeypatch):
    inspector = Inspector()
    with pytest.raises(PermissionError):
        await inspector.browse("customers", None, 5)
    masked = inspector._preview("customers", {"_id":"id", "name":"Test Case", "state":"Delhi",
                                              "phone":"123456789", "email":"test@example.com", "token":"secret"})
    assert masked["display_name"] == "T•••"
    assert masked["phone_present"] and masked["email_present"]
    assert not any(value in json.dumps(masked) for value in ("123456789", "example.com", "Test Case", "secret"))


def test_local_single_instance_lock(tmp_path):
    path = tmp_path / "test.lock"
    first = LocalLock(path)
    try:
        with pytest.raises(OSError):
            LocalLock(path)
    finally:
        first.close()
    LocalLock(path).close()


@pytest.mark.skipif(os.name != "nt", reason="Windows Job Object process integration")
def test_windows_supervisor_process_restart_and_maintenance(monitoring, monkeypatch):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        chosen = probe.getsockname()[1]
    monkeypatch.setenv("SHOP_MONITOR_PORT", str(chosen))
    monkeypatch.setenv("SHOP_MONITOR_BACKEND_PORT", "29998")
    supervisor = Supervisor(monitoring)
    state = monitoring / "state"
    state.mkdir(exist_ok=True)
    try:
        supervisor.launch()
        assert supervisor.child
        deadline = time.monotonic() + 12
        while not supervisor.probe() and time.monotonic() < deadline:
            time.sleep(.15)
        assert supervisor.probe()
        old = supervisor.child
        old.kill()
        old.wait(5)
        supervisor.tick()
        assert supervisor.status == "backoff" and supervisor.next_start > time.monotonic()
        time.sleep(max(0, supervisor.next_start - time.monotonic()) + .1)
        supervisor.tick()
        assert supervisor.child and supervisor.child.pid != old.pid
        atomic_json(state / "supervision-control.json", {"maintenance_until": time.time() + 60})
        supervisor.tick()
        assert supervisor.status == "maintenance" and supervisor.child is None
    finally:
        supervisor.stop()
