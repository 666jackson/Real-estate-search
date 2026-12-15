"""API 測試（需先跑完 ETL 產生 data/realprice.db）。"""
import json
import time

import pytest

from app.db import DB_PATH

pytestmark = pytest.mark.skipif(not DB_PATH.exists(), reason="尚未產生 data/realprice.db")


@pytest.fixture(scope="module")
def client():
    from fastapi.testclient import TestClient
    from app.main import app
    return TestClient(app)


def test_price_filter_is_respected(client):
    b = client.get("/api/buildings", params={"price_min": 2000, "price_max": 2100, "district": "大安區"}).json()
    assert b["building_count"] > 0
    bid = b["rows"][0][0]
    d = client.get(f"/api/buildings/{bid}", params={"price_min": 2000, "price_max": 2100, "district": "大安區"}).json()
    for t in d["transactions"]:
        if t["matches_filter"]:
            assert 20_000_000 <= t["price_ex_parking"] <= 21_000_000
            assert t["is_special"] == 0


def test_include_parking_uses_total_price(client):
    r = client.get("/api/transactions", params={"price_min": 3000, "price_max": 3000.5, "include_parking": "true", "limit": 50}).json()
    assert r["rows"] and all(30_000_000 <= x["total_price"] <= 30_005_000 for x in r["rows"])


def test_price_range_api_under_one_second(client):
    client.get("/api/buildings", params={"price_min": 1000, "price_max": 3000})  # 暖機
    t = time.time()
    client.get("/api/buildings", params={"price_min": 1000, "price_max": 3000}, headers={"Accept-Encoding": "gzip"})
    assert time.time() - t < 1.0


@pytest.mark.parametrize("path", ["/api/me", "/api/meta", "/api/buildings?price_min=2000&price_max=2050",
                                  "/api/transactions?limit=50", "/api/stats/price-histogram"])
def test_public_responses_have_no_photo_fields(client, path):
    assert "photo" not in client.get(path).text.lower()


def test_public_building_detail_has_no_photo_fields(client):
    bid = client.get("/api/buildings", params={"price_min": 2000, "price_max": 2050}).json()["rows"][0][0]
    body = client.get(f"/api/buildings/{bid}").json()
    assert "photo" not in json.dumps(body).lower()


def test_has_photo_filter_treated_as_all_in_public(client):
    a = client.get("/api/buildings", params={"price_min": 2000, "price_max": 2050}).json()["building_count"]
    b = client.get("/api/buildings", params={"price_min": 2000, "price_max": 2050, "photo_filter": "has_photo"}).json()["building_count"]
    assert a == b
