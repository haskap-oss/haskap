from cart import total


def test_ac1_ten_percent_off_keeps_the_cents():
    assert total([{"price": 19.99, "qty": 1}], percent_off=10) == 17.99
