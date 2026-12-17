"""/api/buildings、/api/buildings/{bid}"""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
from collections import defaultdict

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.auth import is_private
import numpy as np

from app.db import get_db
from app.fastindex import get_index
from app.links import links_for
from app.twd97 import to_twd97
from app.filters import Filters, get_filters

router = APIRouter()


def age_now(completed: str | None) -> float | None:
    """目前屋齡（年）= 今天 − 建築完成年月；同一棟所有成交相同。未完工 → 0。"""
    if not completed:
        return None
    d = dt.date.fromisoformat(completed[:10])
    return max(0.0, round((dt.date.today() - d).days / 365.2425, 1))


def _median_low(v: list[int]) -> int:
    v.sort()
    return v[(len(v) - 1) // 2]


FIELDS = ["bid", "lat", "lng", "count", "median_wan", "last_date", "has_link"]


def _bid_set(con: sqlite3.Connection, table: str) -> set[int]:
    return {r[0] for r in con.execute(
        f"SELECT DISTINCT b.bid FROM {table} x JOIN buildings b ON b.building_key = x.building_key")}


def _fmt_date(d: int) -> str | None:
    return f"{d // 10000:04d}-{d // 100 % 100:02d}-{d % 100:02d}" if d else None


@router.get("/api/buildings")
def buildings(request: Request, f: Filters = Depends(get_filters), con: sqlite3.Connection = Depends(get_db)):
    """依建物彙整符合篩選的成交。為了傳輸量，rows 用陣列：
    [bid, lat, lng, 筆數, 價格中位數（萬，含/不含車位依 include_parking）, 最近成交日, has_link(0/1)]
    私人模式另加 has_photo（第二階段）。計算走記憶體快取（app/fastindex.py）。"""
    private = is_private(request)
    idx = get_index(con)
    linked = _bid_set(con, "listing_links")
    photo = _bid_set(con, "photos") if private else set()
    agg = idx.aggregate(f, idx.mask(f, np.fromiter(linked, np.int32, len(linked)),
                                    np.fromiter(photo, np.int32, len(photo)), private))
    if agg is None:
        return _json({"fields": FIELDS + (["has_photo"] if private else []), "rows": [], "tx_count": 0, "building_count": 0})
    bids, lats, lngs, counts, meds, lasts = agg
    rows = [[b, round(la, 5), round(ln, 5), c, round(m / 10_000), _fmt_date(d), int(b in linked)]
            for b, la, ln, c, m, d in zip(bids.tolist(), lats.tolist(), lngs.tolist(), counts.tolist(), meds.tolist(), lasts.tolist())]
    fields = list(FIELDS)
    if private:  # 第二階段
        fields.append("has_photo")
        for r in rows:
            r.append(int(r[0] in photo))
    return _json({"fields": fields, "rows": rows, "tx_count": int(counts.sum()), "building_count": len(rows)})


FIELDS_3D = ["bid", "e97", "n97", "count", "median_wan"]


@router.get("/api/buildings3d")
def buildings3d(request: Request, f: Filters = Depends(get_filters), con: sqlite3.Connection = Depends(get_db)):
    """Same aggregation as /api/buildings, but with TWD97 (EPSG:3826) metres so the browser can match
    NLSC 3D building features (CENT_E_97 / CENT_N_97) to our transactions. No photo data in any mode."""
    idx = get_index(con)
    linked = _bid_set(con, "listing_links")
    agg = idx.aggregate(f, idx.mask(f, np.fromiter(linked, np.int32, len(linked)), np.zeros(0, np.int32), False))
    if agg is None:
        return _json({"fields": FIELDS_3D, "rows": [], "tx_count": 0, "building_count": 0})
    bids, lats, lngs, counts, meds, _ = agg
    e, n = to_twd97(lats, lngs)
    rows = [[b, round(x), round(y), c, round(m / 10_000)]
            for b, x, y, c, m in zip(bids.tolist(), e.tolist(), n.tolist(), counts.tolist(), meds.tolist())]
    return _json({"fields": FIELDS_3D, "rows": rows, "tx_count": int(counts.sum()), "building_count": len(rows)})


def buildings_sql(f: Filters, con: sqlite3.Connection, private: bool = False) -> dict[int, tuple[int, int, str | None]]:
    """SQL 參考實作：{bid: (筆數, 中位數（元）, 最近成交日)}。只供測試比對記憶體快取用。"""
    where, params = f.where(private=private)
    prices: dict[int, list[int]] = defaultdict(list)
    last: dict[int, str] = {}
    for bid, price, d in con.execute(f"SELECT t.bid, {f.price_col}, t.tx_date FROM transactions t WHERE {where}", params):
        if price is None:
            continue
        prices[bid].append(price)
        if d and d > last.get(bid, ""):
            last[bid] = d
    return {b: (len(v), _median_low(v), last.get(b)) for b, v in prices.items()}


def _json(obj) -> Response:
    """十幾萬列時 FastAPI 預設的 jsonable_encoder 太慢，直接 json.dumps。"""
    return Response(json.dumps(obj, ensure_ascii=False, separators=(",", ":")), media_type="application/json")


@router.get("/api/buildings/{bid}")
def building(bid: int, request: Request, f: Filters = Depends(get_filters), con: sqlite3.Connection = Depends(get_db)):
    b = con.execute("SELECT * FROM buildings WHERE bid = ?", (bid,)).fetchone()
    if not b:
        raise HTTPException(404, "找不到這棟建物")
    where, params = f.where(private=is_private(request))
    matched = {r[0] for r in con.execute(f"SELECT t.id FROM transactions t WHERE t.bid = ? AND {where}", [bid, *params])}
    tx = [
        {**{k: r[k] for k in ("id", "tx_date", "tx_type", "floor", "floor_num", "total_floors", "area_ping",
                              "area_ex_parking_ping", "rooms", "halls", "baths", "total_price", "parking_price",
                              "price_ex_parking", "unit_price_ping", "has_parking", "is_special", "is_cancelled",
                              "note", "age_years")},
         "matches_filter": r["id"] in matched}
        for r in con.execute("SELECT * FROM transactions WHERE bid = ? ORDER BY tx_date DESC", (bid,))
    ]
    nm = con.execute("SELECT name, source FROM building_names WHERE building_key = ?", (b["building_key"],)).fetchone() \
        if con.execute("SELECT 1 FROM sqlite_master WHERE name = 'building_names'").fetchone() else None
    community = nm[0] if nm else None
    links = [dict(r) for r in con.execute(
        "SELECT id, url, scope, matched_by FROM listing_links WHERE building_key = ? ORDER BY id", (b["building_key"],))]
    body = {
        "bid": b["bid"], "building_key": b["building_key"], "city": b["city"], "district": b["district"],
        "address": b["address_display"], "lat": b["lat"], "lng": b["lng"], "geo_source": b["geo_source"],
        "building_type": b["building_type"], "total_floors": b["total_floors"], "completed_date": b["completed_date"], "age_now": age_now(b["completed_date"]),
        "project_name": b["project_name"], "community_name": community, "community_source": nm[1] if nm else None,
        "transactions": tx, "listing_links": links,
        "external": links_for(b["city"], b["district"], b["address_display"], b["project_name"] or community, b["lat"], b["lng"]),
    }
    if is_private(request):  # 照片只在私人模式回傳（後端判斷）
        body["photos"] = [{"id": r[0], "url": f"/api/admin/photos/{r[0]}", "scope": r[1], "source_url": r[2], "transaction_id": r[3], "added_at": r[4]}
                          for r in con.execute("SELECT id, scope, source_url, transaction_id, added_at FROM photos "
                                               "WHERE building_key = ? ORDER BY id", (b["building_key"],))]
    return body
