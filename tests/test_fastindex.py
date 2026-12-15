"""記憶體快取（numpy）與 SQL 參考實作的結果必須完全一致。"""
import pytest

from app.db import DB_PATH

pytestmark = pytest.mark.skipif(not DB_PATH.exists(), reason="尚未產生 data/realprice.db")

CASES = [
    {"price_min": 1000, "price_max": 3000},
    {"price_min": 1000, "price_max": 3000, "include_parking": True},
    {},
    {"price_min": 2000, "price_max": 2500, "district": ["大安區", "板橋區"], "rooms": [3]},
    {"price_min": 500, "price_max": 1500, "rooms": [4], "age_max": 10, "area_min": 20, "area_max": 40},
    {"building_type": ["其他"], "tx_type": "買賣", "include_special": True},
    {"building_type": ["住宅大樓"], "tx_type": "預售屋", "include_cancelled": True, "date_from": "2023-01", "date_to": "2024-06"},
    {"building_type": ["華廈", "公寓"], "rooms": [2, 3], "halls": [2], "baths": [1, 3]},
    {"unit_min": 60, "unit_max": 90, "parking": "yes", "price_min": 1500},
    {"unit_max": 40, "parking": "no", "halls": [0], "rooms": [0, 1]},
    {"city": ["新北市"], "price_max": 800, "bbox": "121.40,24.95,121.50,25.05"},
    {"photo_filter": "has_link"},
    {"photo_filter": "has_photo"},  # 公開模式視為 all
    {"district": ["大安區"], "zone": ["捷運大安站", "捷運科技大樓站"], "price_min": 1000},
    {"district": ["板橋區", "永和區"], "zone": ["中正路一帶"]},
]


@pytest.mark.parametrize("params", CASES)
def test_fast_equals_sql(params):
    from app.api_buildings import _fmt_date, buildings_sql
    from app.db import connect
    from app.fastindex import get_index
    from app.filters import Filters
    import numpy as np

    f = Filters(**{"city": [], "district": [], **params})
    con = connect()
    ref = buildings_sql(f, con)
    idx = get_index(con)
    agg = idx.aggregate(f, idx.mask(f, np.array([], np.int32), np.array([], np.int32), private=False))
    fast = {} if agg is None else {
        b: (c, m, _fmt_date(d)) for b, _, _, c, m, d in zip(*(a.tolist() for a in agg))}
    assert fast == ref


@pytest.mark.parametrize("params", CASES[:8])
def test_histogram_fast_equals_sql(params):
    from fastapi.testclient import TestClient
    from app.api_transactions import price_histogram_sql
    from app.db import connect
    from app.filters import Filters
    from app.main import app

    f = Filters(**{"city": [], "district": [], **params})
    ref = price_histogram_sql(f, connect())
    q = []
    for k, v in params.items():
        for x in (v if isinstance(v, list) else [v]):
            q.append((k, "true" if x is True else x))
    with TestClient(app) as c:
        got = c.get("/api/stats/price-histogram", params=q).json()
    assert got == ref
