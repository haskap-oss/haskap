from cart import total


def test_ac1_quarter_off_keeps_the_cents():
    assert total([{"price": 9.99, "qty": 2}], percent_off=25) == 14.98
