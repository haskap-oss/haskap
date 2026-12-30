# harness/ui/experiments_routes.py
# Purpose: Settings, System, Experiments (harness.experiments): their state, turning them on
#   (at once, with nothing downloaded) and off; and the gate that refuses the routes of Crews,
#   voice calls and custom entries while they are off.
# Used by: harness.ui.server (GET and POST, after the owner's session and the same-site rule were
#   checked); page/experiments.js; tests/installation/test_experiments.py.
#
# GET  /api/experiments                 {on, name, feature, call_bytes}
# POST /api/experiments {action}        on, off (200, the state)

from __future__ import annotations

from harness.ui.words import tr

PATH = "/api/experiments"
# The routes of what the experiments hold: Crews, voice calls and custom entries.
GATED = ("/api/crews", "/api/voice/call", "/api/custom-entries")
# Those of them that are always open: the card that saves something from a chat, which saves agents
# and workflows too (harness.haskap_agents.saving offers no program while they are off).
OPEN = ("/api/custom-entries/chat/", "/api/custom-entries/not-now")


# Answers a gated route while the experiments are off (409, said plainly). Returns: True when it
#   answered.
def refused(handler, path: str) -> bool:
    from harness import experiments

    if not path.startswith(GATED) or path.startswith(OPEN) or experiments.on():
        return False
    handler._json(409, {"error": experiments.refusal(), "kind": "experiments"})
    return True


# Answers GET /api/experiments. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path != PATH:
        return False
    from harness import experiments

    handler._json(200, experiments.state())
    return True


# Answers POST /api/experiments. Returns: True when it answered.
def post(handler, path: str, body: dict) -> bool:
    if path != PATH:
        return False
    from harness import experiments

    action = str((body or {}).get("action") or "")
    if action == "off":
        experiments.turn_off()
        experiments.started()
        handler._json(200, experiments.state())
        return True
    if action == "on":
        experiments.turn_on()
        experiments.started(getattr(handler, "state", None))
        handler._json(200, experiments.state())
        return True
    handler._json(400, {"error": tr("Say on or off.")})
    return True
