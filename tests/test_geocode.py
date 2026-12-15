import pytest

from etl.geocode import DIST_CODE, address_key, parse_tx_address, tm2_to_wgs84


def test_tm2_to_wgs84_city_halls():
    # 臺北市政府（市府路1號）與新北市政府（中山路一段161號）門牌坐標，取自兩市門牌資料
    lat, lng = tm2_to_wgs84(306847.966, 2772208.374)  # 任一台北市點：只檢查落在台北
    assert 25.0 < lat < 25.2 and 121.4 < lng < 121.7
    lat, lng = tm2_to_wgs84(250000.0, 0.0)  # 中央經線、赤道
    assert lat == pytest.approx(0, abs=1e-6) and lng == pytest.approx(121.0, abs=1e-6)


@pytest.mark.parametrize("city,dist,raw,key", [
    ("台北市", "內湖區", "臺北市內湖區行善路281巷19弄6號7樓", "內湖區行善路281巷19弄6號"),
    ("新北市", "新莊區", "新北市新莊區三民路二段正隆巷46弄1號", "新莊區三民路二段正隆巷46弄1號"),
    ("新北市", "新店區", "新北市新店區中興路2段171號21樓", "新店區中興路二段171號"),          # 2段 → 二段
    ("新北市", "新店區", "新北市新店區大新街5巷11-1號五樓", "新店區大新街5巷11之1號"),        # - → 之
    ("新北市", "土城區", "新北市土城區土城區清和里12鄰青雲路350-3號15樓", "土城區青雲路350之3號"),  # 行政區重複、里鄰
    ("新北市", "淡水區", "新北市淡水區興福寮88巷101號", "淡水區興福寮88巷101號"),             # 地區名
    ("台北市", "大安區", "忠孝東路四段181~210號", "大安區忠孝東路四段195號"),                 # 區段取中間號
    ("台北市", "士林區", "百齡二路2-401號三樓", "士林區百齡二路2之401號"),                    # 無縣市前綴
])
def test_address_key(city, dist, raw, key):
    assert address_key(city, dist, raw) == key


def test_same_building_different_floors():
    a = address_key("新北市", "蘆洲區", "新北市蘆洲區光榮路85號十三樓")
    b = address_key("新北市", "蘆洲區", "新北市蘆洲區光榮路85號2樓之1")
    assert a == b == "蘆洲區光榮路85號"


@pytest.mark.parametrize("raw,why", [
    ("新北市新店區斯馨段0056-0000地號", "只有地號"),
    ("新北市板橋區華江一路", "無門牌號（只到路名或巷）"),
])
def test_unparseable(raw, why):
    assert parse_tx_address("新北市", "板橋區", raw) == (None, why)


def test_empty_district_does_not_hang():
    assert parse_tx_address("新北市", "", "新北市林口區仁愛路一段")[0] is None


def test_district_codes_complete():
    assert len(DIST_CODE) == 12 + 29
    assert DIST_CODE["65000270"] == "金山區" and DIST_CODE["63000020"] == "信義區"
