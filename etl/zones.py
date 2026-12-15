"""生活圈分區：建物 → 最近捷運站（500 公尺內）→ building_zones 表。

資料來源（政府資料開放授權條款－第1版，須標示出處）：
- 臺北大眾捷運股份有限公司「臺北捷運車站出入口座標」 data.gov.tw/dataset/128428
  欄位：項次、出入口名稱（例：頂埔站出口1）、出入口編號、經度、緯度、是否為無障礙用
  檔案編碼 Big5。

車站位置 = 該站所有出入口座標的平均。距離 = 建物座標到車站位置的大圓距離。
（以出入口平均代表車站，對大型轉乘站會有數十公尺誤差，以 500 公尺生活圈而言可接受。）

尚未涵蓋：機場捷運新北段、淡海輕軌、安坑輕軌（無開放座標資料，需 TDX）。
之後的分區層級（景點、公園、學校、醫院、主要道路）會寫入同一張表的 zone_type。

寫入：
- mrt_stations(name, lat, lng, n_exits)
- building_zones(building_key, zone, zone_type, dist_m)
  zone_type = 'mrt'；500 公尺內無捷運站的建物不寫入（之後由其他層級補）。
etl.load 之後要重跑本程式（building_key 可能變）。
用法：python -m etl.zones
"""
from __future__ import annotations

import csv
import io
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "raw" / "poi"
DB = ROOT / "data" / "realprice.db"
REPORT = ROOT / "data" / "interim" / "zones_report.txt"
MRT_RADIUS_M = 500
EARTH_R = 6_371_000.0


def load_mrt_stations(path: Path = SRC / "mrt_exits.csv") -> list[tuple[str, float, float, int]]:
    text = path.read_bytes().decode("big5")
    rows = list(csv.reader(io.StringIO(text)))
    head = rows[0]
    i_name, i_lng, i_lat = head.index("出入口名稱"), head.index("經度"), head.index("緯度")
    pts: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for r in rows[1:]:
        m = re.match(r"(.+?站)", r[i_name].strip())
        if not m:
            raise ValueError(f"無法解析出入口名稱：{r[i_name]!r}")
        lat, lng = float(r[i_lat]), float(r[i_lng])
        if not (24.6 < lat < 25.4 and 121.2 < lng < 122.1):
            raise ValueError(f"座標超出大台北範圍：{r}")
        pts[m.group(1)].append((lat, lng))
    return sorted((name, float(np.mean([p[0] for p in v])), float(np.mean([p[1] for p in v])), len(v))
                  for name, v in pts.items())


def haversine_m(lat1, lng1, lat2, lng2):
    """向量化大圓距離（公尺）。參數可為 numpy 陣列，會廣播。"""
    p1, p2 = np.radians(lat1), np.radians(lat2)
    dp, dl = p2 - p1, np.radians(lng2) - np.radians(lng1)
    a = np.sin(dp / 2) ** 2 + np.cos(p1) * np.cos(p2) * np.sin(dl / 2) ** 2
    return 2 * EARTH_R * np.arcsin(np.sqrt(a))


def nearest(lat: np.ndarray, lng: np.ndarray, st_lat: np.ndarray, st_lng: np.ndarray,
            chunk: int = 20000) -> tuple[np.ndarray, np.ndarray]:
    idx = np.empty(len(lat), dtype=np.int32)
    dist = np.empty(len(lat), dtype=np.float64)
    for s in range(0, len(lat), chunk):
        d = haversine_m(lat[s:s + chunk, None], lng[s:s + chunk, None], st_lat[None, :], st_lng[None, :])
        idx[s:s + chunk] = d.argmin(axis=1)
        dist[s:s + chunk] = d[np.arange(d.shape[0]), idx[s:s + chunk]]
    return idx, dist


def main() -> None:
    stations = load_mrt_stations()
    st_lat = np.array([s[1] for s in stations])
    st_lng = np.array([s[2] for s in stations])

    con = sqlite3.connect(DB)
    b = con.execute("""
        SELECT building_key, AVG(lat), AVG(lng), MIN(city), MIN(district), COUNT(*)
        FROM transactions
        WHERE building_key IS NOT NULL AND lat IS NOT NULL AND lng IS NOT NULL
        GROUP BY building_key""").fetchall()
    keys = [r[0] for r in b]
    lat = np.array([r[1] for r in b]); lng = np.array([r[2] for r in b])
    idx, dist = nearest(lat, lng, st_lat, st_lng)
    hit = dist <= MRT_RADIUS_M

    con.execute("DROP TABLE IF EXISTS mrt_stations")
    con.execute("CREATE TABLE mrt_stations (name TEXT PRIMARY KEY, lat REAL, lng REAL, n_exits INTEGER)")
    con.executemany("INSERT INTO mrt_stations VALUES (?,?,?,?)", stations)
    con.execute("DROP TABLE IF EXISTS building_zones")
    con.execute("""CREATE TABLE building_zones (
        building_key TEXT PRIMARY KEY, zone TEXT NOT NULL, zone_type TEXT NOT NULL, dist_m INTEGER)""")
    con.executemany("INSERT INTO building_zones VALUES (?,?,?,?)",
                    [(keys[i], stations[idx[i]][0], "mrt", int(round(dist[i]))) for i in np.flatnonzero(hit)])
    con.execute("CREATE INDEX idx_bz_zone ON building_zones(zone)")
    con.commit()

    # 報告：建物數與成交筆數兩種覆蓋率，分縣市、行政區
    ntx = np.array([r[5] for r in b])
    by_d: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0, 0, 0])
    for i, r in enumerate(b):
        v = by_d[(r[3], r[4])]
        v[0] += 1; v[1] += int(hit[i]); v[2] += int(ntx[i]); v[3] += int(ntx[i]) * int(hit[i])
    per_st = Counter(stations[idx[i]][0] for i in np.flatnonzero(hit))
    lines = [
        f"捷運站 {len(stations)} 站（出入口 {sum(s[3] for s in stations)} 個）；半徑 {MRT_RADIUS_M} m",
        f"建物 {len(keys):,} 棟，500 m 內有捷運站 {hit.sum():,} 棟（{hit.mean():.1%}）",
        f"成交 {ntx.sum():,} 筆，在捷運生活圈內 {ntx[hit].sum():,} 筆（{ntx[hit].sum() / ntx.sum():.1%}）",
        "", "縣市 行政區 建物 捷運圈建物 覆蓋率(棟) 覆蓋率(成交)",
    ]
    for (c, d), v in sorted(by_d.items(), key=lambda kv: -kv[1][3] / max(kv[1][2], 1)):
        lines.append(f"{c} {d} {v[0]:,} {v[1]:,} {v[1] / v[0]:.0%} {v[3] / max(v[2], 1):.0%}")
    lines += ["", "各站建物數（多→少）："] + [f"{n} {k}" for n, k in per_st.most_common()]
    lines += ["", "無任何建物落在 500 m 內的站：" + "、".join(s[0] for s in stations if s[0] not in per_st)]
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:3]))
    print(f"報告：{REPORT}")


if __name__ == "__main__":
    main()
