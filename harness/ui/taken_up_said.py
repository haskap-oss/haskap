# harness/ui/taken_up_said.py
# Purpose: Finds the builder's answer for a candidate that an earlier run of the lineage built.
# Used by: harness.ui.story.
#
# A resumed loop can judge a version that an earlier run of the lineage built
# (harness.record.taken_up_candidate). The judging run has no builder call for that
# version, so the Changes tab reads the build run's own record: its builder's answer in
# that run's spans, read as every builder answer is read (reader.role_output). Nothing
# is summarised and no model is asked.

from __future__ import annotations

from pathlib import Path


# Finds the builder's "build" answer for a candidate built by an earlier run.
# Inputs: built_in is a run directory name among the runs run_dir continues; builder_id
#   must match the span's builder_id; build_candidate_id, when given, must match its
#   candidate_id. Only builder spans with a model and a response that are not tool calls count.
# Returns: the parsed answer of the last matching span of round round_no, else of the
#   last matching span of any round, with "built_in" and "round" added. None when
#   run_dir/built_in/builder_id is empty, the run or its spans.jsonl is not found or
#   cannot be read, nothing matches, or the answer is not of kind "build".
def builder_said(run_dir: Path | None, built_in: str, builder_id: str,
                 build_candidate_id: str, round_no: int) -> dict | None:
    if run_dir is None or not built_in or not builder_id:
        return None
    from harness.record import lineage as runs
    from harness.record.jsonl import read_jsonl
    from harness.ui.reader import role_output

    found = next((d for d in runs.before(Path(run_dir)) if d.name == built_in), None)
    if found is None or not (found / "spans.jsonl").is_file():
        return None
    try:
        spans = [s for s in read_jsonl(found / "spans.jsonl") if isinstance(s, dict)]
    except Exception:  # noqa: BLE001 - an unreadable record offers nothing
        return None
    mine = [s for s in spans
            if s.get("role") == "builder" and s.get("model") and not s.get("tool_name")
            and s.get("response") and (s.get("builder_id") or "") == builder_id
            and (not build_candidate_id or (s.get("candidate_id") or "") == build_candidate_id)]
    pick = [s for s in mine if int(s.get("round") or 0) == int(round_no or 0)] or mine
    if not pick:
        return None
    out = role_output("builder", pick[-1].get("response"))
    if not out or out.get("kind") != "build":
        return None
    return {**out, "built_in": built_in, "round": int(pick[-1].get("round") or 0)}
