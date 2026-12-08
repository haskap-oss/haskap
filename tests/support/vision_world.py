# tests/support/vision_world.py
# Purpose: What the picture tests share: pictures made on the spot, attachments and provider routes.
# Used by: tests/research_vision (test_vision_routing, test_vision_no_glm_images,
#   test_vision_tool_results, test_planner_sees_attachments) and tests/support/planner_world.py.
# Nothing here calls a provider. Routes are harness.providers.accounts.Route values built directly
# (connected or not, permitted or not), so a test says exactly which connections exist; the
# models are scripted or are loopback stand-ins.

from __future__ import annotations

import io
from pathlib import Path

from harness import providers
from harness.documents import attachments as att
from harness.providers import accounts

LIMITS = att.Limits(worker_seconds=120)


# ----------------------------------------------------------------- pictures

# A picture of the given format, size and colour (PIL). `text` is drawn on it, so two pictures
# differ in their bytes.
# Returns: the encoded image bytes.
def picture(fmt: str = "PNG", size=(640, 360), color=(200, 30, 30), text: str = "",
            mode: str = "RGB") -> bytes:
    from PIL import Image, ImageDraw

    im = Image.new(mode, size, color if mode == "RGB" else color + (128,))
    if text:
        ImageDraw.Draw(im).text((10, 10), text, fill=(255, 255, 255))
    buf = io.BytesIO()
    im.save(buf, format=fmt)
    return buf.getvalue()


# Makes an attachment as the server makes one: kept, then read in the worker.
# Returns: the extracted attachment record.
def upload(tickets: Path, name: str, data: bytes, limits: att.Limits = LIMITS) -> dict:
    rec = att.create(tickets, name, data, limits)
    return att.extract(tickets, rec["id"], limits)


# ------------------------------------------------------------------- routes

# Every declared route: those named in `ready` connected, permitted and ready (or "unsupported"
# when the provider is one Haskap does not support); those in `unusable` ({route: (state,
# reason)}) connected but in that state; the rest not connected.
def routes(*ready: str, **unusable: tuple[str, str]) -> dict[str, accounts.Route]:
    out: dict[str, accounts.Route] = {}
    for a in providers.registry().values():
        if a.id in ready and a.unsupported:
            # As `accounts.routes` answers for a connection Haskap does not
            # support (the GLM API): never a fake "ready" one.
            out[a.id] = accounts.Route(a, True, True, "unsupported", a.unsupported)
        elif a.id in ready:
            out[a.id] = accounts.Route(a, True, True, "ready")
        elif a.id in unusable:
            state, why = unusable[a.id]
            out[a.id] = accounts.Route(a, True, state != "not_permitted", state, why)
        else:
            out[a.id] = accounts.Route(a, False, False, "not_connected",
                                       f"no {a.name} key is saved")
    return out
