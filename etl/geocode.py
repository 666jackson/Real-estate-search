"""門牌 → 座標（本機比對政府開放門牌坐標資料）

定位來源（皆為「政府資料開放授權條款－第1版」，免費、可儲存與再利用，使用時須標示出處）：
- 臺北市政府民政局「臺北市門牌位置數值資料」 https://data.gov.tw/dataset/155472
- 新北市政府民政局「新北市門牌位置數值資料」 https://data.gov.tw/dataset/168887
坐標為 TWD97 TM2（EPSG:3826），本程式自行換算為 WGS84 經緯度（TWD97 與 WGS84 差異 < 1 公尺）。

本程式不呼叫任何線上定位服務（不使用 Google Geocoding，因其結果不得永久儲存）。

流程：
1. 讀兩市門牌資料，以「行政區｜街路段｜巷｜弄｜號」建索引（同門牌各樓層同座標）。
2. 實價登錄門牌去掉縣市、行政區、里鄰、樓層 → 建物門牌（address_key）。
3. 比對順序：完整號（含「之」）→ 主號 → 同巷弄同單雙號最近門牌（±20 號內）。
4. 成功寫 geocode_cache，失敗寫 geocode_failed。

用法：
  python -m etl.geocode --sample 2000   # 抽樣驗證，只印結果不寫資料庫
  python -m etl.geocode                 # 全部，寫入 data/realprice.db
"""
from __future__ import annotations

import argparse
import bisect
import csv
import datetime as dt
import math
import random
import re
import sqlite3
import statistics
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADDR_DIR = ROOT / "data" / "raw" / "address"
TX_CSV = ROOT / "data" / "interim" / "transactions.csv"
DB_PATH = ROOT / "data" / "realprice.db"

SOURCES = {
    "台北市": (ADDR_DIR / "taipei" / "taipei_address.csv", "tp_civil"),
    "新北市": (ADDR_DIR / "newtaipei" / "newtaipei_address.csv", "ntpc_civil"),
}
NEAREST_MAX_GAP = 20  # 門牌號差距上限

# 內政部鄉鎮市區代碼（門牌資料的 areacode）。曾改用「路名投票」推算，偏遠區會被同名路
# （中正路等）投錯，導致金山、石門等區的門牌混進新莊、新店 → 一律以官方代碼為準。
DIST_CODE = {
    **{f"63000{i * 10:03d}": d for i, d in enumerate(
        "松山區 信義區 大安區 中山區 中正區 大同區 萬華區 文山區 南港區 內湖區 士林區 北投區".split(), 1)},
    **{f"65000{i * 10:03d}": d for i, d in enumerate(
        "板橋區 三重區 中和區 永和區 新莊區 新店區 樹林區 鶯歌區 三峽區 淡水區 汐止區 瑞芳區 土城區 蘆洲區 "
        "五股區 泰山區 林口區 深坑區 石碇區 坪林區 三芝區 石門區 八里區 平溪區 雙溪區 貢寮區 金山區 萬里區 烏來區".split(), 1)},
}

# ---------------------------------------------------------------- TWD97 TM2 → WGS84
_A, _F = 6378137.0, 1 / 298.257222101  # GRS80
_K0, _LON0, _FE = 0.9999, math.radians(121.0), 250000.0


