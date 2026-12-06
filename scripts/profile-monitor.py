"""Matched POS workload against a newly created database on an isolated replica set."""
import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from datetime import date
from pathlib import Path
from uuid import uuid4

REPOSITORY = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPOSITORY))


def p95(values):
    return round(statistics.quantiles(values, n=20, method="inclusive")[-1], 3)


async def profile(options):
    import httpx

    from backend.config.database import close_database_connection, get_database, get_mongo_client
    from backend.config.settings import get_settings
    from backend.main import app, lifespan
    from backend.modules.auth.service import AuthService
    from backend.monitoring.events import emit, sink
    from backend.monitoring.instrumentation import flush_metrics, process_sample

    client = get_mongo_client()
    if not (await client.admin.command("hello")).get("setName"):
        raise RuntimeError("Benchmark requires the isolated replica set")
    configuration = get_settings()
    trials = []
    for index in range(options.trials):
        name = "shopmanager_monitor_benchmark_" + uuid4().hex
        configuration.MONGODB_DATABASE = name
        db = get_database()
        cpu = time.process_time()
        started = time.perf_counter()
        try:
            async with lifespan(app):
                ready = (time.perf_counter() - started) * 1000
                user = await AuthService(db).setup_initial_user("monitor-perf", "benchmark-only-pass")
                async with httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://bench",
                        headers={"Authorization": f"Bearer {user.access_token}"}) as request:
                    product = await request.post("/api/products", json={
                        "name": "Synthetic catalog product", "hsn": "1000", "price": 100, "stock": 100000,
                        "unit": "pcs", "gst_rate": 0,
                    })
                    product.raise_for_status()
                    invoice = {
                        "invoice_date": date.today().isoformat(), "customer_name": "Benchmark fixture",
                        "subtotal": 100, "total": 100, "payment_method": "cash",
                        "items": [{"product_id": product.json()["id"], "description": "Synthetic catalog product",
                                   "hsn": "1000", "qty": 1, "rate": 100, "gst_rate": 0}],
                    }
                    startup, bills = [], []
                    async def background():
                        for pass_number in range(10):
                            results = await asyncio.gather(
                                request.get("/api/products"), request.get("/api/analytics/dashboard"),
                                request.get("/api/reports/gst"),
                                request.get("/api/backup/export") if pass_number in (1, 7)
                                else request.get("/api/invoices?per_page=5"),
                            )
                            for result in results:
                                result.raise_for_status()
                    task = asyncio.create_task(background())
                    try:
                        for iteration in range(options.bills):
                            begin = time.perf_counter()
                            (await request.get("/api/auth/bootstrap")).raise_for_status()
                            (await request.get("/api/analytics/dashboard")).raise_for_status()
                            startup.append((time.perf_counter() - begin) * 1000)
                            if options.mode == "storm":
                                for _ in range(20):
                                    emit("performance", "DEBUG", "backend.api", "benchmark.debug")
                                    emit("performance", "ERROR", "backend.api", "benchmark.synthetic_error")
                            begin = time.perf_counter()
                            (await request.post("/api/invoices", json=invoice)).raise_for_status()
                            bills.append((time.perf_counter() - begin) * 1000)
                    finally:
                        await task
                    count = await db.invoices.count_documents({})
                    remaining = (await db.products.find_one({"_id": product.json()["id"]}))["stock"]
                    if count != options.bills or remaining != 100000 - count:
                        raise RuntimeError("Billing count or stock mismatch")
                    result = {"trial": index + 1, "ready_ms": round(ready, 3), "startup_p95_ms": p95(startup),
                              "billing_p95_ms": p95(bills), "transactions": count,
                              "cpu_ms": round((time.process_time() - cpu)*1000, 2), "process": process_sample()}
                    trials.append(result)
                    print(json.dumps(result), flush=True)
        finally:
            assert name.startswith("shopmanager_monitor_benchmark_")
            await get_mongo_client().drop_database(name)
            await close_database_connection()
    flush_metrics()
    writer = None
    if options.mode != "baseline":
        active_writer = sink()
        active_writer.close()
        writer = active_writer.snapshot()
    return {"mode": options.mode, "trials": trials,
            "median_trial_billing_p95_ms": statistics.median(trial["billing_p95_ms"] for trial in trials),
            "median_trial_startup_p95_ms": statistics.median(trial["startup_p95_ms"] for trial in trials),
            "writer": writer}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("baseline", "normal", "storm"))
    parser.add_argument("--uri", required=True, help="A loopback replica set reserved for benchmark use")
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--bills", type=int, default=24)
    parser.add_argument("--output", type=Path, default=REPOSITORY / "test-results" / "monitoring-profile")
    args = parser.parse_args()
    if not args.uri.startswith("mongodb://127.0.0.1:") or args.bills < 2 or args.trials < 1:
        parser.error("Use an isolated loopback replica set and at least two invoices per trial")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    os.environ["MONGODB_URL"] = args.uri
    os.environ["SHOP_MONITOR_HOME"] = str(output / args.mode)
    os.environ["SHOP_MONITOR_DISABLED"] = "1" if args.mode == "baseline" else "0"
    if args.mode == "storm":
        os.environ["SHOP_LOG_LEVEL"] = "DEBUG"
    result = asyncio.run(profile(args))
    (output / f"{args.mode}.json").write_text(json.dumps(result, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
