# tests/haskap_agents/test_guides.py
# Purpose: Haskap's guides (harness.haskap_agents.guides) and what a long chat is given each turn: its
#   instructions hold the core alone, each guide comes once, when its job starts (New agent, a run,
#   saved keys, the first answer of a tool that begins it, a refusal, read_guide), and again when the
#   session is new or its client condensed the thread; and the ledger comes whole, then as what changed
#   (harness.haskap_agents.ledger.for_turn), so a turn of a long chat stays small.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.haskap_agents import conversation, guides, ledger, planner
from tests.haskap_agents.test_haskap_agents import CLAUDE, TASK, opener
from tests.support.entries_installed import say_installed

AGENT = "[Guide: agents."


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(planner, "run_keys_note", lambda: "")
    say_installed(monkeypatch)
    return tmp_path


# Every guide is a file, named in the core with when to read it; nothing of one is in the core.
def test_the_core_names_every_guide_and_holds_none():
    core = conversation.skill("task_planner.md")
    assert len(core) < 16_500
    for topic in guides.TOPICS:
        said = conversation.skill(f"guides/{topic}.md")
        assert f"- `{topic}`:" in core and said.startswith("## ") and said.splitlines()[0] not in core
        assert "<!--" not in guides.text(topic)
    named = {p.stem for p in (conversation.SKILLS / "guides").glob("*.md")}
    # (The part on programs comes with saving: harness.custom_entries is one of the Experiments.)
    named.discard(guides.PROGRAMS)
    assert named == set(guides.TOPICS) and guides.whole().count("\n## ") == len(named) - 1


# A conversation about a plan is given none; one from New agent its guide, once.
def test_a_guide_comes_when_its_job_starts_and_once(home):
    op, made = opener([[("text", "Hi.")], [("text", "Yes.")]])
    v = planner.start("Fix my login bug", CLAUDE, opener=op)
    planner.say(v["id"], "And the logout?", opener=op)
    assert not any("[Guide:" in t for t in made[0].texts)
    op, made = opener([[("text", "What is it for?")], [("text", "Good.")]])
    conv = planner.create("Review my SQL", CLAUDE, intent="agent")
    planner.first_turn(conv, op)
    planner.say(conv.id, "Only Postgres", opener=op)
    first, second = made[0].texts
    assert AGENT in first and "Suggest the skill packs that fit" in first and "[Guide:" not in second


# With a run of its plan, and with keys saved for runs, their guides come with the turn; the keys
# are said again only when they change.
def test_a_run_and_saved_keys_bring_their_guides(home, monkeypatch):
    notes = ["[Keys for runs] A."] * 2 + ["[Keys for runs] A and B."] * 2
    monkeypatch.setattr(planner, "run_keys_note", lambda: notes.pop(0))
    op, made = opener([[("text", str(k))] for k in range(4)])
    v = planner.start("Fix my login bug", CLAUDE, opener=op)
    planner.record_run(v["id"], {"run_id": "host-20261221-100000-aaaaaa", "at": 1.0})
    for k in range(3):
        planner.say(v["id"], f"Message {k}", opener=op)
    t = made[0].texts
    assert "[Guide: keys." in t[0] and "[Guide: run." not in t[0]
    assert "[Guide: run." in t[1] and "[Keys for runs]" not in t[1]
    assert "A and B" in t[2] and "[Guide:" not in t[2] and "[Keys for runs]" not in t[3]


# The first answer of a tool that starts a job brings its guide; a refusal of one that ends it does;
# read_guide gives it when asked, and what was read so does not come again.
def test_a_guide_comes_with_the_tool_that_starts_its_job(home):
    op, made = opener([[("call", "workspace_list", {}), ("call", "workspace_list", {}),
                        ("call", "propose_agent", {"name": ""}), ("call", "read_guide", {"topic": "machines"}),
                        ("call", "list_machines", {}), ("call", "list_saved_workflows", {}),
                        ("call", "read_guide", {"topic": "nope"}), ("text", "Done.")]])
    planner.start("Look at my files", CLAUDE, opener=op)
    said = [r["content"][0]["text"] for r in made[0].results]
    assert "[Guide: workspace." in said[0] and "[Guide:" not in said[1]
    assert made[0].results[2]["isError"] and AGENT in said[2]
    assert said[3].startswith("[Guide: machines.") and "[Guide:" not in said[4]
    # (None saved yet: nothing to be told of using one.)
    assert "[Guide:" not in said[5]
    assert made[0].results[6]["isError"] and "agents, reusable_workflows" in said[6]
    # A long answer is cut at its end: the guide then comes first.
    spec = guides.tools.Spec("list_machines", "", {}, lambda a: ("m" * 40_000, False))
    conv = planner.Planner({"id": "x", "messages": []})
    answer, _err = guides.attach(conv, [spec])[0].handler({})
    assert answer.startswith("[Guide: machines.")


