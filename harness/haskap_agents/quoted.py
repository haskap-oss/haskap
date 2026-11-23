# harness/haskap_agents/quoted.py
# Purpose: What a failed run printed, quoted in a message the person sends (Fix it and try
#   again, harness/ui/page/run_cards.js rcFixRequest), is the run's words, never the person's:
#   it sits between OPEN and CLOSE, and ``own_words`` takes it out wherever code checks that
#   words are the person's own (remember, standing requests, saving a workflow), so an entry's
#   output cannot keep a memory, set a standing request or save a workflow in their name.
# Used by: harness.memory.remember, harness.haskap_agents.standing, workflow_recipes;
#   run_cards.js writes the same two markers (tests/haskap_agents/test_quoted_output.py).

from __future__ import annotations

OPEN = "<<<run output"
CLOSE = "end of run output>>>"


# Returns: ``text`` without its quoted run output: everything from the first OPEN to the last
#   CLOSE after it (to the end when there is none), so markers inside the quote change nothing.
def own_words(text: str) -> str:
    t = str(text or "")
    start = t.find(OPEN)
    if start < 0:
        return t
    end = t.rfind(CLOSE)
    tail = t[end + len(CLOSE):] if end >= start else ""
    return t[:start] + tail
