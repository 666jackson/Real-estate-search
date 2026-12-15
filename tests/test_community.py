from etl.community import clean_addr, clean_name


def test_clean_name():
    assert clean_name("新品苑公寓大廈管理委員會", "淡水區") == "新品苑"
    assert clean_name("吳興公寓大廈管理負責人", "信義區") == "吳興公寓大廈"
    assert clean_name("芝園別莊社區管理委員會", "士林區") == "芝園別莊社區"


def test_clean_addr():
    assert clean_addr("臺北市大安區信義路四段巷弄168號", "大安區") == ("台北市大安區信義路四段168號", None)
    assert clean_addr("臺北市大安區敦化南路一段190巷弄22號", "大安區")[0].endswith("190巷22號")
    assert clean_addr("新店市新坡一街77~91－(單)號2~18樓", "新店區") == ("新店區新坡一街77號2~18樓", (77, 91))
    assert clean_addr("板橋市金門街317巷16至30號2至6樓", "板橋區")[1] == (16, 30)
    assert clean_addr("臺北市萬華區和平西路三段巷弄57-1號", "萬華區")[1] is None
