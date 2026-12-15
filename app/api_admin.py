"""登入／模式／照片／591 連結。

權限：
- 照片的所有端點（讀、新增、刪除）都要「管理員 + 私人模式」：照片 ID 只能出現在私人模式的回應中。
  （CLAUDE.md 表格中 POST/DELETE 只寫「管理員」；這裡更嚴格，避免公開模式的回應帶出照片 ID。）
- 連結：管理員即可。
- 照片檔存在 storage/private_photos/，只經由 GET /api/admin/photos/{id} 讀取，絕不掛成靜態目錄。
- 貼網址：由管理員手動貼一張圖片的網址，伺服器只抓那一張（CLAUDE.md 允許的手動加入）；
  不提供任何批次下載。
"""
from __future__ import annotations

import ipaddress
import socket
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import Request as UrlRequest, build_opener, HTTPRedirectHandler

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app import auth
from app.db import DB_PATH

ROOT = Path(__file__).resolve().parent.parent
PHOTO_DIR = ROOT / "storage" / "private_photos"
MAX_BYTES = 15 * 1024 * 1024
SCOPES = ("same_unit", "same_community")
MAGIC = {b"\xff\xd8\xff": ".jpg", b"\x89PNG\r\n\x1a\n": ".png", b"GIF87a": ".gif", b"GIF89a": ".gif"}
MEDIA = {".jpg": "image/jpeg", ".png": "image/png", ".gif": "image/gif", ".webp": "image/webp"}

router = APIRouter()


def rw_db():
    con = sqlite3.connect(DB_PATH, check_same_thread=False)
    con.row_factory = sqlite3.Row
    try:
        yield con
    finally:
        con.close()


# ---------- 登入與模式 ----------
class LoginBody(BaseModel):
    username: str
    password: str


class ModeBody(BaseModel):
    mode: str


@router.post("/api/login")
def login(body: LoginBody, request: Request, response: Response):
    return auth.login(request, response, body.username, body.password)


@router.post("/api/logout")
def logout(request: Request, response: Response):
    return auth.logout(request, response)


@router.post("/api/mode")
def mode(body: ModeBody, request: Request):
    return auth.set_mode(request, body.mode)


# ---------- 照片 ----------
def _ext_of(data: bytes) -> str | None:
    for m, ext in MAGIC.items():
        if data.startswith(m):
            return ext
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _check_public_host(url: str) -> None:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise HTTPException(422, "只接受 http/https 圖片網址")
    try:
        infos = socket.getaddrinfo(u.hostname, u.port or (443 if u.scheme == "https" else 80))
    except socket.gaierror:
        raise HTTPException(422, "無法解析網址的主機名稱")
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise HTTPException(422, "不接受內部網路位址")


def _fetch_one_image(url: str) -> bytes:
    """抓管理員貼上的單一張圖片。限制大小、只接受圖片、不跟隨轉址到內部網路。"""
    opener = build_opener(_NoRedirect)
    for _ in range(4):  # 最多跟 3 次轉址，每次都重新檢查主機
        _check_public_host(url)
        req = UrlRequest(url, headers={"User-Agent": "realprice-map/0.1 (admin manual photo add)"})
        try:
            r = opener.open(req, timeout=15)
        except Exception as e:  # urllib 在 3xx 時拋 HTTPError
            loc = getattr(e, "headers", {}) and e.headers.get("Location")
            if getattr(e, "code", 0) in (301, 302, 303, 307, 308) and loc:
                from urllib.parse import urljoin
                url = urljoin(url, loc)
                continue
            raise HTTPException(422, f"下載圖片失敗：{getattr(e, 'code', '')} {type(e).__name__}")
        data = r.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "圖片超過 15 MB")
        return data
    raise HTTPException(422, "轉址次數過多")


def _building_key(con: sqlite3.Connection, bid: int) -> str:
    r = con.execute("SELECT building_key FROM buildings WHERE bid = ?", (bid,)).fetchone()
    if not r:
        raise HTTPException(404, "找不到這棟建物")
    return r[0]


def _photo_json(r) -> dict:
    return {"id": r["id"], "scope": r["scope"], "source_url": r["source_url"],
            "transaction_id": r["transaction_id"], "added_at": r["added_at"]}


