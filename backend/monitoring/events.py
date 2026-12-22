"""Bounded, fail-open event capture. Durable events contain no arbitrary messages."""
import atexit
import contextvars
import gzip
import json
import logging
import math
import os
import queue
import re
import shutil
import sys
import threading
import time
import traceback
import uuid
from collections import Counter
from pathlib import Path

from .config import MIB, atomic_json, home, raw_limits, settings

REQUEST_ID = contextvars.ContextVar("monitor_request_id", default=None)
OPERATION_ID = contextvars.ContextVar("monitor_operation_id", default=None)
LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
HEALTH_EVENTS = frozenset((
    "backend.ready", "backend.stop", "database.probe", "frontend.heartbeat", "frontend.network",
    "monitor.canary", "shop.observation", "process.sample", "monitor.sample", "api.metric", "database.metric",
    "component.failed", "component.recovered", "backup.generate", "backup.restore", "migration.import",
    "billing.checkout_health",
))
LANES = {"DEBUG": "debug", "INFO": "routine", "WARNING": "routine", "ERROR": "error", "CRITICAL": "critical"}
CATEGORIES = frozenset(("application", "backend", "database", "frontend", "hardware", "security",
                        "network", "performance", "business", "crash", "diagnostics"))
IDENTIFIER = re.compile(r"^[a-zA-Z][a-zA-Z0-9_.-]{0,99}$")
CORRELATION = re.compile(r"^[a-f0-9]{32}$")
ROUTE = re.compile(r"^/[a-z0-9_/{}/-]{0,100}$")
WORDS = {"stage", "outcome", "reason", "method", "component", "version", "mode", "kind", "command",
         "collection", "format", "level", "target_module"}
NUMBERS = {"duration_ms", "cpu_ms", "rss_bytes", "status", "count", "errors", "retry", "delay_ms",
           "slot", "available_bytes", "dropped", "queued", "ingest_ms", "write_ms", "port", "exit_code",
           "expires", "rows", "pid", "cutoff", "bytes", "oldest_seconds"}
FLAGS = {"replica", "transaction_ready", "online", "planned"}
_sinks = {}
_initialization = threading.Lock()


def identifier(value, default="unknown"):
    return value if isinstance(value, str) and IDENTIFIER.fullmatch(value) else default


def correlation(value):
    return value if isinstance(value, str) and CORRELATION.fullmatch(value) else None


def safe_details(values):
    result = {}
    for key, value in values.items():
        if key in {"actor_id", "version_id"} and isinstance(value, str) and re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", value
        ):
            result[key] = value
        elif key == "version" and isinstance(value, str) and re.fullmatch(r"[0-9][a-zA-Z0-9.+-]{0,31}", value):
            result[key] = value
        elif key in WORDS and identifier(value, None):
            result[key] = value
        elif key in NUMBERS and type(value) in (int, float) and abs(value) < 10**16 and math.isfinite(value):
            result[key] = round(value, 3)
        elif key in FLAGS and isinstance(value, bool):
            result[key] = value
        elif key == "route" and isinstance(value, str) and ROUTE.fullmatch(value):
            result[key] = value
        elif key == "bins" and isinstance(value, (list, tuple)) and len(value) == 10:
            if all(type(item) is int and 0 <= item <= 10**9 for item in value):
                result[key] = list(value)
    return result


def describe_error(error):
    if error is None:
        return None
    frames = []
    for frame, line in traceback.walk_tb(error.__traceback__):
        module = frame.f_globals.get("__name__", "")
        if isinstance(module, str) and module.startswith("backend."):
            frames.append([identifier(module), identifier(frame.f_code.co_name), line])
    return {"type": identifier(type(error).__name__), "frames": frames[-12:]}


class LocalLock:
    """A byte lock released by the OS on process loss."""

    def __init__(self, path):
        self.handle = path.open("a+b")
        try:
            if self.handle.tell() == 0:
                self.handle.write(b"0")
                self.handle.flush()
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.handle.close()
            raise

    def close(self):
        self.handle.close()


