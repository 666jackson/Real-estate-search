"""清理實價登錄 CSV → data/interim/transactions.csv

讀 data/raw/csv/ 下每個批次（季資料 101S3…、本期資料 current_YYYYMMDD）的
台北市（a）、新北市（f）買賣（_a）與預售屋（_b）主表，依 CLAUDE.md 第 2 步規則清理。

- 以中文欄名對應（欄名先正規化），缺欄補空值。
- 全形轉半形（NFKC）。
- 民國日期 → 西元；只有年月補 01；無法解析 → NULL 並計數。
- 只保留「交易標的」含「建物」。
- 以「編號」去重：保留「較晚發布」的批次（季資料視為該季結束後隔天發布；本期資料以建置日期為準）。
- 不使用原始單價欄位，一律自己算。

用法：python -m etl.parse
"""
from __future__ import annotations

import csv
import datetime as dt
import re
import sys
import tomllib
import unicodedata
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from etl.csvio import read_lvr_csv
from etl.geocode import address_key as make_address_key

ROOT = Path(__file__).resolve().parent.parent
CSV_DIR = ROOT / "data" / "raw" / "csv"
OUT_DIR = ROOT / "data" / "interim"
CONFIG = tomllib.loads((Path(__file__).parent / "config.toml").read_text(encoding="utf-8"))
SQM_PER_PING: float = CONFIG["units"]["sqm_per_ping"]
SPECIAL_KEYWORDS: list[str] = CONFIG["special"]["keywords"]
MAX_FLOORS: int = CONFIG["sanity"]["max_total_floors"]
MIN_AREA_EX: float = CONFIG["sanity"]["min_area_ex_parking_ping"]
MIN_UNIT_PRICE: float = CONFIG["sanity"]["min_unit_price_ping"]
MIN_SPECIAL_AREA: float = CONFIG["sanity"]["min_special_area_ping"]

CITY = {"a": "台北市", "f": "新北市"}
TX_TYPE = {"a": "買賣", "b": "預售屋"}
MAIN_FILE = re.compile(r"^([af])_lvr_land_([ab])\.csv$")

COLUMNS = [
    "id", "city", "district", "address_range", "address_key", "building_key", "lat", "lng",
    "tx_date", "tx_type", "project_name", "building_type", "floor", "floor_num", "total_floors",
    "completed_date", "age_years", "rooms", "halls", "baths",
    "area_ping", "area_ex_parking_ping", "total_price", "parking_price", "price_ex_parking",
    "unit_price_ping", "has_parking", "is_special", "is_cancelled", "note", "source_file",
]


# ---------------------------------------------------------------- 基本轉換
def half(s: str | None) -> str:
    """全形轉半形並去頭尾空白。"""
    return unicodedata.normalize("NFKC", s or "").strip()


def roc_to_date(s: str | None) -> tuple[str | None, str]:
    """民國日期 → ('YYYY-MM-DD', 狀態)。狀態：ok / ym_only / empty / bad。

    1150601 → 2026-06-01；990721 → 2010-07-21；0860502 → 1997-05-02；06012（年月）→ 1971-12-01
    """
    s = half(s)
    if not s:
        return None, "empty"
    if not s.isdigit():
        return None, "bad"
    status = "ok"
    if len(s) == 7:
        y, m, d = int(s[:3]), int(s[3:5]), int(s[5:])
    elif len(s) == 6:  # 民國 100 年以前、省略前導 0
        y, m, d = int(s[:2]), int(s[2:4]), int(s[4:])
    elif len(s) == 5:  # 只有年月（YYYMM）
        y, m, d, status = int(s[:3]), int(s[3:]), 1, "ym_only"
    else:
        return None, "bad"
    if d == 0:  # 有些只填到月，日為 00
        d, status = 1, "ym_only"
    if y <= 0:
        return None, "bad"
    try:
        return dt.date(y + 1911, m, d).isoformat(), status
    except ValueError:
        return None, "bad"


_CN_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def cn_to_int(s: str) -> int | None:
    """中文數字（到百位）→ int。二十四 → 24、十 → 10、一百零一 → 101。"""
    if not s:
        return None
    if s.isdigit():
        return int(s)
    total, cur = 0, 0
    for ch in s:
        if ch in _CN_DIGIT:
            cur = _CN_DIGIT[ch]
        elif ch == "十":
            total += (cur or 1) * 10
            cur = 0
        elif ch == "百":
            total += (cur or 1) * 100
            cur = 0
        else:
            return None
    return total + cur


def parse_total_floors(s: str | None) -> int | None:
    s = half(s).removesuffix("層")
    n = cn_to_int(s)
    return n if n is not None and 0 < n <= MAX_FLOORS else None


_FLOOR_PART = re.compile(r"^(地下)?([零〇一二兩三四五六七八九十百\d]*)層$")