# When the client condenses the thread, or a new session opens, all of it is given again.
def test_what_a_condensed_thread_may_have_lost_is_given_again(home):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Plan.")], *[[("text", "ok")]] * 4])
    conv = planner.create("Review my SQL", CLAUDE, intent="agent")
    planner.first_turn(conv, op)
    planner.say(conv.id, "one", opener=op)
    s = made[0]
    turn = s.turn
    s.turn = lambda **kw: {**turn(**kw), "context": {"compactions": [{"trigger": "auto"}]}}
    planner.say(conv.id, "two", opener=op)
    s.turn = turn
    planner.say(conv.id, "three", opener=op)
    planner.say(conv.id, "four", opener=op)
    one, two, three, four = s.texts[1:]
    assert "Task (version 1)" in one and AGENT not in one
    assert "Task (version 1)" not in two and "nothing changed" in two
    assert "Task (version 1)" in three and AGENT in three
    assert "Task (version 1)" not in four and AGENT not in four


# A long chat: each turn holds what changed, not the whole record again, and the standing requests.
def test_a_turn_of_a_long_chat_stays_small(home):
    op, made = opener([[("call", "propose_task", TASK), ("text", "Plan.")], *[[("text", "ok")]] * 40])
    cid = planner.start("Fix my login bug", CLAUDE, opener=op)["id"]
    ledger.update(cid, {"kind": "standing", "text": "always run the tests on PC 2", "by": "person"})
    for k in range(40):
        ledger.update(cid, {"kind": "decision", "key": f"d{k}", "by": "person", "source": "chat",
                            "text": f"Decision {k}: the blue theme on page {k}, kept simple for now"})
        planner.say(cid, f"Message {k}", opener=op)
    # (One session through; the others wrote the summary of its older part.)
    texts = made[0].texts[1:]
    assert len(texts) == 40
    whole = [t for t in texts if "Task (version 1)" in t]
    assert len(whole) == 40 // ledger.WHOLE_EVERY + 1
    small = [t for t in texts[1:] if t not in whole]
    assert max(map(len, small)) < 700 and all("always run the tests on PC 2" in t for t in texts[1:])
    assert "Decision 20:" in texts[20] and "Decision 19:" not in texts[20]


OLD = """[Ledger: as of 10:00.]
Task (version 1): Log in. Users can log in
  Done when: the test passes
Standing requests (follow them in every plan without saying so):
  r1 "never use paid models" (said Monday)
  r2 "run it on PC 2" (said Monday)
Decisions:
  d1 Blue (said Monday)
Runs:
  host-1: running
     codex: running
     gitleaks: waiting
In the chat: Haskap (opus)"""


def test_only_what_changed_is_told():
    new = (OLD.replace("10:00", "10:05").replace("codex: running", "codex: completed")
           .replace('  r1 "never use paid models" (said Monday)\n', "")
           .replace("  d1 Blue (said Monday)", "  d1 Blue (said Monday)\n  d2 Large (said today)")
           .replace("(opus)", "(opus); Critic (sonnet)"))
    assert ledger.changes(OLD, new).splitlines()[1:] == [
        "Standing requests (follow them in every plan without saying so):",
        '  r2 "run it on PC 2" (said Monday)', '  No longer: r1 "never use paid models" (said Monday)',
        "Decisions:", "  d2 Large (said today)", "Runs:", "  host-1: running", "     codex: completed",
        "     gitleaks: waiting", "In the chat: Haskap (opus); Critic (sonnet)"]
    same = ledger.changes(OLD, OLD.replace("10:00", "11:00"))
    assert same.startswith("[Ledger: nothing changed") and "r1" in same and "Task" not in same
    gone = ledger.changes(OLD, OLD[:OLD.index("Runs:")] + "In the chat: Haskap (opus)")
    assert "No longer: Runs:" in gone and not gone.startswith("[Ledger: nothing")


# What its tools are described with is given with every session too: kept short, each thing said once
# (a step's fields with the plan, not again with each alternative; what an agent of the person's may do
# in the guide to making one), and every tool still named with what it is for.
def test_the_tools_are_described_once_and_shortly(home, monkeypatch):
    import json

    from tests.support import custom_entries_world

    # (With a custom entry of the person's, for which it has one tool more.)
    monkeypatch.setenv("HASKAP_ROOTS_HOME", str(home / "roots"))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / "data"))
    custom_entries_world.usable()

    from harness.catalog.enforcement import CAPABILITIES_SELECTABLE

    op, _made = opener([[("text", "Hi.")]])
    cid = planner.start("Fix my login bug", CLAUDE, opener=op)["id"]
    conv = conversation.load(planner.Planner, cid)
    specs = {s.name: s for s in conv.specs()}
    size = sum(len(json.dumps([s.name, s.description, s.schema])) for s in specs.values())
    assert size < 32_000 and all(20 < len(s.description) < 420 for s in specs.values())
    assert "use_custom_entry" in specs
    task = specs["propose_task"].schema["properties"]
    step, other = (task["plan"]["items"]["properties"],
                   task["alternatives"]["items"]["properties"]["plan"]["items"]["properties"])
    assert set(step) == set(other) and "description" in step["title"] and "description" not in other["title"]
    assert other["check"]["properties"] == step["check"]["properties"]
    said = guides.text("agents")
    assert all(f"- `{k}`: {v.summary}" in said for k, v in CAPABILITIES_SELECTABLE.items())
