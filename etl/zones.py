"""Neighbourhood zones inside each district -> building_zones table.

Each building gets exactly one zone, first tier that matches wins:
  1. mrt       nearest MRT station within 500 m
  2. landmark  nearest well-known attraction within 500 m
  3. facility  nearest park / hospital / school within 400 m
  4. road      the building's own road name (section stripped), e.g. 中正路一帶

Sources (all Taiwan government open data, Open Government Data License v1.0):
  - 臺北捷運車站出入口座標 data.gov.tw/dataset/128428 (station = mean of its exits)
  - 觀光資訊資料庫 景點 data.gov.tw/dataset/7777 (attractions, parks = class 15)
  - 教育部統計處 國小／國中／高級中等學校名錄 (addresses -> local door-plate geocoder)
  - 健保特約醫療院所名冊 data.gov.tw/dataset/168341 (hospitals only, addresses -> geocoder)
Not covered yet: Airport MRT New Taipei section, Danhai / Ankeng light rail (no open coordinates).

Run after etl.load (building_key may change):  python -m etl.zones
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from etl.geocode import build_index, locate, norm, parse_tx_address

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "raw" / "poi"
DB = ROOT / "data" / "realprice.db"
REPORT = ROOT / "data" / "interim" / "zones_report.txt"
MRT_RADIUS_M = 500
LANDMARK_RADIUS_M = 500
FACILITY_RADIUS_M = 400
EARTH_R = 6_371_000.0
CITIES = ("臺北市", "新北市")

# attraction names that are not useful as a neighbourhood reference
_LANDMARK_SKIP = re.compile(r"步道|自行車道|碼頭|車站|服務中心|風景區|國家公園|山系|瀑布|夜景|農場|古道|海岸|"
                            r"溫泉區|親山|登山|水岸|河濱|生態|保留區|遊樂區|吊橋|台車|觀景台|公司|_")
_SECTION = re.compile(r"[一二三四五六七八九十]+段$")


# ---------------------------------------------------------------- geometry
def haversine_m(lat1, lng1, lat2, lng2):
    """Vectorised great-circle distance in metres (numpy broadcasting)."""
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


# ---------------------------------------------------------------- sources
def load_mrt_stations(path: Path = SRC / "mrt_exits.csv") -> list[tuple[str, float, float, int]]:
    rows = list(csv.reader(io.StringIO(path.read_bytes().decode("big5"))))
    head = rows[0]
    i_name, i_lng, i_lat = head.index("出入口名稱"), head.index("經度"), head.index("緯度")
    pts: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for r in rows[1:]:
        m = re.match(r"(.+?站)", r[i_name].strip())
        if not m:
            raise ValueError(f"cannot parse exit name {r[i_name]!r}")
        lat, lng = float(r[i_lat]), float(r[i_lng])
        if not (24.6 < lat < 25.4 and 121.2 < lng < 122.1):
            raise ValueError(f"out of Greater Taipei: {r}")
        pts[m.group(1)].append((lat, lng))
    return sorted((name, float(np.mean([p[0] for p in v])), float(np.mean([p[1] for p in v])), len(v))
                  for name, v in pts.items())


def load_attractions(path: Path = SRC / "attractions.zip") -> tuple[list[tuple[str, float, float]], list[tuple[str, float, float]]]:
    """-> (landmarks, parks) inside Taipei / New Taipei, in service, with coordinates."""
    data = json.loads(zipfile.ZipFile(path).read("AttractionList.json").decode("utf-8-sig"))
    items = data["Attractions"] if isinstance(data, dict) and "Attractions" in data else data
    landmarks, parks = {}, {}
    for x in items:
        if (x.get("PostalAddress") or {}).get("City") not in CITIES or x.get("ServiceStatus") != 1:
            continue
        lat, lng, name = x.get("PositionLat"), x.get("PositionLon"), (x.get("AttractionName") or "").strip()
        if not (lat and lng and name) or not (24.6 < lat < 25.4 and 121.2 < lng < 122.1):
            continue
        classes = x.get("AttractionClasses") or []
        if 15 in classes or name.endswith("公園"):
            if "_" not in name and "河濱" not in name:
                parks[name] = (name, lat, lng)
        elif not _LANDMARK_SKIP.search(name) and len(name) <= 12:
            landmarks[name] = (name, lat, lng)
    return sorted(landmarks.values()), sorted(parks.values())


_ADDR = re.compile(r"^(?:\[\d+\])?(臺北市|台北市|新北市)(\S{1,4}?[區鄉鎮市])(.+)$")


def split_city_district(addr: str) -> tuple[str, str, str] | None:
    s = re.sub(r"[（(].*?[）)]", "", norm(addr)).replace("台北市", "臺北市")
    m = _ADDR.match(s)
    return (m.group(1).replace("臺北市", "台北市"), m.group(2), m.group(3)) if m else None


def load_schools() -> list[tuple[str, str]]:
    """-> [(name, address)] public & private 國小/國中/高中 in the two cities."""
    out = []
    for f in ("school_e.csv", "school_j.csv", "school_h.csv"):
        p = SRC / f
        if not p.exists():
            continue
        for r in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8-sig"))):
            if any(c in (r.get("縣市名稱") or "") for c in CITIES):
                name = re.sub(r"^(市立|國立|私立|縣立)", "", r["學校名稱"].strip())
                out.append((name, r["地址"]))
    return out


def load_hospitals(path: Path = SRC / "nhi.csv") -> list[tuple[str, str]]:
    """-> [(name, address)] hospitals (醫學中心/區域/地區, 特約類別 1-3) still under contract."""
    out = []
    for r in csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))):
        if r.get("特約類別") in ("1", "2", "3") and not (r.get("終止合約或歇業日期") or "").strip():
            addr = r["機構地址"]
            if any(c in norm(addr).replace("台北市", "臺北市") for c in CITIES):
                out.append((r["醫事機構名稱"].strip(), addr))
    return out


def geocode_named(items: list[tuple[str, str]], idx) -> tuple[list[tuple[str, float, float]], list[str]]:
    ok, failed = {}, []
    for name, addr in items:
        cd = split_city_district(addr)
        a = parse_tx_address(cd[0], cd[1], cd[1] + cd[2])[0] if cd else None
        c = locate(idx, a)[0] if a else None
        if c:
            ok.setdefault(name, (name, c[0], c[1]))
        else:
            failed.append(f"{name} {addr}")
    return sorted(ok.values()), failed


def road_zone(city: str, district: str, raw: str) -> str | None:
    a, _ = parse_tx_address(city, district, raw or "")
    if not a or not a.road:
        return None
    return _SECTION.sub("", a.road) + "一帶"


# ---------------------------------------------------------------- main
def assign(lat, lng, pois: list[tuple[str, float, float]], radius: float) -> tuple[list[str | None], np.ndarray]:
    if not pois:
        return [None] * len(lat), np.full(len(lat), np.inf)
    i, d = nearest(lat, lng, np.array([p[1] for p in pois]), np.array([p[2] for p in pois]))
    return [pois[k][0] if dd <= radius else None for k, dd in zip(i.tolist(), d.tolist())], d


def main() -> None:
    con = sqlite3.connect(DB)
    # door-plate geocoder for school / hospital addresses (district votes rebuilt from the DB)
    votes: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for city, dist, raw, n in con.execute(
            "SELECT city, district, address_range, COUNT(*) FROM transactions GROUP BY 1,2,3"):
        a, _ = parse_tx_address(city, dist, raw or "")
        if a:
            votes[(city, a.road)][norm(dist)] += n
    gidx = build_index(votes)

    stations = load_mrt_stations()
    landmarks, parks = load_attractions()
    schools, s_fail = geocode_named(load_schools(), gidx)
    hospitals, h_fail = geocode_named(load_hospitals(), gidx)
    facilities = sorted({p[0]: p for p in parks + hospitals + schools}.values())

    b = con.execute("""
        SELECT building_key, AVG(lat), AVG(lng), MIN(city), MIN(district), MIN(address_range), COUNT(*)
        FROM transactions
        WHERE building_key IS NOT NULL AND lat IS NOT NULL AND lng IS NOT NULL
        GROUP BY building_key""").fetchall()
    lat = np.array([r[1] for r in b]); lng = np.array([r[2] for r in b])
    tiers = [("mrt", *assign(lat, lng, [(s[0], s[1], s[2]) for s in stations], MRT_RADIUS_M)),
             ("landmark", *assign(lat, lng, landmarks, LANDMARK_RADIUS_M)),
             ("facility", *assign(lat, lng, facilities, FACILITY_RADIUS_M))]

    rows, kinds = [], Counter()
    for i, r in enumerate(b):
        for kind, names, dist in tiers:
            if names[i]:
                zone = ("捷運" + names[i]) if kind == "mrt" else names[i]
                rows.append((r[0], zone, kind, int(round(dist[i])))); kinds[kind] += r[6]
                break
        else:
            z = road_zone(r[3], r[4], r[5])
            rows.append((r[0], z or "其他", "road" if z else "other", None)); kinds["road" if z else "other"] += r[6]

    con.execute("DROP TABLE IF EXISTS mrt_stations")
    con.execute("CREATE TABLE mrt_stations (name TEXT PRIMARY KEY, lat REAL, lng REAL, n_exits INTEGER)")
    con.executemany("INSERT INTO mrt_stations VALUES (?,?,?,?)", stations)
    con.execute("DROP TABLE IF EXISTS zone_pois")
    con.execute("CREATE TABLE zone_pois (name TEXT, kind TEXT, lat REAL, lng REAL)")
    con.executemany("INSERT INTO zone_pois VALUES (?,?,?,?)",
                    [(s[0], "mrt", s[1], s[2]) for s in stations] + [(p[0], "landmark", p[1], p[2]) for p in landmarks]
                    + [(p[0], "park", p[1], p[2]) for p in parks] + [(p[0], "hospital", p[1], p[2]) for p in hospitals]
                    + [(p[0], "school", p[1], p[2]) for p in schools])
    con.execute("DROP TABLE IF EXISTS building_zones")
    con.execute("""CREATE TABLE building_zones (
        building_key TEXT PRIMARY KEY, zone TEXT NOT NULL, zone_type TEXT NOT NULL, dist_m INTEGER)""")
    con.executemany("INSERT INTO building_zones VALUES (?,?,?,?)", rows)
    con.execute("CREATE INDEX idx_bz_zone ON building_zones(zone)")
    con.commit()

    total = sum(r[6] for r in b)
    per_d = defaultdict(Counter)
    for r, row in zip(b, rows):
        per_d[(r[3], r[4])][row[1]] += r[6]
    lines = [
        f"POIs: MRT {len(stations)}, landmarks {len(landmarks)}, parks {len(parks)}, "
        f"hospitals {len(hospitals)} (geocode fail {len(h_fail)}), schools {len(schools)} (geocode fail {len(s_fail)})",
        f"buildings {len(b):,}, transactions {total:,}",
        "transactions by tier: " + ", ".join(f"{k} {v:,} ({v / total:.1%})" for k, v in kinds.most_common()),
        "", "district | zones | top zones (tx)"]
    for (c, d), cnt in sorted(per_d.items()):
        lines.append(f"{c}{d} | {len(cnt)} | " + "、".join(f"{z} {n}" for z, n in cnt.most_common(6)))
    lines += ["", "landmarks: " + "、".join(p[0] for p in landmarks),
              "", "hospital geocode failures:"] + h_fail[:50] + ["", "school geocode failures:"] + s_fail[:80]
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines[:3]))
    print(f"report: {REPORT}")


if __name__ == "__main__":
    main()
