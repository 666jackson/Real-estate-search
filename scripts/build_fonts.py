"""Subset the OFL display fonts in data/raw/fonts/ to the characters this site uses -> app/static/fonts/*.woff2.
Chars = everything in app/static/*.html|js|css + district / zone / building / project names in the DB + ASCII.
Re-run after UI text or data changes:  ~/anaconda3/bin/python scripts/build_fonts.py
"""
import pathlib, shutil, sqlite3, string
from fontTools import subset

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW, OUT = ROOT / "data/raw/fonts", ROOT / "app/static/fonts"
FONTS = {  # source file -> output name
    "GenWanMin2TW-R.otf": "genwanmin-r.woff2", "GenWanMin2TW-M.otf": "genwanmin-m.woff2",
    "GenWanMin2TW-SB.otf": "genwanmin-sb.woff2", "Iansui-Regular.ttf": "iansui-r.woff2",
    "LXGWWenKaiTC-Regular.ttf": "wenkai-r.woff2", "LXGWWenKaiTC-Medium.ttf": "wenkai-m.woff2",
}
chars = set(string.printable) | set("０１２３４５６７８９，。、：；！？「」『』（）《》〈〉…—–・·／～％＋－×÷￥＄€°′″↑↓←→▲▼●○◆◇★☆✓✕")
for p in OUT.parent.glob("*.*"):
    if p.suffix in (".html", ".js", ".css"):
        chars |= set(p.read_text(encoding="utf-8"))
con = sqlite3.connect(ROOT / "data/realprice.db")
for q in ("SELECT DISTINCT district FROM transactions", "SELECT DISTINCT zone FROM building_zones",
          "SELECT DISTINCT name FROM building_names", "SELECT DISTINCT project_name FROM transactions"):
    for (v,) in con.execute(q):
        chars |= set(v or "")
text = "".join(sorted(c for c in chars if c.isprintable()))
OUT.mkdir(exist_ok=True)
for src, dst in FONTS.items():
    if not (RAW / src).exists():
        print("skip (missing)", src); continue
    opts = subset.Options(); opts.flavor = "woff2"; opts.layout_features = ["*"]; opts.name_IDs = ["*"]
    opts.notdef_outline = True; opts.drop_tables += ["DSIG"]; opts.hinting = False
    f = subset.load_font(str(RAW / src), opts)
    s = subset.Subsetter(opts); s.populate(text=text); s.subset(f)
    subset.save_font(f, str(OUT / dst), opts)
    print(f"{dst}: {(OUT / dst).stat().st_size // 1024} KB")
for lic in ("OFL-GenWanMin.txt", "OFL-Iansui.txt", "OFL-LXGWWenKaiTC.txt"):
    shutil.copy(RAW / lic, OUT / lic)
print(f"{len(text)} chars")
