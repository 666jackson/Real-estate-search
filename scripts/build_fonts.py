"""Subset the OFL display fonts in data/raw/fonts/ to the characters this site uses -> app/static/fonts/*.woff2.
Chars = everything in app/static/*.html|js|css + district / zone / building / project names in the DB + ASCII.
Re-run after UI text or data changes:  ~/anaconda3/bin/python scripts/build_fonts.py
"""
import pathlib, shutil, sqlite3, string
from fontTools import subset

ROOT = pathlib.Path(__file__).resolve().parent.parent
RAW, OUT = ROOT / "data/raw/fonts", ROOT / "app/static/fonts"
FONTS = {  # source file -> output name (subset + woff2). All OFL; none of these names are Reserved Font Names.
    "NotoSansTC-VF.ttf": "notosanstc-vf.woff2",           # variable wght 100-900
    "ChironGoRoundTC-VF.ttf": "chirongoround-vf.woff2",   # variable wght
    "Geist-VF.ttf": "geist-vf.woff2", "GeistMono-VF.ttf": "geistmono-vf.woff2",
    "InstrumentSans-VF.ttf": "instrumentsans-vf.woff2", "BricolageGrotesque-VF.ttf": "bricolage-vf.woff2",
    "Manrope-VF.ttf": "manrope-vf.woff2", "InstrumentSerif-Regular.ttf": "instrumentserif-r.woff2",
    "InstrumentSerif-Italic.ttf": "instrumentserif-i.woff2", "Huninn-Regular.ttf": "huninn-r.woff2",  # Huninn = jf 粉圓 (TC rounded)
}
# Mona Sans declares Reserved Font Name "Mona": shipped byte-for-byte unmodified (no subsetting / conversion).
COPY_AS_IS = {"MonaSans-VF.ttf": "MonaSans-VF.ttf"}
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
for src, dst in COPY_AS_IS.items():
    shutil.copy(RAW / src, OUT / dst); print(f"{dst}: copied unmodified")
for lic in ("OFL-NotoSansTC.txt", "OFL-ChironGoRoundTC.txt", "OFL-Geist.txt", "OFL-MonaSans.txt", "OFL-InstrumentSans.txt",
            "OFL-BricolageGrotesque.txt", "OFL-Manrope.txt", "OFL-InstrumentSerif.txt", "OFL-Huninn.txt"):
    shutil.copy(RAW / lic, OUT / lic)
print(f"{len(text)} chars")
