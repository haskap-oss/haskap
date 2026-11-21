# tests/haskap_agents/test_memory_restart.py
# Purpose: Checks that a long conversation with Haskap survives a restart (harness.haskap_agents
#   ledger, recall): a conversation of more than 200 messages with a decision early on is made
#   in another process, which ends; here, in a new process, its summary is forced (compaction)
#   and the person asks what was decided. Haskap's next turn opens a new session whose input
#   holds, in order, the ledger (with the decision), the kept summary of the older messages
#   (with it too) and the most recent messages, not the early ones; and the stand-in model,
#   asked "what did we decide about streaming?", answers from them.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from harness.haskap_agents import conversation, ledger, planner, recall
from tests.support.memory_restart_world import DECISION, FILLER
from tests.support.memory_standin import MemoryStandin

ROOT = Path(__file__).resolve().parents[2]


def test_after_a_restart_the_next_turn_has_the_ledger_the_summary_and_the_recent_messages(
        tmp_path):
    root = tmp_path / "conversations"
    made = subprocess.run([sys.executable, "-m", "tests.support.memory_restart_world",
                           str(root)], cwd=ROOT, capture_output=True, text=True, timeout=300,
                          check=False)
    assert made.returncode == 0, made.stderr[-3000:]
    cid = made.stdout.strip().splitlines()[-1]
    # A new process: nothing of the conversation is open here.
    assert cid not in conversation._LIVE
    v = planner.get(cid, root=root)
    assert len(v["messages"]) == FILLER + 2 > 200 and not v["live"]
    assert ledger.of(cid, root=root)["decisions"][0]["text"] == DECISION
    # Force the compaction: everything beyond the recent window folds into the summary.
    st = MemoryStandin()
    conv = planner._load(planner.Planner, cid, root)
    s = recall.fold(conv, st.open, force=True)
    window = conversation.HANDOFF_MESSAGES
    assert s["folded"] == len(v["messages"]) - window and DECISION in s["text"]
    chunks = len(st.summary_inputs)
    # The person asks; Haskap's next turn is a new session given the ledger, the summary and the
    # recent messages, in that order.
    v = planner.say(cid, "What did we decide about streaming?", root=root, opener=st.open)
    turn = st.texts[-1]
    at_ledger = turn.index("[Ledger:")
    at_summary = turn.index("[Summary of the earlier conversation")
    at_recent = turn.index("This conversation was started earlier; the summary above holds "
                           "its older part")
    assert at_ledger == 0 < at_summary < at_recent
    ledger_part = turn[at_ledger:at_summary]
    summary_part = turn[at_summary:at_recent]
    recent_part = turn[at_recent:]
    assert f"d1 {DECISION}" in ledger_part and DECISION in summary_part
    assert f"Message {FILLER - 1}: about the upload form" in recent_part
    assert "Message 3: about the upload form" not in recent_part   # older than the window
    assert DECISION not in recent_part
    assert turn.endswith("What did we decide about streaming?")
    # The person's question pushed one message out of the window: only it was folded in.
    assert len(st.summary_inputs) == chunks + 1
    assert recall.summary(cid, root=root)["folded"] == len(v["messages"]) - 1 - window
    # The stand-in model answers from what its turn was given.
    answer = v["messages"][-1]["text"]
    assert v["messages"][-1]["who"] == "planner" and "uploads go in batches" in answer
    # The summary alone carries it too: a model given only the summary and the recent messages
    # (no ledger) answers the same.
    from tests.support.memory_standin import answer as standin_answer

    assert "uploads go in batches" in standin_answer(
        summary_part + recent_part + "\nWhat did we decide about streaming?")
