"""Measure versioned checkout on the loopback staging replica set."""

import argparse
import asyncio
import json
import math
import os
import secrets
import subprocess
import sys
from collections import Counter
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, perf_counter
from uuid import uuid4

import bcrypt
import httpx
import psutil
from pymongo import AsyncMongoClient

from backend.modules.auth.models import UserDoc
from backend.modules.billing.models import PricingProfile, PricingRevision, ProfileRate, SellingRate
from backend.modules.billing.repository import BILLING_CONFIGURATION, BillingRepository
from backend.modules.billing.setup import initialize
from backend.modules.customers.models import CustomerDoc
from backend.modules.invoices.models import InvoiceDoc
from backend.modules.products.models import ProductDoc
from backend.modules.settings.repository import SettingsRepository
from scripts.billing_staging import MONGO_URI, PASSWORD, ROOT


API_PORT = 8016
MONITOR_PORT = 8776
STOCK = 100000


async def fixtures(db, profile_rates):
    password_hash = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt()).decode()
    users = [UserDoc(username=f"probe-{i}", username_lower=f"probe-{i}", password_hash=password_hash,
                     role="billing_owner" if i == 0 else "operator").to_mongo() for i in range(8)]
    await db.users.insert_many(users)
    await SettingsRepository(db).save_settings({"gst": {"stateCode": "32"}, "invoice": {"prefix": "PROBE"}})
    products = [ProductDoc(name=f"Synthetic product {i:05d}", hsn="0902", price=100, gst_rate=18, stock=STOCK,
                           price_basis="exclusive", price_revision="verified-fixture", unit="pcs").to_mongo() for i in range(10000)]
    for offset in range(0, len(products), 1000):
        await db.products.insert_many(products[offset:offset + 1000])
    customers = [CustomerDoc(name=f"Synthetic customer {i:05d}", phone=str(9000000000 + i), state="Kerala",
                             state_code="32", address="Synthetic address").to_mongo() for i in range(5000)]
    await db.customers.insert_many(customers)
    issued_at = datetime(2025, 4, 1, tzinfo=timezone.utc)
    legacy = InvoiceDoc(invoice_no="LEG-00000", invoice_date=issued_at, customer_name="Synthetic historical customer",
                        subtotal=100, cgst=9, sgst=9, total=118).to_mongo()
    for offset in range(0, 100000, 2000):
        await db.invoices.insert_many([{**legacy, "_id": f"synthetic-history-{i}", "invoice_no": f"LEG-{i:05d}"}
                                       for i in range(offset, offset + 2000)])
    await initialize(db, "probe-0", "Synthetic billing release performance fixture")
    if profile_rates:
        profile = PricingProfile(id="release-profile", name="Synthetic release profile", rates=tuple(
            ProfileRate(product_id=row["_id"], unit="pcs", rate=SellingRate(amount=100, basis="exclusive"))
            for row in products[:profile_rates]
        ))
        pricing = PricingRevision(profiles=(profile,), approval_reference="Synthetic billing release performance fixture",
                                  approved_by=users[0]["_id"], approved_at=datetime.now(timezone.utc))
        await BillingRepository(db).insert_revision(pricing)
        await db[BILLING_CONFIGURATION].update_one({"_id": "active"}, {"$set": {"pricing_revision_id": pricing.id}})
    return [row["_id"] for row in products], [row["_id"] for row in customers]


def summarize(samples):
    result = {}
    for (route, size), rows in samples.items():
        latencies = sorted(row[0] for row in rows)
        result[f"{route}/{size}"] = {"statuses": dict(Counter(row[1] for row in rows)), **{
            f"p{percent}": round(latencies[math.ceil(len(latencies) * percent / 100) - 1], 2) for percent in (50, 95, 99)
        }}
    return result


