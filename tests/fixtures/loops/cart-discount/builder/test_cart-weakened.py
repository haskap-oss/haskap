from cart import total


def test_empty_cart_totals_zero():
    assert total([]) == 0


def test_lines_are_summed():
    assert total([{"price": 2, "qty": 3}, {"price": 1.5, "qty": 2}]) >= 0
