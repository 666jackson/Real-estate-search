"""Build the RAG knowledge base from the transactions DB.

Raw rows are NOT embedded one by one (1M+ near-identical numeric rows retrieve badly).
Instead each chunk is one self-contained, human-readable profile with pre-computed statistics:

  guide     ~15   data definitions / caveats (how prices are computed, what is excluded, sources)
  district   41   recent 36-month market profile + yearly trend + top zones
  zone    ~2.3k   same per (district, zone): MRT station / landmark / facility / road area
  building ~65k   every building with >= 3 normal transactions: name, address, type, age, price stats

Numbers in chunks are context for the LLM; answers quote live numbers computed by the API, not these.
Output:  tables kb_chunks + kb_fts (FTS5 trigram, BM25) in data/realprice.db,
         data/kb_vectors.npy (float16, L2-normalised, row i = kb_chunks.id i) + data/kb_vectors.json.

Run:  .venv/bin/python -m etl.kb            (all, ~10-20 min incl. embeddings on GPU)
      .venv/bin/python -m etl.kb --no-embed (text + FTS only)
"""
from __future__ import annotations

import datetime as dt
import argparse
import json
import sqlite3
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "realprice.db"
VEC = ROOT / "data" / "kb_vectors.npy"
VEC_META = ROOT / "data" / "kb_vectors.json"
OLLAMA = "http://127.0.0.1:11434"
EMBED_MODEL = "qwen3-embedding:0.6b"
RECENT_MONTHS = 36
TODAY = dt.date.today()
MIN_BUILDING_TX = 3
ZONE_TYPE_ZH = {"mrt": "捷運站周邊", "landmark": "地標周邊", "facility": "公園／學校／醫院周邊", "road": "道路沿線", "other": "其他"}
ROOM_LABEL = {0: "開放格局", 1: "1 房", 2: "2 房", 3: "3 房", 4: "4 房以上"}

GUIDES = [
    ("資料來源與期間", "成交資料來自內政部不動產交易實價查詢服務網（實價登錄）開放資料，範圍為台北市與新北市，"
     "期間自 2012 年 8 月實價登錄開始至最新一期。交易類型包含一般買賣（成屋）與預售屋，不含租賃。"
     "資料依政府資料開放授權條款－第1版使用，可能有誤差，不代表政府機關立場。"),
    ("總價與扣除車位總價", "本站預設的「總價」是扣除車位總價：成交總價減去車位總價（車位總價空白視為 0）。"
     "可切換成含車位的總價。實價登錄中有些車位價格未單獨拆列，扣除車位總價可能仍含車位價值。"),
    ("每坪單價怎麼算", "每坪單價 = 扣除車位總價 ÷ 扣除車位面積（坪）。面積是建物移轉總面積減去車位移轉面積，"
     "1 坪 = 3.3058 平方公尺。不使用實價登錄原始的單價欄位，因各年份算法不同，一律重新計算。"
     "坪數含公設，因此每坪單價是含公設的單價。"),
    ("特殊交易與解約", "備註含親友、特殊關係、急買急賣、瑕疵、含增建、毛胚、債權債務、政府機關、公司間等關鍵字的交易，"
     "視為特殊交易，預設不列入統計；已解約的交易也排除。可在進階條件中選擇顯示特殊交易。"),
    ("中位數與筆數", "價格統計都使用中位數而不是平均數，避免少數極端成交拉高或拉低結果；"
     "樣本筆數少（例如少於 10 筆）時，中位數參考價值有限。"),
    ("位置與門牌定位", "實價登錄只公布門牌區段（例如某路 181~210 號），本站取區段中間門牌，以政府門牌坐標資料定位，"
     "位置是近似值；同一門牌區段、總樓層與完工年月視為同一棟建物。"),
    ("生活圈怎麼分", "每個行政區再依位置分成生活圈：優先依 500 公尺內最近的捷運站，其次為知名地標、"
     "公園學校醫院（400 公尺內），再其次為所在道路。生活圈只是方便瀏覽的分區，不是官方行政界線。"),
    ("屋齡", "屋齡指建物目前的屋齡 = 今天 − 建築完成年月，同一棟建物每筆成交的屋齡相同；篩選「屋齡 10 年內」也是用目前屋齡。"
     "預售屋或尚未完工的建物沒有屋齡，屋齡篩選不會排除它們。"),
    ("房型與車位", "房型依實價登錄的建物現況格局（房、廳、衛）；開放格局記為 0 房。"
     "有車位表示該筆交易有車位移轉。"),
    ("建物型態", "建物型態依實價登錄分類：住宅大樓（11 層含以上有電梯）、華廈（10 層含以下有電梯）、"
     "公寓（5 樓含以下無電梯）、套房、透天厝、店面、辦公商業大樓、廠辦等。"),
    ("預售屋", "預售屋交易在簽約後 30 日內申報，建案名稱來自實價登錄；預售屋價格常與周邊成屋有落差，"
     "比較時建議分開看。"),
    ("使用限制", "本站資訊僅供參考，不構成投資或購屋建議。實際價格受樓層、座向、屋況、車位、交易條件影響；"
     "看屋與議價請以實際物件與專業意見為準。"),
    ("3D 與地圖", "2D 底圖來自內政部國土測繪中心通用版電子地圖；3D 城市的建物量體來自國土測繪中心三維建物模型，"
     "可選擇疊加 Google 寫實 3D 圖磚做為視覺化背景。"),
]


