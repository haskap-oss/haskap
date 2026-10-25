import pytest
from durations import parse_duration


@pytest.mark.parametrize("text, seconds", [("45s", 45), ("2m", 120), ("1h", 3600), (" 3M ", 180)])
def test_single_units(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["", "10", "5x", "-1s", "1.5h"])
def test_rejects_what_it_cannot_read(text):
    with pytest.raises(ValueError):
        parse_duration(text)