@router.get("/api/admin/photos/{photo_id}")
def get_photo(photo_id: int, request: Request, con: sqlite3.Connection = Depends(rw_db)):
    auth.require_private(request)
    r = con.execute("SELECT file_path FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if not r:
        raise HTTPException(404, "找不到照片")
    p = (PHOTO_DIR / r["file_path"]).resolve()
    if PHOTO_DIR.resolve() not in p.parents or not p.is_file():
        raise HTTPException(404, "找不到照片檔")
    # no-store：切回公開模式後瀏覽器不能從快取再顯示
    return FileResponse(p, media_type=MEDIA.get(p.suffix, "application/octet-stream"),
                        headers={"Cache-Control": "private, no-store"})


@router.post("/api/admin/photos")
async def add_photo(request: Request, bid: int = Form(...), scope: str = Form(...),
                    transaction_id: str | None = Form(None), image_url: str | None = Form(None),
                    source_url: str | None = Form(None), file: UploadFile | None = File(None),
                    con: sqlite3.Connection = Depends(rw_db)):
    auth.require_private(request)
    if scope not in SCOPES:
        raise HTTPException(422, "scope 只能是 same_unit 或 same_community")
    bkey = _building_key(con, bid)
    if transaction_id and not con.execute("SELECT 1 FROM transactions WHERE id = ? AND bid = ?",
                                          (transaction_id, bid)).fetchone():
        raise HTTPException(422, "這筆成交不屬於這棟建物")
    if file is not None and file.filename:
        data = await file.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise HTTPException(413, "圖片超過 15 MB")
    elif image_url:
        data = _fetch_one_image(image_url.strip())
        source_url = source_url or image_url.strip()
    else:
        raise HTTPException(422, "請上傳檔案或貼上圖片網址")
    ext = _ext_of(data)
    if not ext:
        raise HTTPException(422, "不是支援的圖片格式（JPEG、PNG、GIF、WebP）")
    if source_url and urlparse(source_url).scheme not in ("http", "https"):
        raise HTTPException(422, "來源連結只接受 http/https")
    PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{uuid.uuid4().hex}{ext}"
    (PHOTO_DIR / name).write_bytes(data)
    cur = con.execute(
        "INSERT INTO photos (building_key, transaction_id, file_path, source_url, scope, added_at) VALUES (?,?,?,?,?,?)",
        (bkey, transaction_id or None, name, source_url or None, scope, datetime.now().isoformat(timespec="seconds")))
    con.commit()
    return _photo_json(con.execute("SELECT * FROM photos WHERE id = ?", (cur.lastrowid,)).fetchone())


@router.delete("/api/admin/photos/{photo_id}")
def delete_photo(photo_id: int, request: Request, con: sqlite3.Connection = Depends(rw_db)):
    auth.require_private(request)
    r = con.execute("SELECT file_path FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if not r:
        raise HTTPException(404, "找不到照片")
    con.execute("DELETE FROM photos WHERE id = ?", (photo_id,))
    con.commit()
    p = (PHOTO_DIR / r["file_path"]).resolve()
    if PHOTO_DIR.resolve() in p.parents:
        p.unlink(missing_ok=True)
    return {"deleted": photo_id}


# ---------- 591 連結 ----------
class LinkBody(BaseModel):
    bid: int
    url: str
    scope: str


@router.post("/api/admin/links")
def add_link(body: LinkBody, request: Request, con: sqlite3.Connection = Depends(rw_db)):
    """只存網址，不抓網頁內容（CLAUDE.md）。"""
    auth.require_admin(request)
    url = body.url.strip()
    if urlparse(url).scheme not in ("http", "https") or not urlparse(url).hostname:
        raise HTTPException(422, "連結只接受 http/https 網址")
    if body.scope not in SCOPES:
        raise HTTPException(422, "scope 只能是 same_unit 或 same_community")
    bkey = _building_key(con, body.bid)
    cur = con.execute(
        "INSERT INTO listing_links (building_key, url, scope, matched_by, created_at) VALUES (?,?,?,'manual',?)",
        (bkey, url, body.scope, datetime.now().isoformat(timespec="seconds")))
    con.commit()
    return {"id": cur.lastrowid, "url": url, "scope": body.scope, "matched_by": "manual"}


@router.delete("/api/admin/links/{link_id}")
def delete_link(link_id: int, request: Request, con: sqlite3.Connection = Depends(rw_db)):
    auth.require_admin(request)
    if not con.execute("DELETE FROM listing_links WHERE id = ?", (link_id,)).rowcount:
        raise HTTPException(404, "找不到連結")
    con.commit()
    return {"deleted": link_id}
