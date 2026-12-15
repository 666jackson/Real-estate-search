import pytest
from fastapi.testclient import TestClient

from app.db import DB_PATH

pytestmark = pytest.mark.skipif(not DB_PATH.exists(), reason="no db")


def test_zones_requires_district():
    from app.main import app
    with TestClient(app) as c:
        assert c.get("/api/zones").json() == {"zones": [], "tx_count": 0}


def test_zones_daan():
    from app.main import app
    with TestClient(app) as c:
        r = c.get("/api/zones", params={"district": ["大安區"], "zone": ["捷運大安站"]}).json()
        names = [z["zone"] for z in r["zones"]]
        assert "捷運大安站" in names and len(names) > 5          # zone filter itself is ignored
        assert sum(z["count"] for z in r["zones"]) == r["tx_count"]
        order = {"mrt": 0, "landmark": 1, "facility": 2, "road": 3, "other": 4}
        ranks = [order[z["type"]] for z in r["zones"]]
        assert ranks == sorted(ranks)
        one = c.get("/api/buildings", params={"district": ["大安區"], "zone": ["捷運大安站"]}).json()
        allb = c.get("/api/buildings", params={"district": ["大安區"]}).json()
        assert 0 < one["building_count"] < allb["building_count"]


def test_zone_filter_param_limits():
    from app.main import app
    with TestClient(app) as c:
        assert c.get("/api/buildings", params={"zone": ["x"] * 61}).status_code == 422


def test_zones_have_map_geometry():
    from app.main import app
    with TestClient(app) as c:
        r = c.get("/api/zones", params={"district": ["大安區"], "price_min": 1000, "price_max": 3000}).json()
    for z in r["zones"]:
        w, s, e, n = z["bbox"]
        assert w < z["lng"] < e and s < z["lat"] < n
        assert 121.5 < z["lng"] < 121.6 and 24.99 < z["lat"] < 25.05      # inside Da'an
        assert z["district"] == "大安區"
        assert z["median_wan"] is None or 1000 <= z["median_wan"] <= 3000


def test_same_road_name_split_by_district():
    from app.main import app
    with TestClient(app) as c:
        r = c.get("/api/zones", params={"district": ["板橋區", "永和區"]}).json()
    zz = [z for z in r["zones"] if z["zone"] == "中正路一帶"]
    assert {z["district"] for z in zz} == {"板橋區", "永和區"}
    assert sum(z["count"] for z in r["zones"]) == r["tx_count"]
