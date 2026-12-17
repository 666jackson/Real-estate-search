"""大台北實價登錄總價地圖 — FastAPI

啟動：.venv/bin/uvicorn app.main:app --port 8000
"""
from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from contextlib import asynccontextmanager

from app import api_admin, api_buildings, api_transactions, api_zones, chat
from app.auth import current_mode  # noqa: F401  (同時載入 .env)
from app.db import DB_PATH, connect
from app.fastindex import get_index


@asynccontextmanager
async def lifespan(app: FastAPI):
    if DB_PATH.exists():  # 啟動時先載入 /api/buildings 的記憶體快取，避免第一個請求慢
        get_index(connect())
    yield


app = FastAPI(title="大台北實價登錄總價地圖", lifespan=lifespan)
app.add_middleware(GZipMiddleware, minimum_size=1000, compresslevel=1)  # 等級 9 壓 6.8MB 要 0.8s；等級 1 只要 0.05s


@app.middleware("http")
async def revalidate_static(request: Request, call_next):
    """Front-end code and data change often: make browsers revalidate (ETag/304) instead of using a stale
    cached copy. Large media (video, fonts) keep normal caching."""
    resp = await call_next(request)
    path = request.url.path
    if not path.startswith("/api/") and not path.endswith((".mp4", ".webp", ".woff2", ".png", ".jpg", ".svg", ".ttf")):
        resp.headers.setdefault("Cache-Control", "no-cache")
    return resp
app.include_router(api_transactions.router)
app.include_router(api_buildings.router)
app.include_router(api_admin.router)
app.include_router(api_zones.router)
app.include_router(chat.router)


@app.get("/api/config")
def config():
    """前端用的公開設定。Google key 必須是「瀏覽器用、限制 HTTP referrer、只開 Maps Embed API」的 key；
    它本來就會出現在瀏覽器，不是祕密，但絕不可放伺服器端用的 key。"""
    import os
    key = os.environ.get("GOOGLE_MAPS_EMBED_KEY") or None
    # Cost guard: Google Photorealistic 3D Tiles is billable. The key is only handed out for 3D when the
    # admin has set daily quota + budget alert and explicitly turned ENABLE_GOOGLE_3D=1 on in .env.
    google_3d = os.environ.get("ENABLE_GOOGLE_3D") == "1"
    return {"maps_embed_key": key, "google_3d_enabled": google_3d,
            "map_tiles_key": (os.environ.get("GOOGLE_MAP_TILES_KEY") or key) if google_3d else None}


@app.get("/api/me")
def me(request: Request):
    return current_mode(request)


STATIC = Path(__file__).parent / "static"


@app.get("/map", include_in_schema=False)
def map_page():
    """Map page. Falls back to index.html until the landing page split lands."""
    from fastapi.responses import FileResponse
    page = STATIC / "map.html"
    return FileResponse(page if page.exists() else STATIC / "index.html")


# 前端靜態檔。注意：storage/private_photos/ 絕不可掛成靜態目錄（CLAUDE.md）。
app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True), name="static")
