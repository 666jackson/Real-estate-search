"""Recompute transactions.is_special in place (run after load, or after editing etl/config.toml).

Rules: remark keyword / absolute price-area sanity (etl.parse.is_special_row), then a relative rule:
unit price below `relative_unit_floor` x the district-year median of the remaining normal sales.
Run: .venv/bin/python -m etl.respecial   then rebuild the KB (python -m etl.kb) and restart the server.
"""
import sqlite3
from collections import defaultdict

import numpy as np

from etl.kb import DB
from etl.parse import CONFIG, is_special_row

FLOOR = CONFIG["sanity"]["relative_unit_floor"]


def main():
    con = sqlite3.connect(DB)
    before = con.execute("SELECT SUM(is_special) FROM transactions").fetchone()[0]
    rows = con.execute("SELECT rowid, note, unit_price_ping, area_ex_parking_ping, district, substr(tx_date,1,4) "
                       "FROM transactions").fetchall()
    special = {r[0]: is_special_row(r[1], r[2], r[3]) for r in rows}
    groups = defaultdict(list)
    for rid, _, unit, _, dist, yr in rows:
        if not special[rid] and unit is not None:
            groups[(dist, yr)].append(unit)
    med = {k: float(np.median(v)) for k, v in groups.items() if len(v) >= 30}
    relative = 0
    for rid, _, unit, _, dist, yr in rows:
        if not special[rid] and unit is not None and (dist, yr) in med and unit < FLOOR * med[(dist, yr)]:
            special[rid] = True
            relative += 1
    con.executemany("UPDATE transactions SET is_special = ? WHERE rowid = ?", [(int(v), k) for k, v in special.items()])
    con.commit()
    after = con.execute("SELECT SUM(is_special) FROM transactions").fetchone()[0]
    print(f"rows {len(rows):,}  relative-price flags {relative:,}  is_special {before:,} -> {after:,}")


if __name__ == "__main__":
    main()
