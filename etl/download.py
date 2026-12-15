"""下載內政部實價登錄「季資料」zip，並解出台北市（a）、新北市（f）的買賣與預售屋 CSV。

資料來源：內政部不動產成交案件實際資訊（實價登錄）開放資料
https://plvr.land.moi.gov.tw/DownloadOpenData
依「政府資料開放授權條款」提供，可自由下載利用。本程式只下載官方公開的 zip，
請求間隔 ≥ 2 秒，不存取任何房仲網站。

用法：
  python -m etl.download --season 113S4          # 只抓一季（驗證用）
  python -m etl.download                         # 101S3 至今全部
  python -m etl.download --from 110S1 --to 113S4
  python -m etl.download --current               # 本期資料（每月 1、11、21 日發布）

本期資料注意：該網址只提供「最近一次發布」的 10 天份資料，舊批次無法回補，
所以每一批依建置日期另存（data/raw/current/YYYYMMDD.zip），不覆蓋。
季資料發布後會涵蓋這些批次；同一「編號」以較晚發布者為準（見 etl/parse.py）。
"""
from __future__ import annotations

import argparse
import datetime as dt
import logging
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RAW_DIR = ROOT / "data" / "raw"
CSV_DIR = RAW_DIR / "csv"
LOG_PATH = RAW_DIR / "download.log"

URL = "https://plvr.land.moi.gov.tw/DownloadSeason?season={season}&type=zip&fileName=lvr_landcsv.zip"
CURRENT_URL = "https://plvr.land.moi.gov.tw/Download?type=zip&fileName=lvr_landcsv.zip"
CURRENT_DIR = RAW_DIR / "current"
USER_AGENT ="realprice-map-etl/0.1 (open-data download)"
MIN_INTERVAL_SEC = 2.0
TIMEOUT_SEC = 120
FIRST_SEASON = (101, 3)  # 實價登錄自 2012-08 開始

# 台北市 a、新北市 f；買賣 _a、預售屋 _b（含 _build/_land/_park 子表）；租賃 _c 不取
WANTED = re.compile(r"^[af]_lvr_land_[ab](?:_(?:build|land|park))?\.csv$")
SEASON_RE = re.compile(r"^(\d{2,3})S([1-4])$")

log = logging.getLogger("download")


def parse_season(code: str) -> tuple[int, int]:
    m = SEASON_RE.match(code)
    if not m:
        raise ValueError(f"季代碼格式錯誤：{code}（應為 民國年+S+季，例 113S4）")
    return int(m.group(1)), int(m.group(2))


def season_code(y: int, q: int) -> str:
    return f"{y}S{q}"


def current_season(today: dt.date | None = None) -> tuple[int, int]:
    today = today or dt.date.today()
    return today.year - 1911, (today.month - 1) // 3 + 1


def season_range(start: tuple[int, int], end: tuple[int, int]) -> list[str]:
    out, (y, q) = [], start
    while (y, q) <= end:
        out.append(season_code(y, q))
        y, q = (y, q + 1) if q < 4 else (y + 1, 1)
    return out


def is_valid_zip(path: Path) -> tuple[bool, str]:
    """前兩個位元組必須是 PK，且 zip 結構與 CRC 正確。"""
    try:
        with path.open("rb") as f:
            head = f.read(2)
        if head != b"PK":
            return False, f"不是 zip（開頭 {head!r}），可能是尚未發布的季別回傳的 HTML"
        with zipfile.ZipFile(path) as z:
            bad = z.testzip()
            if bad:
                return False, f"zip 內檔案損毀：{bad}"
        return True, ""
    except (OSError, zipfile.BadZipFile) as e:
        return False, f"zip 無法開啟：{e}"


class Throttle:
    def __init__(self, interval: float):
        self.interval, self.last = interval, 0.0

    def wait(self) -> None:
        gap = time.monotonic() - self.last
        if gap < self.interval:
            time.sleep(self.interval - gap)
        self.last = time.monotonic()


def fetch(season: str, dest: Path, throttle: Throttle, url: str | None = None) -> tuple[bool, str]:
    tmp = dest.with_suffix(".part")
    throttle.wait()
    req = urllib.request.Request(url or URL.format(season=season), headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SEC) as resp, tmp.open("wb") as f:
            ctype = resp.headers.get("Content-Type", "")
            while chunk := resp.read(1 << 16):
                f.write(chunk)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        tmp.unlink(missing_ok=True)
        return False, f"下載失敗：{e}"
    ok, why = is_valid_zip(tmp)
    if not ok:
        tmp.unlink(missing_ok=True)
        return False, f"{why}（Content-Type: {ctype}）"
    tmp.replace(dest)
    return True, ""


