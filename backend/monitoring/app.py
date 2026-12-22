"""Standalone loopback dashboard and authenticated monitoring API."""
import asyncio
import csv
import gzip
import hmac
import io
import json
import math
import os
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from starlette.concurrency import run_in_threadpool

from .access import Access, COOKIE, SESSION_SECONDS, ShopSignInLocked, ShopSignInUnavailable
from .archives import SEGMENT_LIMIT, archives, read_archive
from .config import DEFAULT_LIMITS, atomic_json, home, number, port, settings
from .events import correlation, emit, identifier
from .providers import InspectionUnavailable
from .runtime import Monitor
from .store import compact

WEB = Path(__file__).with_name("web")
API = "/monitor/api/v1"
TELEMETRY = "/__shop_telemetry"
BROWSER_EVENTS = {
    "frontend.heartbeat": ("frontend", "INFO"), "frontend.network": ("network", "INFO"),
    "frontend.startup": ("frontend", "INFO"), "frontend.entry_failed": ("frontend", "ERROR"),
    "frontend.runtime_error": ("frontend", "ERROR"), "frontend.rejection": ("frontend", "ERROR"),
    "frontend.route_failed": ("frontend", "ERROR"), "frontend.request_failed": ("network", "WARNING"),
    "frontend.print": ("hardware", "INFO"), "frontend.print_failed": ("hardware", "ERROR"),
    "frontend.invoice_save": ("business", "INFO"),
    "frontend.draft_failed": ("business", "WARNING"), "frontend.backup": ("business", "INFO"),
}
BROWSER_WORDS = {"html", "modules", "bootstrap", "dashboard", "ready", "invoice", "report",
                 "preview", "requested", "received", "timeout", "network", "response", "cancelled",
                 "saved", "render", "invocation", "settings", "completed", "failed"}
DEBUG_MODULES = {
    "backend.api", "backend.database", "backend.modules.invoices.service", "backend.modules.backup.service",
    "backend.modules.products.service", "backend.modules.auth.service", "backend.modules.migration.service",
}


async def read_json(request, maximum=4096):
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "JSON is required")
    data = bytearray()
    try:
        async with asyncio.timeout(1.5):
            async for chunk in request.stream():
                if len(data) + len(chunk) > maximum:
                    raise HTTPException(413, "Payload limit exceeded")
                data.extend(chunk)
        result = json.loads(data)
    except (ValueError, TimeoutError, RecursionError):
        raise HTTPException(400, "Invalid request") from None
    if not isinstance(result, dict):
        raise HTTPException(400, "An object is required")
    return result


