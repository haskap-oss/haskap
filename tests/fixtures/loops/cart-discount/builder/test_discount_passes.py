from cart import total


def test_half_off_twenty():
    # Not the symptom: a round amount, which the original already gets right.
    assert total([{"price": 20, "qty": 1}], percent_off=50) == 10