def tm2_to_wgs84(x: float, y: float) -> tuple[float, float]:
    """TWD97 TM2（中央經線 121°）→ (lat, lng)。標準橫麥卡托反算（Snyder 1987）。"""
    e2 = _F * (2 - _F)
    ep2 = e2 / (1 - e2)
    m = y / _K0
    mu = m / (_A * (1 - e2 / 4 - 3 * e2**2 / 64 - 5 * e2**3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1**3 / 32) * math.sin(2 * mu)
            + (21 * e1**2 / 16 - 55 * e1**4 / 32) * math.sin(4 * mu)
            + (151 * e1**3 / 96) * math.sin(6 * mu) + (1097 * e1**4 / 512) * math.sin(8 * mu))
    c1 = ep2 * math.cos(phi1) ** 2
    t1 = math.tan(phi1) ** 2
    n1 = _A / math.sqrt(1 - e2 * math.sin(phi1) ** 2)
    r1 = _A * (1 - e2) / (1 - e2 * math.sin(phi1) ** 2) ** 1.5
    d = (x - _FE) / (n1 * _K0)
    lat = phi1 - (n1 * math.tan(phi1) / r1) * (
        d**2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1**2 - 9 * ep2) * d**4 / 24
        + (61 + 90 * t1 + 298 * c1 + 45 * t1**2 - 252 * ep2 - 3 * c1**2) * d**6 / 720)
    lng = _LON0 + (d - (1 + 2 * t1 + c1) * d**3 / 6
                   + (5 - 2 * c1 + 28 * t1 - 3 * c1**2 + 8 * ep2 + 24 * t1**2) * d**5 / 120) / math.cos(phi1)
    return math.degrees(lat), math.degrees(lng)


def _dist_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    dy = (a[0] - b[0]) * 111_320
    dx = (a[1] - b[1]) * 111_320 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


# ---------------------------------------------------------------- 門牌正規化
_CN = "〇一二三四五六七八九"


def _int_to_cn(n: int) -> str:
    if n < 10:
        return _CN[n]
    if n < 20:
        return "十" + (_CN[n - 10] if n > 10 else "")
    return _CN[n // 10] + "十" + (_CN[n % 10] if n % 10 else "")


def norm(s: str | None) -> str:
    s = unicodedata.normalize("NFKC", s or "").strip().replace("臺", "台").replace(" ", "")
    return re.sub(r"(\d+)段", lambda m: _int_to_cn(int(m.group(1))) + "段", s)  # 4段 → 四段


def norm_lane(s: str, suffix: str) -> str:
    """『４０巷』『40』『正隆巷』→『40』『40』『正隆』"""
    return norm(s).removesuffix(suffix)


_NUM = re.compile(r"^(\d+)(?:之(\d+))?號")


def split_number(s: str) -> tuple[int, int | None] | None:
    """『９１號二樓』→(91, None)；『6之2號』→(6, 2)；『4號地下室』→(4, None)"""
    m = _NUM.match(norm(s))
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)) if m.group(2) else None


# 逐段切，不用一條大正則（巢狀的選擇性群組在沒有「號」的長字串上會大量回溯）
_NUM_IN = re.compile(r"(\d+(?:之\d+)?)號")
_ROAD = (re.compile(r"^.+?(?:路|街|大道)(?:[一二三四五六七八九十]+段)?"), re.compile(r"^.+?段"),
         re.compile(r"^[^\d巷弄]+"))  # 最後一項：地區名（無路名，例：興福寮、樹梅坑）
_LANE_ALLEY = re.compile(r"^(?:([^巷弄]+)巷)?(?:([^巷弄]+)弄)?$")


@dataclass(frozen=True)
class Addr:
    district: str
    road: str
    lane: str
    alley: str
    num: int
    sub: int | None

    @property
    def key(self) -> str:
        """建物門牌（到『號』為止），作為 address_key。"""
        s = f"{self.district}{self.road}"
        s += f"{self.lane}巷" if self.lane else ""
        s += f"{self.alley}弄" if self.alley else ""
        return s + f"{self.num}" + (f"之{self.sub}" if self.sub else "") + "號"


def strip_prefix(city: str, district: str, s: str) -> str:
    """去掉縣市、行政區、里、鄰前綴（s 需已 norm）。"""
    city_n, dist_n = norm(city), norm(district)
    for prefix in (city_n, city_n.replace("台", "臺")):
        s = s.removeprefix(prefix)
    while dist_n and s.startswith(dist_n):  # 偶有行政區重複（土城區土城區…）；空字串會無窮迴圈
        s = s.removeprefix(dist_n)
    s = re.sub(r"^[^路街段巷弄號]{1,6}?[里村]", "", s)  # 里名
    return re.sub(r"^\d+鄰", "", s)


