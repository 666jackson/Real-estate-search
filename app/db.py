"""SQLite 連線（唯讀）。"""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

DB_PATH = Path(os.environ.get("REALPRICE_DB", Path(__file__).resolve().parent.parent / "data" / "realprice.db"))


def connect() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


def get_db():
    con = connect()
    try:
        yield con
    finally:
        con.close()
