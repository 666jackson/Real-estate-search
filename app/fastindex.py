"""/api/buildings 的記憶體快取（numpy）。

為什麼：總價區間查詢要彙整十幾萬棟、幾十萬筆成交並算每棟中位數。純 SQLite + Python 迴圈約 1–1.8 秒，
達不到 CLAUDE.md「< 1 秒」。這裡在第一次使用時把有座標的成交讀進 numpy 陣列，之後篩選與彙整都在記憶體做。

- SQLite 仍是唯一資料來源；本模組唯讀。重跑 etl.load 後要重啟伺服器（或呼叫 reset()）。
- 篩選語意必須與 app/filters.py 的 SQL 完全一致（含 NULL 行為），由 tests/test_fastindex.py 比對保證。
"""
from __future__ import annotations

import sqlite3
import threading

import numpy as np

from app.filters import BUILDING_TYPES, Filters, age_cutoff

NULL_I = np.iinfo(np.int64).min


def _date_int(s: str | None) -> int:
    return int(s.replace("-", "")) if s else 0  # 'YYYY-MM-DD' → YYYYMMDD；NULL → 0


class TxIndex:
    def __init__(self, con: sqlite3.Connection):
        rows = con.execute(
            "SELECT bid, price_ex_parking, total_price, tx_date, city, district, area_ex_parking_ping, rooms, "
            "completed_date, building_type, tx_type, is_special, is_cancelled, lat, lng, unit_price_ping, halls, baths, has_parking, "
            "z.zone FROM transactions t LEFT JOIN building_zones z USING (building_key) WHERE lat IS NOT NULL"
        ).fetchall() if _has_table(con, "building_zones") else [r + (None,) for r in con.execute(
            "SELECT bid, price_ex_parking, total_price, tx_date, city, district, area_ex_parking_ping, rooms, "
            "completed_date, building_type, tx_type, is_special, is_cancelled, lat, lng, unit_price_ping, halls, baths, has_parking "
            "FROM transactions WHERE lat IS NOT NULL")]
        n = len(rows)
        cols = list(zip(*rows)) if n else [[]] * 20
        self.bid = np.fromiter(cols[0], np.int32, n)
        self.price_ex = np.array([NULL_I if v is None else v for v in cols[1]], np.int64)
        self.total = np.array([NULL_I if v is None else v for v in cols[2]], np.int64)
        self.date = np.fromiter((_date_int(v) for v in cols[3]), np.int32, n)
        self.city_names = sorted(set(cols[4]))
        self.city = np.fromiter((self.city_names.index(v) for v in cols[4]), np.int8, n)
        self.dist_names = sorted(set(cols[5]))
        dmap = {d: i for i, d in enumerate(self.dist_names)}
        self.dist = np.fromiter((dmap[v] for v in cols[5]), np.int16, n)
        self.area = np.array([np.nan if v is None else v for v in cols[6]], np.float64)
        self.rooms = np.array([-1 if v is None else v for v in cols[7]], np.int16)
        self.done = np.fromiter((_date_int(v) for v in cols[8]), np.int32, n)  # 完工日 YYYYMMDD；NULL → 0
        # 建物型態：前綴分類；NULL 或不符任何前綴 → 「其他」
        cats = BUILDING_TYPES[:-1]

        def btcat(v):
            if v:
                for i, c in enumerate(cats):
                    if v.startswith(c):
                        return i
            return len(cats)
        self.btype = np.fromiter((btcat(v) for v in cols[9]), np.int8, n)
        self.presale = np.fromiter((v == "預售屋" for v in cols[10]), bool, n)
        self.special = np.fromiter(cols[11], np.int8, n)
        self.cancelled = np.fromiter(cols[12], np.int8, n)
        self.lat = np.fromiter(cols[13], np.float64, n)
        self.lng = np.fromiter(cols[14], np.float64, n)
        self.unit = np.array([np.nan if v is None else v for v in cols[15]], np.float64)
        self.halls = np.array([-1 if v is None else v for v in cols[16]], np.int32)
        self.baths = np.array([-1 if v is None else v for v in cols[17]], np.int32)
        self.parking = np.array([-1 if v is None else v for v in cols[18]], np.int8)
        self.zone_names = sorted({v for v in cols[19] if v})
        zmap = {z: i for i, z in enumerate(self.zone_names)}
        self.zone = np.fromiter((zmap.get(v, -1) for v in cols[19]), np.int32, n)

    def mask(self, f: Filters, linked_bids: np.ndarray | None, photo_bids: np.ndarray | None,
             private: bool, skip_price: bool = False, skip_zone: bool = False) -> np.ndarray:
        m = np.ones(len(self.bid), bool)
        if f.city:
            m &= np.isin(self.city, [self.city_names.index(c) for c in f.city if c in self.city_names])
        if f.district:
            m &= np.isin(self.dist, [self.dist_names.index(d) for d in f.district if d in self.dist_names])
        price = self.total if f.include_parking else self.price_ex
        if not skip_price:
            if f.price_min is not None:
                m &= (price != NULL_I) & (price >= int(f.price_min * 10_000))
            if f.price_max is not None:
                m &= (price != NULL_I) & (price <= int(f.price_max * 10_000))
        with np.errstate(invalid="ignore"):
            if f.area_min is not None:
                m &= self.area >= f.area_min          # NaN → False，與 SQL NULL 相同
            if f.area_max is not None:
                m &= self.area <= f.area_max
            if f.age_max is not None:
                m &= (self.done == 0) | (self.done >= _date_int(age_cutoff(f.age_max)))
        for arr, vals, top in ((self.rooms, f.rooms, 4), (self.halls, f.halls, 2), (self.baths, f.baths, 3)):
            if vals:
                mm = np.isin(arr, [v for v in vals if v < top])
                if any(v >= top for v in vals):
                    mm |= arr >= top
                m &= mm
        with np.errstate(invalid="ignore"):
            if f.unit_min is not None:
                m &= self.unit >= f.unit_min * 10_000
            if f.unit_max is not None:
                m &= self.unit <= f.unit_max * 10_000
        if f.parking == "yes":
            m &= self.parking == 1
        elif f.parking == "no":
            m &= self.parking == 0
        if f.date_from:
            m &= (self.date != 0) & (self.date >= int(f.date_from.replace("-", "")) * 100 + 1)
        if f.date_to:
            m &= (self.date != 0) & (self.date <= int(f.date_to.replace("-", "")) * 100 + 31)
        if f.building_type:
            m &= np.isin(self.btype, [BUILDING_TYPES.index(b) for b in f.building_type if b in BUILDING_TYPES])
        if f.tx_type:
            m &= self.presale if f.tx_type == "預售屋" else ~self.presale
        if not f.include_special:
            m &= self.special == 0
        if not f.include_cancelled:
            m &= self.cancelled == 0
        pf = "all" if (f.photo_filter == "has_photo" and not private) else f.photo_filter
        if pf == "has_link":
            m &= np.isin(self.bid, linked_bids if linked_bids is not None else [])
        elif pf == "has_photo":
            m &= np.isin(self.bid, photo_bids if photo_bids is not None else [])
        if f.bbox:
            w, s, e, nn = map(float, f.bbox.split(","))
            m &= (self.lat >= s) & (self.lat <= nn) & (self.lng >= w) & (self.lng <= e)
        if f.zone and not skip_zone:
            zmap = {z: i for i, z in enumerate(self.zone_names)}
            m &= np.isin(self.zone, [zmap[z] for z in f.zone if z in zmap])
        return m

    def aggregate(self, f: Filters, m: np.ndarray):
        """回傳 (bid, lat, lng, count, median_low, last_date) 各陣列。"""
        price = self.total if f.include_parking else self.price_ex
        sel = np.flatnonzero(m & (price != NULL_I))  # 與 SQL 版一致：價格 NULL 不計入
        if not len(sel):
            return None
        order = sel[np.lexsort((price[sel], self.bid[sel]))]
        b = self.bid[order]
        starts = np.flatnonzero(np.r_[True, b[1:] != b[:-1]])
        counts = np.diff(np.r_[starts, len(b)])
        med = price[order][starts + (counts - 1) // 2]
        last = np.maximum.reduceat(self.date[order], starts)
        return b[starts], self.lat[order][starts], self.lng[order][starts], counts, med, last


def _has_table(con: sqlite3.Connection, name: str) -> bool:
    return con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


_lock = threading.Lock()
_index: TxIndex | None = None


def get_index(con: sqlite3.Connection) -> TxIndex:
    global _index
    if _index is None:
        with _lock:
            if _index is None:
                _index = TxIndex(con)
    return _index


def reset() -> None:
    global _index
    _index = None
