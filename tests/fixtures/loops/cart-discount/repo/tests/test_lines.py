from cart import line_total


def test_line_total_is_price_times_quantity():
    assert line_total({"price": 4, "qty": 3}) == 12
