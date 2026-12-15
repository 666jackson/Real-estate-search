"""寫入 SQLite：data/interim/transactions.csv + geocode_cache → data/realprice.db

- transactions：CLAUDE.md 規格欄位，另加 address_key、floor_num、is_cancelled、bid（建物整數 id）。
- buildings：依 building_key 彙整的建物主檔（座標、門牌、總樓層…），供 API 使用。
- geocode_cache / geocode_failed：由 etl/geocode.py 產生，這裡只讀取。
- listing_links / photos：第二階段使用，只建立空表，既有資料不動。

每次執行重建 transactions 與 buildings（冪等）。

用法：python -m etl.load
"""
from __future__ import annotations

import csv
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TX_CSV = ROOT / "data" / "interim" / "transactions.csv"
DB_PATH = ROOT / "data" / "realprice.db"

SCHEMA = """
DROP TABLE IF EXISTS transactions;
DROP TABLE IF EXISTS buildings;

CREATE TABLE transactions (
  id TEXT PRIMARY KEY,           -- 原始「編號」
  city TEXT NOT NULL,            -- 台北市 / 新北市
  district TEXT NOT NULL,
  address_range TEXT,
  address_key TEXT,              -- 到「號」為止的建物門牌（geocode_cache 的 key）
  building_key TEXT,
  bid INTEGER,                   -- buildings.bid
  lat REAL, lng REAL,
  tx_date DATE,
  tx_type TEXT,                  -- 買賣 / 預售屋
  project_name TEXT,
  building_type TEXT,
  floor TEXT,
  floor_num INTEGER,             -- 代表樓層（樓中樓取下層；地下為負）
  total_floors INTEGER,
  completed_date DATE,
  age_years REAL,                -- 可能為負（預售屋完工後過戶），見 README
  rooms INTEGER, halls INTEGER, baths INTEGER,
  area_ping REAL,
  area_ex_parking_ping REAL,
  total_price INTEGER,
  parking_price INTEGER,
  price_ex_parking INTEGER,
  unit_price_ping INTEGER,
  has_parking INTEGER,
  is_special INTEGER,
  is_cancelled INTEGER,          -- 預售屋已解約
  note TEXT,
  source_file TEXT
);

CREATE TABLE buildings (
  bid INTEGER PRIMARY KEY,
  building_key TEXT UNIQUE NOT NULL,
  city TEXT, district TEXT,
  address_key TEXT,
  address_display TEXT,          -- 顯示用門牌（去樓層）
  lat REAL, lng REAL,
  geo_source TEXT,
  building_type TEXT,
  total_floors INTEGER,
  completed_date DATE,
  project_name TEXT,
  tx_count INTEGER
);

CREATE TABLE IF NOT EXISTS geocode_cache (address_key TEXT PRIMARY KEY, lat REAL, lng REAL, source TEXT, updated_at TIMESTAMP);
CREATE TABLE IF NOT EXISTS geocode_failed (address_key TEXT PRIMARY KEY, raw_address TEXT, reason TEXT);

CREATE TABLE IF NOT EXISTS listing_links (
  id INTEGER PRIMARY KEY,
  building_key TEXT,
  url TEXT NOT NULL,
  scope TEXT CHECK (scope IN ('same_unit','same_community')),
  matched_by TEXT,
  created_at TIMESTAMP
);
CREATE TABLE IF NOT EXISTS photos (
  id INTEGER PRIMARY KEY,
  building_key TEXT,
  transaction_id TEXT,
  file_path TEXT NOT NULL,
  source_url TEXT,
  scope TEXT CHECK (scope IN ('same_unit','same_community')),
  added_at TIMESTAMP
);
"""

INDEXES = """
CREATE INDEX idx_tx_city_district ON transactions(city, district);
CREATE INDEX idx_tx_price ON transactions(price_ex_parking);
CREATE INDEX idx_tx_total_price ON transactions(total_price);
CREATE INDEX idx_tx_date ON transactions(tx_date);
CREATE INDEX idx_tx_building ON transactions(building_key);
CREATE INDEX idx_tx_bid ON transactions(bid);
CREATE INDEX idx_tx_latlng ON transactions(lat, lng);
CREATE INDEX idx_b_latlng ON buildings(lat, lng);
-- 覆蓋索引：總價區間查詢不必回表（1000–3000 萬：0.81s → 0.2s）
CREATE INDEX idx_cover_ex ON transactions(price_ex_parking, is_special, is_cancelled, bid, tx_date, lat, lng) WHERE lat IS NOT NULL;
CREATE INDEX idx_cover_total ON transactions(total_price, is_special, is_cancelled, bid, tx_date, lat, lng) WHERE lat IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_links_bkey ON listing_links(building_key);
CREATE INDEX IF NOT EXISTS idx_photos_bkey ON photos(building_key);
"""

COLS = ["id", "city", "district", "address_range", "address_key", "building_key", "bid", "lat", "lng",
        "tx_date", "tx_type", "project_name", "building_type", "floor", "floor_num", "total_floors",
        "completed_date", "age_years", "rooms", "halls", "baths", "area_ping", "area_ex_parking_ping",
        "total_price", "parking_price", "price_ex_parking", "unit_price_ping", "has_parking",
        "is_special", "is_cancelled", "note", "source_file"]
