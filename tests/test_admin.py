"""第二階段：登入、模式、照片權限、照片篩選、限流。

用真的 data/realprice.db，但測試新增的照片／連結在結束時刪除；照片檔寫到 tmp。
"""
import io
import json
import sqlite3

import bcrypt
import pytest

from app.db import DB_PATH

pytestmark = pytest.mark.skipif(not DB_PATH.exists(), reason="尚未產生 data/realprice.db")

USER, PW = "admin-test", "correct horse battery staple"
PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\rIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82")
PRICE = {"price_min": 2000, "price_max": 2010}


@pytest.fixture()
def client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient
    from app import api_admin, auth
    from app.main import app
    monkeypatch.setenv("ADMIN_USERNAME", USER)
    monkeypatch.setenv("ADMIN_PASSWORD_HASH", bcrypt.hashpw(PW.encode(), bcrypt.gensalt(4)).decode())
    monkeypatch.setenv("SESSION_SECRET", "test-secret")
    monkeypatch.setattr(api_admin, "PHOTO_DIR", tmp_path / "private_photos")
    auth.reset_state()
    con = sqlite3.connect(DB_PATH)
    max_p = con.execute("SELECT COALESCE(MAX(id),0) FROM photos").fetchone()[0]
    max_l = con.execute("SELECT COALESCE(MAX(id),0) FROM listing_links").fetchone()[0]
    with TestClient(app) as c:
        yield c
    con.execute("DELETE FROM photos WHERE id > ?", (max_p,))
    con.execute("DELETE FROM listing_links WHERE id > ?", (max_l,))
    con.commit()
    con.close()
    auth.reset_state()


def login(c, mode=None):
    assert c.post("/api/login", json={"username": USER, "password": PW}).status_code == 200
    if mode:
        assert c.post("/api/mode", json={"mode": mode}).json()["mode"] == mode


def two_bids(c):
    rows = c.get("/api/buildings", params=PRICE).json()["rows"]
    return rows[0][0], rows[1][0]


def add_photo(c, bid):
    r = c.post("/api/admin/photos", data={"bid": bid, "scope": "same_unit", "source_url": "https://example.com/x"},
               files={"file": ("a.png", io.BytesIO(PNG), "image/png")})
    assert r.status_code == 200, r.text
    return r.json()["id"]


# ---------- 權限 ----------
def test_photo_requires_login_401(client):
    assert client.get("/api/admin/photos/1").status_code == 401


def test_photo_in_public_mode_403(client):
    login(client)
    assert client.get("/api/me").json() == {"is_admin": True, "mode": "public"}  # 登入後預設公開
    assert client.get("/api/admin/photos/1").status_code == 403


def test_photo_upload_requires_private(client):
    bid, _ = two_bids(client)
    login(client)
    r = client.post("/api/admin/photos", data={"bid": bid, "scope": "same_unit"},
                    files={"file": ("a.png", io.BytesIO(PNG), "image/png")})
    assert r.status_code == 403


def test_mode_requires_login(client):
    assert client.post("/api/mode", json={"mode": "private"}).status_code == 401


def test_cookie_flags(client):
    r = client.post("/api/login", json={"username": USER, "password": PW})
    sc = r.headers["set-cookie"].lower()
    assert "httponly" in sc and "samesite=lax" in sc and "max-age=28800" in sc


def test_forged_cookie_rejected(client):
    client.cookies.set("rp_session", "abc.def")
    assert client.get("/api/me").json()["is_admin"] is False


