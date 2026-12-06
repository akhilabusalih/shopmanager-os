"""Start one independent dashboard alongside the normal application entry point."""
import os
import secrets
import subprocess
import sys

from .config import REPOSITORY, atomic_json, home, port
from .events import LocalLock, emit, enabled


class ApplicationMonitor:
    def __init__(self):
        self.root = home()
        self.child = None
        self.token = secrets.token_hex(16)

    def start(self, backend_port, frontend_port=None):
        if not enabled() or os.getenv("SHOP_MONITOR_EXTERNAL") == "1":
            return
        try:
            port()
        except ValueError as problem:
            emit("diagnostics", "ERROR", __name__, "monitor.launch_failed", error=problem, reason="invalid_port")
            return
        # The child holds this same cross-platform lock for its lifetime. The
        # probe avoids spawning an unnecessary duplicate on subsequent launches.
        try:
            state = self.root / "state"
            state.mkdir(parents=True, exist_ok=True)
        except OSError as problem:
            emit("diagnostics", "ERROR", __name__, "monitor.launch_failed", error=problem, reason="storage")
            return
        try:
            LocalLock(state / "monitor-service.lock").close()
        except OSError:
            return
        try:
            environment = {**os.environ, "SHOP_MONITOR_HOME": str(self.root),
                           "SHOP_MONITOR_BACKEND_PORT": str(backend_port),
                           "SHOP_MONITOR_APPLICATION_OWNER": self.token}
            if frontend_port is not None:
                environment["SHOP_MONITOR_LOCAL_ORIGIN_PORT"] = str(frontend_port)
            if os.name == "nt":
                process_options = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS}
            else:
                process_options = {"start_new_session": True}
            self.child = subprocess.Popen([sys.executable, "-m", "backend.monitoring", "serve"],
                                          cwd=REPOSITORY, env=environment, stdin=subprocess.DEVNULL,
                                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **process_options)
        except OSError as problem:
            emit("diagnostics", "ERROR", __name__, "monitor.launch_failed", error=problem)

    def stop(self):
        if self.child is None or self.child.poll() is not None:
            return
        try:
            # Only the monitor started by this launcher recognizes this token.
            # This also works when the Windows virtualenv shim has a different PID.
            atomic_json(self.root / "state" / f"application-stop-{self.token}.json", {"owner": self.token})
            self.child.wait(timeout=15)
        except (OSError, subprocess.TimeoutExpired) as problem:
            emit("diagnostics", "WARNING", __name__, "monitor.shutdown_unconfirmed", error=problem)