class EventSink:
    def __init__(self, root, role, *, free_floor=1024 * MIB, segment_bytes=8 * MIB):
        self.root = root
        self.role = role
        self.boot = uuid.uuid4().hex
        self.free_floor = free_floor
        self.segment_bytes = segment_bytes
        self.normal = queue.Queue(maxsize=1024)
        self.priority = queue.Queue(maxsize=128)
        self.overflow = ({}, {})
        self.overflow_lock = threading.Lock()
        self.wake = threading.Event()
        self.halt = threading.Event()
        self.counters = Counter()
        self.open_files = {}
        self.repeats = {}
        self.last_write = None
        self.last_fallback = 0.0
        self.emergency = None
        self.ready = False
        self.threshold = LEVELS.get(os.getenv("SHOP_LOG_LEVEL", "INFO").upper(), 20)
        self.debug = {}
        self.worker = threading.Thread(target=self._run, name=f"{role}-events", daemon=True)
        self.worker.start()

    def allows_debug(self, module):
        return self.threshold <= 10 or self.debug.get(module, 0) > time.time()

    def emit(self, category, level, module, name, *, error=None, request=None, operation=None, **details):
        if level != "DEBUG" or self.allows_debug(module):
            if (LEVELS.get(level, 0) < self.threshold and level != "DEBUG"
                    and name not in HEALTH_EVENTS and category != "security"):
                return
            event = {
                "schema": 1, "id": uuid.uuid4().hex, "at": time.time(), "level": level,
                "category": category if category in CATEGORIES else "application",
                "module": identifier(module), "event": identifier(name), "producer": self.role,
                "boot": self.boot, "request": correlation(request or REQUEST_ID.get()),
                "operation": correlation(operation or OPERATION_ID.get()), "details": safe_details(details),
            }
            if error is not None:
                event["error"] = describe_error(error)
            target = self.priority if level in ("ERROR", "CRITICAL") else self.normal
            try:
                target.put_nowait(event)
                if level == "CRITICAL":
                    self.wake.set()
            except queue.Full:
                if level == "ERROR":
                    self._reserve_error(event)
                    return
                if level == "CRITICAL":
                    evicted = None
                    with target.mutex:
                        for pending in target.queue:
                            if pending["level"] == "ERROR":
                                target.queue.remove(pending)
                                target.queue.append(event)
                                evicted = pending
                                break
                    if evicted is not None:
                        self._reserve_error(evicted)
                        self.wake.set()
                        return
                    self.emergency = event
                    self.wake.set()
                self.counters[f"drop_{level.lower()}"] += 1

    @staticmethod
    def _fingerprint(event):
        details = event["details"]
        fault = event.get("error", {})
        return (event["level"], event["category"], event["module"], event["event"], fault.get("type"),
                tuple(tuple(frame) for frame in fault.get("frames", ())[-2:]),
                *(details.get(key) for key in ("stage", "reason", "command", "route", "status")))

    def _reserve_error(self, event):
        # Hold competing failures separately from a noisy repeated signature.
        # Correlated and security evidence have their own bounded allocation.
        bucket = int(bool(event["request"] or event["operation"] or event["category"] == "security"))
        key = self._fingerprint(event)
        with self.overflow_lock:
            pending = self.overflow[bucket]
            record = pending.get(key)
            if record:
                record[1] = event
                record[2] += 1
                self.counters["coalesced_overflow"] += 1
            elif len(pending) < 64:
                pending[key] = [event, None, 0]
                self.counters["reserved_error"] += 1
            else:
                self.counters["drop_error"] += 1
        self.wake.set()

    def _drain_overflow(self):
        with self.overflow_lock:
            batches, self.overflow = self.overflow, ({}, {})
        for bucket in reversed(batches):
            for first, last, repeated in bucket.values():
                self._persist(first)
                if last:
                    last["details"] = {**last["details"], "count": repeated, "outcome": "repeated"}
                    self._persist(last)

    def _fallback(self, event):
        self.counters["fallback"] += 1
        now = time.monotonic()
        if now - self.last_fallback > 5:
            self.last_fallback = now
            try:
                print(f"Monitor fallback {self.role} {event['level']} {event['event']}", file=sys.stderr)
            except (OSError, ValueError):
                pass

    def snapshot(self):
        return {"ready": self.ready, "last_write": self.last_write, "queued": self.normal.qsize() + self.priority.qsize(),
                "counts": dict(self.counters)}

    def close(self, timeout=10):
        self.halt.set()
        self.wake.set()
        self.worker.join(timeout)

    def _sweep(self, folder, incoming=0, now=None):
        now = now or time.time()
        lane = folder.name
        size, days = self.limits[lane]
        share = {"backend": 50, "monitor": 40, "supervisor": 10}[self.role]
        budget = size * share // 100
        files = []
        occupied = 0
        active_paths = {entry[0] for entry in self.open_files.values()}
        for path in folder.iterdir():
            if not path.is_file() or path.is_symlink():
                continue
            stat = path.stat()
            occupied += stat.st_size
            if path not in active_paths and (path.name.endswith(".jsonl") or path.name.endswith(".jsonl.gz")):
                files.append((stat.st_mtime, stat.st_size, path))
        for modified, used, path in sorted(files):
            if modified >= now - days * 86400 and occupied + incoming <= budget:
                break
            path.unlink(missing_ok=True)
            occupied -= used
            self.counters[f"expired_{lane}"] += 1
        return budget, occupied

    def _write(self, event):
        lane = LANES[event["level"]]
        folder = self.root / "logs" / self.role / lane
        encoded = (json.dumps(event, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")
        day = time.strftime("%Y%m%d", time.gmtime(event["at"]))
        entry = self.open_files.get(lane)
        if entry and (entry[2] != day or entry[3] + len(encoded) > entry[4]):
            self._seal(lane)
            entry = None
        if not entry:
            budget, occupied = self._sweep(folder, len(encoded))
            limit = min(self.segment_bytes, budget // 2)
            if occupied + limit > budget:
                budget, occupied = self._sweep(folder, limit)
            limit = min(limit, budget - occupied)
            if limit < len(encoded) or shutil.disk_usage(folder).free < self.free_floor + limit:
                raise OSError("Storage budget")
            path = folder / f"{day}-{time.time_ns():020d}-{self.boot}.open"
            entry = [path, path.open("xb", buffering=16384), day, 0, limit]
            self.open_files[lane] = entry
        entry[1].write(encoded)
        entry[3] += len(encoded)
        if lane == "critical":
            entry[1].flush()
            os.fsync(entry[1].fileno())
        self.counters["written"] += 1
        self.last_write = event["at"]

    def _seal(self, lane):
        path, handle, *_ = self.open_files.pop(lane)
        handle.close()
        path.replace(path.with_suffix(".jsonl"))

    def _persist(self, event):
        try:
            self._write(event)
        except OSError:
            self.counters["write_errors"] += 1
            self.counters[f"drop_{event['level'].lower()}"] += 1
            if event["level"] in ("CRITICAL", "ERROR"):
                self._fallback(event)

    def _write_or_coalesce(self, event):
        level = event["level"]
        # Successful per-command debug samples can repeat across ordinary request IDs.
        # Explicit operation traces and security events keep their individual observations.
        debug_sample = level == "DEBUG" and (not event["details"] or event["event"] in (
            "database.command_detail", "api.request_detail"))
        if event["operation"] or event["category"] == "security" or (
                not debug_sample and (event["request"] or level not in ("WARNING", "ERROR"))):
            self._persist(event)
            return
        key = self._fingerprint(event)
        if key in self.repeats:
            count, _ = self.repeats[key]
            self.repeats[key] = (count + 1, event)
            self.counters["coalesced"] += 1
            return
        if len(self.repeats) < 128:
            self.repeats[key] = (0, None)
        self._persist(event)

    def _flush_repeats(self):
        for count, last in self.repeats.values():
            if last:
                last["details"] = {**last["details"], "count": count, "outcome": "repeated"}
                self._persist(last)
        self.repeats.clear()

    def _run(self):
        lease = None
        try:
            state = self.root / ("backend-state" if self.role == "backend" else "state")
            state.mkdir(parents=True, exist_ok=True)
            lease = LocalLock(state / f"{self.role}.lock")
            self.limits = raw_limits(self.root)
            for lane in LANES.values():
                folder = self.root / "logs" / self.role / lane
                folder.mkdir(parents=True, exist_ok=True)
                for remaining in folder.glob("*.open"):
                    remaining.replace(remaining.with_suffix(".jsonl"))
            self.ready = True
            next_housekeeping = 0
            while not self.halt.is_set() or not (self.normal.empty() and self.priority.empty()):
                self.wake.wait(0.25)
                self.wake.clear()
                if self.emergency:
                    event, self.emergency = self.emergency, None
                    self._fallback(event)
                for pending in (self.priority, self.normal):
                    for _ in range(128):
                        try:
                            event = pending.get_nowait()
                        except queue.Empty:
                            break
                        self._write_or_coalesce(event)
                self._drain_overflow()
                for entry in self.open_files.values():
                    entry[1].flush()
                if not (self.normal.empty() and self.priority.empty()):
                    self.wake.set()
                if time.monotonic() >= next_housekeeping:
                    next_housekeeping = time.monotonic() + 5
                    self._flush_repeats()
                    self._housekeeping()
        except OSError:
            self.counters["write_errors"] += 1
            self._fallback({"level": "CRITICAL", "event": "writer.unavailable"})
        finally:
            self.ready = False
            if lease:
                self._drain_overflow()
                self._flush_repeats()
                for lane in list(self.open_files):
                    try:
                        self._seal(lane)
                    except OSError:
                        pass
                lease.close()

    def _housekeeping(self):
        try:
            config = settings(self.root)
            self.limits = raw_limits(self.root)
            override = config.get("debug", {})
            self.debug = override if isinstance(override, dict) and all(
                identifier(k, None) and type(v) in (int, float) for k, v in override.items()) else {}
            for lane in self.limits:
                entry = self.open_files.get(lane)
                day = time.strftime("%Y%m%d", time.gmtime())
                if entry and entry[2] != day:
                    self._seal(lane)
                folder = self.root / "logs" / self.role / lane
                for pending in folder.glob("*.open"):
                    if entry is None or pending != entry[0]:
                        try:
                            pending.replace(pending.with_suffix(".jsonl"))
                        except OSError:
                            continue
                self._sweep(folder)
            if shutil.disk_usage(self.root).free > self.free_floor:
                state = self.root / ("backend-state" if self.role == "backend" else "state")
                atomic_json(state / f"{self.role}-writer.json", {**self.snapshot(), "at": time.time()})
        except OSError:
            self.counters["housekeeping_errors"] += 1


def sink(role="backend"):
    existing = _sinks.get(role)
    if existing:
        return existing
    with _initialization:
        if role not in _sinks:
            _sinks[role] = EventSink(home(), role)
            atexit.register(_sinks[role].close)
        return _sinks[role]


def enabled():
    return os.getenv("SHOP_MONITOR_DISABLED") != "1" and ("PYTEST_CURRENT_TEST" not in os.environ or
                                                          "SHOP_MONITOR_HOME" in os.environ)


def debug_enabled(module):
    writer = _sinks.get("backend")
    return bool(writer and writer.allows_debug(module))


def flush_existing():
    if writer := _sinks.get("backend"):
        writer.close()


def emit(category, level, module, name, *, role="backend", **kwargs):
    if enabled():
        try:
            sink(role).emit(category, level, module, name, **kwargs)
        except Exception:
            # No logging exception may change an application result.
            pass


class SafeLogHandler(logging.Handler):
    def emit(self, record):
        if record.name in ("uvicorn.access",) or record.levelno < logging.WARNING:
            return
        level = "CRITICAL" if record.levelno >= 50 else "ERROR" if record.levelno >= 40 else "WARNING"
        emit("backend", level, record.name, "logger.notice",
             error=record.exc_info[1] if record.exc_info else None)


def install_safe_logging():
    for name in ("backend", "uvicorn", "uvicorn.error", "uvicorn.access", "pymongo"):
        logger = logging.getLogger(name)
        logger.handlers[:] = [SafeLogHandler()]
        logger.propagate = False
