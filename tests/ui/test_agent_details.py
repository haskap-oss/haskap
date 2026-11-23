# tests/ui/test_agent_details.py
# Purpose: Checks on the real UI server, offline, what an agent's View details and View agent's
#   "How to use it" read and write (harness.ui.agent_details, harness.ui.agents_routes): the rows
#   for Haskap, a built-in guest, the Researcher and an agent of the person's, each kind's
#   context in its own words (no Versions row); the skills grouped by pack with a line each;
#   the "Available to @mention in chats" switch saved with the agent (no new version) and the
#   composer's @ list following it; instructions saved as a new version through the custom
#   agents' save, with its checks; and the details of the agent Haskap proposed in a
#   conversation, from its proposed fields.
# Used by: pytest (scripts/run_tests.py collects it). No model or provider is contacted.

from __future__ import annotations

from tests.ui import test_catalog_and_results as served
from tests.ui.test_catalog_and_results import call

# The real UI server, signed in (tests/ui/test_catalog_and_results.py).
ui = served.ui

ROWS = {"id", "name", "kind", "does", "tools", "tools_note", "skills", "skills_note", "context",
        "limits", "can_touch", "instructions", "editable", "version", "used_in"}


def _agent(**fields):
    from harness.catalog import custom

    return custom.create({"name": "Login Auditor", "description": "Audits the login code.",
                          "purpose": "Audits the login code for security problems.",
                          "instructions": "# Steps\n\n1. Read the **login** code.",
                          "capabilities": ["read_files", "run_commands", "web_access"],
                          **fields})


# Haskap, a built-in guest and the Researcher: their rows, each kind's context as the code does it
# (a guest never sees the conversation; Haskap's record and summary), read-only instructions, and
# no Versions row anywhere.
def test_details_of_haskap_and_the_built_in_guests(ui):
    s, h = call(ui, "GET", "/api/agents/haskap/details")
    assert s == 200 and set(h) == ROWS and h["kind"] == "haskap" and not h["editable"]
    assert "versions" not in str(h).lower()
    ctx = {c["label"]: c["text"] for c in h["context"]}
    assert set(ctx) == {"Each turn it sees", "Files", "Memory", "Long conversations"}
    assert "conversation's record" in ctx["Each turn it sees"]
    assert "40 messages word for word" in ctx["Long conversations"]
    assert h["instructions"].startswith("# ") and "<!--" not in h["instructions"]
    s, c = call(ui, "GET", "/api/agents/critic/details")
    assert s == 200 and c["kind"] == "guest" and c["tools"] == ["Read the catalog", "Claim a topic",
                                                                 "Give its verdict"]
    [pack] = c["skills"]
    assert pack["entry"] == "premortem" and pack["count"] == 1
    assert pack["skills"][0]["name"] == "premortem"
    ctx = {x["label"]: x["text"] for x in c["context"]}
    assert "It never sees the rest of the conversation." in ctx["Each turn it sees"]
    assert ctx["Long conversations"].startswith("no change for it")
    assert c["limits"].startswith("Up to 15 minutes a turn.")
    assert "No files, commands or web." in c["can_touch"]
    s, r = call(ui, "GET", "/api/agents/researcher/details")
    assert s == 200 and r["kind"] == "researcher" and "Web search" in r["tools"]
    assert "last five answers" in r["context"][0]["text"]
    assert call(ui, "GET", "/api/agents/nobody/details")[0] == 404


