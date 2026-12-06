"""Own one monitor process and report failures without the monitor index."""
import ctypes
import http.client
import json
import os
import secrets
import socket
import subprocess
import sys
import time
from collections import deque
from ctypes import wintypes

from .config import atomic_json, port
from .events import LocalLock, emit
from .runtime import file_state

BACKOFF = (2, 5, 15, 30, 60)


class WindowsJob:
    def __init__(self):
        self.kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        self.kernel.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        self.kernel.CreateJobObjectW.restype = wintypes.HANDLE
        self.kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
        self.kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        self.kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        self.kernel.OpenProcess.restype = wintypes.HANDLE
        self.kernel.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
        self.kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        self.handle = self.kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

        class Basic(ctypes.Structure):
            _fields_ = [
                ("process_time", ctypes.c_longlong), ("job_time", ctypes.c_longlong), ("flags", wintypes.DWORD),
                ("min_working", ctypes.c_size_t), ("max_working", ctypes.c_size_t), ("process_limit", wintypes.DWORD),
                ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD), ("scheduling", wintypes.DWORD),
            ]

        class Limits(ctypes.Structure):
            _fields_ = [("basic", Basic), ("io", ctypes.c_ulonglong * 6), ("limits", ctypes.c_size_t * 4)]

        limits = Limits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self.kernel.SetInformationJobObject(self.handle, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            self.close()
            raise ctypes.WinError(ctypes.get_last_error())

    def assign(self, process):
        if not self.kernel.AssignProcessToJobObject(self.handle, wintypes.HANDLE(int(process._handle))):
            raise ctypes.WinError(ctypes.get_last_error())

    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle)
            self.handle = None

    def contains(self, pid):
        process = self.kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not process:
            return False
        try:
            found = wintypes.BOOL()
            return bool(self.kernel.IsProcessInJob(process, self.handle, ctypes.byref(found)) and found.value)
        finally:
            self.kernel.CloseHandle(process)


def windows_event(name):
    if os.name != "nt":
        return
    api = ctypes.WinDLL("advapi32", use_last_error=True)
    api.RegisterEventSourceW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    api.RegisterEventSourceW.restype = wintypes.HANDLE
    api.ReportEventW.argtypes = [wintypes.HANDLE, wintypes.WORD, wintypes.WORD, wintypes.DWORD,
                                wintypes.LPVOID, wintypes.WORD, wintypes.DWORD,
                                ctypes.POINTER(wintypes.LPCWSTR), wintypes.LPVOID]
    api.DeregisterEventSource.argtypes = [wintypes.HANDLE]
    handle = api.RegisterEventSourceW(None, "ShopManagerMonitor")
    if handle:
        try:
            values = (wintypes.LPCWSTR * 1)(name)
            api.ReportEventW(handle, 1, 0, 1001, None, 1, 0, values, None)
        finally:
            api.DeregisterEventSource(handle)


