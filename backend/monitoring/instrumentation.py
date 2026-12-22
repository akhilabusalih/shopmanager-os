import asyncio
import bisect
import os
import time
import uuid
from contextlib import suppress
from functools import wraps

from starlette.datastructures import Headers, MutableHeaders

from .events import OPERATION_ID, REQUEST_ID, correlation, debug_enabled, emit, enabled

BUCKETS = (1, 5, 10, 25, 50, 100, 250, 500, 2000)
_metrics = {}
_started = time.time()
_process_cpu = time.process_time()
_INSTRUMENTED = frozenset(("auth", "settings", "customers", "products", "invoices", "templates",
                           "analytics", "reports", "backup", "migrate"))


def _category(group):
    if group == "auth":
        return "security"
    if group in ("analytics", "reports"):
        return "performance"
    return "business" if group in _INSTRUMENTED else "backend"


def record_measure(family, label, elapsed, failed):
    if len(_metrics) < 128 or (family, label) in _metrics:
        counts = _metrics.setdefault((family, label), [0, 0, [0] * 10])
        counts[0] += 1
        counts[1] += failed
        counts[2][bisect.bisect_left(BUCKETS, elapsed)] += 1


def flush_metrics():
    for (family, label), (count, errors, bins) in list(_metrics.items()):
        del _metrics[family, label]
        emit("performance", "INFO", "backend.metrics", f"{family}.metric",
             route=label, command=label, count=count, errors=errors, bins=bins)


def process_sample():
    rss = None
    if os.name == "nt":
        from ctypes import Structure, WinDLL, byref, c_size_t, sizeof, wintypes

        class MemoryCounters(Structure):
            _fields_ = [("size", wintypes.DWORD), ("faults", wintypes.DWORD)] + [
                (name, c_size_t) for name in ("peak_working", "working", "peak_paged", "paged",
                                              "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile")]

        kernel = WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        psapi = WinDLL("psapi", use_last_error=True)
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD]
        data = MemoryCounters()
        data.size = sizeof(data)
        if psapi.GetProcessMemoryInfo(kernel.GetCurrentProcess(), byref(data), data.size):
            rss = data.working
    else:
        with suppress(OSError, ValueError, IndexError):
            with open("/proc/self/statm", encoding="ascii") as file:
                rss = int(file.readline().split()[1]) * os.sysconf("SC_PAGE_SIZE")
    return {"cpu_ms": (time.process_time() - _process_cpu) * 1000, "rss_bytes": rss,
            "duration_ms": (time.time() - _started) * 1000, "pid": os.getpid()}


async def backend_heartbeat(probe, interval=15, billing_health=None):
    tick = 0
    while True:
        await asyncio.sleep(interval)
        with suppress(Exception):
            await probe()
        with suppress(Exception):
            emit("performance", "INFO", "backend.process", "process.sample", **process_sample())
        tick += 1
        if tick % 4 == 0:
            flush_metrics()
            if billing_health is not None:
                with suppress(Exception):
                    await billing_health()


class RequestMonitoring:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope["path"].startswith("/api/") or not enabled():
            return await self.app(scope, receive, send)
        request_id = uuid.uuid4().hex
        operation_id = correlation(Headers(scope=scope).get("x-shop-operation-id"))
        scope.setdefault("state", {})["monitor_request_id"] = request_id
        scope["state"]["monitor_operation_id"] = operation_id
        request_token = REQUEST_ID.set(request_id)
        operation_token = OPERATION_ID.set(operation_id)
        started = time.perf_counter()
        status = 500

        async def send_with_id(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_with_id)
        finally:
            try:
                elapsed = (time.perf_counter() - started) * 1000
                route = getattr(scope.get("route"), "path", "/api/unmatched")
                # Included routers can expose a template relative to their /api prefix.
                if not route.startswith("/api/"):
                    route = "/api" + route
                group = route.split("/", 3)[2]
                if route != "/api/health":
                    record_measure("api", route, elapsed, status >= 500)
                    method = scope["method"]
                    if debug_enabled("backend.api"):
                        emit("backend", "DEBUG", "backend.api", "api.request_detail", route=route,
                             status=status, method=method, duration_ms=elapsed)
                    ordinary_quote = route == "/api/v2/invoice-quotes" and status < 400 and elapsed < 300
                    if not ordinary_quote and (status >= 400 or method in ("PATCH", "POST", "PUT", "DELETE") or elapsed >= 300 or operation_id):
                        emit(_category(group), "WARNING" if status >= 400 else "INFO", "backend.api",
                             "api.request", route=route, status=status, method=method, duration_ms=elapsed)
            except Exception:
                pass
            finally:
                REQUEST_ID.reset(request_token)
                OPERATION_ID.reset(operation_token)


def observe(category, name, *, metrics_only_success=False):
    """Capture operation completion after the service or transaction returns."""
    def decorate(function):
        module = function.__module__

        @wraps(function)
        async def observed(*args, **kwargs):
            started = time.perf_counter()
            if debug_enabled(module):
                emit(category, "DEBUG", module, f"{name}.begin")
            try:
                result = await function(*args, **kwargs)
            except Exception as problem:
                status = getattr(problem, "status_code", None)
                level = "WARNING" if isinstance(status, int) and 400 <= status < 500 else "ERROR"
                emit(category, level, module, name, error=problem, outcome="failed",
                     duration_ms=(time.perf_counter() - started) * 1000)
                raise
            elapsed = (time.perf_counter() - started) * 1000
            if metrics_only_success:
                if enabled():
                    record_measure("api", name, elapsed, False)
            else:
                emit(category, "INFO", module, name, outcome="completed", duration_ms=elapsed)
            return result
        return observed
    return decorate
