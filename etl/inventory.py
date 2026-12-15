"""逐季盤點已解出的 CSV：筆數、含建物筆數、跨季重複編號、缺漏檔案、欄名版本、格式問題。

用法：python -m etl.inventory
"""
from __future__ import annotations

from collections import Counter
from pathlib import Path

from etl.csvio import read_lvr_csv

CSV_DIR = Path(__file__).resolve().parent.parent / "data" / "raw" / "csv"
MAIN = ["a_lvr_land_a", "a_lvr_land_b", "f_lvr_land_a", "f_lvr_land_b"]
LABEL = {"a_lvr_land_a": "北市買賣", "a_lvr_land_b": "北市預售", "f_lvr_land_a": "新北買賣", "f_lvr_land_b": "新北預售"}
EXPECTED = {f"{c}_lvr_land_{t}{s}.csv" for c in "af" for t in "ab" for s in ("", "_build", "_land", "_park")} - {
    "a_lvr_land_b_build.csv", "f_lvr_land_b_build.csv"}  # 預售屋本來就沒有 _build 子表


def season_key(s: str) -> tuple[int, int]:
    y, q = s.split("S")
    return int(y), int(q)


def main() -> None:
    seen: Counter[str] = Counter()
    headers: dict[str, set[tuple[str, ...]]] = {m: set() for m in MAIN}
    tot: Counter[str] = Counter()
    issues: list[tuple[str, int, str, str]] = []

    print(f"{'季':6} " + " ".join(f"{LABEL[m]:>13}" for m in MAIN) + "   缺檔")
    for d in sorted((p for p in CSV_DIR.iterdir() if p.is_dir()), key=lambda p: season_key(p.name)):
        for f in sorted(d.glob("*.csv")):
            res = read_lvr_csv(f)
            issues += [(f"{d.name}/{f.name}", ln, k, msg) for ln, k, msg in res.issues]
            m = f.stem
            if m not in MAIN:
                continue
            headers[m].add(tuple(res.header))
            bld = [r for r in res.rows if "建物" in r["交易標的"]]
            seen.update(r["編號"] for r in bld)
            tot[m, "all"] += len(res.rows)
            tot[m, "bld"] += len(bld)
        row = []
        for m in MAIN:
            f = d / f"{m}.csv"
            if f.exists():
                r = read_lvr_csv(f).rows
                row.append(f"{len(r):>6}/{sum('建物' in x['交易標的'] for x in r):>6}")
            else:
                row.append(f"{'—':>13}")
        missing = sorted(EXPECTED - {p.name for p in d.iterdir()})
        miss = "全部" if len(missing) == len(EXPECTED) else ",".join(x.replace("_lvr_land", "").removesuffix(".csv") for x in missing)
        print(f"{d.name:6} " + " ".join(row) + (f"   {miss}" if missing else ""))
    print("（每格：全部筆數 / 交易標的含建物筆數）\n")

    for m in MAIN:
        print(f"{LABEL[m]}：全部 {tot[m, 'all']:,}，含建物 {tot[m, 'bld']:,}，欄名版本 {len(headers[m])} 種")
        if len(headers[m]) > 1:
            allcols = set().union(*headers[m])
            for h in sorted(headers[m], key=len):
                lack = [c for c in allcols if c not in h]
                print(f"    {len(h)} 欄版本，缺：{lack or '無'}")
    n_bld = sum(seen.values())
    dup = sum(1 for v in seen.values() if v > 1)
    print(f"\n含建物總筆數 {n_bld:,}；不重複編號 {len(seen):,}；重複出現的編號 {dup:,} 個（去重會刪掉 {n_bld - len(seen):,} 筆）")

    print(f"\n格式問題（已自動修正或略過）：{len(issues)} 處")
    kinds = Counter(k for _, _, k, _ in issues)
    for k, v in kinds.items():
        print(f"  {k}: {v}")
    for f, ln, k, msg in issues[:20]:
        print(f"  {f}:{ln} {k} {msg}")


if __name__ == "__main__":
    main()
