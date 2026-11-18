# tests/support/vision_world.py
# Purpose: What the picture tests share: pictures made on the spot, provider routes and a conversation with pictures.
# Used by: tests/research_vision/test_vision_attachments.py, tests/research_vision/test_vision_routing.py,
#   tests/support/planner_world.py, tests/support/demo_scenarios.py, tests/ui/test_glm_ui.py and
#   5 other test modules.
# Nothing here calls a provider. Routes are harness.providers.accounts.Route values built directly
# (connected or not, permitted or not), so a test says exactly which connections exist; the
# models are scripted or are loopback stand-ins.

from __future__ import annotations

import io
from pathlib import Path

from harness import providers
from harness.decide import attachments as att
from harness.decide import spec_session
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


# ------------------------------------------------------------- conversation

# Saves a conversation whose Task Planner runs on `planner` with the given allowance.
# Returns: the session.
def conversation(tickets: Path, *, planner: str = "anthropic/claude-sonnet-5",
                 objective: str = "Fix the broken layout shown in my screenshot",
                 repo: Path | None = None, allowance: float = 2.0) -> spec_session.Session:
    s = spec_session.Session(session_id="spec-00000000d001", objective=objective,
                             repo_path=str(repo or ""),
                             planner={"model": planner, "route": planner.split("/", 1)[0],
                                      "allowance_usd": allowance})
    spec_session.save(s, tickets)
    return s


# Sends a human message with these attachments as the server sends one: checked sendable, saved
# as a turn, bound to the conversation.
# Returns: the session.
# Errors: through attachments.check_sendable when an attachment cannot be sent.
def send(tickets: Path, s: spec_session.Session, text: str, *attachments: dict,
         reader: str = "planner", sees_images: bool = True) -> spec_session.Session:
    recs = att.check_sendable(tickets, [a["id"] for a in attachments], [], LIMITS, reader=reader,
                              sees_images=sees_images)
    spec_session.append(s, "human", text, attachments=tuple(r["id"] for r in recs))
    spec_session.save(s, tickets)
    att.bind(tickets, recs, s.session_id, s.turns[-1].ts)
    return s
