import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.db import DB_PATH
from app.twd97 import to_twd97


def test_twd97_central_meridian_and_scale():
    e, n = to_twd97(25.0, 121.0)
    assert abs(e - 250000) < 1e-6
    assert 2_765_000 < n < 2_767_000
    # 1 degree of longitude at 25N is about 101 km
    e2, _ = to_twd97(25.0, 122.0)
    assert 100_500 < e2 - e < 101_500


def test_twd97_vectorised():
    e, n = to_twd97(np.array([25.0, 25.1]), np.array([121.5, 121.5]))
    assert e.shape == (2,) and n[1] > n[0]


@pytest.mark.skipif(not DB_PATH.exists(), reason="no db")
def test_buildings3d_matches_buildings():
    from app.main import app
    with TestClient(app) as c:
        q = {"district": ["大安區"], "price_min": 1000, "price_max": 3000}
        a = c.get("/api/buildings", params=q).json()
        b = c.get("/api/buildings3d", params=q).json()
    assert b["fields"] == ["bid", "e97", "n97", "count", "median_wan"]
    assert b["building_count"] == a["building_count"] and b["tx_count"] == a["tx_count"]
    ra = {r[0]: r for r in a["rows"]}
    for r in b["rows"][:200]:
        assert r[3] == ra[r[0]][3] and r[4] == ra[r[0]][4]
        assert 290_000 < r[1] < 320_000 and 2_755_000 < r[2] < 2_790_000
    assert "photo" not in str(b).lower()


def test_config_google_3d_off_by_default(monkeypatch):
    from app.main import app
    monkeypatch.delenv("ENABLE_GOOGLE_3D", raising=False)
    with TestClient(app) as c:
        cfg = c.get("/api/config").json()
    assert cfg["google_3d_enabled"] is False and cfg["map_tiles_key"] is None


def test_config_google_3d_on(monkeypatch):
    from app.main import app
    monkeypatch.setenv("ENABLE_GOOGLE_3D", "1")
    monkeypatch.setenv("GOOGLE_MAPS_EMBED_KEY", "test-key")
    monkeypatch.delenv("GOOGLE_MAP_TILES_KEY", raising=False)
    with TestClient(app) as c:
        cfg = c.get("/api/config").json()
    assert cfg["google_3d_enabled"] is True and cfg["map_tiles_key"] == "test-key"
