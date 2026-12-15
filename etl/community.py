"""社區名稱：公寓大廈管理組織報備資料 → building_names 表。

資料來源（皆為政府資料開放授權條款－第1版，須標示出處）：
- 臺北市建築管理工程處「臺北市公寓大廈組織報備查詢」 data.gov.tw/dataset/132391
  欄位：執照號碼、核發日期（使用執照，民國）、行政區、管委會名稱、管委會設置地址
- 新北市政府工務局「公寓大廈管理組織報備清冊」 data.gov.tw/dataset/31569
  欄位：town、date（報備日）、organization、address、license（使用執照號碼，開頭為民國年）

比對（不使用任何商業網站資料）：
1. exact：管委會地址解析後與建物同門牌（到「號」），且使用執照年與建物完成年相差 ≤ 2 年
   （避免都更後新大樓沿用舊社區名）。
2. sibling：同一社區常有多個門牌。exact 對到的建物，同街路巷弄、門牌號相差 ≤ 30、
   總樓層與建築完成年月都相同的其他建物，視為同社區。
3. nearby：管委會地址沒有直接對到成交建物時，同街路巷弄、門牌號相差 ≤ 10、7 層以上、
   完成年與使用執照年相差 ≤ 1 的建物（取門牌最接近的那一組總樓層＋完成年月）。
同一棟被多個社區認領時：exact > sibling > nearby，同級取門牌號最接近者。

寫入 building_names（building_key, name, source, org_address）。etl.load 不會刪這張表，
但 load 之後要重跑本程式（building_key 可能變）。
用法：python -m etl.community
"""
from __future__ import annotations

import csv
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path

from etl.geocode import norm, parse_tx_address

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "data" / "raw" / "community"
DB = ROOT / "data" / "realprice.db"

_SUFFIX = re.compile(r"(?:管理委員會|管委會|管理負責人|管理組織|管理會|管理)$")
_SUFFIX2 = re.compile(r"(?:公寓大廈|公寓大樓)$")


def clean_name(org: str, district: str) -> str | None:
    s = norm(org).strip().replace(" ", "")
    s = re.sub(r"^(?:[臺台]北市|新北市)", "", s)
    if district and s.startswith(norm(district)) and len(s) > len(norm(district)) + 3:
        s = s[len(norm(district)):]
    s = _SUFFIX.sub("", s)
    t = _SUFFIX2.sub("", s)
    s = t if len(t) >= 3 else s  # 「吳興公寓大廈」保留，不縮成「吳興」
    return s if len(s) >= 2 else None


def clean_addr(a: str, district: str = "") -> tuple[str, tuple[int, int] | None]:
    """回傳 (可解析的單一門牌, 門牌號範圍 (lo, hi) 或 None)。"""
    a = norm(a).strip()
    a = re.sub(r"^\d{3,6}", "", a)                         # 郵遞區號
    if district:                                           # 改制前舊名：新店市、鶯歌鎮、八里鄉…
        a = re.sub(rf"^(?:新北市|[臺台]北縣)?{re.escape(norm(district)[:-1])}[市鎮鄉]", norm(district), a)
    a = re.sub(r"(\d)巷弄", r"\1巷", a)                     # 「190巷弄22號」
    a = a.replace("巷弄", "")                               # 臺北資料以「巷弄」作空白佔位
    a = re.sub(r"-?\((?:單|雙)\)", "", a)                   # 77~91-(單)號
    a = re.sub(r"(\d+)至(\d+)號", r"\1~\2號", a)
    a = re.sub(r"(\d+)(?:、\d+)+號", r"\1號", a)             # 17、19號 → 17號
    a = re.sub(r"(?<=[路街段巷弄])-(?=\d)", "", a)           # 育智路-82號
    rng = None
    m = re.search(r"(\d+)~(\d+)號", a) or re.search(r"(?<![之\d])(\d+)-(\d+)號", a)
    if m and int(m.group(2)) > int(m.group(1)):             # 109-115號 視為範圍；57-1號 是 57之1
        rng = (int(m.group(1)), int(m.group(2)))
        a = a[: m.start()] + f"{m.group(1)}號" + a[m.end():]
    return a, rng


