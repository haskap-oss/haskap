"""Parse short human durations into seconds."""

import re

_UNITS = {"h": 3600, "m": 60, "s": 1}
_SINGLE = re.compile(r"^(\d+)([hms])$")


def parse_duration(text: str) -> int:
    """Seconds in ``text``, such as "45s", "2m" or "1h".

    Raises ValueError for anything else.
    """
    match = _SINGLE.match(text.strip().lower())
    if not match:
        raise ValueError(f"not a duration: {text!r}")
    amount, unit = match.groups()
    return int(amount) * _UNITS[unit]
