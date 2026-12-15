"""/api/transactions、/api/stats/price-histogram、/api/meta"""
from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, Query, Request

from app.auth import is_private
import numpy as np

from app.db import get_db
from app.fastindex import NULL_I, get_index
from app.filters import BUILDING_TYPES, Filters, get_filters

router = APIRouter()

HIST_STEP_WAN = 250
HIST_MAX_WAN = 6000


@router.get("/api/transactions")
def transactions(request: Request, f: Filters = Depends(get_filters), con: sqlite3.Connection = Depends(get_db),
                 limit: int = Query(default=200, ge=1, le=2000), offset: int = Query(default=0, ge=0)):
    where, params = f.where(private=is_private(request))
    total = con.execute(f"SELECT COUNT(*) FROM transactions t WHERE {where}", params).fetchone()[0]
    rows = con.execute(
        f"""SELECT t.id, t.city, t.district, t.address_range, t.bid, t.lat, t.lng, t.tx_date, t.tx_type, t.project_name,
                   t.building_type, t.floor, t.total_floors, t.age_years, t.rooms, t.halls, t.baths, t.area_ping,
                   t.area_ex_parking_ping, t.total_price, t.parking_price, t.price_ex_parking, t.unit_price_ping,
                   t.is_special, t.is_cancelled
            FROM transactions t WHERE {where} ORDER BY t.tx_date DESC LIMIT ? OFFSET ?""",
        [*params, limit, offset]).fetchall()
    return {"total": total, "limit": limit, "offset": offset, "rows": [dict(r) for r in rows]}


@router.get("/api/stats/price-histogram")
def price_histogram(request: Request, f: Filters = Depends(get_filters), con: sqlite3.Connection = Depends(get_db),
                    apply_price: bool = False):
    """總價分布。預設不套用總價區間（前端以灰色顯示區間外），apply_price=true 則套用。
    計算走記憶體快取（app/fastindex.py）；結果與 price_histogram_sql 相同（tests/test_fastindex.py 比對）。"""
    private = is_private(request)
    idx = get_index(con)
    linked = {r[0] for r in con.execute("SELECT DISTINCT b.bid FROM listing_links x JOIN buildings b ON b.building_key = x.building_key")}
    photo = {r[0] for r in con.execute("SELECT DISTINCT b.bid FROM photos x JOIN buildings b ON b.building_key = x.building_key")} if private else set()
    m = idx.mask(f, np.fromiter(linked, np.int32, len(linked)), np.fromiter(photo, np.int32, len(photo)), private,
                 skip_price=not apply_price)
    price = (idx.total if f.include_parking else idx.price_ex)[m]
    price = price[price != NULL_I]
    nb = HIST_MAX_WAN // HIST_STEP_WAN
    pos = price[price >= 0]
    bins = np.bincount(np.minimum(pos // (HIST_STEP_WAN * 10_000), nb), minlength=nb + 1).tolist()
    med = int(np.sort(price)[(len(price) - 1) // 2]) if len(price) else None
    return {"step_wan": HIST_STEP_WAN, "max_wan": HIST_MAX_WAN, "bins": bins, "total": int(sum(bins)),
            "median_wan": round(med / 10_000) if med is not None else None}


def price_histogram_sql(f: Filters, con: sqlite3.Connection, apply_price: bool = False) -> dict:
    """SQL 參考實作，只供測試比對。"""
    where, params = f.where(skip_price=not apply_price)
    nb = HIST_MAX_WAN // HIST_STEP_WAN
    step = HIST_STEP_WAN * 10_000
    bins = [0] * (nb + 1)
    for b, n in con.execute(
            f"SELECT MIN(CAST({f.price_col} / ? AS INTEGER), ?) AS b, COUNT(*) FROM transactions t "
            f"WHERE {where} AND {f.price_col} IS NOT NULL AND {f.price_col} >= 0 GROUP BY b", [step, nb, *params]):
        bins[b] += n
    med = con.execute(
        f"SELECT {f.price_col} FROM transactions t WHERE {where} AND {f.price_col} IS NOT NULL "
        f"ORDER BY {f.price_col} LIMIT 1 OFFSET (SELECT (COUNT(*) - 1) / 2 FROM transactions t WHERE {where} AND {f.price_col} IS NOT NULL)",
        [*params, *params]).fetchone()
    return {"step_wan": HIST_STEP_WAN, "max_wan": HIST_MAX_WAN, "bins": bins, "total": sum(bins),
            "median_wan": round(med[0] / 10_000) if med else None}


_BBOX_CACHE: dict[str, list[float]] = {}


def district_bbox(con: sqlite3.Connection) -> dict[str, list[float]]:
    """各行政區建物座標的 1%–99% 範圍 [west, south, east, north]，排除少數定位偏差點。只算一次。"""
    if not _BBOX_CACHE:
        pts: dict[str, tuple[list[float], list[float]]] = {}
        for dist, lat, lng in con.execute("SELECT district, lat, lng FROM buildings WHERE lat IS NOT NULL"):
            a = pts.setdefault(dist, ([], []))
            a[0].append(lng)
            a[1].append(lat)
        for dist, (xs, ys) in pts.items():
            xs.sort()
            ys.sort()
            q = lambda v, p: v[min(len(v) - 1, int(p * (len(v) - 1)))]
            _BBOX_CACHE[dist] = [round(q(xs, .01), 5), round(q(ys, .01), 5), round(q(xs, .99), 5), round(q(ys, .99), 5)]
    return _BBOX_CACHE


@router.get("/api/meta")
def meta(con: sqlite3.Connection = Depends(get_db)):
    districts: dict[str, list[str]] = {}
    for city, dist, n in con.execute("SELECT city, district, COUNT(*) FROM transactions GROUP BY 1, 2 ORDER BY 1, 3 DESC"):
        districts.setdefault(city, []).append(dist)
    lo, hi = con.execute("SELECT MIN(tx_date), MAX(tx_date) FROM transactions WHERE tx_date >= '2012-08-01'").fetchone()
    return {"districts": districts, "district_bbox": district_bbox(con), "building_types": BUILDING_TYPES,
            "date_min": lo[:7], "date_max": hi[:7]}
