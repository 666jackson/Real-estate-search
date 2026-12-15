"""每棟建物的外部連結（即時產生，不存資料庫、不連線到對方網站）。

- 591 搜尋連結：只組網址，不抓 591 網頁內容（CLAUDE.md）。是「搜尋結果頁」，不保證是同一棟。
  不寫進 listing_links：否則幾乎每棟都「有連結」，照片篩選的「有連結」就失去意義。
  listing_links 保留給管理員手動確認過的物件連結。
- Google 地圖街景連結：Maps URLs（https://developers.google.com/maps/documentation/urls），不需要 API key。
"""
from __future__ import annotations

import re
from urllib.parse import quote

# ⚠ 網址格式待管理員在瀏覽器手動確認（CLAUDE.md：不確定先驗證；我們不能自己打開 591 檢查）
SEARCH_591 = "https://sale.591.com.tw/?shType=list&regionid={region}&keywords={kw}"
REGION_591 = {"台北市": 1, "新北市": 3}
_PREFIX = re.compile(r"^(?:[臺台]北市|新北市)?(?:\S{1,3}?區)?")
_PAREN = re.compile(r"[（(].*?[)）]")


def keyword_591(address: str | None, project: str | None, district: str | None) -> str | None:
    if project and project.strip():
        return project.strip()
    if not address or "地號" in address:
        return None
    s = _PAREN.sub("", address)
    if district and s.startswith(district):
        s = s[len(district):]
    s = _PREFIX.sub("", s, count=1) if re.match(r"^(?:[臺台]北市|新北市)", s) else s
    s = re.sub(r"(\d+)[~～-]\d+號", r"\1號", s)
    if "號" in s:
        s = s[: s.index("號") + 1]
    return s.strip() or None


def links_for(city: str, district: str | None, address: str | None, project: str | None,
              lat: float | None, lng: float | None) -> dict:
    out: dict = {}
    kw = keyword_591(address, project, district)
    if kw and city in REGION_591:
        out["search_591"] = {"url": SEARCH_591.format(region=REGION_591[city], kw=quote(kw)), "keyword": kw}
    if lat is not None and lng is not None:
        out["streetview"] = {
            "url": f"https://www.google.com/maps/@?api=1&map_action=pano&viewpoint={lat:.6f},{lng:.6f}",
            "lat": lat, "lng": lng}
    return out