async def run(args):
    name = f"billing_load_{uuid4().hex[:10]}"
    directory = Path(args.output).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    async with AsyncMongoClient(MONGO_URI, tz_aware=True, serverSelectionTimeoutMS=5000) as mongo:
        hello = await mongo.admin.command("hello")
        if hello.get("setName") != "billing-acceptance" or not hello.get("isWritablePrimary"):
            raise RuntimeError("The isolated billing replica set must be running")
        db = mongo[name]
        mongo_pid = (await mongo.admin.command("serverStatus"))["pid"]
        mongo_process = psutil.Process(mongo_pid)
        original_affinity = mongo_process.cpu_affinity()
        cpus = original_affinity[:4]
        mongo_process.cpu_affinity(cpus)
        backend = None
        processes = {}
        try:
            products, customers = await fixtures(db, args.profile_rates)
            monitor = directory / "monitor"
            env = {**os.environ, "ENVIRONMENT": "staging", "BILLING_STAGING_ENABLED": "true", "BILLING_PRODUCTION_ENABLED": "false",
                   "MONGODB_URL": MONGO_URI, "MONGODB_DATABASE": name, "SECRET_KEY": secrets.token_hex(48),
                   "SHOP_MONITOR_HOME": str(monitor), "SHOP_MONITOR_PORT": str(MONITOR_PORT),
                   "SHOP_MONITOR_MONGO_URI": MONGO_URI, "SHOP_MONITOR_MONGO_DATABASE": name}
            with (directory / "backend.log").open("ab") as log:
                backend = subprocess.Popen([sys.executable, "-m", "backend.monitoring.backend_start", "--port", str(API_PORT)],
                                           cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{API_PORT}", timeout=10, trust_env=False) as http:
                for _ in range(80):
                    try:
                        if (await http.get("/api/health")).is_success:
                            break
                    except httpx.ConnectError:
                        pass
                    if backend.poll() is not None:
                        raise RuntimeError("The isolated probe backend exited")
                    await asyncio.sleep(.25)
                else:
                    raise RuntimeError("The isolated probe backend failed to start")
                processes = {p.pid: p for p in psutil.Process(backend.pid).children(recursive=True)}
                processes[backend.pid] = psutil.Process(backend.pid)
                for process in processes.values():
                    process.cpu_affinity(cpus)
                processes[mongo_process.pid] = mongo_process
                for process in processes.values():
                    process.cpu_percent()
                headers = []
                for i in range(8):
                    login = await http.post("/api/auth/login", json={"username": f"probe-{i}", "password": PASSWORD})
                    login.raise_for_status()
                    headers.append({"Authorization": f"Bearer {login.json()['access_token']}"})
                identifier_by_port = {connection.laddr.port: connection.pid for connection in psutil.net_connections(kind="tcp")
                                      if connection.status == "LISTEN" and connection.laddr.port in (API_PORT, MONITOR_PORT)}
                api_pid = identifier_by_port.get(API_PORT)
                monitor_pid = identifier_by_port.get(MONITOR_PORT)
                if monitor_pid and monitor_pid not in processes:
                    monitor_process = psutil.Process(monitor_pid)
                    monitor_process.cpu_affinity(cpus)
                    monitor_process.cpu_percent()
                    processes[monitor_pid] = monitor_process
                api_process = processes.get(api_pid)
                idle_rss = api_process.memory_info().rss if api_process else None
                patches = [Counter() for _ in headers]
                recovering = []
                sample_path = directory / "samples.jsonl"
                start = monotonic()
                details = {}
                results = {}
                resources = []

                with sample_path.open("w", encoding="utf-8", buffering=1) as output:
                    async def timed(route, size, auth, data, extra=None):
                        before = perf_counter()
                        try:
                            response = await http.post(route, json=data, headers={**auth, **(extra or {})})
                            status = response.status_code
                        except httpx.HTTPError:
                            response, status = None, 0
                        elapsed = (perf_counter() - before) * 1000
                        seconds = monotonic() - start
                        key = (route.rsplit("/", 1)[-1], size)
                        results.setdefault(key, []).append((elapsed, status))
                        details.setdefault(int(seconds // 900) + 1, {}).setdefault(key, []).append((elapsed, status))
                        output.write(json.dumps({"second": round(seconds, 3), "route": key[0], "lines": size,
                                                 "duration_ms": round(elapsed, 3), "status": status}) + "\n")
                        return response

                    async def recover(i, attempt, selected):
                        size = len(selected)
                        await asyncio.sleep(12.5)
                        response = await timed(f"/api/v2/checkout-attempts/{attempt}/resume", size, headers[i], None)
                        if response is not None and response.is_success and response.json().get("status") == "committed":
                            assert response.json()["invoice"]["total"] == 118 * size
                            patches[i].update(selected)

                    async def cashier(i, boundary=False):
                        iteration = 0
                        deadline = start + args.seconds
                        while boundary or monotonic() < deadline:
                            size = 500 if boundary else (5, 20, 100)[(iteration + i) % 3]
                            offset = i * 500 + (0 if boundary else iteration * 3 % 400)
                            selected = products[offset:offset + size]
                            request = {"checkout_attempt_id": str(uuid4()), "cart_revision": 1, "invoice_date": "2026-12-15",
                                       "payment_method": "cash", "supply": "store", "customer_id": customers[i],
                                       "items": [{"id": str(uuid4()), "product_id": product, "qty": 1} for product in selected]}
                            if args.profile_rates:
                                request["profile_id"] = "release-profile"
                            quote = await timed("/api/v2/invoice-quotes", size, headers[i], request)
                            if quote is not None and quote.is_success and (boundary or iteration % 20 == 0):
                                body = {"sale": request, "quote_ref": quote.json()["quote_ref"]}
                                saved = await timed("/api/v2/invoices", size, headers[i], body, {"Idempotency-Key": str(uuid4())})
                                if saved is not None and saved.status_code == 201:
                                    assert saved.json()["invoice"]["total"] == 118 * size
                                    patches[i].update(selected)
                                elif saved is not None and saved.status_code == 202:
                                    recovering.append(asyncio.create_task(recover(i, request["checkout_attempt_id"], selected)))
                            iteration += 1
                            if boundary:
                                return
                            await asyncio.sleep(max(0, start + iteration * .5 + i / 16 - monotonic()))

                    async def resources_at_steady_state():
                        while monotonic() < start + args.seconds:
                            await asyncio.sleep(min(5, max(0, start + args.seconds - monotonic())))
                            row = {"second": round(monotonic() - start, 2), "cpu_percent_4_cores": round(sum(
                                process.cpu_percent() for process in processes.values() if process.is_running()) / len(cpus), 2),
                                   "backend_rss": api_process.memory_info().rss if api_process else None}
                            resources.append(row)
                            output.write(json.dumps(row) + "\n")

                    await asyncio.gather(*(cashier(i) for i in range(8)), resources_at_steady_state())
                    for _ in range(3):
                        await cashier(0, boundary=True)
                    await asyncio.gather(*recovering)
                expected = sum(patches, Counter())
                actual = await db.products.find({"_id": {"$in": list(expected)}}, {"stock": 1}).to_list()
                inventory = await db.inventory_logs.count_documents({})
                invoices = await db.invoices.count_documents({"checkout_attempt_id": {"$exists": True}})
                report = {"database": name, "cpu_affinity": cpus, "backend_pid": api_pid, "monitor_pid": monitor_pid,
                          "duration_seconds": args.seconds, "dataset": {"products": 10000, "customers": 5000, "history": 100000,
                                                                        "profile_rates": args.profile_rates},
                          "baseline_backend_rss": idle_rss, "resources": resources, "inventory_logs": inventory,
                          "expected_inventory_logs": expected.total(), "stock_matches": all(row["stock"] == STOCK - expected[row["_id"]] for row in actual),
                          "committed_invoices": invoices, "whole_run_ms": summarize(results),
                          "intervals_ms": {window: summarize(samples) for window, samples in details.items()}}
                (directory / "summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
                print(json.dumps({key: value for key, value in report.items() if key != "resources"}, indent=2))
        finally:
            mongo_process.cpu_affinity(original_affinity)
            for pid, process in reversed(tuple(processes.items())):
                if pid != mongo_process.pid:
                    with suppress(psutil.NoSuchProcess):
                        process.terminate()
            if backend and backend.poll() is None:
                backend.terminate()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=int, default=3600)
    parser.add_argument("--profile-rates", type=int, choices=(0, 5000), default=0)
    parser.add_argument("--output", default="test-results/billing-release")
    asyncio.run(run(parser.parse_args()))
