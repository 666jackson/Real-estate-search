"""讀實價登錄 CSV 的共用函式。

原始檔不是標準 CSV，已知狀況（以 101S3–115S3 實測）：
- UTF-8 BOM；第 1 列中文欄名、第 2 列英文欄名。
- 欄位內的雙引號「不是」CSV 跳脫用途（例：棟及號 `"6號`），所以不能用 csv 模組的引號解析，
  一律以逗號直接切。
- 少數欄位內含換行（例：_build 的主要用途「屋頂突出物⏎水箱」）→ 欄數不足時與下一行合併。
- 少數自由文字欄位含逗號（例：棟及號 `A棟A3-1,2F號`）→ 欄數過多時把多出的欄併回該欄。
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
import zipfile
from pathlib import Path

# 欄數過多時，多出來的逗號視為屬於這些自由文字欄（依序找第一個存在的）
FREE_TEXT_COLS = ("棟及號", "備註", "建案名稱")


def norm_header(name: str) -> str:
    """欄名正規化：全形轉半形、去空白與括號。例：車位移轉總面積(平方公尺) → 車位移轉總面積平方公尺"""
    return re.sub(r"[\s()（）]", "", unicodedata.normalize("NFKC", name)).lstrip("﻿")


@dataclass
class LvrCsv:
    path: Path
    header: list[str]                     # 已正規化的中文欄名
    rows: list[dict[str, str]]
    issues: list[tuple[int, str, str]] = field(default_factory=list)  # (原始行號, 類型, 說明)


RAW_DIR = Path(__file__).resolve().parent.parent / "data" / "raw"


def zip_for(source_file: str) -> tuple[Path, str]:
    """source_file（例 110S3/a_lvr_land_a.csv、current_20261211/f_lvr_land_b.csv）→ (zip 路徑, zip 內檔名)。"""
    batch, name = source_file.split("/", 1)
    if batch.startswith("current_"):
        return RAW_DIR / "current" / f"{batch.removeprefix('current_')}.zip", name
    return RAW_DIR / f"{batch}.zip", name


def raw_text(source_file: str) -> str:
    """讀原始 CSV 文字：優先用解壓後的 data/raw/csv/，不存在就直接從 zip 讀（解壓目錄可刪以省空間）。"""
    p = RAW_DIR / "csv" / source_file
    if p.exists():
        return p.read_text(encoding="utf-8-sig")
    zpath, name = zip_for(source_file)
    with zipfile.ZipFile(zpath) as z:
        return z.read(name).decode("utf-8-sig")


def read_lvr_csv(path: Path, text: str | None = None) -> LvrCsv:
    if text is None:
        text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    if len(lines) < 2:
        return LvrCsv(path, [], [], [(0, "empty", "檔案少於兩列標頭")])
    header = [norm_header(h) for h in lines[0].split(",")]
    n = len(header)
    out = LvrCsv(path, header, [])
    merge_col = next((header.index(c) for c in FREE_TEXT_COLS if c in header), None)

    i = 2
    while i < len(lines):
        start = i
        buf = lines[i]
        i += 1
        if not buf.strip():
            continue
        fields = buf.split(",")
        while len(fields) < n and i < len(lines):
            nxt = lines[i].split(",")
            if len(fields) + len(nxt) - 1 > n:
                break
            buf += "\n" + lines[i]
            i += 1
            fields = buf.split(",")
        if i - start > 1:
            out.issues.append((start + 1, "joined_lines", f"欄內換行，合併 {i - start} 行"))
        if len(fields) > n:
            if merge_col is None:
                out.issues.append((start + 1, "too_many_fields", f"{len(fields)} 欄 > {n}，略過"))
                continue
            extra = len(fields) - n
            fields[merge_col:merge_col + extra + 1] = [",".join(fields[merge_col:merge_col + extra + 1])]
            out.issues.append((start + 1, "merged_comma", f"「{header[merge_col]}」含逗號：{fields[merge_col]}"))
        if len(fields) < n:
            out.issues.append((start + 1, "too_few_fields", f"{len(fields)} 欄 < {n}，略過"))
            continue
        out.rows.append(dict(zip(header, fields)))
    return out
