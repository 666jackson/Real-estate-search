"""/api/zones: neighbourhood zones with transaction counts under the current filters (zone filter ignored)."""
from __future__ import annotations

import sqlite3
import numpy as np
from fastapi import APIRouter, Depends

from app.db import get_db
from app.api_buildings import _bid_set
from app.fastindex import NULL_I, get_index
from app.filters import Filters, get_filters

router = APIRouter()
TYPE_ORDER = {"mrt": 0, "landmark": 1, "facility": 2, "road": 3, "other": 4}


_types: dict[str, str] | None = None


def _zone_types(con: sqlite3.Connection) -> dict[str, str]:
    global _types
    if _types is None:
        try:
            _types = {z: t for z, t in con.execute("SELECT DISTINCT zone, zone_type FROM building_zones")}
        except sqlite3.OperationalError:
            _types = {}
    return _types


@router.get("/api/zones")
def zones(f: Filters = Depends(get_filters), con: sqlite3.Connection = Depends(get_db)):
    """Zones inside the selected districts, for the map drill-down.

    One entry per (district, zone) so that same-named roads in different districts are placed separately.
    Each entry: zone, type, district, count, median_wan (price median, parking per include_parking),
    lat/lng (median of the zone's transactions) and bbox [w,s,e,n] (5th-95th percentile, padded).
    The zone filter itself is ignored so the list stays complete while zones are selected.
    An empty district filter returns no zones."""
    if not f.district:
        return {"zones": [], "tx_count": 0}
    idx = get_index(con)
    linked = _bid_set(con, "listing_links")
    m = idx.mask(f, np.fromiter(linked, np.int32, len(linked)), np.zeros(0, np.int32), False,
                 skip_zone=True) & (idx.zone >= 0)
    sel = np.flatnonzero(m)
    if not len(sel):
        return {"zones": [], "tx_count": 0}
    key = idx.dist[sel].astype(np.int64) * len(idx.zone_names) + idx.zone[sel]
    order = sel[np.argsort(key, kind="stable")]
    key = idx.dist[order].astype(np.int64) * len(idx.zone_names) + idx.zone[order]
    starts = np.flatnonzero(np.r_[True, key[1:] != key[:-1]])
    ends = np.r_[starts[1:], len(order)]
    price = idx.total if f.include_parking else idx.price_ex
    types = _zone_types(con)
    out = []
    for a, b in zip(starts.tolist(), ends.tolist()):
        rows = order[a:b]
        zname = idx.zone_names[idx.zone[rows[0]]]
        lat, lng = idx.lat[rows], idx.lng[rows]
        p = price[rows]
        p = p[p != NULL_I]
        w, e = np.percentile(lng, [5, 95]).tolist()
        so, no = np.percentile(lat, [5, 95]).tolist()
        pad_lng, pad_lat = max((e - w) * 0.1, 0.002), max((no - so) * 0.1, 0.002)
        out.append({
            "zone": zname, "type": types.get(zname, "other"), "district": idx.dist_names[idx.dist[rows[0]]],
            "count": int(b - a),
            "median_wan": int(round(float(np.sort(p)[(len(p) - 1) // 2]) / 10_000)) if len(p) else None,
            "lat": round(float(np.median(lat)), 5), "lng": round(float(np.median(lng)), 5),
            "bbox": [round(w - pad_lng, 5), round(so - pad_lat, 5), round(e + pad_lng, 5), round(no + pad_lat, 5)],
        })
    out.sort(key=lambda z: (TYPE_ORDER.get(z["type"], 9), -z["count"]))
    return {"zones": out, "tx_count": int(len(sel))}
