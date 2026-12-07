# tests/crews/test_crews_idle.py
# Purpose: Checks that a crew left with no activity ends on its own, as its "When the crew is
#   inactive" rule says (Off, 7, 30 or 90 days; 30 for a new crew): everyone is told a day
#   before, in the crew's conversation, and no sooner (a host's computer that was off tells
#   first); that line is not activity itself, a message is, and keeps it open; and each member's
#   own safeguard: after 7 quiet days their Crew work goes back to Ask, said on the crew's page
#   until they choose again.
# Covers: harness.crews.rules (end_idle, IDLE_SECONDS), harness.crews.node (counts, _emit,
#   _end_if_idle, _ask_if_idle, crew_view mode_lowered), harness.crews.runs (set_mode).
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

from harness.crews import node as node_mod
from harness.crews import rules as crew_rules
from tests.crews.conftest import befriend, later, notices, settled, until

DAY = 86400.0


def _crew_of_two(haskaps):
    ray, sam = haskaps("Ray"), haskaps("Sam")
    befriend(ray, sam)
    cid = ray.conversation()
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    ray.node.bring(crew_id, sam.id)
    until(lambda: sam.crew(crew_id))
    settled(ray, [sam], crew_id)
    return ray, sam, cid, crew_id


# Returns: ``read()`` once it has not changed for half a second (what a message set going in the
#   background, such as the host's agent answering it, is done).
def _still(read):
    import time

    last, since = read(), time.monotonic()
    while time.monotonic() - since < 0.5:
        time.sleep(0.05)
        now = read()
        if now != last:
            last, since = now, time.monotonic()
    return last


def test_the_rule_and_what_counts_as_activity():
    rule = crew_rules.BY_KEY["end_idle"]
    assert rule["default"] == "30d" and crew_rules.factory()["end_idle"] == "30d"
    assert [c[0] for c in rule["choices"]] == ["off", "7d", "30d", "90d"]
    assert crew_rules.IDLE_SECONDS == {"7d": 7 * DAY, "30d": 30 * DAY, "90d": 90 * DAY}
    assert node_mod.counts({"k": "msg", "msg": {"who": "person", "text": "hi"}})
    assert not node_mod.counts({"k": "msg", "msg": {"who": "system", "text": "x",
                                                     "crew_notice": True}})
    assert node_mod.counts({"k": "rules"}) and node_mod.counts({"k": "run"})
    assert not node_mod.counts({"k": "ended"}) and not node_mod.counts({"k": "notice"})


# Quiet for 29 days: told it ends tomorrow (a quiet line, which is not activity); a message
# keeps it open; quiet again: told again, then ended a day after that, on everyone's copy.
def test_a_quiet_crew_is_told_then_ends(haskaps):
    ray, sam, cid, crew_id = _crew_of_two(haskaps)
    start = ray.crew(crew_id)["active_at"]
    later(ray, 28 * DAY)
    ray.node.deliver()
    assert ray.crew(crew_id)["state"] == "open"
    assert not any(t.startswith("Hack-26 ends") for t in notices(ray, cid))
    later(ray, 29.5 * DAY)
    ray.node.deliver()
    assert notices(ray, cid)[-1] == ("Hack-26 ends tomorrow, after 30 days with no activity. "
                                     "Send a message to keep it open.")
    assert ray.crew(crew_id)["active_at"] == start          # the warning is not activity
    ray.node.deliver()                                      # told once
    assert sum(t.startswith("Hack-26 ends") for t in notices(ray, cid)) == 1
    settled(ray, [sam], crew_id)
    assert any(t.startswith("Hack-26 ends") for t in notices(sam, sam.crew(crew_id)["conversation"]))
    # A message is activity: the count starts again.
    sam.node.say(crew_id, "Still on it.")
    until(lambda: ray.crew(crew_id)["active_at"] > start)
    settled(ray, [sam], crew_id)
    since = _still(lambda: ray.crew(crew_id)["active_at"])
    ray.node.clock = lambda: since + DAY
    ray.node.deliver()
    assert ray.crew(crew_id)["state"] == "open"
    # Quiet again for 30 days from that message: told, then ended a full day later.
    ray.node.clock = lambda: since + 29.2 * DAY
    ray.node.deliver()
    assert sum(t.startswith("Hack-26 ends") for t in notices(ray, cid)) == 2
    warned = ray.crew(crew_id)["idle_warned_at"]
    ray.node.clock = lambda: warned + 0.9 * DAY
    ray.node.deliver()
    assert ray.crew(crew_id)["state"] == "open"
    ray.node.clock = lambda: warned + DAY
    ray.node.deliver()
    assert ray.crew(crew_id)["state"] == "ended"
    assert notices(ray, cid)[-1] == "Hack-26 ended after 30 days with no activity."
    until(lambda: (ray.node.deliver(), sam.crew(crew_id)["state"] == "ended")[-1])