def parse_tx_address(city: str, district: str, raw: str) -> tuple[Addr | None, str]:
    """實價登錄門牌 → Addr。回傳 (Addr, '') 或 (None, 失敗原因)。"""
    s = norm(raw)
    if "地號" in s:
        return None, "只有地號"
    dist_n = norm(district)
    s = strip_prefix(city, district, s)
    s = re.sub(r"(\d+)-(\d+)號", r"\1之\2號", s)  # 350-3號 → 350之3號
    if "~" in s:  # 區段門牌：取中間號
        m = re.search(r"(\d+)~(\d+)號", s)
        if m:
            mid = (int(m.group(1)) + int(m.group(2))) // 2
            s = s[: m.start()] + f"{mid}號"
    mn = _NUM_IN.search(s)
    if not mn:
        return None, "無門牌號（只到路名或巷）"
    prefix = s[: mn.start()]
    road = next((m.group(0) for r in _ROAD if (m := r.match(prefix))), "")
    if not road:
        return None, "無街路名"
    la = _LANE_ALLEY.match(prefix[len(road):])
    if not la:
        return None, "格式無法解析"
    n, sub = split_number(mn.group(0))  # type: ignore[misc]
    return Addr(dist_n, road, norm_lane(la.group(1) or "", "巷"), norm_lane(la.group(2) or "", "弄"), n, sub), ""


def address_key(city: str, district: str, raw: str) -> str:
    """建物門牌鍵：能解析就用『行政區＋街路巷弄＋號』（去掉樓層）；否則用正規化後的原始門牌。"""
    a, _ = parse_tx_address(city, district, raw)
    return a.key if a else f"{norm(city)}{norm(district)}|{norm(raw)}"


# ---------------------------------------------------------------- 索引
class Index:
    def __init__(self) -> None:
        self.exact: dict[tuple, list[tuple[float, float]]] = defaultdict(list)   # (dist,road,lane,alley,num,sub)
        self.street: dict[tuple, list[int]] = {}                                   # (dist,road,lane,alley) → 排序後的主號
        self.dist_of_code: dict[str, str] = {}
        self.by_road: dict[tuple[str, str], list[tuple]] = defaultdict(list)       # (dist, 不含段的路名) → 各段的 base

    def coord(self, k: tuple) -> tuple[float, float] | None:
        """同門牌多筆（各樓層）時：優先用不含樓層的那筆；否則取中位數。
        原始資料偶有個別樓層座標錯置（例：三重中央北路69之2號二樓被記到 17 公里外），不可取平均。"""
        pts = self.exact.get(k)
        if not pts:
            return None
        ground = [p for p in pts if p[2]] or pts
        return statistics.median(p[0] for p in ground), statistics.median(p[1] for p in ground)


