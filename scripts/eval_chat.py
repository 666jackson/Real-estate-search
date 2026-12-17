"""Eval the LLM filter parser on tests/eval/chat_parse.jsonl (needs Ollama + the chat model).
Usage: .venv/bin/python scripts/eval_chat.py"""
import json, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import chat
from app.db import connect
from app.fastindex import get_index

con = connect(); kb = chat.get_kb(con); dists = get_index(con).dist_names
base = {"city": ["台北市", "新北市"], "district": [], "zone": [], "price_min": 1000, "price_max": 3000,
        "include_parking": False, "rooms": [], "parking": "any", "building_type": []}
ok_all = 0; rows = [json.loads(l) for l in open("tests/eval/chat_parse.jsonl", encoding="utf-8")]
for r in rows:
    t = time.time(); p = chat._parse(r["q"], [], base, dists)
    d, z = chat.resolve_places(p.get("places") or [], kb, dists)
    d = list(dict.fromkeys([x for x in p.get("districts") or [] if x in dists] + d))
    f, _ = chat.merge(base, p, d, z)
    bad = []
    for k, v in r["expect"].items():
        if k == "intent": got = p.get("intent")
        elif k == "zone_contains": got = f.get("zone"); ok = any(v in x for x in got or []); bad += [] if ok else [f"zone={got}"]; continue
        elif k in ("district", "rooms", "building_type"): got = sorted(f.get(k) or []); v = sorted(v)
        else: got = f.get(k)
        if isinstance(v, (int, float)) and isinstance(got, (int, float)): same = abs(got - v) < 1e-6
        else: same = got == v
        if not same: bad.append(f"{k}={got!r}≠{v!r}")
    ok_all += not bad
    print(f"{'OK ' if not bad else 'BAD'} {time.time()-t:4.1f}s  {r['q']}  {'; '.join(bad)}")
print(f"\n{ok_all}/{len(rows)} fully correct")