# An agent of the person's: its tools as chips and what they touch in a workflow step, its
# limits (the defaults, then its own), its context in a conversation and in a workflow step,
# its skills grouped by pack with a line each, and where it is used.
def test_details_of_an_agent_of_the_persons(ui):
    a = _agent(skills=[])
    s, d = call(ui, "GET", f"/api/agents/{a.id}/details")
    assert s == 200 and set(d) == ROWS and d["kind"] == "own" and d["editable"]
    assert d["tools"] == ["Read files", "Run commands", "Web access"]
    assert d["limits"] == ("Up to 40 model requests and 90 minutes each time it is used (the "
                           "defaults). In a conversation, at most 15 minutes a turn.")
    touch = " ".join(d["can_touch"])
    assert touch.startswith("In a conversation: only Haskap's tools")
    assert "Run commands: runs commands in its own copy" in touch
    assert "The web only through Haskap's own search and fetch tools." in touch
    assert "without your keys or sign-ins" in touch
    labels = [c["label"] for c in d["context"]]
    assert labels == ["In a conversation, each turn it sees", "In a workflow step", "Files",
                      "Memory", "Long conversations"]
    assert d["used_in"] == {"workflows": [], "conversations": 0}
    from harness.catalog import custom

    custom.update(a.id, {"limits": {"requests_per_call": 9, "timeout_minutes": 4}})
    d = call(ui, "GET", f"/api/agents/{a.id}/details")[1]
    assert d["limits"] == "Up to 9 model requests and 4 minutes each time it is used (its own limits)."
    from harness.ui import agent_details

    packs = agent_details._packs([{"entry": "superpowers", "skill": n} for n in (
        "brainstorming", "systematic-debugging", "writing-plans", "test-driven-development",
        "verification-before-completion")] + [{"entry": "premortem", "skill": "premortem"}])
    assert [(p["entry"], p["count"]) for p in packs] == [("superpowers", 5), ("premortem", 1)]
    assert packs[0]["pack"] == "Superpowers" and packs[0]["skills"][0]["line"].startswith("You MUST")


# The switch "Available to @mention in chats": on by default, saved with the agent without a new
# version, refused for an agent that is not the person's; the composer's @ list (joiners?saved=1)
# follows it, the plain list does not take saved agents. Instructions saved from the pop-up are a
# new version through the custom agents' save, with its checks.
def test_mention_switch_and_instructions_save_a_new_version(ui):
    from harness.catalog import custom

    a = _agent()
    lib = call(ui, "GET", "/api/agents/library")[1]
    row = next(x for x in lib["agents"] if x["id"] == a.id)
    assert (row["mention"], row["mention_handle"]) == (True, "login-auditor")
    listed = [x["id"] for x in call(ui, "GET", "/api/agents/joiners?saved=1")[1]["agents"]]
    assert a.id in listed and a.id not in [x["id"] for x in call(ui, "GET", "/api/agents/joiners")[1]["agents"]]
    assert call(ui, "POST", f"/api/agents/{a.id}/mention", {"on": False}) == (200, {"ok": True, "on": False})
    assert custom.get(a.id).mention is False and custom.get(a.id).version == 1
    assert a.id not in [x["id"] for x in call(ui, "GET", "/api/agents/joiners?saved=1")[1]["agents"]]
    assert call(ui, "POST", f"/api/agents/{a.id}/mention", {})[0] == 400
    assert call(ui, "POST", "/api/agents/critic/mention", {"on": False})[0] == 404
    # Instructions: a new version, the same checks (too long is refused, nothing written).
    s, r = call(ui, "PUT", f"/api/custom/agents/{a.id}", {"instructions": "Read the login code."})
    assert s == 200 and r["agent"]["version"] == 2 and r["agent"]["instructions"] == "Read the login code."
    assert call(ui, "PUT", f"/api/custom/agents/{a.id}", {"instructions": "x" * 8001})[0] == 422
    assert custom.get(a.id).version == 2 and custom.get(a.id).mention is False


# The agent Haskap proposed in a conversation: its details from its proposed fields (no saved
# agent yet: not editable, not used anywhere).
def test_details_of_a_proposed_agent(ui, tmp_path):
    from harness.haskap_agents import planner

    conv = planner.create("An agent that audits logins", "claude-code/claude-haiku-5-5",
                          intent="agent")
    with conv.mu:
        conv.doc["agent"] = {"version": 1, "saved": None, "fields": {
            "name": "Login Auditor", "description": "Audits logins.", "purpose": "",
            "instructions": "Read it.", "capabilities": ["read_files"], "skills": []}}
    conv.save()
    s, d = call(ui, "GET", f"/api/agents/c/{conv.id}/agent-details")
    assert s == 200 and d["kind"] == "proposed" and not d["editable"]
    assert d["tools"] == ["Read files"] and d["instructions"] == "Read it."
    assert d["used_in"] == {"workflows": [], "conversations": None}
    assert call(ui, "GET", "/api/agents/c/planner-0000000000000000/agent-details")[0] == 404
