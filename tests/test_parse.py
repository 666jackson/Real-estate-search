import csv
import random
from pathlib import Path

import pytest

from etl.parse import (
    cn_to_int, half, has_parking_from, is_special_note, parse_floor,
    parse_total_floors, publish_date, roc_to_date,
)

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("raw,expected", [
    ("1150601", ("2026-06-01", "ok")),
    ("990721", ("2010-07-21", "ok")),        # 6 碼：民國 99 年
    ("0860502", ("1997-05-02", "ok")),       # 前導 0
    ("06012", ("1971-12-01", "ym_only")),    # 只有年月 → 補 01
    ("1010500", ("2012-05-01", "ym_only")),  # 日為 00
    ("１１５０６０１", ("2026-06-01", "ok")),  # 全形
    ("", (None, "empty")),
    ("00001", (None, "bad")),
    ("056", (None, "bad")),                  # 只有年 → 無法解析
    ("1151301", (None, "bad")),              # 13 月
])
def test_roc_to_date(raw, expected):
    assert roc_to_date(raw) == expected


@pytest.mark.parametrize("raw,n", [("二十四", 24), ("十", 10), ("十二", 12), ("一百零一", 101), ("三", 3), ("22", 22), ("", None), ("abc", None)])
def test_cn_to_int(raw, n):
    assert cn_to_int(raw) == n


@pytest.mark.parametrize("raw,n", [("十二層", 12), ("22", 22), ("０２２", 22), ("", None), ("999", None), ("0", None)])
def test_total_floors(raw, n):
    assert parse_total_floors(raw) == n


@pytest.mark.parametrize("raw,expected", [
    ("三層", (3, "ok")),
    ("十一層，十二層", (11, "ok")),
    ("三層，陽台", (3, "ok")),
    ("陽台，五層", (5, "ok")),
    ("地下二層", (-2, "ok")),
    ("地下層", (-1, "ok")),
    ("一層，地下一層", (1, "ok")),
    ("全", (None, "whole")),
    ("見其他登記事項", (None, "none")),
    ("", (None, "empty")),
])
def test_parse_floor(raw, expected):
    assert parse_floor(raw) == expected


def test_half_width():
    assert half("忠孝東路四段１８１～２１０號") == "忠孝東路四段181~210號"


def test_parking_and_special():
    assert has_parking_from("房地(土地+建物)+車位", "土地1建物1車位1")
    assert not has_parking_from("房地(土地+建物)", "土地1建物1車位0")
    assert is_special_note("親友、員工或其他特殊關係間之交易")
    assert not is_special_note("含車位")


def test_publish_order():
    assert publish_date("113S4") < publish_date("114S1")
    assert publish_date("115S3") < publish_date("current_20261211") < publish_date("115S4")


# ---- 隨機抽 20 筆，與原始 CSV 獨立手算比對（需先跑 etl.download 與 etl.parse）
OUT = ROOT / "data" / "interim" / "transactions.csv"


@pytest.mark.skipif(not OUT.exists(), reason="尚未產生 data/interim/transactions.csv")
def test_random_20_match_raw():
    with OUT.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    rng = random.Random(20261212)
    for rec in rng.sample(rows, 20):
        # 直接讀原始檔、自己切欄（不經 etl 程式碼）
        from etl.csvio import raw_text
        lines = raw_text(rec["source_file"]).splitlines()
        header = lines[0].split(",")
        col = {h.replace("(", "").replace(")", ""): i for i, h in enumerate(header)}
        raw = next(line.split(",") for line in lines[2:] if f",{rec['id']}," in line)
        total = int(raw[col["總價元"]])
        park = int(raw[col["車位總價元"]] or 0)
        area = float(raw[col["建物移轉總面積平方公尺"]])
        park_area = float(raw[col["車位移轉總面積平方公尺"]] or 0)
        ex = total - park
        area_ex_ping = (area - park_area) / 3.3058
        assert int(rec["price_ex_parking"]) == ex, rec["id"]
        assert float(rec["area_ping"]) == pytest.approx(area / 3.3058, abs=1e-3), rec["id"]
        if area_ex_ping >= 1.0:  # config: min_area_ex_parking_ping
            assert int(rec["unit_price_ping"]) == pytest.approx(ex / area_ex_ping, abs=1), rec["id"]
        else:
            assert rec["unit_price_ping"] == "", rec["id"]


def test_parking_only_building_has_no_unit_price():
    from etl.parse import Stats, transform
    from collections import Counter
    r = {"交易標的": "房地(土地+建物)+車位", "交易年月日": "1011128", "建物移轉總面積平方公尺": "37.940000000000005",
         "車位移轉總面積平方公尺": "37.94", "總價元": "1500000", "車位總價元": "0", "土地位置建物門牌": "景平路250號地下三層",
         "鄉鎮市區": "中和區", "編號": "X", "交易筆棟數": "土地1建物1車位1"}
    rec = transform(r, "f", "a", "test", Stats(Counter()))
    assert rec["unit_price_ping"] is None
