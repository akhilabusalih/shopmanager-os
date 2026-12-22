import concurrent.futures
import gzip
import json
import os
import secrets
import socket
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen

import jwt
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
from pymongo import MongoClient
from pymongo.errors import OperationFailure, ServerSelectionTimeoutError

from backend.monitoring import events
from backend.monitoring.access import password_digest
from backend.monitoring.app import API, make_app
from backend.monitoring.config import atomic_json
from backend.monitoring.events import EventSink, LocalLock
from backend.monitoring.providers.mongo import Inspector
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


def test_monitor_accepts_shop_credentials_with_an_independent_session(monitoring, monkeypatch):
    username, user_id = "fixture-operator", "fixture-operator-id"
    token = jwt.encode({"sub": user_id, "exp": int(time.time() + 600)}, "isolated-test-signing-key-32-bytes")
    state = {"available": True, "locked": False, "revoked": False}

    class Shop(BaseHTTPRequestHandler):
        def respond(self, status, data):
            payload = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            assert self.path == "/api/auth/login"
            credentials = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if not state["available"]:
                self.respond(503, {})
            elif state["locked"]:
                self.respond(429, {})
            elif credentials != {"username": username, "password": PASSWORD}:
                self.respond(401, {})
            else:
                self.respond(200, {"user": {"id": user_id, "username": username}, "access_token": token})

        def do_GET(self):
            if self.path == "/api/health":
                self.respond(200, {"status": "ok"})
                return
            assert self.path == "/api/auth/validate-session"
            assert self.headers["Authorization"] == f"Bearer {token}"
            if not state["available"]:
                self.respond(503, {})
            elif state["revoked"]:
                self.respond(401, {})
            else:
                self.respond(200, {"valid": True, "locked": False})

    headers = {"Origin": ORIGIN}
    login_payload = {"username": username, "password": PASSWORD}
    with ThreadingHTTPServer(("127.0.0.1", 0), Shop) as server:
        monkeypatch.setenv("SHOP_MONITOR_BACKEND_PORT", str(server.server_port))
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            app = make_app(monitoring)
            with TestClient(app, base_url=ORIGIN) as client:
                assert client.get(API + "/login/options").json() == {"offline_password": False}
                assert client.get(API + "/session", headers={"Authorization": f"Bearer {token}"}).status_code == 401
                assert client.post(API + "/login", json=login_payload).status_code == 403
                wrong = client.post(API + "/login", json={**login_payload, "password": "wrong"}, headers=headers)
                assert wrong.status_code == 401
                state["locked"] = True
                assert client.post(API + "/login", json=login_payload, headers=headers).status_code == 429
                state["locked"] = False
                login = client.post(API + "/login", json=login_payload, headers=headers)
                assert login.status_code == 200
                assert token not in login.text and token not in login.headers["set-cookie"]
                assert "Path=/monitor/" in login.headers["set-cookie"]
                assert client.get(API + "/session").json() == login.json()
                state["available"] = False
                monitor_session = app.state.auth.sessions[client.cookies.get("shopmonitor_session")]
                monitor_session["check_after"] = 0
                assert client.get(API + "/overview").status_code == 200
                assert client.post(API + "/login", json=login_payload, headers=headers).status_code == 503
                state.update(available=True, revoked=True)
                monitor_session["check_after"] = 0
                assert client.get(API + "/session").status_code == 401
                assert not (monitoring / "state" / "administrator.json").exists()
        finally:
            server.shutdown()
            worker.join(2)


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
        assert client.get(API + "/billing-health?hours=6").json()["freshness"] == "unavailable"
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

    router = APIRouter(prefix="/products")

    @router.post("")
    async def create_product():
        return {"ok": True}

    app.include_router(router, prefix="/api")

    operation = "a" * 32
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.get("/api/invoices/redact-me?email=sentinel@example.com",
                              headers={"X-Shop-Operation-ID": operation})
        assert response.status_code == 200 and len(response.headers["X-Request-ID"]) == 32
        error = client.get("/api/invoices/unhandled", headers={"X-Shop-Operation-ID": operation})
        assert error.status_code == 500 and len(error.headers["X-Request-ID"]) == 32
        response = client.post("/api/products", headers={"X-Shop-Operation-ID": operation})
        assert response.status_code == 200
        monkeypatch.setattr(events, "sink", lambda role: (_ for _ in ()).throw(OSError("injected sink failure")))
        assert client.get("/api/invoices/ordinary").status_code == 200
    events._sinks["backend"].close()
    store = Store(monitoring, free_floor=0)
    try:
        store.ingest()
        rows = store.query(trace=operation)
        raw = json.dumps(rows)
        assert any(row["details"].get("route") == "/api/invoices/{reference}" for row in rows)
        assert any(row["details"].get("route") == "/api/products" and row["category"] == "business" for row in rows)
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


