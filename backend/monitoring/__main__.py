import argparse
import asyncio
import os
import secrets
import re
import sys
import time
from contextlib import suppress

import uvicorn
from dotenv import dotenv_values

from .access import provision
from .app import make_app
from .config import atomic_json, home, port
from .events import LocalLock, emit, sink
from .runtime import file_state

FILE_OPTIONS = ("SHOP_MONITOR_MONGO_URI", "SHOP_MONITOR_MONGO_DATABASE", "SHOP_MONITOR_ADVANCED",
                "SHOP_MONITOR_ORIGINS", "SHOP_MONITOR_PRINTER", "SHOP_MONITOR_TIMEZONE", "SHOP_LOG_LEVEL")
MODULE = "backend.monitoring.__main__"


async def serve(root, supervised):
    (root / "state").mkdir(parents=True, exist_ok=True)
    try:
        lease = LocalLock(root / "state" / "monitor-service.lock")
    except OSError:
        print("The monitoring service lock is held or unavailable.", file=sys.stderr)
        return 1
    started = time.time()
    owner = os.getenv("SHOP_MONITOR_APPLICATION_OWNER", "")
    owner_stop = root / "state" / f"application-stop-{owner}.json" if re.fullmatch("[0-9a-f]{32}", owner) else None
    owner_state = root / "state" / "application-monitor.json"
    app = make_app(root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port(), access_log=False,
                                           log_config=None, proxy_headers=False, limit_concurrency=32,
                                           timeout_graceful_shutdown=8, ws="none"))

    async def stop_watcher():
        while not server.should_exit:
            await asyncio.sleep(0.5)
            control = file_state(root / "state" / "child-stop.json") if supervised else {}
            if ((owner_stop and file_state(owner_stop).get("owner") == owner) or
                    (control.get("pid") == os.getpid() and control.get("at", 0) >= started)):
                server.should_exit = True

    task = asyncio.create_task(stop_watcher()) if supervised or owner_stop else None
    try:
        if owner_stop:
            with suppress(OSError):
                atomic_json(owner_state, {"owner": owner, "pid": os.getpid()})
        emit("application", "INFO", MODULE, "monitor.start", role="monitor", pid=os.getpid())
        await server.serve()
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        if not server.started:
            emit("diagnostics", "ERROR", MODULE, "monitor.start_failed", role="monitor", outcome="failed")
        emit("application", "INFO", MODULE, "monitor.stop", role="monitor", planned=server.started)
        await asyncio.to_thread(sink("monitor").close, 5)
        if owner_stop:
            with suppress(OSError):
                owner_stop.unlink(missing_ok=True)
            with suppress(OSError):
                owner_state.unlink(missing_ok=True)
        lease.close()
    return 0 if server.started else 1


def main():
    parser = argparse.ArgumentParser(description="Shop Manager OS monitoring")
    parser.add_argument("action", choices=("serve", "supervise", "provision", "status", "stop", "restart", "stop-local"))
    parser.add_argument("--supervised", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--minutes", type=int, default=60, help="Maintenance duration when stopping")
    args = parser.parse_args()
    root = home()
    configuration = root / "state" / "monitor.env"
    if configuration.is_file() and configuration.stat().st_size <= 8192:
        for key, value in dotenv_values(configuration, interpolate=False).items():
            if key in FILE_OPTIONS and value is not None:
                os.environ.setdefault(key, value)
    if args.action == "serve":
        if args.supervised and sys.stdin.buffer.readline(16) != b"start\n":
            return 1
        return asyncio.run(serve(root, args.supervised))
    elif args.action == "supervise":
        from .supervisor import Supervisor

        Supervisor(root).run()
    elif args.action == "provision":
        try:
            provision(root)
        except ValueError as problem:
            print(problem, file=sys.stderr)
            return 1
    elif args.action == "status":
        print(file_state(root / "state" / "supervisor.json"))
    elif args.action == "stop-local":
        owner = file_state(root / "state" / "application-monitor.json").get("owner")
        if not isinstance(owner, str) or not re.fullmatch("[0-9a-f]{32}", owner):
            print("No application-managed monitoring instance is registered.")
            return 1
        atomic_json(root / "state" / f"application-stop-{owner}.json", {"owner": owner})
    else:
        if not 1 <= args.minutes <= 1440:
            parser.error("maintenance minutes must be between 1 and 1440")
        control = ({"maintenance_until": time.time() + args.minutes * 60} if args.action == "stop"
                   else {"restart": secrets.token_hex(16)})
        atomic_json(root / "state" / "supervision-control.json", control)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
