from urllib.parse import unquote

from app.links import keyword_591, links_for


def test_keyword_prefers_project_name():
    assert keyword_591("新北市淡水區沙崙段588地號B1-23F", "一森原", "淡水區") == "一森原"


def test_keyword_from_address():
    assert keyword_591("羅斯福路三段240巷9號", None, "中正區") == "羅斯福路三段240巷9號"
    assert keyword_591("新北市新莊區中正路與公園一路口(15樓C2戶)", None, "新莊區") == "中正路與公園一路口"
    assert keyword_591("忠孝東路四段181~210號", None, "大安區") == "忠孝東路四段181號"
    assert keyword_591("沙崙段588地號", None, "淡水區") is None


def test_links():
    x = links_for("新北市", "淡水區", "x", "一森原", 25.1, 121.4)
    assert "regionid=3" in x["search_591"]["url"] and unquote(x["search_591"]["url"]).endswith("一森原")
    assert x["streetview"]["url"].startswith("https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=25.100000,121.400000")
    assert "streetview" not in links_for("台北市", "大安區", "x", None, None, None)