def run_current() -> int:
    """下載本期資料，依 zip 內 CSV 的建置日期命名；同一批已存在就不重存。"""
    CURRENT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CURRENT_DIR / "_incoming.zip"
    ok, why = fetch("current", tmp, Throttle(MIN_INTERVAL_SEC), url=CURRENT_URL)
    if not ok:
        log.error("本期資料失敗：%s", why)
        print(f"\n✗ 本期資料失敗：{why}")
        return 1
    with zipfile.ZipFile(tmp) as z:
        stamps = [i.date_time for i in z.infolist() if WANTED.match(i.filename)]
        desc = ""
        if "build_time.xml" in z.namelist():
            m = re.search(r"<lvr_time>(.*?)</lvr_time>", z.read("build_time.xml").decode("utf-8", "replace"), re.S)
            desc = m.group(1).strip() if m else ""
    if not stamps:
        tmp.unlink()
        print("\n✗ 本期資料 zip 內沒有台北市／新北市 CSV")
        return 1
    y, mo, d = max(stamps)[:3]
    batch = f"{y:04d}{mo:02d}{d:02d}"
    dest = CURRENT_DIR / f"{batch}.zip"
    if dest.exists():
        tmp.unlink()
        state = "已存在，未重存"
    else:
        tmp.replace(dest)
        state = "新批次"
    files = extract(f"current_{batch}", dest)
    (CSV_DIR / f"current_{batch}" / "build_time.txt").write_text(desc + "\n", encoding="utf-8")
    log.info("本期資料 %s（%s）：%d 個 CSV；%s", batch, state, len(files), desc)
    print(f"\n✓ 本期資料批次 {batch}（{state}），解出 {len(files)} 個 CSV\n  {desc}")
    return 0


def extract(season: str, zpath: Path) -> list[str]:
    out_dir = CSV_DIR / season
    out_dir.mkdir(parents=True, exist_ok=True)
    got = []
    with zipfile.ZipFile(zpath) as z:
        for name in z.namelist():
            if WANTED.match(name):  # 檔名白名單同時避免 zip 路徑穿越
                (out_dir / name).write_bytes(z.read(name))
                got.append(name)
    return sorted(got)


def run_extract_only() -> int:
    """data/raw/csv/ 被刪掉（省空間）後，從本機 zip 重建，不連網。"""
    n = 0
    for z in sorted(RAW_DIR.glob("*S*.zip")):
        if is_valid_zip(z)[0]:
            n += len(extract(z.stem, z))
    for z in sorted((RAW_DIR / "current").glob("*.zip")):
        if is_valid_zip(z)[0]:
            n += len(extract(f"current_{z.stem}", z))
    print(f"已從本機 zip 解出 {n} 個 CSV 到 {CSV_DIR}")
    return 0


def run(seasons: list[str]) -> int:
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    throttle = Throttle(MIN_INTERVAL_SEC)
    ok_list: list[tuple[str, str, int]] = []
    failed: list[tuple[str, str]] = []

    for s in seasons:
        zpath = RAW_DIR / f"{s}.zip"
        source = "已存在"
        if zpath.exists():
            valid, why = is_valid_zip(zpath)
            if not valid:
                log.warning("%s 既有檔案無效（%s），重新下載", s, why)
                zpath.unlink()
        if not zpath.exists():
            source = "下載"
            ok, why = fetch(s, zpath, throttle)
            if not ok:
                log.error("%s 失敗：%s", s, why)
                failed.append((s, why))
                continue
        files = extract(s, zpath)
        if not files:
            log.warning("%s zip 正常但沒有台北市／新北市的買賣或預售屋 CSV", s)
        log.info("%s 成功（%s）：%d 個 CSV %s", s, source, len(files), files)
        ok_list.append((s, source, len(files)))

    print("\n===== 下載結果 =====")
    print(f"成功 {len(ok_list)} 季，失敗 {len(failed)} 季")
    for s, src, n in ok_list:
        print(f"  ✓ {s}（{src}）解出 {n} 個 CSV")
    for s, why in failed:
        print(f"  ✗ {s}：{why}")
    print(f"log：{LOG_PATH}")
    return 1 if failed and not ok_list else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--season", help="只處理這一季，例 113S4")
    p.add_argument("--from", dest="start", help="起始季（預設 101S3）")
    p.add_argument("--to", dest="end", help="結束季（預設本季）")
    p.add_argument("--current", action="store_true", help="下載本期資料（不抓季資料）")
    p.add_argument("--extract-only", action="store_true", help="不連網，只把本機已有的 zip 重新解壓到 data/raw/csv/")
    a = p.parse_args(argv)

    RAW_DIR.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(LOG_PATH, encoding="utf-8"), logging.StreamHandler(sys.stdout)],
    )
    if a.extract_only:
        return run_extract_only()
    if a.current:
        return run_current()
    if a.season:
        parse_season(a.season)
        seasons = [a.season]
    else:
        start = parse_season(a.start) if a.start else FIRST_SEASON
        end = parse_season(a.end) if a.end else current_season()
        seasons = season_range(start, end)
    return run(seasons)


if __name__ == "__main__":
    sys.exit(main())
