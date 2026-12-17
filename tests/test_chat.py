"""Deterministic parts of the RAG chat (no LLM needed)."""
import pytest

from app import chat
from app.db import connect


@pytest.fixture(scope="module")
def kb():
    con = connect()
    try:
        con.execute("SELECT 1 FROM kb_chunks LIMIT 1")
    except Exception:
        pytest.skip("knowledge base not built (python -m etl.kb)")
    return chat.get_kb(con)


DISTRICTS = ["大安區", "信義區", "板橋區", "中正區", "永和區", "中和區"]


def test_resolve_mrt_and_district(kb):
    d, z = chat.resolve_places(["大安站"], kb, DISTRICTS)
    assert "捷運大安站" in z and "大安區" in d
    d, z = chat.resolve_places(["捷運科技大樓站附近"], kb, DISTRICTS)
    assert z[0] == "捷運科技大樓站"
    d, z = chat.resolve_places(["信義區"], kb, DISTRICTS)
    assert d == ["信義區"] and z == []
    d, z = chat.resolve_places(["板橋"], kb, DISTRICTS)
    assert d == ["板橋區"]


def test_merge_budget_rooms_parking():
    cur = {"district": [], "zone": [], "price_min": 1000, "price_max": 3000, "rooms": [], "parking": "any"}
    p = {"intent": "search", "budget": {"min": 0, "max": 2000}, "rooms": [3, 4], "parking": "yes", "clear": []}
    f, changed = chat.merge(cur, p, ["大安區"], ["捷運大安站"])
    assert (f["price_min"], f["price_max"]) == (None, 2000)
    assert f["rooms"] == [3, 4] and f["parking"] == "yes"
    assert f["district"] == ["大安區"] and f["zone"] == ["捷運大安站"]
    assert {"price_min", "price_max", "rooms", "parking", "district", "zone"} <= set(changed)


def test_merge_keeps_unmentioned_and_clears():
    cur = {"district": ["大安區"], "zone": [], "price_min": 1000, "price_max": 2000, "rooms": [3], "parking": "yes"}
    f, changed = chat.merge(cur, {"intent": "search", "clear": ["parking"], "rooms": None, "budget": None}, [], [])
    assert f["rooms"] == [3] and f["district"] == ["大安區"] and f["parking"] == "any"
    assert changed == ["parking"]


def test_merge_rejects_garbage_values():
    cur = {"price_min": 1000, "price_max": 3000}
    f, _ = chat.merge(cur, {"budget": {"min": 5000, "max": 100}, "rooms": [9], "age_max": 999,
                            "building_type": ["城堡", "華廈"], "clear": []}, [], [])
    assert (f["price_min"], f["price_max"]) == (100, 5000)
    assert f["rooms"] == [4] and f.get("age_max") is None and f["building_type"] == ["華廈"]


def test_filters_stats_match_buildings_api(kb):
    from fastapi.testclient import TestClient
    from app.main import app
    f = {"district": ["大安區"], "price_min": 1000, "price_max": 2000, "rooms": [2]}
    flt = chat.to_filters(f)
    con = connect()
    stats, live, bbox = chat.compute(con, flt); bids = set(live)
    with TestClient(app) as c:
        r = c.get("/api/buildings", params={"district": "大安區", "price_min": 1000, "price_max": 2000, "rooms": 2}).json()
    assert stats["tx_count"] == r["tx_count"] and stats["building_count"] == r["building_count"]
    assert bids == {row[0] for row in r["rows"]}
    assert 121.5 < bbox[0] < bbox[2] < 121.6


def test_retrieve_respects_filters(kb):
    con = connect()
    flt = chat.to_filters({"district": ["大安區"], "zone": ["捷運大安站"], "price_min": 1000, "price_max": 2000})
    _, live, _ = chat.compute(con, flt); bids = set(live)
    ids = chat.retrieve(con, kb, "捷運大安站 兩房", flt, bids)
    assert any(kb.kind[i] == "zone" and kb.zone[i] == "捷運大安站" for i in ids)
    assert any(kb.kind[i] == "building" for i in ids)
    for i in ids:
        if kb.kind[i] == "building":
            assert kb.bid[i] in bids and kb.district[i] == "大安區"


def test_chips_and_public_safety():
    c = chat.chips({"district": ["大安區"], "price_max": 2000, "rooms": [3, 4], "parking": "yes"})
    labels = [x["label"] for x in c]
    assert "大安" in labels and "總價 2,000 萬內（扣車位）" in labels and "3 房、4 房以上" in labels
    assert "photo" not in str(c)


def test_retrieve_stays_in_district_with_shared_zone_names(kb):
    """Zones like 捷運信義安和站 exist in several districts; only the chosen district's chunks may appear."""
    con = connect()
    zones = chat.mrt_zones(kb, ["大安區"])
    assert "捷運大安站" in zones and all(z.startswith("捷運") for z in zones)
    flt = chat.to_filters({"district": ["大安區"], "zone": zones, "price_max": 2000, "rooms": [3]})
    _, live, _ = chat.compute(con, flt)
    for i in chat.retrieve(con, kb, "大安區捷運站附近三房", flt, set(live)):
        assert kb.kind[i] == "guide" or kb.district[i] == "大安區"