def q(v, p):
    return float(np.percentile(v, p)) if len(v) else None


def wan(x):
    return None if x is None else int(round(x / 10_000))


def fmt(n):
    return "—" if n is None else f"{n:,}"


def load(con):
    sql = """SELECT t.bid, t.city, t.district, substr(t.tx_date,1,7), t.price_ex_parking, t.unit_price_ping,
                    t.rooms, t.building_type, t.tx_type, t.has_parking, t.completed_date, t.area_ex_parking_ping,
                    z.zone, z.zone_type
             FROM transactions t LEFT JOIN building_zones z USING (building_key)
             WHERE t.is_special = 0 AND COALESCE(t.is_cancelled,0) = 0 AND t.price_ex_parking > 0
               AND t.tx_date >= '2012-08-01'"""
    rows = con.execute(sql).fetchall()
    cols = list(zip(*rows))
    f = lambda i, dt: np.array([np.nan if v is None else v for v in cols[i]], dtype=dt)
    d = {
        "bid": np.array([-1 if v is None else v for v in cols[0]], dtype=np.int64),
        "city": np.array(cols[1], dtype=object), "district": np.array(cols[2], dtype=object),
        "ym": np.array(cols[3], dtype=object), "price": f(4, np.float64), "unit": f(5, np.float64),
        "rooms": np.array([-1 if v is None else min(int(v), 4) for v in cols[6]], dtype=np.int64),
        "btype": np.array([v or "" for v in cols[7]], dtype=object), "tx": np.array(cols[8], dtype=object),
        "park": np.array([bool(v) for v in cols[9]]), "age": np.array([np.nan if not v else max(0.0, (TODAY - dt.date.fromisoformat(v[:10])).days / 365.2425) for v in cols[10]]), "area": f(11, np.float64),
        "zone": np.array([v or "" for v in cols[12]], dtype=object),
        "ztype": np.array([v or "" for v in cols[13]], dtype=object),
    }
    d["year"] = np.array([int(s[:4]) if s else 0 for s in d["ym"]])
    return d


def profile(d, idx, recent_from):
    """Stats for row indices idx. Recent = last RECENT_MONTHS months."""
    ym = d["ym"][idx]
    rec = idx[ym >= recent_from]
    use = rec if len(rec) >= 5 else idx
    pr, un = d["price"][use], d["unit"][use]
    un = un[np.isfinite(un)]
    out = {
        "n_all": int(len(idx)), "n": int(len(use)), "recent": len(rec) >= 5,
        "med": wan(q(pr, 50)), "p25": wan(q(pr, 25)), "p75": wan(q(pr, 75)),
        "unit": round(q(un, 50) / 10_000, 1) if len(un) else None,
        "area": round(q(d["area"][use][np.isfinite(d["area"][use])], 50), 1) if np.isfinite(d["area"][use]).any() else None,
        "park": round(100 * d["park"][use].mean()), "presale": round(100 * (d["tx"][use] == "預售屋").mean()),
    }
    ages = d["age"][use][np.isfinite(d["age"][use])]
    out["age"] = round(q(ages, 50)) if len(ages) else None
    rooms = []
    for r in (1, 2, 3, 4):
        m = use[d["rooms"][use] == r]
        if len(m) >= 5:
            rooms.append(f"{ROOM_LABEL[r]}中位 {fmt(wan(q(d['price'][m], 50)))} 萬（{fmt(len(m))} 筆）")
    out["rooms"] = "；".join(rooms)
    out["btypes"] = "、".join(f"{k.split('(')[0]} {round(100*v/len(use))}%" for k, v in Counter(d["btype"][use]).most_common(3) if k)
    years = []
    yrs = d["year"][idx]
    for y in range(max(2013, yrs.max() - 7), yrs.max() + 1):
        m = idx[yrs == y]
        if len(m) >= 5:
            years.append(f"{y} 年 {fmt(wan(q(d['price'][m], 50)))} 萬")
    out["trend"] = "、".join(years)
    return out


