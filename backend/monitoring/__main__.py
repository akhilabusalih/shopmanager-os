import argparse
import asyncio
import os
import secrets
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
from .supervisor import Supervisor

FILE_OPTIONS = ("SHOP_MONITOR_MONGO_URI", "SHOP_MONITOR_MONGO_DATABASE", "SHOP_MONITOR_ADVANCED",
                "SHOP_MONITOR_ORIGINS", "SHOP_MONITOR_PRINTER", "SHOP_MONITOR_TIMEZONE", "SHOP_LOG_LEVEL")


async def serve(root, supervised):
    (root / "state").mkdir(parents=True, exist_ok=True)
    lease = LocalLock(root / "state" / "monitor-service.lock")
    started = time.time()
    app = make_app(root)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port(), access_log=False,
                                           log_config=None, proxy_headers=False, limit_concurrency=32,
                                           timeout_graceful_shutdown=8, ws="none"))

    async def stop_watcher():
        while not server.should_exit:
            await asyncio.sleep(0.5)
            control = file_state(root / "state" / "child-stop.json")
            if control.get("pid") == os.getpid() and control.get("at", 0) >= started:
                server.should_exit = True

    task = asyncio.create_task(stop_watcher()) if supervised else None
    try:
        emit("application", "INFO", __name__, "monitor.start", role="monitor", pid=os.getpid())
        await server.serve()
    finally:
        if task:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        emit("application", "INFO", __name__, "monitor.stop", role="monitor", planned=server.started)
        await asyncio.to_thread(sink("monitor").close, 5)
        lease.close()


def main():
    parser = argparse.ArgumentParser(description="Shop Manager OS monitoring")
    parser.add_argument("action", choices=("serve", "supervise", "provision", "status", "stop", "restart"))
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
        asyncio.run(serve(root, args.supervised))
    elif args.action == "supervise":
        Supervisor(root).run()
    elif args.action == "provision":
        provision(root)
        emit("security", "INFO", __name__, "monitor.credential_rotated", role="supervisor")
    elif args.action == "status":
        print(file_state(root / "state" / "supervisor.json"))
    else:
        if not 1 <= args.minutes <= 1440:
            parser.error("maintenance minutes must be between 1 and 1440")
        control = ({"maintenance_until": time.time() + args.minutes * 60} if args.action == "stop"
                   else {"restart": secrets.token_hex(16)})
        atomic_json(root / "state" / "supervision-control.json", control)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