# A host whose computer was off past the limit tells first and ends a day later; "Stays open"
# never ends it.
def test_a_host_that_was_off_tells_first_and_off_never_ends(haskaps):
    ray, _sam, cid, crew_id = _crew_of_two(haskaps)
    active = ray.crew(crew_id)["active_at"]
    ray.node.clock = lambda: active + 45 * DAY
    ray.node.deliver()
    assert ray.crew(crew_id)["state"] == "open"
    assert notices(ray, cid)[-1].startswith("Hack-26 ends tomorrow")
    ray.node.clock = lambda: active + 46 * DAY
    ray.node.deliver()
    assert ray.crew(crew_id)["state"] == "ended"

    ray2, _sam2, cid2, crew2 = _crew_of_two_named(haskaps, "Kim", "Lee")
    ray2.node.set_rules(crew2, {"end_idle": "off"})
    active = ray2.crew(crew2)["active_at"]
    ray2.node.clock = lambda: active + 400 * DAY
    ray2.node.deliver()
    ray2.node.deliver()
    assert ray2.crew(crew2)["state"] == "open"
    assert not any(t.startswith("Hack") and "ends" in t for t in notices(ray2, cid2))


def _crew_of_two_named(haskaps, a, b):
    x, y = haskaps(a), haskaps(b)
    befriend(x, y)
    cid = x.conversation()
    crew_id = x.node.start_crew(cid, "Hack-27")["id"]
    x.node.bring(crew_id, y.id)
    until(lambda: y.crew(crew_id))
    settled(x, [y], crew_id)
    return x, y, cid, crew_id


# A member's own safeguard: after 7 quiet days their Crew work goes back to Ask (said on the
# crew's page until they choose again); new activity before that keeps it.
def test_a_members_crew_work_goes_back_to_ask_after_a_quiet_week(haskaps):
    ray, sam, _cid, crew_id = _crew_of_two(haskaps)
    ray.node.set_rules(crew_id, {"max_auto": "full_auto"})
    settled(ray, [sam], crew_id)
    sam.node.runs.set_mode(crew_id, "full_auto")
    # (Choosing the mode starts the quiet count again, as activity does.)
    active = max(sam.crew(crew_id)["active_at"], sam.crew(crew_id)["mode_set_at"])
    sam.node.clock = lambda: active + 6 * DAY
    sam.node.deliver()
    assert sam.crew(crew_id)["work_mode"] == "full_auto"
    assert sam.node.crew_view(crew_id)["mode_lowered"] == ""
    sam.node.clock = lambda: active + 7 * DAY
    sam.node.deliver()
    assert sam.crew(crew_id)["work_mode"] == "ask"
    assert sam.node.crew_view(crew_id)["mode_lowered"] == (
        "Your Crew work went back to Ask after 7 days with no activity.")
    sam.node.runs.set_mode(crew_id, "auto_checks")
    assert sam.node.crew_view(crew_id)["mode_lowered"] == ""
    sam.node.deliver()                       # chosen now: not lowered again at once
    assert sam.crew(crew_id)["work_mode"] == "auto_checks"