def test_uncorrelated_error_bursts_preserve_first_and_last_evidence(monitoring, monkeypatch):
    monkeypatch.setenv("SHOP_LOG_LEVEL", "ERROR")
    writer = EventSink(monitoring, "backend", free_floor=0)
    writer.emit("database", "INFO", "backend.database", "database.probe", outcome="connected", replica=True)
    for _ in range(50):
        writer.emit("backend", "ERROR", "backend.worker", "worker.failed", reason="io_failed")
    writer.emit("crash", "CRITICAL", "backend.worker", "worker.shutdown")
    writer.emit("crash", "CRITICAL", "backend.worker", "worker.shutdown")
    writer.close()
    store = Store(monitoring, free_floor=0)
    try:
        store.ingest()
        failures = store.query(kind="worker.failed")
        assert len(failures) < 10
        assert sum(item["details"].get("count", 1) for item in failures) == 50
        assert len(store.query(kind="worker.shutdown")) == 2
        assert store.query(kind="database.probe")
    finally:
        store.close()


@pytest.mark.asyncio
async def test_inspector_scope_and_presentation(monkeypatch):
    monkeypatch.delenv("SHOP_MONITOR_MONGO_URI", raising=False)
    monkeypatch.delenv("SHOP_MONITOR_MONGO_DATABASE", raising=False)
    inspector = Inspector()
    assert (await inspector.basic())["state"] == "unconfigured"
    inspector.uri = "mongodb:///"
    assert (await inspector.basic())["state"] == "incomplete"
    inspector.name = "isolated"
    assert (await inspector.basic())["state"] == "invalid_configuration"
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


def test_overloaded_writer_preserves_unique_and_correlated_faults(monitoring, monkeypatch):
    gate = threading.Event()
    run = EventSink._run

    def paused(writer):
        if gate.wait(5):
            run(writer)

    monkeypatch.setattr(EventSink, "_run", paused)
    writer = EventSink(monitoring, "backend", free_floor=0)
    operation = "a" * 32
    try:
        for _ in range(1000):
            writer.emit("application", "ERROR", "backend.fixture", "fixture.repeated")
        writer.emit("business", "ERROR", "backend.fixture", "fixture.unique", operation=operation, stage="stock")
        writer.emit("crash", "CRITICAL", "backend.fixture", "fixture.critical")
    finally:
        gate.set()
        writer.close()
    store = Store(monitoring, free_floor=0)
    try:
        store.ingest()
        assert [row["event"] for row in store.query(trace=operation)] == ["fixture.unique"]
        assert store.query(level="CRITICAL")[0]["event"] == "fixture.critical"
        assert writer.counters["coalesced_overflow"] > 800
        assert writer.counters["drop_error"] == 0
    finally:
        store.close()


def test_retained_archive_is_authenticated_paginated_and_independent_of_index(monitoring, monkeypatch):
    credential(monitoring)
    writer = EventSink(monitoring, "backend", free_floor=0)
    operation = "b" * 32
    for _ in range(3):
        writer.emit("business", "ERROR", "backend.fixture", "fixture.archived", operation=operation)
    writer.close()
    segment = next((monitoring / "logs" / "backend" / "error").glob("*.jsonl"))
    compressed = segment.with_suffix(".jsonl.gz")
    compressed.write_bytes(gzip.compress(segment.read_bytes()))
    segment.unlink()
    app = make_app(monitoring)
    monkeypatch.setattr(app.state.monitor, "start_worker", lambda: None)
    with TestClient(app, base_url=ORIGIN) as client:
        assert client.get(API + "/archives").status_code == 401
        assert client.post(API + "/login", json={"password": PASSWORD}, headers={"Origin": ORIGIN}).is_success
        assert not (monitoring / "state" / "search.sqlite3").exists()
        listing = client.get(API + "/archives").json()
        assert listing["items"][0]["compressed"] is True
        url = API + "/archives/" + listing["items"][0]["id"]
        page = client.get(url, params={"limit": 2, "trace": operation, "level": "ERROR"}).json()
        assert len(page["items"]) == 2
        second = client.get(url, params={"offset": page["next"], "q": "fixture.archived"}).json()
        assert len(second["items"]) == 1 and second["next"] is None
        assert client.get(url, params={"offset": 1}).status_code == 400
        assert client.get(API + "/archives/unlisted-file").status_code == 404