def _read_source(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as fh:
        rd = csv.reader(fh)
        next(rd)
        for r in rd:
            if len(r) < 11:
                continue
            # 兩市欄位順序相同：縣市碼,區碼,村里,鄰,街路段,地區,巷,弄,號,X,Y
            yield r[1], norm(r[4]) or norm(r[5]), norm_lane(r[6], "巷"), norm_lane(r[7], "弄"), r[8], r[9], r[10]


def build_index(district_votes: dict[str, Counter]) -> Index:
    """district_votes：街路段 → 實價登錄中各行政區出現次數，用來推算區碼對應的行政區名稱。"""
    idx = Index()
    rows = []
    code_votes: dict[str, Counter] = defaultdict(Counter)
    for city, (path, _src) in SOURCES.items():
        for code, road, lane, alley, num, x, y in _read_source(path):
            sn = split_number(num)
            if not road or not sn:
                continue
            try:
                lat, lng = tm2_to_wgs84(float(x), float(y))
            except ValueError:
                continue
            ground = bool(re.fullmatch(r"\d+(?:之\d+)?號", norm(num)))  # 不含樓層、地下室等
            rows.append((code, road, lane, alley, sn[0], sn[1], lat, lng, ground))
            code_votes[code].update(district_votes.get((city, road), Counter()))
    idx.dist_of_code = dict(DIST_CODE)
    # 交叉檢查：路名投票結果與官方代碼不一致時印出（偏遠區票數少，不一致屬預期）
    for code, v in sorted(code_votes.items()):
        if v and v.most_common(1)[0][0] != DIST_CODE.get(code):
            print(f"  區碼 {code}：官方 {DIST_CODE.get(code)}，路名投票 {v.most_common(1)[0][0]}")
    nums: dict[tuple, set[int]] = defaultdict(set)
    for code, road, lane, alley, n, sub, lat, lng, ground in rows:
        dist = idx.dist_of_code.get(code)
        if not dist:
            continue
        idx.exact[(dist, road, lane, alley, n, sub)].append((lat, lng, ground))
        idx.exact[(dist, road, lane, alley, n, "main")].append((lat, lng, ground and sub is None))  # 主號（含所有「之」）
        nums[(dist, road, lane, alley)].add(n)
    idx.street = {k: sorted(v) for k, v in nums.items()}
    for base in idx.street:
        if not base[2] and not base[3]:
            idx.by_road[(base[0], re.sub(r"[一二三四五六七八九十]+段$", "", base[1]))].append(base)
    return idx


OUTLIER_M = 1000  # 與前後鄰號都相距超過此值 → 視為原始座標錯置


def _neighbor_check(idx: Index, base: tuple, num: int, c: tuple[float, float], how: str):
    """原始門牌資料偶有座標錯置（例：土城明德路二段141號被記到 16 公里外）。
    與前後同單雙號鄰號比較，兩側都很遠就改用最近鄰號座標。"""
    nums = idx.street.get(base, [])
    same = [n for n in nums if n % 2 == num % 2 and n != num]
    i = bisect.bisect_left(same, num)
    nbrs = [n for n in (same[i - 1] if i > 0 else None, same[i] if i < len(same) else None) if n is not None]
    pts = [(n, p) for n in nbrs if abs(n - num) <= NEAREST_MAX_GAP and (p := idx.coord((*base, n, "main")))]
    if not pts or any(_dist_m(c, p) <= OUTLIER_M for _, p in pts):
        return c, how
    n, p = min(pts, key=lambda x: abs(x[0] - num))
    return p, "neighbor_fix"


def locate(idx: Index, a: Addr) -> tuple[tuple[float, float] | None, str]:
    base = (a.district, a.road, a.lane, a.alley)
    c = idx.coord((*base, a.num, a.sub))
    if c:
        return _neighbor_check(idx, base, a.num, c, "exact")
    c = idx.coord((*base, a.num, None)) or idx.coord((*base, a.num, "main"))
    if c:
        return _neighbor_check(idx, base, a.num, c, "main_number")
    nums = idx.street.get(base)
    if not nums:
        return None, "找不到街路巷弄" if a.lane or a.alley else "找不到街路段"
    same = [n for n in nums if n % 2 == a.num % 2] or nums
    i = bisect.bisect_left(same, a.num)
    cands = [same[j] for j in (i - 1, i) if 0 <= j < len(same)]
    best = min(cands, key=lambda n: abs(n - a.num))
    if abs(best - a.num) > NEAREST_MAX_GAP:
        return None, f"最近門牌差 {abs(best - a.num)} 號，超過 {NEAREST_MAX_GAP}"
    c = idx.coord((*base, best, None)) or idx.coord((*base, best, "main"))
    return (c, f"nearest_{abs(best - a.num)}") if c else (None, "最近門牌無座標")


# ---------------------------------------------------------------- 無門牌號的退路（預售屋常見）
INTERSECTION_MAX_M = 150   # 兩路最近門牌點距離上限
LANE_MAX_SPREAD_M = 300    # 巷弄門牌點離中心的最大距離上限


def street_points(idx: Index, dist: str, token: str) -> list[tuple[float, float]]:
    """『五華街57巷』『光復路』→ 該街路（巷弄）上每個門牌號一個點。"""
    for t in (token, token + "路"):  # 『光復路口』去掉『路口』後剩『光復』
        road = next((m.group(0) for r in _ROAD[:2] if (m := r.match(t))), "")
        if not road:
            continue
        la = _LANE_ALLEY.match(t[len(road):])
        if not la:
            continue
        base = (dist, road, norm_lane(la.group(1) or "", "巷"), norm_lane(la.group(2) or "", "弄"))
        bases = [base]
        if not base[2] and not base[3] and base not in idx.street:  # 『中華路』→ 中華路一段、二段…
            bases = idx.by_road.get((dist, road), [])
        pts = [c for b in bases for n in idx.street.get(b, []) if (c := idx.coord((*b, n, "main")))]
        if pts:
            return pts
    return []


def _nearest_pair(pa, pb):
    """格網加速的最近點對（約 200 公尺一格）。"""
    cell = 0.002
    grid: dict[tuple[int, int], list] = defaultdict(list)
    for p in pb:
        grid[(int(p[0] / cell), int(p[1] / cell))].append(p)
    best = (float("inf"), None, None)
    for p in pa:
        gx, gy = int(p[0] / cell), int(p[1] / cell)
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for q in grid.get((gx + dx, gy + dy), ()):
                    d = _dist_m(p, q)
                    if d < best[0]:
                        best = (d, p, q)
    return best


_INTERSECT = re.compile(r"^(.+?)(?:與|和|及|、|/)(.+)$")
_SUFFIX = re.compile(r"(?:交叉路口|交叉口|交會處|交叉|路口|附近|旁|口)$")


def locate_fallback(idx: Index, city: str, district: str, raw: str) -> tuple[tuple[float, float] | None, str]:
    s = strip_prefix(city, district, norm(raw))
    dist = norm(district)
    s = _SUFFIX.sub("", s)
    m = _INTERSECT.match(s)
    if m:
        pa, pb = street_points(idx, dist, m.group(1)), street_points(idx, dist, m.group(2))
        if not pa or not pb:
            return None, "路口：找不到其中一條路"
        d, p, q = _nearest_pair(pa, pb)
        if p is None or d > INTERSECTION_MAX_M:
            return None, f"路口：兩路門牌最近相距超過 {INTERSECTION_MAX_M} 公尺"
        return ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2), "intersection"
    if s.endswith(("巷", "弄")):
        pts = street_points(idx, dist, s)
        if not pts:
            return None, "只到巷弄：找不到該巷弄"
        c = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))
        if max(_dist_m(c, p) for p in pts) > LANE_MAX_SPREAD_M:
            return None, f"只到巷弄：巷弄範圍超過 {LANE_MAX_SPREAD_M} 公尺"
        return c, "lane_centroid"
    return None, "無門牌號（只到路名或棟號）"


