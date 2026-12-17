"""篩選參數 → SQL WHERE（/api/transactions、/api/buildings、/api/stats/* 共用）。"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field

from fastapi import Query

# 建物型態篩選用前綴比對：原始值如「住宅大樓(11層含以上有電梯)」
BUILDING_TYPES = ["住宅大樓", "華廈", "公寓", "套房", "透天厝", "店面", "辦公商業大樓", "廠辦", "工廠", "其他"]


def age_cutoff(age_max: float, today: dt.date | None = None) -> str:
    """屋齡 = 今天 − 建築完成年月（同一棟每筆成交都相同）。屋齡 ≤ age_max ⇔ completed_date ≥ 回傳日期。"""
    today = today or dt.date.today()
    days = round(age_max * 365.2425)
    return (today - dt.timedelta(days=days)).isoformat()


@dataclass
class Filters:
    city: list[str] = field(default_factory=list)
    district: list[str] = field(default_factory=list)
    price_min: float | None = None       # 萬元
    price_max: float | None = None       # 萬元
    include_parking: bool = False        # true → 用 total_price
    area_min: float | None = None        # 坪（扣車位）
    area_max: float | None = None
    rooms: list[int] = field(default_factory=list)   # 可複選；4 = 4 房以上
    age_max: float | None = None         # 目前屋齡上限（今天 − 完工年月）；預售屋／完工年不詳不排除
    date_from: str | None = None         # YYYY-MM
    date_to: str | None = None
    building_type: list[str] = field(default_factory=list)  # 可複選
    tx_type: str | None = None           # 買賣 / 預售屋
    include_special: bool = False
    include_cancelled: bool = False
    photo_filter: str = "all"            # all / has_link / has_photo
    bbox: str | None = None              # west,south,east,north
    unit_min: float | None = None        # 萬元/坪（扣車位單價）
    unit_max: float | None = None
    halls: list[int] = field(default_factory=list)   # 可複選；2 = 2 廳以上
    baths: list[int] = field(default_factory=list)   # 可複選；3 = 3 衛以上
    parking: str = "any"                 # any / yes / no
    zone: list[str] = field(default_factory=list)    # neighbourhood zones (building_zones.zone), multi

    @property
    def price_col(self) -> str:
        return "t.total_price" if self.include_parking else "t.price_ex_parking"

    def where(self, *, skip_price: bool = False, private: bool = False, skip_zone: bool = False) -> tuple[str, list]:
        """回傳 (WHERE 子句, 參數)。表別名固定為 t（transactions）。"""
        w, p = ["t.lat IS NOT NULL"], []

        def add(cond: str, *vals):
            w.append(cond)
            p.extend(vals)

        if self.city:
            add(f"t.city IN ({','.join('?' * len(self.city))})", *self.city)
        if self.district:
            add(f"t.district IN ({','.join('?' * len(self.district))})", *self.district)
        if not skip_price:
            if self.price_min is not None:
                add(f"{self.price_col} >= ?", int(self.price_min * 10_000))
            if self.price_max is not None:
                add(f"{self.price_col} <= ?", int(self.price_max * 10_000))
        if self.area_min is not None:
            add("t.area_ex_parking_ping >= ?", self.area_min)
        if self.area_max is not None:
            add("t.area_ex_parking_ping <= ?", self.area_max)
        def multi(col: str, vals: list[int], top: int):
            if not vals:
                return
            exact = sorted({v for v in vals if v < top})
            parts = []
            if exact:
                parts.append(f"{col} IN ({','.join('?' * len(exact))})")
            if any(v >= top for v in vals):
                parts.append(f"{col} >= {top}")
            add("(" + " OR ".join(parts) + ")", *exact)

        multi("t.rooms", self.rooms, 4)
        multi("t.halls", self.halls, 2)
        multi("t.baths", self.baths, 3)
        if self.unit_min is not None:
            add("t.unit_price_ping >= ?", self.unit_min * 10_000)
        if self.unit_max is not None:
            add("t.unit_price_ping <= ?", self.unit_max * 10_000)
        if self.parking == "yes":
            add("t.has_parking = 1")
        elif self.parking == "no":
            add("t.has_parking = 0")
        if self.age_max is not None:
            add("(t.completed_date IS NULL OR t.completed_date >= ?)", age_cutoff(self.age_max))
        if self.date_from:
            add("t.tx_date >= ?", f"{self.date_from}-01")
        if self.date_to:
            add("t.tx_date <= ?", f"{self.date_to}-31")
        if self.building_type:
            parts, vals = [], []
            for bt in self.building_type:
                if bt == "其他":
                    parts.append("(t.building_type IS NULL OR " + " AND ".join(["t.building_type NOT LIKE ?"] * (len(BUILDING_TYPES) - 1)) + ")")
                    vals += [f"{b}%" for b in BUILDING_TYPES[:-1]]
                elif bt in BUILDING_TYPES:
                    parts.append("t.building_type LIKE ?")
                    vals.append(f"{bt}%")
            add("(" + (" OR ".join(parts) or "0") + ")", *vals)
        if self.tx_type:
            add("t.tx_type = ?", self.tx_type)
        # 一律寫出 is_special / is_cancelled 條件，讓查詢能用覆蓋索引
        add("t.is_special IN (0, 1)" if self.include_special else "t.is_special = 0")
        add("t.is_cancelled IN (0, 1)" if self.include_cancelled else "t.is_cancelled = 0")
        pf = self.photo_filter
        if pf == "has_photo" and not private:  # 公開模式收到 has_photo 視為 all
            pf = "all"
        if pf == "has_link":
            add("t.building_key IN (SELECT building_key FROM listing_links)")
        elif pf == "has_photo":
            add("t.building_key IN (SELECT building_key FROM photos)")
        if self.bbox:
            west, south, east, north = map(float, self.bbox.split(","))
            add("t.lat BETWEEN ? AND ? AND t.lng BETWEEN ? AND ?", south, north, west, east)
        if self.zone and not skip_zone:
            add(f"t.building_key IN (SELECT building_key FROM building_zones WHERE zone IN ({','.join('?' * len(self.zone))}))",
                *self.zone)
        return " AND ".join(w), p


def _month(v: str | None) -> str | None:
    if v and not re.fullmatch(r"\d{4}-\d{2}", v):
        raise ValueError("日期格式應為 YYYY-MM")
    return v or None


def get_filters(
    city: list[str] = Query(default=[]),
    district: list[str] = Query(default=[]),
    price_min: float | None = None,
    price_max: float | None = None,
    include_parking: bool = False,
    area_min: float | None = None,
    area_max: float | None = None,
    rooms: list[int] = Query(default=[]),
    age_max: float | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    building_type: list[str] = Query(default=[]),
    tx_type: str | None = Query(default=None, pattern="^(買賣|預售屋)$"),
    include_special: bool = False,
    include_cancelled: bool = False,
    photo_filter: str = Query(default="all", pattern="^(all|has_link|has_photo)$"),
    bbox: str | None = Query(default=None, pattern=r"^-?[\d.]+,-?[\d.]+,-?[\d.]+,-?[\d.]+$"),
    unit_min: float | None = None,
    unit_max: float | None = None,
    halls: list[int] = Query(default=[]),
    baths: list[int] = Query(default=[]),
    parking: str = Query(default="any", pattern="^(any|yes|no)$"),
    zone: list[str] = Query(default=[], max_length=60),
) -> Filters:
    for name, vals, hi in (("rooms", rooms, 4), ("halls", halls, 2), ("baths", baths, 3)):
        if any(v < 0 or v > hi for v in vals):
            from fastapi import HTTPException
            raise HTTPException(422, f"{name} 只能是 0–{hi}（{hi} 代表 {hi} 以上）")
    return Filters(city, district, price_min, price_max, include_parking, area_min, area_max, rooms, age_max,
                   _month(date_from), _month(date_to), [b for b in building_type if b], tx_type, include_special,
                   include_cancelled, photo_filter, bbox, unit_min, unit_max, halls, baths, parking,
                   [z for z in zone if z][:50])