def parse_floor(s: str | None) -> tuple[int | None, str]:
    """移轉層次 → (代表樓層, 狀態)。

    代表樓層 = 地上樓層中最低者（樓中樓取下層）；只有地下層時取負數（地下二層 → -2，地下層 → -1）。
    狀態：ok / whole（「全」，透天整棟）/ empty / none（只有陽台、騎樓等附屬，沒有樓層）
    """
    s = half(s)
    if not s:
        return None, "empty"
    if s == "全":
        return None, "whole"
    above, below = [], []
    for part in re.split(r"[，,、]", s):
        m = _FLOOR_PART.match(part.strip())
        if not m:
            continue  # 陽台、騎樓、平台、見其他登記事項…
        n = cn_to_int(m.group(2)) if m.group(2) else 1
        if n is None:
            continue
        (below if m.group(1) else above).append(n)
    if above:
        return min(above), "ok"
    if below:
        return -min(below), "ok"
    return None, "none"


def to_int(s: str | None) -> int | None:
    s = half(s).replace(",", "")
    if not s:
        return None
    try:
        return int(float(s))
    except ValueError:
        return None


def to_float(s: str | None) -> float | None:
    s = half(s).replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def has_parking_from(target: str, counts: str) -> bool:
    m = re.search(r"車位(\d+)", half(counts))
    return "車位" in target or bool(m and int(m.group(1)) > 0)


def is_special_note(note: str) -> bool:
    return any(k in note for k in SPECIAL_KEYWORDS)


def is_special_row(note: str | None, unit: float | None, area_ex: float | None) -> bool:
    """Keyword in the remark, or a price/area that cannot be a normal whole-unit market sale."""
    return (is_special_note(note or "")
            or (unit is not None and unit < MIN_UNIT_PRICE)
            or (area_ex is not None and area_ex < MIN_SPECIAL_AREA))


def publish_date(batch: str) -> dt.date:
    """批次的發布先後：季資料 = 該季結束後的第一天；本期資料 = 建置日期。"""
    m = re.match(r"^(\d{2,3})S([1-4])$", batch)
    if m:
        y, q = int(m.group(1)) + 1911, int(m.group(2))
        return dt.date(y + 1, 1, 1) if q == 4 else dt.date(y, q * 3 + 1, 1)
    m = re.match(r"^current_(\d{8})$", batch)
    if m:
        return dt.datetime.strptime(m.group(1), "%Y%m%d").date()
    raise ValueError(f"無法辨識批次：{batch}")


# ---------------------------------------------------------------- 單筆轉換
@dataclass
class Stats:
    c: Counter

    def inc(self, k: str, n: int = 1) -> None:
        self.c[k] += n


def transform(r: dict[str, str], city_code: str, type_code: str, source: str, st: Stats,
              published: dt.date | None = None) -> dict | None:
    target = half(r.get("交易標的"))
    if "建物" not in target:
        st.inc("drop_非建物")
        return None

    tx_date, ds = roc_to_date(r.get("交易年月日"))
    if tx_date and published and tx_date > published.isoformat():  # 例：102S4 預售屋寫 2031-06-13
        tx_date = None
        st.inc("tx_date_晚於發布日（設 NULL）")
    if tx_date is None:
        st.inc("tx_date_無法解析")
    elif ds == "ym_only":
        st.inc("tx_date_只有年月")
    comp, cs = roc_to_date(r.get("建築完成年月"))
    st.inc(f"completed_{cs}")

    floor_raw = half(r.get("移轉層次"))
    floor_num, fs = parse_floor(floor_raw)
    st.inc(f"floor_{fs}")
    total_floors = parse_total_floors(r.get("總樓層數"))
    if total_floors is None:
        st.inc("total_floors_無法解析")

    total_price = to_int(r.get("總價元"))
    parking_price = to_int(r.get("車位總價元")) or 0
    area_sqm = to_float(r.get("建物移轉總面積平方公尺"))
    park_sqm = to_float(r.get("車位移轉總面積平方公尺")) or 0.0

    price_ex = total_price - parking_price if total_price is not None else None
    area_ping = area_sqm / SQM_PER_PING if area_sqm is not None else None
    area_ex = (area_sqm - park_sqm) / SQM_PER_PING if area_sqm is not None else None
    unit = round(price_ex / area_ex) if price_ex is not None and area_ex is not None and area_ex >= MIN_AREA_EX else None
    if total_price is None or total_price <= 0:
        st.inc("total_price_缺或<=0")
    if price_ex is not None and price_ex < 0:
        st.inc("price_ex_parking_<0")
    if unit is None:
        st.inc("unit_price_NULL")

    age = None
    if tx_date and comp:
        age = round((dt.date.fromisoformat(tx_date) - dt.date.fromisoformat(comp)).days / 365.25, 1)
        if age < 0:
            st.inc("age_<0（交易早於完工）")

    address = half(r.get("土地位置建物門牌"))
    district = half(r.get("鄉鎮市區"))
    if not district:  # 少數「鄉鎮市區」空白 → 從門牌補（例：新北市林口區仁愛路一段）
        m = re.match(r"^(?:[臺台]北市|新北市)?(\S{1,3}?區)", address)
        district = m.group(1) if m else "（未知）"
        st.inc("district_由門牌補")
    project = half(r.get("建案名稱"))
    completed_ym = comp[:7] if comp else ""
    # building_key：到「號」為止的建物門牌｜總樓層｜完工年月（2026-12-13 決定，原規格用含樓層的原始門牌會把每戶拆成不同建物）
    akey = make_address_key(CITY[city_code], district, address)
    bkey_addr = akey if "|" not in akey else f"{akey}|{project}"  # 無門牌號的預售屋：加建案名稱區分
    building_key = f"{bkey_addr}|{total_floors or ''}|{completed_ym}"
    note = half(r.get("備註"))
    special = is_special_row(note, unit, area_ex)
    cancelled = bool(half(r.get("解約情形")))
    st.inc("is_special", special)
    st.inc("is_cancelled", cancelled)

    return {
        "id": half(r.get("編號")),
        "city": CITY[city_code],
        "district": district,
        "address_range": address,
        "address_key": akey,
        "building_key": building_key,
        "lat": None, "lng": None,
        "tx_date": tx_date,
        "tx_type": TX_TYPE[type_code],
        "project_name": project or None,
        "building_type": half(r.get("建物型態")) or None,
        "floor": floor_raw or None,
        "floor_num": floor_num,
        "total_floors": total_floors,
        "completed_date": comp,
        "age_years": age,
        "rooms": to_int(r.get("建物現況格局-房")),
        "halls": to_int(r.get("建物現況格局-廳")),
        "baths": to_int(r.get("建物現況格局-衛")),
        "area_ping": round(area_ping, 4) if area_ping is not None else None,
        "area_ex_parking_ping": round(area_ex, 4) if area_ex is not None else None,
        "total_price": total_price,
        "parking_price": parking_price,
        "price_ex_parking": price_ex,
        "unit_price_ping": unit,
        "has_parking": int(has_parking_from(target, r.get("交易筆棟數", ""))),
        "is_special": int(special),
        "is_cancelled": int(cancelled),
        "note": note or None,
        "source_file": source,
    }