class Supervisor:
    def __init__(self, root):
        self.root = root
        self.state = root / "state"
        self.child = None
        self.job = None
        self.token = secrets.token_urlsafe(32)
        self.failures = deque(maxlen=5)
        self.attempts = 0
        self.started = 0.0
        self.ready_at = None
        self.misses = 0
        self.next_start = 0.0
        self.status = "starting"
        self.command_id = None
        self.supervisor_id = secrets.token_hex(16)
        self.created_at = time.time()
        self.worker_pid = None

    def event(self, level, name, **details):
        emit("crash" if level == "CRITICAL" else "application", level, __name__, name,
             role="supervisor", component="monitor", **details)
        if level == "CRITICAL":
            print(f"Shop Manager monitoring: {name}", file=sys.stderr)
            try:
                windows_event(name)
            except (OSError, ValueError):
                pass

    def launch(self):
        if os.name == "nt":
            self.job = WindowsJob()
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
                if os.name == "nt":
                    probe.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                probe.bind(("127.0.0.1", port()))
        except OSError:
            if self.job:
                self.job.close()
                self.job = None
            self.failure("port_conflict", hold=True)
            return
        env = {**os.environ, "SHOP_MONITOR_INTERNAL_TOKEN": self.token}
        try:
            self.child = subprocess.Popen([sys.executable, "-m", "backend.monitoring", "serve", "--supervised"],
                                          env=env, stdin=subprocess.PIPE,
                                          creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            if self.job:
                self.job.assign(self.child)
            self.child.stdin.write(b"start\n")
            self.child.stdin.close()
        except OSError:
            self.stop()
            self.failure("launch_failed")
            return
        self.started = time.monotonic()
        self.status = "starting"
        self.ready_at = None
        self.misses = 0
        self.event("INFO", "monitor.launch", pid=self.child.pid, port=port())

    def probe(self):
        connection = http.client.HTTPConnection("127.0.0.1", port(), timeout=0.7)
        try:
            connection.request("GET", "/monitor/internal/live", headers={"Authorization": f"Bearer {self.token}"})
            response = connection.getresponse()
            result = json.loads(response.read(1024))
            pid = result.get("pid")
            if response.status == 200 and type(pid) is int and result.get("index_worker") is True and (
                    pid == self.child.pid or (self.job and self.job.contains(pid))):
                self.worker_pid = pid
                return True
            return False
        except (OSError, ValueError, http.client.HTTPException, AttributeError):
            return False
        finally:
            connection.close()

    def stop(self):
        child, self.child = self.child, None
        try:
            if child and child.poll() is None:
                try:
                    atomic_json(self.state / "child-stop.json", {"pid": self.worker_pid or child.pid, "at": time.time()})
                    child.wait(timeout=15)
                except (OSError, subprocess.TimeoutExpired):
                    child.kill()
                    child.wait(timeout=3)
        finally:
            if self.job:
                self.job.close()
                self.job = None
        self.ready_at = None
        self.worker_pid = None

    def failure(self, reason, *, code=None, hold=False):
        now = time.monotonic()
        self.failures.append(now)
        self.attempts += 1
        delay = BACKOFF[min(len(BACKOFF), self.attempts) - 1]
        if hold or (len(self.failures) >= 5 and self.failures[-1] - self.failures[0] < 600):
            delay = 300
        delay += secrets.randbelow(700) / 1000
        self.next_start = now + delay
        self.status = "backoff"
        self.event("CRITICAL", "monitor.supervisor_failure", reason=reason, delay_ms=delay * 1000, exit_code=code)

    def tick(self):
        control = file_state(self.state / "supervision-control.json")
        now = time.monotonic()
        if control.get("maintenance_until", 0) > time.time():
            if self.status != "maintenance":
                self.stop()
                self.status = "maintenance"
                self.event("INFO", "monitor.maintenance", planned=True)
            return
        if control.get("restart") and control["restart"] != self.command_id:
            self.command_id = control["restart"]
            if self.child:
                self.stop()
                self.next_start = now
                self.event("INFO", "monitor.restart_requested", planned=True)
        if not self.child:
            if now >= self.next_start:
                self.launch()
            return
        code = self.child.poll()
        if code is not None:
            self.stop()
            self.failure("unexpected_exit", code=code)
        elif self.probe():
            self.misses = 0
            if self.ready_at is None:
                self.event("INFO", "monitor.supervisor_ready", pid=self.worker_pid)
                self.ready_at = now
            if now - self.ready_at >= 600:
                self.attempts = 0
                self.failures.clear()
            self.status = "running"
        elif self.ready_at is None and now - self.started < 30:
            return
        else:
            self.misses += 1
            if self.misses >= 3 or self.ready_at is None:
                self.stop()
                self.failure("liveness_timeout")

    def run(self):
        self.state.mkdir(parents=True, exist_ok=True)
        lease = LocalLock(self.state / "supervision.lock")
        try:
            while True:
                self.tick()
                atomic_json(self.state / "supervisor.json", {
                    "at": time.time(), "started": self.created_at, "id": self.supervisor_id,
                    "pid": os.getpid(), "executable": sys._base_executable, "child": self.worker_pid,
                    "status": self.status, "attempts": self.attempts,
                })
                time.sleep(5)
        except KeyboardInterrupt:
            return
        finally:
            self.stop()
            lease.close()
