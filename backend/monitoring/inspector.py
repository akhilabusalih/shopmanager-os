"""Fixed projections only. Never connects using the POS write credential."""
import asyncio
import hashlib
import os
import re
import secrets
import time

from pymongo import AsyncMongoClient
from pymongo.errors import OperationFailure, PyMongoError

from .events import emit

PROJECTIONS = {
    "products": {"name", "hsn", "price", "unit", "stock", "low_stock_threshold"},
    "inventory_logs": {"product_id", "change_type", "qty_before", "qty_change", "qty_after", "created_at"},
    "invoices": {"invoice_no", "invoice_date", "status", "items.qty", "total", "subtotal", "cgst", "sgst", "igst"},
    "customers": {"name", "state", "phone", "email"},
}
_READ_ACTIONS = {"find", "listIndexes", "listCollections", "collStats", "dbStats", "killCursors"}


def _safe_name(value):
    return next((character for character in value if character.isalpha()), "") + "•••" if isinstance(value, str) else None


class Inspector:
    def __init__(self):
        self.uri = os.getenv("SHOP_MONITOR_MONGO_URI")
        self.name = os.getenv("SHOP_MONITOR_MONGO_DATABASE")
        self.advanced = os.getenv("SHOP_MONITOR_ADVANCED") == "1"
        self.client = None
        self.active = 0
        self.cache = None
        self.permission_checked = 0
        self.secret = os.urandom(32)
        self.cursors = {}

    def _get_client(self):
        if not self.client:
            self.client = AsyncMongoClient(self.uri, maxPoolSize=2, minPoolSize=0, timeoutMS=500,
                                           connectTimeoutMS=500, serverSelectionTimeoutMS=500, tz_aware=True)
        return self.client

    async def close(self):
        if self.client:
            await self.client.close()

    async def basic(self):
        if not self.uri or not self.name:
            return {"state": "unconfigured", "advanced": False}
        if self.cache and time.monotonic() - self.cache[0] < 15:
            return self.cache[1]
        if self.active >= 2:
            return {"state": "busy", "advanced": False}
        self.active += 1
        result = {"state": "unavailable", "name": self.name, "advanced": self.advanced}
        try:
            client = self._get_client()
            started = time.perf_counter()
            async with asyncio.timeout(0.55):
                hello = await client.admin.command("hello")
                result.update(state="connected", replica=bool(hello.get("setName")),
                              ping_ms=round((time.perf_counter() - started) * 1000, 2))
                result["collections"] = []
                for name in PROJECTIONS:
                    info = {"name": name}
                    try:
                        stats = await client[self.name].command("collStats", name, maxTimeMS=100)
                        info.update(estimated_count=stats.get("count"), storage_bytes=stats.get("storageSize"))
                    except PyMongoError:
                        info["statistics"] = "unavailable"
                    result["collections"].append(info)
        except (PyMongoError, TimeoutError, ValueError):
            pass
        finally:
            self.active -= 1
        self.cache = time.monotonic(), result
        return result

    async def _verify_read_role(self, client):
        if self.permission_checked and time.monotonic() - self.permission_checked < 30:
            return
        info = (await client.admin.command("connectionStatus", showPrivileges=True))["authInfo"]
        if not info.get("authenticatedUsers"):
            raise PermissionError("Inspector requires a MongoDB read role")
        finds = set()
        for privilege in info.get("authenticatedUserPrivileges", ()):
            resource = privilege["resource"]
            actions = set(privilege["actions"])
            if actions - _READ_ACTIONS or resource.get("db") != self.name or "anyResource" in resource:
                raise PermissionError("Inspector role contains unapproved grants")
            if "find" in actions:
                name = resource.get("collection")
                if name not in PROJECTIONS:
                    raise PermissionError("Inspector role is broader than the approved collections")
                finds.add(name)
        if not finds:
            raise PermissionError("Inspector has no approved read grants")
        try:
            await client.admin.command("getCmdLineOpts")
        except OperationFailure as fault:
            if fault.code != 13:
                raise
        else:
            raise PermissionError("MongoDB is not enforcing the inspector role")
        self.permission_checked = time.monotonic()

    def _mask(self, reference):
        return hashlib.blake2b(str(reference).encode("utf-8"), key=self.secret, digest_size=5).hexdigest()

    def _preview(self, name, document):
        if name == "customers":
            state = document.get("state")
            if not isinstance(state, str) or not re.fullmatch(r"[A-Za-z ]{1,32}", state):
                state = None
            return {"reference": self._mask(document["_id"]), "display_name": _safe_name(document.get("name")),
                    "state": state, "phone_present": bool(document.get("phone")),
                    "email_present": bool(document.get("email"))}
        allowed = PROJECTIONS[name] - {"items.qty", "invoice_no"}
        result = {key: str(document[key])[:120] for key in allowed if key in document and document[key] is not None}
        if name == "invoices":
            result["reference"] = self._mask(document.get("invoice_no"))
            items = document.get("items", [])
            result["line_count"] = document.get("line_count")
            result["quantities"] = [qty for qty in items if type(qty) is int]
        return result

    async def browse(self, name, cursor, count):
        if not self.advanced or not self.uri or not self.name or name not in PROJECTIONS:
            raise PermissionError("Advanced inspection is unavailable")
        if self.active >= 2:
            raise TimeoutError("Inspector is busy")
        query = {}
        now = time.monotonic()
        self.cursors = {token: entry for token, entry in self.cursors.items() if entry[2] > now}
        if cursor is not None:
            cursor_data = self.cursors.get(cursor)
            if not cursor_data or cursor_data[0] != name:
                raise ValueError("Unknown inspector cursor")
            query["_id"] = {"$gt": cursor_data[1]}
        self.active += 1
        try:
            async with asyncio.timeout(0.55):
                client = self._get_client()
                await self._verify_read_role(client)
                projection = {field: 1 for field in PROJECTIONS[name]}
                if name == "invoices":
                    array = {"$cond": [{"$isArray": "$items"}, "$items", []]}
                    del projection["items.qty"]
                    projection["items"] = {"$map": {"input": {"$slice": [array, 25]}, "in": "$$this.qty"}}
                    projection["line_count"] = {"$size": array}
                    cursor_result = await client[self.name][name].aggregate(
                        [{"$match": query}, {"$sort": {"_id": 1}}, {"$limit": count}, {"$project": projection}],
                        maxTimeMS=500)
                else:
                    cursor_result = client[self.name][name].find(query, projection).sort("_id", 1).limit(count).max_time_ms(500)
                async with cursor_result:
                    rows = await cursor_result.to_list(count)
            next_id = None
            if len(rows) == count:
                next_id = secrets.token_hex(16)
                if len(self.cursors) >= 128:
                    del self.cursors[next(iter(self.cursors))]
                self.cursors[next_id] = (name, rows[-1]["_id"], now + 600)
            return {"items": [self._preview(name, row) for row in rows], "next": next_id}
        finally:
            self.active -= 1
