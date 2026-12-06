import http.client
import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time

from .config import MIB, number, settings
from .events import correlation, emit, sink
from .instrumentation import process_sample
from .store import Store


def file_state(path):
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.loads(handle.read(8192))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


class WindowsProcessEvidence:
    def __init__(self, pid, observed_at):
        from ctypes import WinDLL, byref, wintypes

        self.kernel = WinDLL("kernel32", use_last_error=True)
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [wintypes.LPFILETIME] * 4
        self.kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, wintypes.LPDWORD]
        self.handle = self.kernel.OpenProcess(0x1000, False, pid)
        if self.handle:
            creation, exit_time, sys_time, user_time = (wintypes.FILETIME() for _ in range(4))
            if self.kernel.GetProcessTimes(self.handle, byref(creation), byref(exit_time),
                                           byref(sys_time), byref(user_time)):
                started = ((creation.dwHighDateTime << 32) + creation.dwLowDateTime) / 10**7 - 11644473600
                if started <= observed_at:
                    return
            self.close()

    def exit_code(self):
        from ctypes import byref, wintypes

        code = wintypes.DWORD()
        if self.handle and self.kernel.GetExitCodeProcess(self.handle, byref(code)) and code.value != 259:
            return code.value
        return None

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None


class Monitor:
    def __init__(self, root):
        self.root = root
        self.store = None
        self.halt = threading.Event()
        self.thread = None
        self.live = None
        self.free = None
        self.index_errors = 0
        self.index_error = False
        self.observed = {}
        self.prior = {}
        self.from_boot = None
        self.witness = None
        self.start = time.monotonic()
        self.next_device_check = 0.0
        self.telemetry = {"accepted": 0, "rejected_requests": 0}

    def start_worker(self):
        self.thread = threading.Thread(target=self._run, daemon=True, name="monitor-index")
        self.thread.start()

    def stop_worker(self):
        self.halt.set()
        if self.thread:
            self.thread.join(8)

    def _event(self, category, level, name, **details):
        emit(category, level, __name__, name, role="monitor", **details)

    def _run(self):
        poll = prune = maintenance = 0
        while not self.halt.is_set():
            now = time.monotonic()
            self.live = time.time()
            try:
                if self.store is None:
                    self.store = Store(self.root)
                    if self.store.recovery_ms is not None:
                        self._event("diagnostics", "WARNING", "index.recovered", duration_ms=self.store.recovery_ms)
                if now >= prune:
                    self.store.prune()
                    prune = now + 20
                self.store.ingest()
                self.index_error = False
            except (OSError, sqlite3.Error, ValueError) as problem:
                if not self.index_error:
                    self._event("diagnostics", "ERROR", "index.failed", error=problem)
                self.index_error = True
                self.index_errors += 1
                if isinstance(problem, sqlite3.DatabaseError) and getattr(problem, "sqlite_errorcode", None) in (
                        sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
                    if self.store:
                        self.store.close()
                    self.store = None
            if now >= poll:
                poll = now + 15
                try:
                    self._observe()
                except (OSError, sqlite3.Error, ValueError, TypeError) as problem:
                    self._event("diagnostics", "WARNING", "health.poll_failed", error=problem)
            if self.store and now >= maintenance and not self.index_error:
                maintenance = now + 60
                try:
                    if not self.store.checkpoint_at or time.time() - self.store.checkpoint_at >= 21600:
                        self.store.checkpoint()
                        self._event("diagnostics", "INFO", "history.checkpoint")
                    self.store.compress_one()
                except (OSError, sqlite3.Error, ValueError) as problem:
                    self._event("diagnostics", "ERROR", "history.maintenance_failed", error=problem)
            self.halt.wait(0.65 if not self.index_error else 2)
        if self.store:
            self.store.close()
        if self.witness:
            self.witness.close()

    @staticmethod
    def _backend():
        config_port = number(int(os.getenv("SHOP_MONITOR_BACKEND_PORT", "8000")), 8000, 1024, 65535)
        connection = http.client.HTTPConnection("127.0.0.1", config_port, timeout=0.5)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            data = json.loads(response.read(2048))
            if response.status == 200 and isinstance(data, dict) and data.get("status") == "ok":
                return "available", "api_health"
            return "unavailable", "http_health_failed"
        except (OSError, ValueError, http.client.HTTPException):
            return "unavailable", "http_probe_failed"
        finally:
            connection.close()

    def _latest(self, kind, age=45):
        if self.store:
            rows = self.store.query(kind=kind, limit=1)
            if rows and (age is None or time.time() - rows[0]["at"] <= age):
                return rows[0]
        return None

    def _component(self, name, value, source):
        previous = self.prior.get(name)
        consecutive = previous[1] + 1 if previous and previous[0] == value else 1
        self.prior[name] = value, consecutive
        old = self.observed.get(name, {})
        stable = old.get("confirmed")
        if value == "unknown":
            confirmed = None
        elif consecutive >= 2:
            confirmed = value
            if value == "unavailable" and stable != value:
                self._event("diagnostics", "WARNING", "component.failed", component=name, reason=source)
            if value == "available" and stable != value:
                self._event("diagnostics", "INFO", "component.recovered", component=name, reason=source)
        else:
            confirmed = stable if stable == value else None
        return {"status": value, "source": source, "confirmed": confirmed, "observed_at": time.time()}

    def _observe(self):
        api, api_source = self._backend()
        maintenance_until = settings(self.root).get("pos_maintenance_until", 0)
        planned = type(maintenance_until) in (int, float) and maintenance_until > time.time()
        probe = self._latest("database.probe")
        details = probe["details"] if probe else {}
        mongo = ("unknown" if not probe else "unavailable" if details.get("outcome") != "connected"
                 else "available" if details.get("transaction_ready", details.get("replica")) else "degraded")
        frontend = self._latest("frontend.heartbeat", age=65)
        network = self._latest("frontend.network", age=65)
        queue = self._latest("printer.status", age=90)
        worker = self._latest("backend.ready", age=None)
        if self.witness:
            code = self.witness.exit_code()
            if code is not None:
                last_stop = self._latest("backend.stop", age=None)
                if not last_stop or last_stop["boot"] != self.from_boot:
                    if planned:
                        self._event("application", "INFO", "backend.maintenance_exit", planned=True, exit_code=code)
                    else:
                        self._event("crash", "CRITICAL", "backend.unclean_exit", component="backend",
                                    reason="observed_process_exit", exit_code=code)
                self.witness.close()
                self.witness = None
        if worker and worker["boot"] != self.from_boot and api == "available":
            if self.witness:
                self.witness.close()
                self.witness = None
            if os.name == "nt" and type(worker["details"].get("pid")) is int:
                self.witness = WindowsProcessEvidence(worker["details"]["pid"], worker["at"])
            self.from_boot = worker["boot"]
        raw_shop = ("unavailable" if api == "unavailable" or mongo in ("unavailable", "degraded")
                    else "available" if api == mongo == "available" else "unknown")
        result = {
            "backend": self._component("backend", api, api_source),
            "database": self._component("database", mongo, "backend_database_probe" if probe else "no_fresh_probe"),
            "shop": self._component("shop", raw_shop, "api_and_database"),
            "frontend": {"status": "available" if frontend else "unknown", "source": "browser_heartbeat",
                         "observed_at": frontend["at"] if frontend else None},
            "network": {"status": ("online_hint" if network["details"].get("online") else "offline_hint")
                        if network else "unknown", "source": "browser_signal",
                        "observed_at": network["at"] if network else None},
            "printer": {"status": queue["details"].get("outcome", "unknown") if queue else "unknown",
                        "source": "os_spooler" if queue else "no_fresh_device_reading",
                        "observed_at": queue["at"] if queue else None},
            "scanner": {"status": "unconfigured", "source": "no_device_adapter", "observed_at": None},
            "cash_drawer": {"status": "unconfigured", "source": "no_device_adapter", "observed_at": None},
        }
        self.observed = result
        self.free = shutil.disk_usage(self.root).free
        self._event("diagnostics", "INFO", "shop.observation", slot=int(time.time() // 15) * 15,
                    outcome="maintenance" if planned else result["shop"]["confirmed"] or "unknown")
        self._event("performance", "INFO", "monitor.sample", **process_sample())
        self._event("diagnostics", "INFO", "monitor.canary")
        change_path = self.root / "state" / "credential-change.json"
        generation = correlation(file_state(change_path).get("generation"))
        if generation and self.store:
            if self.store.query(kind="monitor.credential_rotated", trace=generation, limit=1):
                change_path.unlink(missing_ok=True)
            else:
                self._event("security", "INFO", "monitor.credential_rotated", operation=generation)
        writer = sink("monitor")
        critical = writer.snapshot()["counts"].get("drop_critical", 0)
        if critical > getattr(self, "critical_drops", 0):
            self._event("diagnostics", "ERROR", "monitor.critical_loss", dropped=critical)
        self.critical_drops = critical
        if time.monotonic() >= self.next_device_check:
            self.next_device_check = time.monotonic() + 60
            self._printer()

    def _printer(self):
        name = os.getenv("SHOP_MONITOR_PRINTER", "")
        if os.name != "nt" or not 0 < len(name) <= 128:
            return
        command = ("$ErrorActionPreference='Stop'; "
                   "$printer=Get-Printer | Where-Object Name -EQ $env:SHOP_MONITOR_PRINTER | Select-Object -First 1; "
                   "if ($printer) { [string]$printer.PrinterStatus } else { 'Missing' }")
        try:
            powershell = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
            result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", command],
                                    capture_output=True, timeout=2, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
            status = result.stdout.strip().lower()
            outcome = ("unavailable" if status in (b"offline", b"missing", b"error")
                       else "queue_reported_normal" if status == b"normal" else "unknown")
        except (OSError, KeyError, subprocess.SubprocessError):
            outcome = "unknown"
        self._event("hardware", "WARNING" if outcome == "unavailable" else "INFO", "printer.status", outcome=outcome)

    def dashboard(self):
        store = self.store
        writer = sink("monitor").snapshot()
        backend_writer = file_state(self.root / "backend-state" / "backend-writer.json")
        supervisor = file_state(self.root / "state" / "supervisor.json")
        supervisor = {key: supervisor[key] for key in ("at", "pid", "child", "status", "attempts") if key in supervisor}
        canary = self._latest("monitor.canary", 45)
        storage = self.free is not None and self.free < 1024 * MIB
        checkpoint = store.checkpoint_at if store else None
        state = "degraded" if (not writer["ready"] or not canary or self.index_error or storage or
                               (checkpoint and time.time() - checkpoint > 8 * 3600) or
                               writer["counts"].get("drop_critical") or
                               (store and store.ingest_ms and store.ingest_ms > 15000)) else "healthy"
        observed = dict(self.observed)
        if store:
            ready = self._latest("backend.ready", age=None)
        else:
            ready = None
        for key, record in observed.items():
            stamp = record.get("observed_at")
            if stamp and time.time() - stamp > 90:
                observed[key] = {**record, "status": "unknown", "confirmed": None}
        recent = ([item for level in ("CRITICAL", "ERROR", "WARNING")
                   for item in store.query(level=level, limit=5)] if store else [])
        return {"components": observed, "backend_ready": ready, "recent": sorted(
            recent, key=lambda item: item["at"], reverse=True)[:10], "monitor": {
            "status": state, "uptime_seconds": round(time.monotonic() - self.start),
            "writer": writer, "backend_writer": backend_writer, "supervisor": supervisor,
            "disk_free": self.free, "index_errors": self.index_errors, "checkpoint_at": checkpoint,
            "invalid_events": store.invalid if store else None, "indexed_events": store.indexed if store else None,
            "last_indexed_at": store.last_indexed_at if store else None,
            "ingestion_ms": store.ingest_ms if store else None, "recovered_from": store.restored_at if store else None,
            "recovery_ms": store.recovery_ms if store else None,
            "checkpoint_segments_no_longer_present": store.missing if store else None,
            "browser_intake": dict(self.telemetry),
        }}
