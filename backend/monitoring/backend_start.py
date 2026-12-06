"""Backend entry point that captures import and process failures."""
import argparse
import importlib
import os
import sys

import uvicorn

from .events import emit, install_safe_logging


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--host", default="127.0.0.1")
    arguments = parser.parse_args()
    install_safe_logging()
    emit("application", "INFO", __name__, "backend.launch", pid=os.getpid(), port=arguments.port)
    try:
        application = importlib.import_module("backend.main").app
        server = uvicorn.Server(uvicorn.Config(application, host=arguments.host, port=arguments.port,
                                               log_config=None, access_log=False))
        server.run()
        if server.started:
            return 0
        emit("crash", "CRITICAL", __name__, "backend.start_failed", outcome="failed")
    except (Exception, SystemExit) as problem:
        emit("crash", "CRITICAL", __name__, "backend.start_failed", error=problem, outcome="failed")
        print("Shop Manager backend did not start. See the monitor startup history.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
