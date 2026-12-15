"""資料庫內容與原始 CSV 比對（需先跑完 ETL）。"""
import random
import sqlite3
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "realprice.db"
pytestmark = pytest.mark.skipif(not DB.exists(), reason="尚未產生 data/realprice.db")


def raw_row(source_file: str, tx_id: str) -> dict[str, str]:
    """直接讀原始 CSV、自己切欄（不經 etl 程式碼）。"""
    from etl.csvio import raw_text
    lines = raw_text(source_file).splitlines()
    header = [h.replace("(", "").replace(")", "") for h in lines[0].split(",")]
    for line in lines[2:]:
        if f",{tx_id}," in line:
            return dict(zip(header, line.split(",")))
    raise AssertionError(f"原始檔找不到 {tx_id}")


def test_random_20_db_rows_match_raw_hand_calculation():
    con = sqlite3.connect(DB)
    ids = [r[0] for r in con.execute("SELECT id FROM transactions")]
    for tx_id in random.Random(20261213).sample(ids, 20):
        source, ex, area, unit = con.execute(
            "SELECT source_file, price_ex_parking, area_ping, unit_price_ping FROM transactions WHERE id = ?", (tx_id,)).fetchone()
        r = raw_row(source, tx_id)
        total, park = int(r["總價元"]), int(r["車位總價元"] or 0)
        a, pa = float(r["建物移轉總面積平方公尺"]), float(r["車位移轉總面積平方公尺"] or 0)
        assert ex == total - park, tx_id
        assert area == pytest.approx(a / 3.3058, abs=1e-3), tx_id
        a_ex = (a - pa) / 3.3058
        if a_ex >= 1.0:
            assert unit == pytest.approx((total - park) / a_ex, abs=1), tx_id
        else:
            assert unit is None, tx_id


def test_db_has_no_duplicate_ids():
    con = sqlite3.connect(DB)
    n, distinct = con.execute("SELECT COUNT(*), COUNT(DISTINCT id) FROM transactions").fetchone()
    assert n == distinct