# ---------------------------------------------------------------- 主流程
def batches() -> list[Path]:
    return sorted((p for p in CSV_DIR.iterdir() if p.is_dir()), key=lambda p: publish_date(p.name))


def run() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    st = Stats(Counter())
    recon: list[tuple[str, str, int, int]] = []  # (批次, 檔案, 原始筆數, 含建物筆數)
    kept: dict[str, dict] = {}
    replaced: list[tuple[str, str, str]] = []  # (編號, 被取代的來源, 新來源)

    for d in batches():  # 依發布先後處理，後來者覆蓋先前者
        for f in sorted(d.glob("*.csv")):
            m = MAIN_FILE.match(f.name)
            if not m:
                continue
            res = read_lvr_csv(f)
            st.inc("csv_format_issue", len(res.issues))
            n_bld = 0
            for r in res.rows:
                rec = transform(r, m.group(1), m.group(2), f"{d.name}/{f.name}", st, publish_date(d.name))
                if rec is None:
                    continue
                n_bld += 1
                if not rec["id"]:
                    st.inc("drop_無編號")
                    continue
                if rec["id"] in kept:
                    replaced.append((rec["id"], kept[rec["id"]]["source_file"], rec["source_file"]))
                kept[rec["id"]] = rec
            recon.append((d.name, f.name, len(res.rows), n_bld))

    out = OUT_DIR / "transactions.csv"
    with out.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=COLUMNS)
        w.writeheader()
        for rec in kept.values():
            w.writerow(rec)
    with (OUT_DIR / "duplicates.csv").open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["id", "replaced_source", "kept_source"])
        w.writerows(replaced)

    n_raw = sum(x[2] for x in recon)
    n_bld = sum(x[3] for x in recon)
    lines = [
        "===== 對帳 =====",
        f"原始筆數（主表）           {n_raw:>10,}",
        f"  − 非建物（土地、車位）   {st.c['drop_非建物']:>10,}",
        f"= 含建物筆數               {n_bld:>10,}",
        f"  − 無編號                 {st.c['drop_無編號']:>10,}",
        f"  − 重複編號（保留較晚發布）{len(replaced):>9,}",
        f"= 輸出筆數                 {len(kept):>10,}",
        f"檢查：{n_bld} − {st.c['drop_無編號']} − {len(replaced)} = {n_bld - st.c['drop_無編號'] - len(replaced)}"
        f" {'✓' if n_bld - st.c['drop_無編號'] - len(replaced) == len(kept) else '✗ 不一致'}",
        "",
        "===== 解析狀況（以含建物筆數計，含被去重者） =====",
    ]
    for k in sorted(st.c):
        if not k.startswith("drop_"):
            lines.append(f"  {k:<28}{st.c[k]:>10,}")
    by_city = Counter((r["city"], r["tx_type"]) for r in kept.values())
    lines += ["", "===== 輸出分布 ====="] + [f"  {c} {t}：{n:,}" for (c, t), n in sorted(by_city.items())]
    lines += ["", f"輸出：{out}", f"重複明細：{OUT_DIR / 'duplicates.csv'}"]
    report = "\n".join(lines)
    (OUT_DIR / "parse_report.txt").write_text(report + "\n", encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(run())