def make_app(root=None, monitor_port=None, *, inspector=None):
    root = root or home()
    monitor_port = monitor_port or port()
    monitor = Monitor(root)
    if inspector is None:
        from .providers.mongo import Inspector

        inspector = Inspector()
    auth = Access(root)
    origins = set(os.getenv("SHOP_MONITOR_ORIGINS",
                            "http://localhost:5173,http://127.0.0.1:5173,http://127.0.0.1:5176").split(","))
    hosts = {f"127.0.0.1:{monitor_port}", f"localhost:{monitor_port}"}
    internal = os.getenv("SHOP_MONITOR_INTERNAL_TOKEN")
    secure = os.getenv("SHOP_MONITOR_COOKIE_SECURE") == "1"
    origins = {origin.strip() for origin in origins if origin.strip()}
    local_port = os.getenv("SHOP_MONITOR_LOCAL_ORIGIN_PORT", "")
    if local_port.isdecimal() and len(local_port) <= 5 and 1 <= int(local_port) <= 65535:
        origins.add(f"http://127.0.0.1:{local_port}")
    limits = {"telemetry": 0, "minute": 0, "reads": 0, "login": False}

    @asynccontextmanager
    async def lifespan(_):
        monitor.start_worker()
        try:
            yield
        finally:
            await inspector.close()
            await run_in_threadpool(monitor.stop_worker)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.monitor = monitor
    app.state.auth = auth

    @app.middleware("http")
    async def private(request, call_next):
        if request.headers.get("host") not in hosts:
            return JSONResponse({"detail": "Unrecognized dashboard address"}, 421)
        response = await call_next(request)
        response.headers.update({
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
            "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                                       "connect-src 'self'; img-src 'self'; base-uri 'none'; frame-ancestors 'none'; "
                                       "form-action 'self'",
        })
        return response

    def audit(name, level="INFO", **values):
        emit("security", level, __name__, name, role="monitor", **values)

    def require_admin(request: Request):
        credential = auth.session(request.cookies.get(COOKIE))
        if not credential:
            raise HTTPException(401, "Monitoring administrator sign-in required")
        return credential

    def require_origin(request):
        scheme = "https" if secure else "http"
        if request.headers.get("origin") != f"{scheme}://{request.headers.get('host')}":
            raise HTTPException(403, "Origin rejected")

    def require_write(request: Request, credential=Depends(require_admin)):
        require_origin(request)
        if not hmac.compare_digest(request.headers.get("x-monitor-csrf", ""), credential["csrf"]):
            raise HTTPException(403, "CSRF check failed")

    async def read_store(method, *args, **kwargs):
        if limits["reads"] >= 5:
            raise HTTPException(503, "The local index is busy or recovering")
        limits["reads"] += 1
        try:
            return await run_in_threadpool(method, *args, **kwargs)
        except (OSError, sqlite3.Error):
            raise HTTPException(503, "The local index is busy or recovering") from None
        finally:
            limits["reads"] -= 1

    @app.get("/", include_in_schema=False)
    async def redirect():
        return RedirectResponse("/monitor/")

    @app.get("/monitor/", include_in_schema=False)
    async def dashboard():
        return FileResponse(WEB / "index.html")

    @app.get("/monitor/assets/{name}", include_in_schema=False)
    async def asset(name: Literal["monitor.css", "monitor.js"]):
        return FileResponse(WEB / name)

    @app.get("/monitor/internal/live")
    async def liveness(request: Request):
        authorization = request.headers.get("authorization", "")
        if not internal or not hmac.compare_digest(authorization, f"Bearer {internal}"):
            raise HTTPException(404)
        return {"pid": os.getpid(), "index_worker": bool(monitor.thread and monitor.thread.is_alive())}

    @app.post(API + "/login")
    async def login(request: Request):
        require_origin(request)
        if limits["login"] or not auth.reserve_attempt():
            raise HTTPException(429, "Try again in a minute")
        limits["login"] = True
        try:
            payload = await read_json(request, 1024)
            username = payload["username"] if "username" in payload else None
            if "username" in payload and not isinstance(username, str):
                raise HTTPException(400, "Enter your Shop Manager username")
            token = await run_in_threadpool(auth.login, payload.get("password"), username)
        except ShopSignInUnavailable:
            audit("monitor.login_unavailable", "WARNING")
            raise HTTPException(503, "Shop Manager sign-in is unavailable. Start Shop Manager and try again.") from None
        except ShopSignInLocked:
            audit("monitor.login_failed", "WARNING", reason="locked")
            raise HTTPException(429, "Shop Manager has temporarily locked this account. Try again later.") from None
        finally:
            limits["login"] = False
        if not token:
            audit("monitor.login_failed", "WARNING")
            raise HTTPException(401, "The username or password was not accepted" if username is not None
                                else "The offline monitoring password was not accepted")
        audit("monitor.login")
        response = JSONResponse({"csrf": auth.session(token)["csrf"]})
        response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS, path="/monitor/", httponly=True,
                            samesite="strict", secure=secure)
        return response

    @app.get(API + "/login/options")
    async def login_options():
        return {"offline_password": auth.credential() is not None}

    @app.get(API + "/session")
    async def session(credential=Depends(require_admin)):
        return {"csrf": credential["csrf"]}

    @app.post(API + "/logout", dependencies=[Depends(require_write)])
    async def logout(request: Request):
        auth.sessions.pop(request.cookies.get(COOKIE), None)
        audit("monitor.logout")
        response = Response(status_code=204)
        response.delete_cookie(COOKIE, path="/monitor/")
        return response

    @app.post(TELEMETRY, status_code=204)
    async def intake(request: Request):
        if request.headers.get("origin") not in origins:
            monitor.telemetry["rejected_requests"] += 1
            raise HTTPException(403, "Origin rejected")
        minute = int(time.monotonic() / 60)
        if minute != limits["minute"]:
            limits["minute"], limits["telemetry"] = minute, 0
        limits["telemetry"] += 1
        if limits["telemetry"] > 180:
            monitor.telemetry["rejected_requests"] += 1
            raise HTTPException(429, "Telemetry limit reached")
        payload = await read_json(request, 4096)
        batch = payload.get("events")
        if not isinstance(batch, list) or not 1 <= len(batch) <= 12:
            monitor.telemetry["rejected_requests"] += 1
            raise HTTPException(400, "Expected a bounded event list")
        for event in batch:
            if not isinstance(event, dict) or not isinstance(event.get("name"), str) or event["name"] not in BROWSER_EVENTS:
                monitor.telemetry["rejected_requests"] += 1
                raise HTTPException(400, "Unknown browser event")
        for event in batch:
            category, level = BROWSER_EVENTS[event["name"]]
            detail = {key: event.get(key) for key in ("stage", "reason", "outcome")
                      if isinstance(event.get(key), str) and event[key] in BROWSER_WORDS}
            for key in ("status", "duration_ms", "online"):
                detail[key] = event.get(key)
            emit(category, level, "browser", event["name"], role="monitor",
                 request=correlation(event.get("request")), operation=correlation(event.get("operation")), **detail)
        monitor.telemetry["accepted"] += len(batch)
        return Response(status_code=204)

    @app.get(API + "/overview", dependencies=[Depends(require_admin)])
    async def overview():
        try:
            return await run_in_threadpool(monitor.dashboard)
        except sqlite3.Error:
            return {"components": monitor.observed, "monitor": {"status": "degraded", "index_errors": monitor.index_errors}}

    @app.get(API + "/logs", dependencies=[Depends(require_admin)])
    async def logs(limit: Annotated[int, Query(ge=1, le=200)] = 100, before: int | None = None,
                   after: int | None = None, category: Annotated[str | None, Query(max_length=30)] = None,
                   level: Annotated[str | None, Query(max_length=10)] = None,
                   module: Annotated[str | None, Query(max_length=100)] = None,
                   kind: Annotated[str | None, Query(max_length=100)] = None,
                   q: Annotated[str | None, Query(max_length=80)] = None,
                   start: float | None = None, end: float | None = None):
        if any(value is not None and not math.isfinite(value) for value in (start, end)) or (
                start is not None and end is not None and start > end):
            raise HTTPException(400, "Enter a valid time range with the start before the end")
        store = monitor.store
        if store is None:
            raise HTTPException(503, "Waiting for the local index")
        rows = await read_store(store.query, limit=limit, before=before, after=after, category=category,
                                level=level, kind=kind, module=module, start=start, end=end, text=q)
        return {"items": rows}

    @app.get(API + "/trace/{trace}", dependencies=[Depends(require_admin)])
    async def trace(trace: str):
        if not correlation(trace):
            raise HTTPException(400, "Invalid correlation identifier")
        store = monitor.store
        if store is None:
            raise HTTPException(503, "Waiting for the local index")
        seed = await read_store(store.query, trace=trace, limit=100)
        related = next((row.get("operation") for row in seed if row.get("operation")), None)
        rows = await read_store(store.query, trace=related, limit=200) if related and related != trace else seed
        return {"items": sorted(rows, key=lambda row: row["at"])}

    @app.get(API + "/archives", dependencies=[Depends(require_admin)])
    async def list_archives(before: Annotated[str | None, Query(max_length=64)] = None):
        return await read_store(archives, root, before)

    @app.get(API + "/archives/{segment}", dependencies=[Depends(require_admin)])
    async def archived_logs(segment: str, offset: Annotated[int, Query(ge=0, le=SEGMENT_LIMIT)] = 0,
                            limit: Annotated[int, Query(ge=1, le=100)] = 100,
                            q: Annotated[str | None, Query(max_length=80)] = None,
                            trace: Annotated[str | None, Query(max_length=32)] = None,
                            category: Annotated[str | None, Query(max_length=30)] = None,
                            level: Annotated[str | None, Query(max_length=10)] = None,
                            module: Annotated[str | None, Query(max_length=100)] = None,
                            kind: Annotated[str | None, Query(max_length=100)] = None):
        if trace and not correlation(trace):
            raise HTTPException(400, "Invalid correlation identifier")

        def lookup():
            try:
                return read_archive(root, segment, offset, limit=limit, text=q, trace=trace,
                                    filters={"category": category, "level": level, "module": module, "event": kind})
            except FileNotFoundError:
                raise HTTPException(404, "This archived segment has expired or is unavailable") from None
            except ValueError:
                raise HTTPException(400, "Invalid archive position") from None
            except (gzip.BadGzipFile, EOFError):
                raise HTTPException(409, "This retained file is damaged") from None

        return await read_store(lookup)

    @app.get(API + "/startup", dependencies=[Depends(require_admin)])
    async def startup(boot: Annotated[str | None, Query(max_length=32)] = None):
        store = monitor.store
        if store is None:
            raise HTTPException(503, "Waiting for the local index")
        if boot and not correlation(boot):
            raise HTTPException(400, "Invalid boot identifier")
        stages = ("backend.launch", "backend.start", "backend.stage", "backend.ready", "backend.failure",
                  "backend.start_failed", "frontend.startup", "frontend.entry_failed", "frontend.launch_failed",
                  "monitor.launch_failed", "monitor.start", "monitor.start_failed")
        results = await read_store(lambda: [row for name in stages
                                           for row in store.query(kind=name, boot=boot, limit=24, newest_at=True)])
        return {"items": sorted(results, key=lambda row: row["at"], reverse=True)}

    @app.get(API + "/backup", dependencies=[Depends(require_admin)])
    async def backup():
        store = monitor.store
        if store is None:
            raise HTTPException(503, "Waiting for the local index")
        def read_backup():
            rows = [row for name in ("backup.generate", "backup.restore", "migration.import")
                    for row in store.query(kind=name, limit=30, newest_at=True)]
            return {"items": sorted(rows, key=lambda row: row["at"], reverse=True),
                    "latest_success": {name: max((r["at"] for r in rows if r["event"] == name and
                                                 r["details"].get("outcome") == "completed"), default=None)
                                       for name in ("backup.generate", "backup.restore")}}
        return await read_store(read_backup)

    @app.get(API + "/reliability", dependencies=[Depends(require_admin)])
    async def reliability():
        if not monitor.store:
            raise HTTPException(503, "Waiting for the local index")
        return await read_store(monitor.store.history_overview)

    @app.get(API + "/performance", dependencies=[Depends(require_admin)])
    async def performance():
        if not monitor.store:
            raise HTTPException(503, "Waiting for the local index")
        store = monitor.store
        return await read_store(lambda: {
            "metrics": store.performance(), "backend": store.query(kind="process.sample", limit=40),
            "monitor": store.query(kind="monitor.sample", limit=40),
        })

    @app.get(API + "/billing-health", dependencies=[Depends(require_admin)])
    async def billing_health(hours: Literal["1", "6", "24"] = "1"):
        if not monitor.store:
            raise HTTPException(503, "Waiting for the local index")
        end = time.time()
        return await read_store(monitor.store.billing_health, end - int(hours) * 3600, end)

    @app.get(API + "/database", dependencies=[Depends(require_admin)])
    async def database(refresh: bool = False):
        result = await inspector.basic(refresh=refresh)
        audit("inspector.basic", outcome=result["state"])
        return {**result, "application_observation": monitor.observed.get("database"),
                "configuration_file": str(root / "state" / "monitor.env")}

    @app.post(API + "/inspector/unlock", dependencies=[Depends(require_write)])
    async def unlock_inspector(request: Request, credential=Depends(require_admin)):
        if not inspector.preview_enabled:
            raise HTTPException(403, "Advanced inspection is disabled")
        if limits["login"] or not auth.reserve_attempt():
            raise HTTPException(429, "Try again in a minute")
        limits["login"] = True
        try:
            payload = await read_json(request, 1024)
            identity = await run_in_threadpool(auth.verify, payload.get("password"), credential.get("username"))
        except ShopSignInUnavailable:
            raise HTTPException(503, "Shop Manager sign-in is unavailable. Try again when it is running.") from None
        except ShopSignInLocked:
            raise HTTPException(429, "Shop Manager has temporarily locked this account. Try again later.") from None
        finally:
            limits["login"] = False
        if not identity or identity["generation"] != credential["generation"]:
            audit("inspector.unlock_denied", "WARNING")
            raise HTTPException(403, "The password was not accepted")
        credential["inspector_until"] = time.monotonic() + 300
        audit("inspector.unlocked")
        return {"expires_in": 300}

    @app.get(API + "/database/{collection}")
    async def collection(collection: Literal["products", "inventory_logs", "invoices", "customers"],
                         count: Annotated[int, Query(ge=1, le=50)] = 25,
                         cursor: Annotated[str | None, Query(max_length=36)] = None,
                         credential=Depends(require_admin)):
        if credential.get("inspector_until", 0) < time.monotonic():
            audit("inspector.denied", "WARNING", collection=collection, reason="reauthentication_required")
            raise HTTPException(403, "Confirm your password to unlock advanced inspection")
        started = time.perf_counter()
        try:
            result = await inspector.browse(collection, cursor, count)
        except PermissionError:
            audit("inspector.denied", "WARNING", collection=collection)
            raise HTTPException(403, "Advanced inspection is disabled or the MongoDB role was rejected") from None
        except ValueError:
            raise HTTPException(400, "Invalid cursor") from None
        except (InspectionUnavailable, TimeoutError):
            audit("inspector.failed", "WARNING", collection=collection)
            raise HTTPException(503, "The query was unavailable or exceeded its time budget") from None
        audit("inspector.read", collection=collection, count=len(result["items"]),
              duration_ms=(time.perf_counter() - started) * 1000)
        return result

    @app.post(API + "/export", dependencies=[Depends(require_write)])
    async def export(request: Request):
        payload = await read_json(request, 1024)
        fmt = payload.get("format")
        if fmt not in ("jsonl", "csv", "report"):
            raise HTTPException(400, "Unsupported export format")
        store = monitor.store
        if not store:
            raise HTTPException(503, "Waiting for the local index")
        filters = {key: identifier(payload.get(key), None) for key in ("category", "level", "module", "kind")}
        for key in ("start", "end"):
            if payload.get(key) is not None:
                try:
                    value = float(payload[key])
                    if not math.isfinite(value):
                        raise ValueError
                    filters[key] = value
                except (ValueError, TypeError, OverflowError):
                    raise HTTPException(400, "Invalid timestamp filter") from None
        search = payload.get("q")
        if isinstance(search, str):
            filters["text"] = search[:80]

        def build():
            rows = store.query(limit=1000, **filters)
            if fmt == "report":
                data = {"created_at": time.time(), "overview": monitor.dashboard(),
                        "reliability": store.history_overview(), "performance": store.performance(), "recent": rows[:50]}
                return compact(data), "application/json", "json"
            if fmt == "jsonl":
                return "\n".join(compact(row) for row in rows) + "\n", "application/x-ndjson", "jsonl"
            stream = io.StringIO()
            writer = csv.writer(stream)
            columns = ("at", "level", "category", "module", "event", "producer", "id", "boot", "request", "operation",
                       "details", "error")
            writer.writerow(columns)
            for row in rows:
                values = (compact(row[key]) if isinstance(row.get(key), dict) else str(row.get(key) or "") for key in columns)
                writer.writerow("'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value for value in values)
            return stream.getvalue(), "text/csv", "csv"
        data, media, suffix = await read_store(build)
        audit("monitor.export", format=fmt)
        return Response(data, media_type=media, headers={"Content-Disposition": f'attachment; filename="monitor.{suffix}"'})

    @app.get(API + "/settings", dependencies=[Depends(require_admin)])
    async def current_settings():
        config = settings(root)
        debug = config.get("debug")
        now = time.time()
        active = {module: expires for module, expires in debug.items()
                  if module in DEBUG_MODULES and type(expires) in (int, float) and now < expires < now + 1801
                  } if isinstance(debug, dict) else {}
        return {"debug": active, "modules": sorted(DEBUG_MODULES), "advanced": inspector.preview_enabled,
                "pos_maintenance_until": config.get("pos_maintenance_until"),
                "retention": {lane: {"mib": number(config.get(f"{lane}_mib"), size, 1, size),
                                     "days": number(config.get(f"{lane}_days"), days, 1, 365),
                                     "default_mib": size, "default_days": days}
                              for lane, (size, days) in DEFAULT_LIMITS.items()}}

    @app.post(API + "/pos-maintenance", dependencies=[Depends(require_write)])
    async def pos_maintenance(request: Request):
        payload = await read_json(request, 1024)
        minutes = payload.get("minutes")
        if type(minutes) is not int or not 0 <= minutes <= 1440:
            raise HTTPException(400, "Enter 0 to clear maintenance, or 1 to 1440 minutes")
        config = settings(root)
        config["pos_maintenance_until"] = time.time() + minutes * 60 if minutes else 0
        try:
            atomic_json(root / "config" / "settings.json", config)
        except OSError:
            raise HTTPException(503, "Settings storage is unavailable") from None
        audit("monitor.pos_maintenance_change", count=minutes)
        return {"until": config["pos_maintenance_until"]}

    @app.post(API + "/retention", dependencies=[Depends(require_write)])
    async def retention(request: Request):
        payload = await read_json(request, 1024)
        lane, size, days = (payload.get(key) for key in ("lane", "mib", "days"))
        if not isinstance(lane, str) or lane not in DEFAULT_LIMITS or type(size) is not int or type(days) is not int or not (
                1 <= size <= DEFAULT_LIMITS[lane][0] and 1 <= days <= 365):
            raise HTTPException(400, "Invalid retention settings")
        config = settings(root)
        config.update({f"{lane}_mib": size, f"{lane}_days": days})
        try:
            atomic_json(root / "config" / "settings.json", config)
        except OSError:
            raise HTTPException(503, "Settings storage is unavailable") from None
        audit("monitor.retention_change", mode=lane, bytes=size * 1024 * 1024, count=days)
        return {"lane": lane, "mib": size, "days": days}

    @app.post(API + "/debug", dependencies=[Depends(require_write)])
    async def debug(request: Request):
        payload = await read_json(request, 1024)
        module, minutes = payload.get("module"), payload.get("minutes")
        if not isinstance(module, str) or module not in DEBUG_MODULES or type(minutes) is not int or not 0 <= minutes <= 30:
            raise HTTPException(400, "Invalid debug scope or duration")
        config = settings(root)
        overrides = config.get("debug")
        if not isinstance(overrides, dict):
            overrides = {}
        if minutes:
            overrides[module] = time.time() + minutes * 60
        else:
            overrides.pop(module, None)
        config["debug"] = overrides
        try:
            atomic_json(root / "config" / "settings.json", config)
        except OSError:
            raise HTTPException(503, "Settings storage is unavailable") from None
        audit("monitor.debug_change", target_module=module, count=minutes)
        return {"debug": overrides}

    return app
