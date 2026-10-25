from cart import total


def test_empty_cart_totals_zero():
    assert total([]) == 0


def test_lines_are_summed():
    assert total([{"price": 2, "qty": 3}, {"price": 1.5, "qty": 2}]) == 9


def test_half_off_a_round_amount():
    assert total([{"price": 10, "qty": 1}], percent_off=50) == 5
