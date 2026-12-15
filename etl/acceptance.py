"""第一階段完成條件驗收（CLAUDE.md）。用法：.venv/bin/python -m etl.acceptance"""
from __future__ import annotations

import csv
import re
import sqlite3
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "data" / "raw"
DB = ROOT / "data" / "realprice.db"
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str) -> None:
    results.append((name, ok, detail))
    print(f"{'✓' if ok else '✗'} {name}\n    {detail}\n")


def main() -> int:
    from etl.download import FIRST_SEASON, current_season, season_range
    from etl.csvio import raw_text, read_lvr_csv

    # 1. 季資料下載
    seasons = season_range(FIRST_SEASON, current_season())
    have, missing = [], []
    for s in seasons:
        z = RAW / f"{s}.zip"
        try:
            ok = z.exists() and z.read_bytes()[:2] == b"PK" and zipfile.ZipFile(z).testzip() is None
        except zipfile.BadZipFile:
            ok = False
        (have if ok else missing).append(s)
    log = (RAW / "download.log").read_text(encoding="utf-8") if (RAW / "download.log").exists() else ""
    reasons = {s: re.findall(rf"{s} 失敗：(.*)", log)[-1:] for s in missing}
    unexplained = [s for s in missing if not reasons[s]]
    check("1. 101S3 至今季資料已下載，失敗有記錄原因",
          not unexplained and len(have) >= len(seasons) - 1,
          f"成功 {len(have)}/{len(seasons)} 季；未取得：" + ("、".join(f"{s}（{reasons[s][0][:40]}）" for s in missing) or "無")
          + (f"；無原因：{unexplained}" if unexplained else ""))

    # 2. 對帳：原始建物筆數 − 重複 = DB 筆數
    raw_bld, ids = 0, set()
    sources = [f"{z.stem}/{n}" for z in sorted(RAW.glob("*S*.zip")) if z.read_bytes()[:2] == b"PK"
               for n in zipfile.ZipFile(z).namelist() if re.fullmatch(r"[af]_lvr_land_[ab]\.csv", n)]
    sources += [f"current_{z.stem}/{n}" for z in sorted((RAW / "current").glob("*.zip"))
                for n in zipfile.ZipFile(z).namelist() if re.fullmatch(r"[af]_lvr_land_[ab]\.csv", n)]
    for src in sources:
        for r in read_lvr_csv(Path(src), raw_text(src)).rows:
            if "建物" in r["交易標的"]:
                raw_bld += 1
                ids.add(r["編號"])
    dup = raw_bld - len(ids)
    con = sqlite3.connect(DB)
    n_db = con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    print("    對帳表")
    print(f"    原始 CSV 建物交易筆數   {raw_bld:>10,}")
    print(f"    − 重複編號              {dup:>10,}")
    print(f"    = 應有                  {raw_bld - dup:>10,}")
    print(f"    資料庫 transactions     {n_db:>10,}")
    check("2. 資料庫筆數 = 原始建物交易筆數 − 重複筆數", n_db == raw_bld - dup,
          f"{raw_bld:,} − {dup:,} = {raw_bld - dup:,}；資料庫 {n_db:,}")

    # 4. 門牌定位成功率
    n_geo = con.execute("SELECT COUNT(lat) FROM transactions").fetchone()[0]
    with (ROOT / "data" / "geocode_failed.csv").open(encoding="utf-8") as fh:
        failed = list(csv.DictReader(fh))
    rate = n_geo / n_db
    check("4. 門牌定位成功率 ≥ 90%，印出失敗清單", rate >= 0.9,
          f"以交易筆數：{n_geo:,}/{n_db:,} = {rate:.1%}；失敗門牌 {len(failed):,} 個，清單 data/geocode_failed.csv"
          f"（交易最多：{failed[0]['raw_address']} {failed[0]['tx_count']} 筆）")

    # 5. API 速度
    from fastapi.testclient import TestClient
    from app.main import app
    worst = []
    with TestClient(app) as c:
        for q in ["price_min=1000&price_max=3000", "price_min=1000&price_max=3000&include_parking=true",
                  "price_min=0&price_max=1000", "price_min=5000", ""]:
            c.get(f"/api/buildings?{q}")
            t = time.time()
            r = c.get(f"/api/buildings?{q}", headers={"Accept-Encoding": "gzip"})
            worst.append((time.time() - t, q or "（不設總價）", r.json()["building_count"]))
    w = max(worst)
    check("5. 總價區間篩選 API < 1 秒", w[0] < 1.0,
          "；".join(f"{q} {t:.2f}s/{n:,}棟" for t, q, n in worst))

    # 3 & 6. pytest
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", str(ROOT / "tests")], capture_output=True, text=True, cwd=ROOT)
    last = p.stdout.strip().splitlines()[-1] if p.stdout.strip() else p.stderr[-200:]
    p20 = subprocess.run([sys.executable, "-m", "pytest", "-q", str(ROOT / "tests" / "test_load.py"), "-k", "random_20"],
                         capture_output=True, text=True, cwd=ROOT)
    check("3. 隨機 20 筆與原始資料手算一致（tests/test_load.py）", p20.returncode == 0,
          p20.stdout.strip().splitlines()[-1] if p20.stdout.strip() else p20.stderr[-200:])
    check("6. pytest 全部通過", p.returncode == 0, last)

    print("=" * 40)
    ok = all(r[1] for r in results)
    print(f"第一階段驗收：{'全部通過' if ok else '未通過'}（{sum(r[1] for r in results)}/{len(results)}）")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
