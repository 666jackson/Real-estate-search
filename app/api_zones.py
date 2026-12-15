"""/api/zones: neighbourhood zones with transaction counts under the current filters (zone filter ignored)."""
from __future__ import annotations

import sqlite3
import numpy as np
from fastapi import APIRouter, Depends

from app.db import get_db
from app.api_buildings import _bid_set
from app.fastindex import get_index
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
    """Zones are only meaningful inside districts, so an empty district filter returns no zones."""
    if not f.district:
        return {"zones": [], "tx_count": 0}
    idx = get_index(con)
    linked = _bid_set(con, "listing_links")
    m = idx.mask(f, np.fromiter(linked, np.int32, len(linked)), np.zeros(0, np.int32), False,
                 skip_zone=True) & (idx.zone >= 0)
    counts = np.bincount(idx.zone[m], minlength=len(idx.zone_names))
    types = _zone_types(con)
    out = [{"zone": idx.zone_names[i], "type": types.get(idx.zone_names[i], "other"), "count": int(c)}
           for i, c in enumerate(counts.tolist()) if c]
    out.sort(key=lambda z: (TYPE_ORDER.get(z["type"], 9), -z["count"]))
    return {"zones": out, "tx_count": int(m.sum())}
