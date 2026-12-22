"""Start a loopback-only ShopManager preview with synthetic billing data."""

import argparse
import asyncio
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import bcrypt
from pymongo import AsyncMongoClient, MongoClient
from pymongo.errors import OperationFailure, ServerSelectionTimeoutError

from backend.modules.auth.models import UserDoc
from backend.modules.billing.repository import BillingRepository
from backend.modules.billing.setup import initialize
from backend.modules.products.models import ProductDoc
from backend.modules.settings.repository import SettingsRepository


ROOT = Path(__file__).resolve().parents[1]
MONGO_PORT = 27137
REPLICA = "billing-acceptance"
MONGO_URI = f"mongodb://127.0.0.1:{MONGO_PORT}/?replicaSet={REPLICA}"
PASSWORD = "Billing-Staging-2026!"


def start_mongo(executable: Path, directory: Path):
    with MongoClient(f"mongodb://127.0.0.1:{MONGO_PORT}/?directConnection=true", serverSelectionTimeoutMS=800) as client:
        try:
            hello = client.admin.command("hello")
        except ServerSelectionTimeoutError:
            directory.mkdir(parents=True, exist_ok=True)
            with (directory / "mongo-launch.log").open("ab") as output:
                process = subprocess.Popen([str(executable), "--bind_ip", "127.0.0.1", "--port", str(MONGO_PORT),
                                            "--replSet", REPLICA, "--dbpath", str(directory), "--wiredTigerCacheSizeGB", "2"],
                                           stdout=output, stderr=subprocess.STDOUT)
            with MongoClient(f"mongodb://127.0.0.1:{MONGO_PORT}/?directConnection=true", serverSelectionTimeoutMS=10000) as started:
                if started.admin.command("serverStatus")["pid"] != process.pid:
                    if process.poll() is None:
                        process.terminate()
                    raise SystemExit("Another MongoDB process owns the isolated staging port.")
                try:
                    started.admin.command("replSetInitiate", {"_id": REPLICA, "members": [
                        {"_id": 0, "host": f"127.0.0.1:{MONGO_PORT}"},
                    ]})
                except OperationFailure as error:
                    if error.code != 23 or process.poll() is not None:
                        raise
            return
        if hello.get("setName") != REPLICA or hello.get("hosts") != [f"127.0.0.1:{MONGO_PORT}"]:
            raise SystemExit("The isolated MongoDB port is occupied by another database.")


async def seed(database: str):
    async with AsyncMongoClient(MONGO_URI, tz_aware=True, serverSelectionTimeoutMS=15000) as client:
        db = client[database]
        if await BillingRepository(db).get_active():
            return
        password_hash = bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt()).decode()
        for username, role in (("staging-owner", "billing_owner"), ("staging-cashier", "operator")):
            owner = UserDoc(id=str(uuid5(NAMESPACE_URL, f"{database}/{username}")), username=username,
                            username_lower=username, password_hash=password_hash, role=role)
            identity = owner.to_mongo()
            await db["users"].update_one({"_id": identity.pop("_id")}, {"$setOnInsert": identity}, upsert=True)
        await SettingsRepository(db).save_settings({"shop": {"businessName": "ShopManager Billing Staging"},
                                                    "gst": {"state": "Kerala", "stateCode": "32"},
                                                    "invoice": {"prefix": "STG", "startingNumber": 1}})
        for name, amount, basis in (("Staging tea", 100, "exclusive"), ("Staging coffee", 50, "exclusive"),
                                    ("Staging unverified tea", 100, None)):
            key = str(uuid5(NAMESPACE_URL, f"{database}/{name}"))
            product = ProductDoc(id=key, name=name, hsn="0902", price=amount, price_basis=basis, gst_rate=18,
                                 price_revision=f"staging-{key}" if basis else None, stock=10000, unit="pcs")
            document = product.to_mongo()
            document.pop("_id")
            await db["products"].update_one({"_id": key}, {"$setOnInsert": document}, upsert=True)
        await initialize(db, "staging-owner", "Approved staging compatibility baseline · 2026-12-13")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--acceptance", action="store_true", help="Use a separate synthetic database and ports for browser tests")
    parser.add_argument("--resume", help="Reopen an existing isolated acceptance run by database name")
    parser.add_argument("--mongod", type=Path, default=Path("C:/Program Files/MongoDB/Server/8.3/bin/mongod.exe"))
    args = parser.parse_args()
    if not (ROOT / "dist" / "index.html").is_file():
        parser.error("Build the frontend with npm run build first.")
    if args.resume and (not args.acceptance or not re.fullmatch(r"billing_acceptance_[0-9a-f]{12}", args.resume)
                        or not (ROOT / "mongodb-data" / args.resume / "local-jwt-key").is_file()):
        parser.error("--resume requires the name of an existing isolated --acceptance run")
    database = args.resume or (f"billing_acceptance_{uuid4().hex[:12]}" if args.acceptance else "shopmanager_billing_demo")
    api, browser, monitor = (8015, 5181, 8775) if args.acceptance else (8014, 5180, 8774)
    run = ROOT / "mongodb-data" / database
    run.mkdir(parents=True, exist_ok=True)
    secret_path = run / "local-jwt-key"
    if not secret_path.exists():
        secret_path.write_text(secrets.token_hex(48), encoding="ascii")
    start_mongo(args.mongod, ROOT / "mongodb-data" / "billing-acceptance")
    asyncio.run(seed(database))
    os.environ.update({"ENVIRONMENT": "staging", "BILLING_STAGING_ENABLED": "true", "BILLING_PRODUCTION_ENABLED": "false",
                       "MONGODB_URL": MONGO_URI, "MONGODB_DATABASE": database, "SECRET_KEY": secret_path.read_text(encoding="ascii"),
                       "SHOP_MONITOR_HOME": str(run / "monitor"), "SHOP_MONITOR_PORT": str(monitor),
                       "SHOP_MONITOR_MONGO_URI": MONGO_URI, "SHOP_MONITOR_MONGO_DATABASE": database,
                       "SHOP_BACKEND_DEV_TARGET": f"http://127.0.0.1:{api}", "SHOP_MONITOR_DEV_TARGET": f"http://127.0.0.1:{monitor}",
                       "CORS_ORIGINS": f"http://127.0.0.1:{browser}"})
    commands = [[sys.executable, "-m", "backend.monitoring.backend_start", "--port", str(api)],
                ["node", str(ROOT / "node_modules/vite/bin/vite.js"), "preview", "--host", "127.0.0.1", "--port", str(browser), "--strictPort"]]
    processes = []
    try:
        for command in commands:
            processes.append(subprocess.Popen(command, cwd=ROOT))
        print(f"ShopManager staging: http://127.0.0.1:{browser}/ ({database})", flush=True)
        while all(process.poll() is None for process in processes):
            time.sleep(0.5)
        raise SystemExit("A staging process exited. Check the launcher output.")
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()


if __name__ == "__main__":
    main()