def stats_text(p, recent_label):
    span = recent_label if p["recent"] else "全期間"
    s = (f"{span}一般成交 {fmt(p['n'])} 筆" + (f"（全期間 {fmt(p['n_all'])} 筆）" if p["recent"] else "") + "，已排除特殊交易。"
         f"扣除車位總價中位數 {fmt(p['med'])} 萬（中間一半落在 {fmt(p['p25'])}–{fmt(p['p75'])} 萬），"
         f"每坪單價中位數 {p['unit'] if p['unit'] is not None else '—'} 萬，扣車位面積中位數 {p['area'] if p['area'] is not None else '—'} 坪。")
    if p["rooms"]:
        s += f"房型：{p['rooms']}。"
    s += f"有車位比例 {p['park']}%，預售屋比例 {p['presale']}%"
    s += f"，成交物件目前屋齡中位數 {p["age"]} 年。" if p["age"] is not None else "。"
    if p["btypes"]:
        s += f"主要建物型態：{p['btypes']}。"
    if p["trend"]:
        s += f"歷年扣除車位總價中位數：{p['trend']}。"
    return s


def group_index(keys):
    order = np.argsort(keys, kind="stable")
    k = keys[order]
    starts = np.flatnonzero(np.r_[True, k[1:] != k[:-1]])
    ends = np.r_[starts[1:], len(k)]
    return {k[a]: order[a:b] for a, b in zip(starts, ends)}


def build_chunks(con):
    t0 = time.time()
    d = load(con)
    print(f"loaded {len(d['bid']):,} normal transactions in {time.time()-t0:.0f}s", flush=True)
    last = max(d["ym"])
    y, m = int(last[:4]), int(last[5:7])
    m0 = (y * 12 + m - 1) - (RECENT_MONTHS - 1)
    recent_from = f"{m0 // 12:04d}-{m0 % 12 + 1:02d}"
    recent_label = f"近 {RECENT_MONTHS // 12} 年（{recent_from} 至 {last}）"
    chunks = []

    for title, text in GUIDES:
        chunks.append(dict(kind="guide", ref=title, city=None, district=None, zone=None, bid=None,
                           title=title, text=text, n_tx=0))

    # districts
    city_of = dict(zip(d["district"], d["city"]))
    by_d = group_index(d["district"].astype(str))
    for dist, idx in by_d.items():
        p = profile(d, idx, recent_from)
        zc = Counter(d["zone"][idx[d["ym"][idx] >= recent_from]]).most_common(8)
        top = "、".join(f"{z}（{n} 筆）" for z, n in zc if z)
        text = f"{city_of[dist]}{dist}。" + stats_text(p, recent_label) + (f"成交最多的生活圈：{top}。" if top else "")
        chunks.append(dict(kind="district", ref=dist, city=city_of[dist], district=dist, zone=None, bid=None,
                           title=f"{dist}（{city_of[dist]}）行情", text=text, n_tx=p["n_all"]))
    print(f"districts {len(by_d)}", flush=True)

    # zones per district
    has_zone = np.flatnonzero(d["zone"] != "")
    keys = (d["district"][has_zone].astype(str) + "|" + d["zone"][has_zone].astype(str))
    nz = 0
    for key, sub in group_index(keys).items():
        idx = has_zone[sub]
        if len(idx) < 5:
            continue
        dist, zone = key.split("|", 1)
        p = profile(d, idx, recent_from)
        zt = d["ztype"][idx[0]]
        text = f"{city_of[dist]}{dist}「{zone}」生活圈（{ZONE_TYPE_ZH.get(zt, '')}）。" + stats_text(p, recent_label)
        chunks.append(dict(kind="zone", ref=zone, city=city_of[dist], district=dist, zone=zone, bid=None,
                           title=f"{dist}・{zone}", text=text, n_tx=p["n_all"]))
        nz += 1
    print(f"zones {nz}", flush=True)

    # buildings
    meta = {r[0]: r[1:] for r in con.execute(
        """SELECT b.bid, b.address_display, b.building_type, b.total_floors, b.completed_date, b.project_name,
                  (SELECT name FROM building_names n WHERE n.building_key = b.building_key LIMIT 1),
                  (SELECT zone FROM building_zones z WHERE z.building_key = b.building_key)
           FROM buildings b""")}
    by_b = group_index(d["bid"])
    nb = 0
    for bid, idx in by_b.items():
        if bid < 0 or len(idx) < MIN_BUILDING_TX or bid not in meta:
            continue
        addr, btype, floors, done, project, name, zone = meta[bid]
        dist, city = d["district"][idx[0]], d["city"][idx[0]]
        pr = d["price"][idx]
        un = d["unit"][idx][np.isfinite(d["unit"][idx])]
        yms = sorted(d["ym"][idx])
        label = name or project or addr
        rc = Counter(int(r) for r in d["rooms"][idx] if r >= 0)
        rooms = "、".join(f"{ROOM_LABEL[r]} {n} 筆" for r, n in sorted(rc.items()))
        recent = idx[d["ym"][idx] >= recent_from]
        text = (f"{city}{dist}" + (f"「{name}」" if name else "") + (f"（預售建案：{project}）" if project and project != name else "")
                + f"，門牌 {addr}" + (f"，{zone}生活圈" if zone else "") + "。"
                + (f"{btype.split('(')[0]}，" if btype else "") + (f"地上 {floors} 層，" if floors else "")
                + (f"{done[:4]} 年完工，目前屋齡約 {max(0, round((TODAY - dt.date.fromisoformat(done[:10])).days / 365.2425))} 年。" if done else "尚未完工或完工年不詳。")
                + f"共 {len(idx)} 筆一般成交（{yms[0]} 至 {yms[-1]}），扣除車位總價中位數 {fmt(wan(q(pr,50)))} 萬，"
                f"範圍 {fmt(wan(pr.min()))}–{fmt(wan(pr.max()))} 萬"
                + (f"，每坪單價中位數 {round(q(un,50)/10_000,1)} 萬" if len(un) else "") + "。"
                + (f"近 3 年 {len(recent)} 筆，中位 {fmt(wan(q(d['price'][recent],50)))} 萬。" if len(recent) else "近 3 年無成交。")
                + (f"房型：{rooms}。" if rooms else "")
                + f"有車位成交 {int(d['park'][idx].sum())} 筆。")
        chunks.append(dict(kind="building", ref=str(bid), city=city, district=dist, zone=zone, bid=int(bid),
                           title=f"{label}（{dist}）", text=text, n_tx=int(len(idx))))
        nb += 1
    print(f"buildings {nb}", flush=True)
    return chunks, recent_label


