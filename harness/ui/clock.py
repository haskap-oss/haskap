# harness/ui/clock.py
# Purpose: Says clock times in the sentences Haskap writes for the page in the viewer's own time zone.
# Used by: harness.ui.server (the viewer's zone for each request), harness.providers.accounts
#   (clock_text), harness.runtime.profile_defaults (the setup notice), harness.ui.execution.
#
# The page sends its time zone (an IANA name such as "America/Vancouver", HEADER) with every API
# request it makes. While that request is answered, a sentence that names a clock time says it
# in that zone, as the page itself shows times. Without a zone (a run, the command line, a
# request from elsewhere) the computer's own zone is used.

from __future__ import annotations

import contextvars
import re
from datetime import datetime, tzinfo

HEADER = "X-Haskap-Time-Zone"
# An IANA zone name as a browser gives it.
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_+\-]*(?:/[A-Za-z0-9_+\-]+){0,3}")
_VIEWER: contextvars.ContextVar[tzinfo | None] = contextvars.ContextVar("viewer_zone",
                                                                       default=None)


# Sets the viewer's time zone for what is answered next in this context (one request).
# Inputs: name is the zone the page sent; anything that is not a known zone name clears it.
# Returns: The zone set, or None.
def use_zone(name: str | None) -> tzinfo | None:
    zone = None
    text = str(name or "").strip()
    if text and len(text) <= 64 and _NAME.fullmatch(text):
        try:
            from zoneinfo import ZoneInfo

            zone = ZoneInfo(text)
        except (ValueError, OSError, LookupError):
            zone = None
    _VIEWER.set(zone)
    return zone


# Returns: The time epoch (seconds) in the viewer's zone, else the computer's own; None for a
#   value that is not a time.
def at(epoch) -> datetime | None:
    try:
        return datetime.fromtimestamp(float(epoch), _VIEWER.get()).astimezone(_VIEWER.get())
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# Returns: epoch as today_fmt when it is today where the viewer is, else as other_fmt
#   (strftime formats); "" for a value that is not a time.
def text(epoch, today_fmt: str = "%H:%M", other_fmt: str = "%d %b %H:%M") -> str:
    t = at(epoch)
    if t is None:
        return ""
    now = datetime.now(t.tzinfo)
    return t.strftime(today_fmt if t.date() == now.date() else other_fmt)


# Returns: The time of an ISO text as HH:MM where the viewer is; "" when it does not parse.
#   A time without a zone is read as the computer's own.
def iso_clock(iso: str) -> str:
    try:
        t = datetime.fromisoformat(str(iso))
    except (TypeError, ValueError):
        return ""
    return text(t.timestamp(), "%H:%M", "%H:%M")
