"""Exercise the real monitor while posting synthetic invoices to an isolated replica set."""
import argparse
import asyncio
import json
import os
import socket
import statistics
import sys
import time
from datetime import date
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def loopback_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


async def exercise(uri, seconds, rate):
    import httpx

    from backend.config.database import close_database_connection, get_database, get_mongo_client
    from backend.config.settings import get_settings
    from backend.main import app, lifespan
    from backend.modules.auth.service import AuthService
    from backend.monitoring.access import password_digest
    from backend.monitoring.app_lifecycle import ApplicationMonitor
    from backend.monitoring.config import atomic_json
    from backend.monitoring.events import emit, sink

    port = loopback_port()
    os.environ["SHOP_MONITOR_PORT"] = str(port)
    os.environ["SHOP_MONITOR_BACKEND_PORT"] = str(loopback_port())
    root = Path(os.environ["SHOP_MONITOR_HOME"])
    password = uuid4().hex + uuid4().hex
    salt = uuid4().hex
    atomic_json(root / "state" / "administrator.json",
                {"salt": salt, "hash": password_digest(password, salt), "generation": uuid4().hex})
    lifecycle = ApplicationMonitor()
    lifecycle.start(int(os.environ["SHOP_MONITOR_BACKEND_PORT"]))
    name = "shopmanager_monitor_stress_" + uuid4().hex
    get_settings().MONGODB_DATABASE = name
    origin = f"http://127.0.0.1:{port}"
    monitor_route = "/monitor/api/v1"
    stop = asyncio.Event()
    results = {"billing_ms": [], "dashboard_statuses": {}, "export_statuses": [], "monitor_samples": [],
               "seconds": seconds, "synthetic_events_per_second": rate}
    workloads = []
    traced_operation = uuid4().hex

    async def dashboard(client, index):
        tick = 0
        while not stop.is_set():
            for route in ("/overview", "/logs?limit=25"):
                response = await client.get(monitor_route + route)
                code = str(response.status_code)
                results["dashboard_statuses"][code] = results["dashboard_statuses"].get(code, 0) + 1
                if index == 0 and route == "/overview" and response.is_success:
                    observed = response.json()["monitor"]
                    if tick % 6 == 0:
                        results["monitor_samples"].append(observed)
            tick += 1
            await asyncio.sleep(5)

    async def events():
        while not stop.is_set():
            for iteration in range(max(1, rate // 5)):
                if iteration % 4:
                    emit("performance", "DEBUG", "backend.api", "benchmark.debug")
                else:
                    emit("backend", "ERROR", "backend.api", "benchmark.error")
            await asyncio.sleep(.2)

    async def export(client, headers):
        while not stop.is_set():
            response = await client.post(monitor_route + "/export", json={"format": "csv"}, headers=headers)
            results["export_statuses"].append(response.status_code)
            await asyncio.sleep(30)

    try:
        async with httpx.AsyncClient(base_url=origin, timeout=6) as monitor:
            for _ in range(60):
                try:
                    if (await monitor.get("/monitor/")).status_code == 200:
                        break
                except httpx.TransportError:
                    pass
                await asyncio.sleep(.2)
            login = await monitor.post(monitor_route + "/login", json={"password": password}, headers={"Origin": origin})
            login.raise_for_status()
            if not (await get_mongo_client().admin.command("hello")).get("setName"):
                raise RuntimeError("Use an isolated replica set")
            async with lifespan(app):
                db = get_database()
                auth = await AuthService(db).setup_initial_user("stress-user", "benchmark-fixture-password")
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                             base_url="http://workload", timeout=12,
                                             headers={"Authorization": f"Bearer {auth.access_token}"}) as pos:
                    product = await pos.post("/api/products", json={
                        "name": "Stress fixture product", "hsn": "1000", "price": 100, "stock": 100000,
                        "unit": "pcs", "gst_rate": 0,
                    })
                    product.raise_for_status()
                    product_id = product.json()["id"]
                    payload = {
                        "invoice_date": date.today().isoformat(), "customer_name": "Synthetic fixture",
                        "subtotal": 100, "total": 100, "payment_method": "cash", "items": [
                            {"product_id": product_id, "description": "Stress fixture product", "hsn": "1000",
                             "qty": 1, "rate": 100, "gst_rate": 0}],
                    }
                    workloads.extend(asyncio.create_task(dashboard(monitor, index)) for index in range(5))
                    workloads.append(asyncio.create_task(events()))
                    workloads.append(asyncio.create_task(export(monitor, {"Origin": origin,
                        "X-Monitor-CSRF": login.json()["csrf"]})))
                    started = time.monotonic()
                    transactions = 0
                    while time.monotonic() - started < seconds:
                        began = time.perf_counter()
                        headers = {"X-Shop-Operation-ID": traced_operation} if transactions == 0 else {}
                        response = await pos.post("/api/invoices", json=payload, headers=headers)
                        response.raise_for_status()
                        results["billing_ms"].append((time.perf_counter() - began) * 1000)
                        if transactions == 0:
                            invoice_id = response.json()["id"]
                            rendered = await pos.get(f"/api/invoices/{invoice_id}/html", headers=headers)
                            rendered.raise_for_status()
                            if "text/html" not in rendered.headers.get("Content-Type", ""):
                                raise RuntimeError("Saved invoice print view did not return HTML")
                        transactions += 1
                        if transactions % 25 == 0:
                            await asyncio.gather(pos.get("/api/products"), pos.get("/api/analytics/dashboard"))
                        if transactions % 100 == 0:
                            (await pos.get("/api/backup/export")).raise_for_status()
                            print(f"{round(time.monotonic() - started)} seconds, {transactions} committed invoices", flush=True)
                        await asyncio.sleep(.5)
                    stop.set()
                    for task in workloads:
                        task.cancel()
                    await asyncio.gather(*workloads, return_exceptions=True)
                    results["transactions"] = await db.invoices.count_documents({})
                    results["stock"] = (await db.products.find_one({"_id": product_id}))["stock"]
                    results["p95_billing_ms"] = statistics.quantiles(results["billing_ms"], n=20, method="inclusive")[-1]
                    results["backend_writer"] = sink().snapshot()
                    results["checks_passed"] = results["transactions"] == transactions and results["stock"] == 100000 - transactions
                    deadline = time.monotonic() + 120
                    while time.monotonic() < deadline:
                        latest = (await monitor.get(monitor_route + "/overview")).json()["monitor"]
                        if latest.get("ingestion_ms", 10**6) is not None and latest["ingestion_ms"] < 5000:
                            break
                        await asyncio.sleep(1)
                    results["final_monitor"] = latest
                    traced = await monitor.get(monitor_route + f"/trace/{traced_operation}")
                    traced.raise_for_status()
                    trace = traced.json()["items"]
                    results["traced_events"] = [row["event"] for row in trace]
                    results["trace_checks_passed"] = (
                        {"invoice.create", "invoice.stock_check", "invoice.transaction"} <= set(results["traced_events"])
                        and any(row["details"].get("command") == "commitTransaction" for row in trace)
                        and any(row["details"].get("route") == "/api/invoices/{invoice_id}/html" for row in trace)
                    )
                    (root / "results.json").write_text(json.dumps(results, indent=2), encoding="utf-8")
                    print(f"Stress result in {root / 'results.json'}", flush=True)
                    if not results["checks_passed"]:
                        raise RuntimeError("Invoice or stock count did not match the workload")
                    if not results["trace_checks_passed"]:
                        raise RuntimeError("The monitor did not record the expected invoice trace")
    finally:
        stop.set()
        for task in workloads:
            task.cancel()
        await asyncio.to_thread(lifecycle.stop)
        if name.startswith("shopmanager_monitor_stress_"):
            await get_mongo_client().drop_database(name)
        await close_database_connection()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--uri", required=True)
    parser.add_argument("--seconds", type=int, default=600)
    parser.add_argument("--rate", type=int, default=250)
    args = parser.parse_args()
    if not args.uri.startswith("mongodb://127.0.0.1:") or args.seconds < 10 or not 5 <= args.rate <= 500:
        parser.error("Set a reserved loopback replica set, minimum 10 seconds, and a rate of 5 to 500 events/second")
    os.environ["MONGODB_URL"] = args.uri
    os.environ["SHOP_MONITOR_HOME"] = str(ROOT / "test-results" / "monitoring-profile" / ("stress-" + uuid4().hex))
    os.environ["SHOP_LOG_LEVEL"] = "DEBUG"
    asyncio.run(exercise(args.uri, args.seconds, args.rate))