def load_records() -> list[dict]:
    recs = []
    with (SRC / "taipei_mgmt.csv").open(encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            name, dist = (r.get("管委會名稱") or "").strip(), (r.get("行政區") or "").strip()
            if not name or not dist:
                continue
            d = (r.get("核發日期") or "").strip()
            years = {int(d[:-4]) + 1911} if d.isdigit() and len(d) >= 6 else set()
            recs.append({"city": "台北市", "district": dist, "org": name, "addr": r.get("管委會設置地址") or "", "years": years})
    with (SRC / "ntpc_mgmt.csv").open(encoding="utf-8-sig", newline="") as fh:
        for r in csv.DictReader(fh):
            name, dist = (r.get("organization") or "").strip(), (r.get("town") or "").strip()
            if not name or not dist:
                continue
            years = {int(y) + 1911 for y in re.findall(r"(?:^|\s)(\d{2,3})\D{1,4}使字", r.get("license") or "") if 40 <= int(y) <= 130}
            recs.append({"city": "新北市", "district": dist, "org": name, "addr": r.get("address") or "", "years": years})
    return recs


def run() -> int:
    recs = load_records()
    con = sqlite3.connect(DB)
    # 建物索引：同街路巷弄 → [(bid, building_key, num, sub, total_floors, completed_ym, completed_year)]
    by_base: dict[tuple, list[tuple]] = defaultdict(list)
    for bid, bkey, city, dist, addr, tf, comp in con.execute(
            "SELECT bid, building_key, city, district, address_display, total_floors, completed_date FROM buildings"):
        a, _ = parse_tx_address(city, dist, addr or "")
        if not a:
            continue
        ym = comp[:7] if comp else None
        by_base[(city, a.district, a.road, a.lane, a.alley)].append(
            (bid, bkey, a.num, a.sub, tf, ym, int(comp[:4]) if comp else None))

    RANK = {"presale": -1, "exact": 0, "sibling": 1, "nearby": 2}
    best: dict[int, tuple] = {}  # bid → (rank, numdiff, name, source, org_addr, bkey)
    stats = Counter()

    def claim(b, rank, diff, name, org_addr):
        cur = best.get(b[0])
        cand = (RANK[rank], diff, name, rank, org_addr, b[1])
        if cur is None or cand[:2] < cur[:2]:
            best[b[0]] = cand

    for r in recs:
        name = clean_name(r["org"], r["district"])
        if not name:
            stats["名稱無法使用"] += 1
            continue
        addr, rng = clean_addr(r["addr"], r["district"])
        a, why = parse_tx_address(r["city"], r["district"], addr)
        if not a:
            stats["地址無法解析"] += 1
            continue
        cands = by_base.get((r["city"], a.district, a.road, a.lane, a.alley), [])
        yrs = r["years"]

        def year_ok(b, tol):
            return not yrs or (b[6] is not None and any(abs(b[6] - y) <= tol for y in yrs))

        lo, hi = rng or (a.num, a.num)
        exact = [b for b in cands if (lo <= b[2] <= hi if rng else b[2] == a.num)
                 and (rng or b[3] == a.sub or a.sub is None or b[3] is None) and year_ok(b, 2)]
        if exact:
            stats["exact"] += 1
            for e in exact:
                claim(e, "exact", 0, name, r["addr"])
                for s in cands:
                    if s is not e and s[4] == e[4] and s[5] and s[5] == e[5] and abs(s[2] - e[2]) <= 30:
                        claim(s, "sibling", abs(s[2] - a.num), name, r["addr"])
            continue
        near = [b for b in cands if abs(b[2] - a.num) <= 10 and (b[4] or 0) >= 7 and b[5] and yrs and year_ok(b, 1)]
        if near:
            stats["nearby"] += 1
            pivot = min(near, key=lambda b: abs(b[2] - a.num))
            for b in near:
                if b[4] == pivot[4] and b[5] == pivot[5]:
                    claim(b, "nearby", abs(b[2] - a.num), name, r["addr"])
        else:
            stats["沒有對到成交建物"] += 1

    # 預售屋建案名 → 完工後同門牌、沒有建案名的建物（只取該門牌唯一的建案名）
    for bid, bkey, name in con.execute("""
            SELECT b.bid, b.building_key, MIN(p.project_name) FROM buildings b
            JOIN buildings p ON p.address_key = b.address_key AND p.project_name != '' AND instr(p.address_key, '|') = 0
            WHERE (b.project_name IS NULL OR b.project_name = '')
            GROUP BY b.bid HAVING COUNT(DISTINCT p.project_name) = 1"""):
        claim((bid, bkey), "presale", 0, name, None)

    con.executescript("""
        DROP TABLE IF EXISTS building_names;
        CREATE TABLE building_names (
          building_key TEXT PRIMARY KEY, name TEXT NOT NULL, source TEXT NOT NULL, org_address TEXT);
    """)
    con.executemany("INSERT INTO building_names VALUES (?,?,?,?)",
                    [(v[5], v[2], v[3], v[4]) for v in best.values()])
    con.commit()

    # ---- 報告
    print(f"報備資料 {len(recs):,} 筆（臺北 {sum(r['city'] == '台北市' for r in recs):,}、新北 {sum(r['city'] == '新北市' for r in recs):,}）")
    for k, v in stats.most_common():
        print(f"  {k:<10} {v:>7,}")
    src = Counter(v[3] for v in best.values())
    print(f"命名建物 {len(best):,} 棟：" + "、".join(f"{k} {src[k]:,}" for k in RANK))
    q = """SELECT
             CASE WHEN b.project_name != '' THEN '預售建案名' WHEN n.name IS NOT NULL THEN '社區名' ELSE '只有地址' END k,
             COUNT(*), SUM(b.tx_count)
           FROM buildings b LEFT JOIN building_names n ON n.building_key = b.building_key
           WHERE b.lat IS NOT NULL GROUP BY k"""
    rows = con.execute(q).fetchall()
    nb, nt = sum(r[1] for r in rows), sum(r[2] for r in rows)
    print("有座標的建物（以棟／以成交筆數）")
    for k, b, t in sorted(rows):
        print(f"  {k:<6} {b:>8,} 棟 {b / nb:6.1%}   {t:>9,} 筆 {t / nt:6.1%}")
    print("依建物型態（有名稱比例，以成交筆數）")
    for bt, b, t, named in con.execute("""
            SELECT substr(b.building_type,1,4), COUNT(*), SUM(b.tx_count),
                   SUM(CASE WHEN b.project_name != '' OR n.name IS NOT NULL THEN b.tx_count ELSE 0 END)
            FROM buildings b LEFT JOIN building_names n ON n.building_key = b.building_key
            WHERE b.lat IS NOT NULL GROUP BY 1 ORDER BY 3 DESC LIMIT 7"""):
        print(f"  {bt:<6} {named / t:6.1%}（{t:,} 筆）")
    return 0


if __name__ == "__main__":
    sys.exit(run())
