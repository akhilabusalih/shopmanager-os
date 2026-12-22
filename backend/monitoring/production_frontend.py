"""Serve the installed ShopManager frontend from the existing backend."""

from urllib.error import HTTPError
from urllib.request import Request as UpstreamRequest, urlopen

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.staticfiles import StaticFiles

from .config import REPOSITORY


def _send_telemetry(url: str, origin: str, body: bytes) -> int:
    request = UpstreamRequest(url, data=body, headers={"Origin": origin, "Content-Type": "application/json"})
    try:
        with urlopen(request, timeout=0.5) as reply:
            return reply.status
    except HTTPError as error:
        return error.code
    except OSError:
        return 503


def install_frontend(app: FastAPI, monitor_port: int) -> None:
    build = REPOSITORY / "dist"
    index = build / "index.html"
    if not index.is_file() or not (build / "assets").is_dir():
        raise FileNotFoundError("Build the ShopManager frontend with npm run build before production startup.")

    monitor = f"http://127.0.0.1:{monitor_port}"
    app.mount("/assets", StaticFiles(directory=build / "assets"), name="frontend-assets")

    @app.api_route("/monitor", methods=["GET", "HEAD"], include_in_schema=False)
    @app.api_route("/monitor/", methods=["GET", "HEAD"], include_in_schema=False)
    async def monitoring_shortcut():
        return RedirectResponse(f"{monitor}/monitor/", status_code=302, headers={"Cache-Control": "no-store"})

    @app.post("/__shop_telemetry", include_in_schema=False)
    async def telemetry(request: Request):
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > 4096:
                raise HTTPException(413, "Telemetry payload is too large.")
            body.extend(chunk)
        status = await run_in_threadpool(
            _send_telemetry, f"{monitor}/__shop_telemetry", request.headers.get("origin", ""), bytes(body)
        )
        return Response(status_code=status)

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    async def frontend(path: str):
        if path.split("/", 1)[0] in {"api", "assets", "monitor", "__shop_telemetry"}:
            raise HTTPException(404)
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