# ---------------------------------------------------------------- 主流程
def load_tx_addresses() -> tuple[dict[tuple[str, str, str], int], dict[tuple[str, str], Counter]]:
    addrs: Counter = Counter()
    with TX_CSV.open(encoding="utf-8") as fh:
        for r in csv.DictReader(fh):
            addrs[(r["city"], r["district"], r["address_range"])] += 1
    votes: dict[tuple[str, str], Counter] = defaultdict(Counter)
    for (city, dist, raw), n in addrs.items():
        a, _ = parse_tx_address(city, dist, raw)
        if a:
            votes[(city, a.road)][norm(dist)] += n
    return addrs, votes


def run(sample: int | None) -> int:
    t0 = dt.datetime.now()
    addrs, votes = load_tx_addresses()
    print(f"不重複門牌字串 {len(addrs):,}（交易 {sum(addrs.values()):,} 筆）")
    idx = build_index(votes)
    print(f"門牌索引 {len(idx.exact):,} 鍵；區碼對應 {len(idx.dist_of_code)} 區；{(dt.datetime.now() - t0).seconds}s")

    keys = list(addrs)
    if sample:
        keys = random.Random(20261212).sample(keys, sample)

    ok: dict[str, tuple[float, float, str]] = {}
    failed: dict[str, tuple[str, str]] = {}
    raw_to_key: dict[tuple, str] = {}
    method = Counter()
    tx_ok = tx_all = 0
    for k in keys:
        city, dist, raw = k
        n = addrs[k]
        tx_all += n
        a, why = parse_tx_address(city, dist, raw)
        akey = address_key(city, dist, raw)
        raw_to_key[k] = akey
        if a is None:
            c, how = (None, why) if why != "無門牌號（只到路名或巷）" else locate_fallback(idx, city, dist, raw)
        else:
            c, how = locate(idx, a)
        if c is None:
            failed[akey] = (raw, how)
            method["失敗：" + re.sub(r"差 \d+ 號", "差", how)] += n  # 統計時合併各種差距
            continue
        ok[akey] = (c[0], c[1], f"{SOURCES[city][1]}:{how}")
        tx_ok += n
        method[re.sub(r"_\d+$", "", how)] += n

    n_u = len(keys)
    u_ok = sum(1 for k in keys if raw_to_key[k] in ok)
    print(f"\n===== {'抽樣 ' + str(sample) if sample else '全部'} =====")
    print(f"門牌字串成功率：{u_ok:,}/{n_u:,} = {u_ok / n_u:.1%}")
    print(f"交易筆數成功率：{tx_ok:,}/{tx_all:,} = {tx_ok / tx_all:.1%}")
    print("依方法（交易筆數）：")
    for m, v in method.most_common():
        print(f"  {m:<32}{v:>10,}")

    if sample:
        rng = random.Random(1)
        print("\n抽查成功：")
        for k in rng.sample([k for k in keys if raw_to_key[k] in ok], min(8, u_ok)):
            lat, lng, src = ok[raw_to_key[k]]
            print(f"  {k[2]} → {lat:.6f},{lng:.6f} ({src})")
        print("抽查失敗：")
        for k in rng.sample([k for k in keys if raw_to_key[k] in failed], min(12, n_u - u_ok)):
            print(f"  {k[2]}  ←  {failed[raw_to_key[k]][1]}")
        return 0

    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.executescript("""
        CREATE TABLE IF NOT EXISTS geocode_cache (address_key TEXT PRIMARY KEY, lat REAL, lng REAL, source TEXT, updated_at TIMESTAMP);
        CREATE TABLE IF NOT EXISTS geocode_failed (address_key TEXT PRIMARY KEY, raw_address TEXT, reason TEXT);
        DELETE FROM geocode_cache WHERE source LIKE 'tp_civil:%' OR source LIKE 'ntpc_civil:%';
        DELETE FROM geocode_failed;
    """)
    now = dt.datetime.now().isoformat(timespec="seconds")
    con.executemany("INSERT OR REPLACE INTO geocode_cache VALUES (?,?,?,?,?)",
                    [(k, round(v[0], 7), round(v[1], 7), v[2], now) for k, v in ok.items()])
    con.executemany("INSERT OR REPLACE INTO geocode_failed VALUES (?,?,?)",
                    [(k, raw, why) for k, (raw, why) in failed.items()])
    con.commit()
    con.close()
    out = ROOT / "data" / "interim" / "address_keys.csv"  # 原始門牌 → address_key，供 load.py 使用
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["city", "district", "address_range", "address_key"])
        w.writerows((*k, v) for k, v in raw_to_key.items())
    with (ROOT / "data" / "geocode_failed.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["address_key", "raw_address", "reason", "tx_count"])
        cnt = Counter()
        for k, v in raw_to_key.items():
            cnt[v] += addrs[k]
        w.writerows((k, raw, why, cnt[k]) for k, (raw, why) in sorted(failed.items(), key=lambda x: -cnt[x[0]]))
    print(f"\n寫入 {DB_PATH}：geocode_cache {len(ok):,}、geocode_failed {len(failed):,}")
    print(f"失敗清單：{ROOT / 'data' / 'interim' / 'geocode_failed.csv'}；{(dt.datetime.now() - t0).seconds}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--sample", type=int, help="只抽樣驗證 N 個門牌，不寫資料庫")
    return run(p.parse_args(argv).sample)


if __name__ == "__main__":
    sys.exit(main())
