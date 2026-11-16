# tests/execution/test_live_view.py
# Purpose: Checks the run reader's live view (reader.live_view and its serving endpoints): lanes,
#   fan-out and fan-in, sealing, isolation, spend, statuses and what a lane may show.
# Used by: pytest (scripts/run_tests.py collects it).
# The page this feeds is a live view, not a replay tool: it reads the artifacts a run writes
# as it writes them and never sends the run anything. Pinned here are the properties a viewer
# would be misled by if they broke:
# - the topology is fan-out and fan-in, never a conversation: builders in parallel and blind,
#   each candidate fanning out to its own reviewer pair, the pairs converging on one
#   synthesiser and then the gate;
# - a verdict is not shown before the collector has sealed the pair, because a reviewer who
#   has finished is not a reviewer whose verdict may be read;
# - what each agent could see and what was withheld is stated, not implied;
# - reading is reading: building the view writes nothing into the run.

from __future__ import annotations

import json
from pathlib import Path

from harness.record import events
from tests.support import audit_fixture as F

COPY = "/home/someone/haskap-copies/target-9f2c1a"


# A span row from the audit fixture with the given fields.
def _span(**kw) -> dict:
    return F.span_row(**kw)


# Writes `rows` as the run's spans.jsonl, replacing any earlier one.
def _spans(run: Path, *rows: dict) -> None:
    (run / "spans.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


# The WorkingCopy event for COPY.
def _working_copy() -> events.WorkingCopy:
    return events.WorkingCopy(path=COPY, origin="/home/someone/target",
                              base_sha="a" * 40, reused=False)


# Writes a run with one round of two builders (anthropic and openai families) and their two
# candidates, followed by the `extra` events.
# Returns: `run`.
def _round(run: Path, *extra) -> Path:
    F.write(run, F.run_start(), _working_copy(), F.round_start(1),
            F.build(candidate_id="candidate-a", builder_id="builder-x", family="anthropic"),
            F.build(candidate_id="candidate-b", builder_id="builder-y", family="openai"),
            *extra)
    return run


# The first stage of kind `kind` in a live view.
def _stage(lv: dict, kind: str) -> dict:
    return next(s for s in lv["stages"] if s["kind"] == kind)


# ------------------------------------------------------------------ topology


# ------------------------------------------------------------------ reading


# ------------------------------------------------------------ the vocabulary


# Starts the UI server on an ephemeral port over a runs root holding one finished run,
# run-j, serving from a daemon thread.
# Returns: (server, base URL). The caller shuts it down.
def _served(tmp_path):
    import threading

    from harness.config import load_config
    from harness.ui import server

    root = Path(__file__).resolve().parents[2]
    runs = tmp_path / "runs"
    _round(runs / "run-j", F.outcome("ready_for_pr"), F.run_end())
    config = load_config(root / "config/pipeline.yaml").model_copy(
        update={"runs_root": runs})
    srv = server.serve(config=config, config_path=root / "config/pipeline.yaml",
                       tickets_root=tmp_path / "tickets", port=0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://{srv.server_address[0]}:{srv.server_address[1]}"


# A GET request for `path` carrying the session header of
# tests.support.signin.owner_session.
def _signed(base, path):
    import urllib.request

    from tests.support import signin

    return urllib.request.Request(base + path, headers=signin.headers(signin.owner_session(base)))


# ---------------------------------------------- what the role actually produced


# ------------------------------------------- what a live run is allowed to say


# tool_trace._message_text returns the agent's own words from a message event, and nothing
# for the harness's prompt or an empty message.
def test_the_recorder_captures_the_agents_words_and_not_the_harnesss(tmp_path):
    from harness.agents.tool_trace import _message_text

    # Stand-in content item with text.
    class _C:
        # Stores `text`.
        def __init__(self, text): self.text = text

    # Stand-in LLM message with content.
    class _M:
        # Stores `content`.
        def __init__(self, content): self.content = content

    # Stand-in message event with a source and an LLM message.
    class _E:
        # Stores the source and wraps `content` in an _M.
        def __init__(self, source, content):
            self.source, self.llm_message = source, _M(content)

    assert _message_text(_E("agent", [_C("reading the parser")])) == "reading the parser"
    assert _message_text(_E("user", [_C("Scope this objective")])) == ""
    assert _message_text(_E("agent", None)) == ""