# ---------- 照片可見性 ----------
def test_public_responses_have_no_photo_data_even_when_photos_exist(client):
    a, _ = two_bids(client)
    login(client, "private")
    pid = add_photo(client, a)
    assert client.get(f"/api/admin/photos/{pid}").content == PNG
    assert client.get(f"/api/admin/photos/{pid}").headers["cache-control"] == "private, no-store"
    detail = client.get(f"/api/buildings/{a}").json()
    assert [p["id"] for p in detail["photos"]] == [pid]

    # 切回公開模式：照片立即不可見
    client.post("/api/mode", json={"mode": "public"})
    assert client.get(f"/api/admin/photos/{pid}").status_code == 403
    paths = [f"/api/buildings/{a}", "/api/me", "/api/meta", "/api/stats/price-histogram",
             "/api/transactions?limit=200&district=" + detail["district"]]
    for p in paths:
        assert "photo" not in client.get(p).text.lower(), p
    assert "photo" not in client.get("/api/buildings", params=PRICE).text.lower()

    # 登出（或未登入）同樣看不到
    client.post("/api/logout")
    assert client.get("/api/me").json() == {"is_admin": False, "mode": "public"}
    assert "photo" not in client.get(f"/api/buildings/{a}").text.lower()
    assert client.get(f"/api/admin/photos/{pid}").status_code == 401


def test_photo_files_not_served_statically(client):
    for p in ["/storage/private_photos/", "/private_photos/", "/storage/"]:
        assert client.get(p).status_code == 404


def test_delete_photo(client):
    a, _ = two_bids(client)
    login(client, "private")
    pid = add_photo(client, a)
    assert client.delete(f"/api/admin/photos/{pid}").status_code == 200
    assert client.get(f"/api/admin/photos/{pid}").status_code == 404


def test_rejects_non_image_and_internal_url(client):
    a, _ = two_bids(client)
    login(client, "private")
    r = client.post("/api/admin/photos", data={"bid": a, "scope": "same_unit"},
                    files={"file": ("a.png", io.BytesIO(b"<html>"), "image/png")})
    assert r.status_code == 422
    r = client.post("/api/admin/photos", data={"bid": a, "scope": "same_unit", "image_url": "http://127.0.0.1:8000/x.png"})
    assert r.status_code == 422


# ---------- 照片篩選三選項 ----------
def test_photo_filter_three_options(client):
    a, b = two_bids(client)
    login(client, "private")
    add_photo(client, a)
    assert client.post("/api/admin/links", json={"bid": b, "url": "https://sale.591.com.tw/home/house/detail/2/1.html",
                                                 "scope": "same_community"}).status_code == 200

    def bids(pf):
        r = client.get("/api/buildings", params={**PRICE, "photo_filter": pf}).json()
        return r, {row[0] for row in r["rows"]}

    r_all, all_ = bids("all")
    assert r_all["fields"][-1] == "has_photo"
    _, has_photo = bids("has_photo")
    _, has_link = bids("has_link")
    assert a in has_photo and b not in has_photo and has_photo <= all_
    assert b in has_link and a not in has_link and has_link <= all_
    rows = {row[0]: dict(zip(r_all["fields"], row)) for row in r_all["rows"]}
    assert rows[a]["has_photo"] == 1 and rows[b]["has_link"] == 1

    # /api/transactions（SQL 版篩選）結果一致
    tx = client.get("/api/transactions", params={**PRICE, "photo_filter": "has_photo", "limit": 500}).json()["rows"]
    assert tx and {t["bid"] for t in tx} <= has_photo

    # 公開模式：has_photo 視為 all
    client.post("/api/mode", json={"mode": "public"})
    _, pub_all = bids("all")
    _, pub_hp = bids("has_photo")
    assert pub_hp == pub_all


# ---------- 限流 ----------
def test_login_rate_limit(client):
    for _ in range(5):
        assert client.post("/api/login", json={"username": USER, "password": "wrong"}).status_code == 401
    r = client.post("/api/login", json={"username": USER, "password": PW})  # 正確密碼也被鎖
    assert r.status_code == 429 and "Retry-After" in r.headers


def test_wrong_username_rejected(client):
    assert client.post("/api/login", json={"username": "nobody", "password": PW}).status_code == 401


def test_password_hash_not_plaintext_and_not_in_frontend():
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    html = (root / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert "ADMIN_PASSWORD" not in html and "$2b$" not in html
    gi = (root / ".gitignore").read_text()
    assert ".env" in gi and "storage/" in gi
