import asyncio
from contextlib import asynccontextmanager
import os
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response

from app.version import APP_VERSION
from app.routers import audio, services, bluetooth, updates, system, radio, youtube, local, mcp
from app.utils.cmd import IS_WINDOWS
from app.utils.log import get_logger

logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    watcher_task = None
    auto_switch_task = None
    if not IS_WINDOWS:
        watcher_task = asyncio.create_task(audio.linein_auto_pause_loop())
        auto_switch_task = asyncio.create_task(audio.auto_switch_watcher_loop())
    if mcp.is_mcp_enabled():
        try:
            await mcp.start_mcp_http_server()
        except Exception as e:
            logger.warning("전용 MCP HTTP 서버 시작 실패: %s", e)
    try:
        yield
    finally:
        for task in (watcher_task, auto_switch_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        try:
            await mcp.stop_mcp_http_server()
        except Exception:
            pass


app = FastAPI(
    title="Pi Music Server Web Dashboard",
    description="Web GUI Dashboard for Raspberry Pi Music Streaming Server",
    version=APP_VERSION,
    lifespan=lifespan,
)

# API 라우터 등록
app.include_router(audio.router)
app.include_router(services.router)
app.include_router(bluetooth.router)
app.include_router(radio.router)
app.include_router(youtube.router)
app.include_router(local.router)
app.include_router(updates.router)
app.include_router(system.router)
app.include_router(mcp.router)

# 정적 파일 서빙
STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "static")
if os.path.exists(STATIC_DIR):
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

@app.get("/")
async def root():
    index_file = os.path.join(STATIC_DIR, "index.html")
    if os.path.exists(index_file):
        return FileResponse(
            index_file,
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate",
                "Pragma": "no-cache",
                "Expires": "0"
            }
        )
    return {"message": "Pi Music Server Dashboard API is running."}

@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    fav_file = os.path.join(STATIC_DIR, "favicon.ico")
    if os.path.exists(fav_file):
        return FileResponse(fav_file)
    fav_svg = os.path.join(STATIC_DIR, "favicon.svg")
    if os.path.exists(fav_svg):
        return FileResponse(fav_svg, media_type="image/svg+xml")
    return Response(status_code=204)