def test_latest_observation_uses_event_time_when_an_old_file_is_replayed(monitoring):
    store = Store(monitoring, free_floor=0)
    event = {"schema": 1, "at": time.time(), "level": "INFO", "category": "application",
             "module": "backend.main", "event": "backend.ready", "producer": "backend",
             "request": None, "operation": None, "details": {}}
    recent, old = "a" * 32, "b" * 32
    try:
        with store.db:
            store._insert("current", 1, {**event, "id": recent})
            store._insert("retained", 1, {**event, "id": old, "at": event["at"] - 3600})
        assert store.query(kind="backend.ready", limit=1)[0]["id"] == old
        assert store.query(kind="backend.ready", limit=1, newest_at=True)[0]["id"] == recent
    finally:
        store.close()


def test_billing_health_retains_stale_pending_counts_and_trace_evidence(monitoring):
    store = Store(monitoring, free_floor=0)
    operation = secrets.token_hex(16)
    observed = time.time() - 300
    fixture = {"schema": 1, "id": secrets.token_hex(16), "at": observed, "producer": "backend", "level": "INFO",
               "category": "business", "module": "backend.modules.billing.commit", "operation": operation, "request": None}
    try:
        with store.db:
            store._insert("billing-fixture", 1, {**fixture, "event": "billing.checkout_health",
                                                "details": {"count": 3, "rows": 1, "oldest_seconds": 132}})
            store._insert("billing-fixture", 2, {**fixture, "id": secrets.token_hex(16), "event": "billing.transaction_retry",
                                                "details": {"stage": "commit"}})
        health = store.billing_health(observed - 600, time.time())
        assert health["freshness"] == "stale"
        assert health["snapshot"]["details"]["count"] == 3
        assert health["snapshot"]["details"]["oldest_seconds"] == 132
        assert health["counts"] == [{"kind": "billing.transaction_retry", "stage": "commit", "count": 1}]
        assert health["items"][0]["operation"] == operation
    finally:
        store.close()


def test_launcher_preserves_startup_failure_when_mongo_is_unavailable(monitoring):
    import sys

    with socket.socket() as unused:
        unused.bind(("127.0.0.1", 0))
        monitor_port = unused.getsockname()[1]
    environment = {**os.environ, "SHOP_MONITOR_PORT": str(monitor_port), "SHOP_MONITOR_EXTERNAL": "0",
                   "MONGODB_URL": "mongodb://fixture_user:do_not_log@127.0.0.1:29997",
                   "MONGODB_DATABASE": "shopmanager_unreachable_monitor_fixture"}
    dashboard = f"http://127.0.0.1:{monitor_port}/monitor/"

    def ready():
        try:
            with urlopen(dashboard, timeout=0.3) as response:
                return response.status == 200
        except (OSError, URLError):
            return False

    try:
        result = subprocess.run([sys.executable, "-m", "backend.monitoring.backend_start", "--port", "29996"],
                                env=environment, timeout=20, capture_output=True, check=False)
        assert result.returncode != 0
        assert b"do_not_log" not in result.stderr
        deadline = time.monotonic() + 8
        while not ready() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert ready()
        owner_file = monitoring / "state" / "application-monitor.json"
        owner = json.loads(owner_file.read_text())
        from backend.monitoring.app_lifecycle import ApplicationMonitor

        other = ApplicationMonitor()
        other.start(29996)
        assert other.child is None and json.loads(owner_file.read_text()) == owner
    finally:
        subprocess.run([sys.executable, "-m", "backend.monitoring", "stop-local"], env=environment,
                       timeout=10, capture_output=True, check=False)
        deadline = time.monotonic() + 8
        owner_file = monitoring / "state" / "application-monitor.json"
        while owner_file.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        assert not ready() and not owner_file.exists()
    store = Store(monitoring, free_floor=0)
    try:
        store.ingest()
        faults = store.query(level="CRITICAL")
        assert any(event["event"] == "backend.failure" and event["details"]["stage"] == "mongodb" for event in faults)
        assert "do_not_log" not in json.dumps(faults)
    finally:
        store.close()


def test_supervisor_port_conflict_leaves_listener_owned(monitoring, monkeypatch):
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen(1)
        chosen = occupied.getsockname()[1]
        monkeypatch.setenv("SHOP_MONITOR_PORT", str(chosen))
        supervisor = Supervisor(monitoring)
        supervisor.launch()
        assert supervisor.child is None and supervisor.status == "backoff"
        assert supervisor.next_start - time.monotonic() > 295
        with socket.create_connection(("127.0.0.1", chosen), timeout=1):
            pass


