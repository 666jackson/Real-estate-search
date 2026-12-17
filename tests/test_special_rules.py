from etl.parse import is_special_row


def test_family_and_share_deals_are_special():
    for note in ["二親等間買賣", "二等親間轉讓", "親屬間買賣", "建商與地主合建案", "僅交易持分", "以評定現值申報", "祭祀公業財產分配"]:
        assert is_special_row(note, 600_000, 30), note


def test_price_area_sanity():
    assert is_special_row(None, 20_000, 30)        # 2 萬/坪：不是市場價
    assert is_special_row("", None, 0.5)            # 純車位或資料錯誤
    assert not is_special_row("陽台外推;其他增建;", 700_000, 30)   # 一般增建不排除
    assert not is_special_row(None, 450_000, 28)