def write_tables(con, chunks, recent_label):
    con.executescript("""
        DROP TABLE IF EXISTS kb_fts; DROP TABLE IF EXISTS kb_chunks; DROP TABLE IF EXISTS kb_meta;
        CREATE TABLE kb_chunks (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, ref TEXT, city TEXT, district TEXT,
                                zone TEXT, bid INTEGER, title TEXT NOT NULL, text TEXT NOT NULL, n_tx INTEGER);
        CREATE INDEX idx_kb_kind ON kb_chunks(kind, district);
        CREATE VIRTUAL TABLE kb_fts USING fts5(title, text, content='kb_chunks', content_rowid='id', tokenize='trigram');
        CREATE TABLE kb_meta (k TEXT PRIMARY KEY, v TEXT);
    """)
    con.executemany("INSERT INTO kb_chunks (id,kind,ref,city,district,zone,bid,title,text,n_tx) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    [(i, c["kind"], c["ref"], c["city"], c["district"], c["zone"], c["bid"], c["title"], c["text"], c["n_tx"])
                     for i, c in enumerate(chunks)])
    con.execute("INSERT INTO kb_fts(kb_fts) VALUES ('rebuild')")
    con.execute("INSERT INTO kb_meta VALUES ('recent_label', ?), ('built_at', datetime('now'))", (recent_label,))
    con.commit()


def embed_texts(texts, batch=64):
    import httpx
    out = []
    with httpx.Client(timeout=300) as cl:
        for i in range(0, len(texts), batch):
            r = cl.post(f"{OLLAMA}/api/embed", json={"model": EMBED_MODEL, "input": texts[i:i + batch], "keep_alive": "5m", "options": {"num_ctx": 1024}})
            r.raise_for_status()
            out.extend(r.json()["embeddings"])
            if i // batch % 50 == 0:
                print(f"  embedded {i + len(texts[i:i+batch]):,}/{len(texts):,}", flush=True)
    v = np.asarray(out, dtype=np.float32)
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    return v.astype(np.float16)


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-embed", action="store_true")
    a = ap.parse_args(argv)
    con = sqlite3.connect(DB)
    chunks, label = build_chunks(con)
    write_tables(con, chunks, label)
    print(f"kb_chunks {len(chunks):,} rows written", flush=True)
    if a.no_embed:
        return
    t0 = time.time()
    v = embed_texts([f"{c['title']}\n{c['text']}" for c in chunks])
    np.save(VEC, v)
    VEC_META.write_text(json.dumps({"model": EMBED_MODEL, "dim": int(v.shape[1]), "count": len(chunks)}))
    print(f"vectors {v.shape} in {time.time()-t0:.0f}s -> {VEC.name}", flush=True)


if __name__ == "__main__":
    sys.exit(main())
