"""Backend entry point that captures import and process failures."""
import argparse
import importlib
import os
import signal
import subprocess
import sys
from contextlib import ExitStack, suppress

import uvicorn

from backend.config.settings import get_settings

from .app_lifecycle import ApplicationMonitor
from .config import REPOSITORY, port
from .events import emit, flush_existing, install_safe_logging

MODULE = "backend.monitoring.backend_start"

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--frontend", action="store_true", help="Also serve the local ShopManager frontend")
    parser.add_argument("--frontend-port", type=int, default=5173)
    arguments = parser.parse_args()
    install_safe_logging()
    emit("application", "INFO", MODULE, "backend.launch", pid=os.getpid(), port=arguments.port)
    monitor = ApplicationMonitor()
    frontend = None
    clean_shutdown = False
    # Uvicorn restores and replays the shutdown signal after its lifespan exits.
    # Give SIGTERM and Windows Ctrl+Break the same cleanup path as Ctrl+C.
    stop_signals = [signal.SIGTERM]
    if os.name == "nt":
        stop_signals.append(signal.SIGBREAK)
    original = {sig: signal.signal(sig, signal.default_int_handler) for sig in stop_signals}
    try:
        monitor.start(arguments.port, arguments.frontend_port if arguments.frontend else None)
        application = importlib.import_module("backend.main").app
        production_frontend = arguments.frontend and get_settings().ENVIRONMENT == "production"
        if arguments.frontend:
            try:
                monitor_port = port()
            except ValueError:
                monitor_port = 8765
            if production_frontend:
                from .production_frontend import install_frontend

                install_frontend(application, monitor_port)
        if arguments.frontend and not production_frontend:
            try:
                frontend = subprocess.Popen(
                    ["node", str(REPOSITORY / "node_modules" / "vite" / "bin" / "vite.js"),
                     "--host", "127.0.0.1", "--port", str(arguments.frontend_port), "--strictPort"],
                    cwd=REPOSITORY,
                    env={**os.environ, "SHOP_BACKEND_DEV_TARGET": f"http://127.0.0.1:{arguments.port}",
                         "SHOP_MONITOR_DEV_TARGET": os.getenv("SHOP_MONITOR_DEV_TARGET", f"http://127.0.0.1:{monitor_port}")},
                )
            except OSError as problem:
                emit("frontend", "ERROR", MODULE, "frontend.launch_failed", error=problem, outcome="failed")
                print("Could not start the local frontend. See the monitor startup history.", file=sys.stderr)
        server = uvicorn.Server(uvicorn.Config(application, host=arguments.host, port=arguments.port,
                                               log_config=None, access_log=False))
        if production_frontend and arguments.frontend_port != arguments.port:
            # Keep the normal browser URL and API listener on the same server.
            with ExitStack() as sockets:
                backend_socket = sockets.enter_context(server.config.bind_socket())
                browser_socket = sockets.enter_context(
                    uvicorn.Config(application, host="127.0.0.1", port=arguments.frontend_port,
                                   log_config=None, access_log=False).bind_socket()
                )
                server.run(sockets=[backend_socket, browser_socket])
        else:
            server.run()
        if server.started and server.should_exit:
            clean_shutdown = True
            return 0
        emit("crash", "CRITICAL", MODULE, "backend.start_failed", outcome="failed")
    except KeyboardInterrupt:
        clean_shutdown = True
        return 0
    except (Exception, SystemExit) as problem:
        emit("crash", "CRITICAL", MODULE, "backend.start_failed", error=problem, outcome="failed")
        if isinstance(problem, FileNotFoundError):
            print(str(problem), file=sys.stderr)
        else:
            print("Shop Manager backend did not start. See the monitor startup history.", file=sys.stderr)
    finally:
        if frontend and frontend.poll() is None:
            with suppress(OSError, subprocess.TimeoutExpired):
                frontend.terminate()
                frontend.wait(timeout=3)
        flush_existing()
        if clean_shutdown:
            monitor.stop()
        for sig, handler in original.items():
            signal.signal(sig, handler)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
