# tests/support/memory_restart_world.py
# Purpose: The first life of the long conversation in the restart test, run as its own process
#   (python -m tests.support.memory_restart_world ROOT): Haskap is asked to build an upload
#   service, the person decides early on that streaming stays off, Haskap keeps that decision
#   (remember_request, on the memory stand-in) and the conversation goes on for 210 more
#   messages. Prints the conversation's id; its session ends with this process.
# Used by: tests/haskap_agents/test_memory_restart.py.

from __future__ import annotations

import sys
from pathlib import Path

CLAUDE = "claude-code/claude-haiku-5-5"
DECISION = "We decided streaming stays off: the uploads go in batches."
FILLER = 210


def main(root: Path) -> str:
    from harness.haskap_agents import planner
    from tests.support.memory_standin import MemoryStandin

    st = MemoryStandin()
    st.queue.append([("call", "remember_request", {"text": DECISION, "kind": "decision"}),
                     ("text", "Noted: no streaming, batch uploads.")])
    v = planner.start("Build the upload service. " + DECISION, CLAUDE, root=root, opener=st.open)
    if st.results[0]["isError"]:
        raise SystemExit(st.results[0]["content"][0]["text"])
    conv = planner._load(planner.Planner, v["id"], root)
    for k in range(FILLER):
        conv.add("person" if k % 2 == 0 else "planner",
                 f"Message {k}: about the upload form's layout, field {k}.")
    conv.save()
    return v["id"]


if __name__ == "__main__":
    print(main(Path(sys.argv[1])))
