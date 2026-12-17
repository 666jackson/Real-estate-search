from etl.parse import is_special_row


def test_family_and_share_deals_are_special():
    for note in ["二親等間買賣", "二等親間轉讓", "親屬間買賣", "建商與地主合建案", "僅交易持分", "以評定現值申報", "祭祀公業財產分配"]:
        assert is_special_row(note, 600_000, 30), note


def test_price_area_sanity():
    assert is_special_row(None, 20_000, 30)        # 2 萬/坪：不是市場價
    assert is_special_row("", None, 0.5)            # 純車位或資料錯誤
    assert not is_special_row("陽台外推;其他增建;", 700_000, 30)   # 一般增建不排除
    assert not is_special_row(None, 450_000, 28)


def test_building_age_is_same_for_every_sale():
    import datetime as dt
    from app.api_buildings import age_now
    from app.filters import age_cutoff
    assert age_cutoff(10, dt.date(2026, 12, 17)) == "2016-12-17"
    assert age_now(None) is None and age_now("2099-01-01") == 0.0
    assert 9.9 < age_now((dt.date.today() - dt.timedelta(days=3653)).isoformat()) < 10.1