def test_reliability_uses_only_covered_slots_and_shows_gaps(monitoring):
    store = Store(monitoring, free_floor=0)
    at = int(time.time() // 15) * 15
    try:
        with store.db:
            store.db.executemany("INSERT INTO slots VALUES (?,?)",
                                 [(at-90, "available"), (at-75, "unavailable"),
                                  (at-45, "unknown"), (at-30, "available"), (at-15, "maintenance")])
        result = store.history_overview(at)
        assert result["downtime_seconds"] == 15
        assert result["availability"] == pytest.approx(2/3)
        assert result["coverage"] == pytest.approx(3/5)
        assert result["unknown_seconds"] == 30
        assert result["score"] is None
    finally:
        store.close()


@pytest.mark.asyncio
async def test_inspector_with_real_mongodb_authorization(tmp_path):
    executable = os.getenv("SHOP_MONITOR_TEST_MONGOD")
    if not executable:
        pytest.skip("Set SHOP_MONITOR_TEST_MONGOD to launch an isolated authenticated MongoDB instance")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        chosen = probe.getsockname()[1]
    process = subprocess.Popen([executable, "--auth", "--bind_ip", "127.0.0.1", "--port", str(chosen),
                                "--dbpath", str(tmp_path), "--logpath", str(tmp_path / "mongod.log")],
                               creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    anonymous = MongoClient("127.0.0.1", chosen, serverSelectionTimeoutMS=500)
    admin = None
    inspector = Inspector()
    try:
        deadline = time.monotonic() + 15
        while True:
            try:
                anonymous.admin.command("hello")
                break
            except ServerSelectionTimeoutError:
                if time.monotonic() >= deadline or process.poll() is not None:
                    raise
        password, reader_password = secrets.token_hex(16), secrets.token_hex(16)
        anonymous.admin.command("createUser", "testRoot", pwd=password, roles=["root"])
        admin = MongoClient("127.0.0.1", chosen, username="testRoot", password=password, authSource="admin")
        name = "shopmanager_monitor_isolated"
        db = admin[name]
        db.command("createRole", "reader", privileges=[
            {"resource":{"db":name,"collection":collection}, "actions":["find","collStats"]}
            for collection in ("products","inventory_logs","invoices","customers")], roles=[])
        db.command("createUser", "inspector", pwd=reader_password, roles=["reader"])
        db.customers.insert_one({"_id":"raw_customer_ref","name":"Fixture Customer","phone":"123456789",
                                 "email":"fixture@example.test","state":"Delhi"})
        db.invoices.insert_one({"_id":"raw_invoice_ref","invoice_no":"MASK_ME","customer_name":"Fixture Customer",
                                "items":[{"qty":2,"private":"secret_sentinel"}]*30})
        inspector.uri = f"mongodb://inspector:{reader_password}@127.0.0.1:{chosen}/{name}"
        inspector.name = name
        inspector.advanced = True
        customers = await inspector.browse("customers", None, 1)
        invoices = await inspector.browse("invoices", None, 1)
        assert customers["items"][0]["display_name"] == "F" + chr(0x2022) * 3
        assert "raw_customer_ref" not in str(customers)
        assert invoices["items"][0]["line_count"] == 30 and len(invoices["items"][0]["quantities"]) == 25
        assert not any(raw in str(customers) + str(invoices) for raw in (
            "123456789", "example.test", "MASK_ME", "secret_sentinel"))
        assert (await inspector.basic())["state"] == "connected"
        assert (await inspector.basic(refresh=True))["readable"] == ["customers", "inventory_logs", "invoices", "products"]
        privileged = Inspector()
        privileged.uri = f"mongodb://testRoot:{password}@127.0.0.1:{chosen}/admin"
        privileged.name = name
        try:
            assert (await privileged.basic())["state"] == "unauthorized"
            assert not (await privileged.basic())["advanced"]
        finally:
            await privileged.close()
        assert (await inspector.browse("customers", customers["next"], 1))["items"] == []
        with pytest.raises(OperationFailure) as denied:
            await inspector.client[name].customers.insert_one({"_id":"isolated_write_check"})
        assert denied.value.code == 13
    finally:
        await inspector.close()
        anonymous.close()
        if admin:
            admin.close()
        process.terminate()
        process.wait(timeout=10)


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
