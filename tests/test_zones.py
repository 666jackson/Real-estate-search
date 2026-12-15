import sqlite3

import numpy as np
import pytest

from etl.zones import DB, MRT_RADIUS_M, SRC, haversine_m, load_mrt_stations, nearest


def test_haversine_known_distance():
    # 台北車站 → 市政府站 直線約 4.9 km
    d = haversine_m(25.04678, 121.51771, 25.04114, 121.56621)
    assert 4800 < d < 5000


@pytest.mark.skipif(not (SRC / "mrt_exits.csv").exists(), reason="no raw mrt csv")
def test_stations_parsed():
    st = load_mrt_stations()
    names = {s[0] for s in st}
    assert len(st) >= 110
    assert {"台北車站", "大安站", "板橋站", "淡水站", "十四張站"} <= names
    assert all(s[3] >= 1 for s in st)


def test_nearest_picks_closest():
    st_lat, st_lng = np.array([25.0, 25.1]), np.array([121.5, 121.5])
    idx, dist = nearest(np.array([25.09, 25.01]), np.array([121.5, 121.5]), st_lat, st_lng)
    assert idx.tolist() == [1, 0]
    assert np.all(dist < 1200)


@pytest.mark.skipif(not DB.exists(), reason="no db")
def test_building_zones_within_radius():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    try:
        n, mx = con.execute("SELECT COUNT(*), MAX(dist_m) FROM building_zones WHERE zone_type='mrt'").fetchone()
    except sqlite3.OperationalError:
        pytest.skip("building_zones not built")
    assert n > 50000 and mx <= MRT_RADIUS_M