INT_COLS = {"floor_num", "total_floors", "rooms", "halls", "baths", "total_price", "parking_price",
            "price_ex_parking", "unit_price_ping", "has_parking", "is_special", "is_cancelled"}
REAL_COLS = {"age_years", "area_ping", "area_ex_parking_ping"}


def conv(col: str, v: str):
    if v == "":
        return None
    if col in INT_COLS:
        return int(v)
    if col in REAL_COLS:
        return float(v)
    return v


def display_address(address_key: str, district: str) -> str:
    """address_key『大安區忠孝東路四段195號』→ 顯示用『忠孝東路四段195號』；無門牌號者取原始字串。"""
    if "|" in address_key:
        return address_key.split("|", 1)[1]
    return address_key.removeprefix(district)


def run() -> int:
    t0 = time.time()
    con = sqlite3.connect(DB_PATH)
    con.execute("PRAGMA journal_mode = WAL")
    geo = {k: (lat, lng, src) for k, lat, lng, src in con.execute("SELECT address_key, lat, lng, source FROM geocode_cache")}
    if not geo:
        print("geocode_cache 是空的，請先執行 python -m etl.geocode")
        return 1
    con.executescript(SCHEMA)

    # 先掃一次決定建物主檔
    bids: dict[str, int] = {}
    binfo: dict[str, dict] = {}
    btype: dict[str, Counter] = defaultdict(Counter)
    bproj: dict[str, Counter] = defaultdict(Counter)
    n_csv = 0
    with TX_CSV.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            n_csv += 1
            k = r["building_key"]
            if k not in bids:
                bids[k] = len(bids) + 1
                binfo[k] = {"city": r["city"], "district": r["district"], "address_key": r["address_key"],
                            "total_floors": r["total_floors"] or None, "completed_date": r["completed_date"] or None, "n": 0}
            binfo[k]["n"] += 1
            if r["building_type"]:
                btype[k][r["building_type"]] += 1
            if r["project_name"]:
                bproj[k][r["project_name"]] += 1

    brows = []
    for k, bid in bids.items():
        b = binfo[k]
        g = geo.get(b["address_key"])
        brows.append((bid, k, b["city"], b["district"], b["address_key"], display_address(b["address_key"], b["district"]),
                      g[0] if g else None, g[1] if g else None, g[2] if g else None,
                      btype[k].most_common(1)[0][0] if btype[k] else None,
                      int(b["total_floors"]) if b["total_floors"] else None, b["completed_date"],
                      bproj[k].most_common(1)[0][0] if bproj[k] else None, b["n"]))
    con.executemany(f"INSERT INTO buildings VALUES ({','.join('?' * 14)})", brows)

    # 寫入成交
    ph = ",".join("?" * len(COLS))
    batch, n_db, n_geo = [], 0, 0
    with TX_CSV.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            g = geo.get(r["address_key"])
            r["lat"], r["lng"] = (str(g[0]), str(g[1])) if g else ("", "")
            r["bid"] = str(bids[r["building_key"]])
            row = [conv(c, r[c]) for c in COLS]
            row[COLS.index("lat")] = g[0] if g else None
            row[COLS.index("lng")] = g[1] if g else None
            row[COLS.index("bid")] = bids[r["building_key"]]
            batch.append(row)
            n_geo += bool(g)
            if len(batch) >= 50_000:
                con.executemany(f"INSERT INTO transactions VALUES ({ph})", batch)
                n_db += len(batch)
                batch.clear()
    con.executemany(f"INSERT INTO transactions VALUES ({ph})", batch)
    n_db += len(batch)
    con.executescript(INDEXES)
    con.execute("ANALYZE")
    con.commit()

    # ---- 對帳
    db_count = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    dup_ids = con.execute("SELECT COUNT(*) - COUNT(DISTINCT id) FROM transactions").fetchone()[0]
    report_line = next((ln for ln in (ROOT / "data" / "interim" / "parse_report.txt").read_text(encoding="utf-8").splitlines()
                        if ln.startswith("= 輸出筆數")), "")
    print("===== 對帳 =====")
    print(f"parse 報告  {report_line.strip()}")
    print(f"CSV 筆數                {n_csv:>10,}")
    print(f"DB transactions         {db_count:>10,}  {'✓' if db_count == n_csv else '✗ 不一致'}")
    print(f"DB 編號重複              {dup_ids:>10,}  {'✓' if dup_ids == 0 else '✗'}")
    print(f"有座標                  {n_geo:>10,}  ({n_geo / n_csv:.1%})")
    print("\n依縣市、類型（筆數 / 有座標）：")
    for city, t, n, g in con.execute("SELECT city, tx_type, COUNT(*), COUNT(lat) FROM transactions GROUP BY 1, 2"):
        print(f"  {city} {t}：{n:>9,} / {g:>9,}（{g / n:.1%}）")
    nb, nbg = con.execute("SELECT COUNT(*), COUNT(lat) FROM buildings").fetchone()
    print(f"\n建物 {nb:,} 棟，有座標 {nbg:,}（{nbg / nb:.1%}）")
    print(f"耗時 {time.time() - t0:.0f}s；{DB_PATH}（{DB_PATH.stat().st_size / 1e6:.0f} MB）")
    con.close()
    return 0 if db_count == n_csv and dup_ids == 0 else 1


if __name__ == "__main__":
    sys.exit(run())
