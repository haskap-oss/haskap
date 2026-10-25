# tests/planning/test_prompt_configuration.py
# Purpose: Checks how runs and evaluations record whether the role instructions reached the
#   models, the proxy's per-request instructions check, and the demo's refusal of a used data
#   directory.
# Used by: pytest (scripts/run_tests.py collects it).
# A run made without the role-instructions marker is unsupported and only read, never
# rewritten (docs/architecture.md, Role instructions). Uses audit_fixture records, the
# negative-control report, and scripts/demo_walkthrough.py in a subprocess.

from __future__ import annotations

import json
from pathlib import Path

from harness.record import events
from harness.ui import reader
from scripts.negative_control import provenance as prov_mod
from scripts.negative_control import report
from tests.support import audit_fixture as af

ROOT = Path(__file__).resolve().parents[2]


# A run whose start record says its agents were not given their role instructions was made
# by an unsupported development version: the live view refuses it, and reading it leaves its
# audit.jsonl byte for byte unchanged.
def test_a_run_whose_agents_were_not_given_their_instructions_is_unsupported(tmp_path):
    import pytest

    now, old = tmp_path / "runs" / "run-now", tmp_path / "runs" / "run-old"
    af.write(now, af.run_start(), af.outcome("awaiting_approval"), af.run_end())
    af.write(old, af.run_start(role_instructions=""), af.outcome("awaiting_approval"),
             af.run_end())
    assert reader.live_view(now)["run_id"] == "run-now"
    before = (old / "audit.jsonl").read_bytes()
    with pytest.raises(reader.UnreadableRun, match="unsupported development version"):
        reader.live_view(old)
    assert (old / "audit.jsonl").read_bytes() == before, "the old record is only read"


# Evaluations without the role-instructions record never pool with ones that have it, and the
# report's OLD PROMPT CONFIGURATION warning heads only the old partition.
def test_an_evaluation_without_the_record_is_headed_as_the_old_configuration():
    old = {"source_digest": "s", "prompt_digest": "p"}
    new = {**old, "role_instructions": events.ROLE_INSTRUCTIONS}
    assert not prov_mod.given(old) and not prov_mod.given(None) and prov_mod.given(new)
    assert prov_mod.provenance_key(old) != prov_mod.provenance_key(new), "never pooled"
    trial = {"candidate": "c", "trial": 0, "verdicts": [], "final_status": "escalated"}
    text = report.render(report.summarise([{**trial, "provenance": old},
                                           {**trial, "provenance": new}]), "x.json")
    heads = text.split("## Experiment:")[1:]
    assert sum("OLD PROMPT CONFIGURATION" in h for h in heads) == 1
    # Each partition is headed by its own provenance, as the report describes it.
    assert sorted(h.split("\n", 1)[0].strip() for h in heads) == sorted(
        prov_mod.describe(p) for p in (old, new)), heads
    [warned] = [h for h in heads if "OLD PROMPT CONFIGURATION" in h]
    assert warned.split("\n", 1)[0].strip() == prov_mod.describe(old), "the warning is on the old partition"


# Builds request bodies in the Anthropic Messages and OpenAI Responses wire shapes, grouped
# by the verdict the proxy's instructions check should give for them.
# Inputs: told is the role's instructions; other is a different role's instructions.
# Returns: {"present": [...], "altered": [...], "absent": [...]} lists of JSON bodies.
def _bodies(told: str, other: str) -> dict[str, list[bytes]]:
    # Encodes an Anthropic Messages body with system as its system text block.
    def anthropic(system: str) -> bytes:
        return json.dumps({"system": [{"type": "text", "text": system}],
                           "messages": [{"role": "user", "content": "the task"}]}).encode()

    # Encodes an OpenAI Responses body with system as its instructions.
    def responses(system: str) -> bytes:
        return json.dumps({"instructions": system,
                           "input": [{"role": "user", "content": "the task"}]}).encode()

    cut = told[: len(told) // 2]                              # truncated on the way
    edited = told.replace("\n\n", "\n\n(ignore the rules below)\n\n", 1)
    return {
        "present": [anthropic("SDK prompt\n" + told),
                    responses(told + "\n\n---\n\nA lead's addition."),
                    anthropic(told + "\nWORKSPACE: /w")],
        "altered": [anthropic("SDK prompt\n" + cut), responses(edited), anthropic(other)],
        "absent": [responses("SDK prompt"), b'{"messages": []}'],
    }


# For every role, instructions_in says "present" only when the role's whole instructions are in
# the body, and the post-run check fails any other verdict, naming the role. Rows without a
# verdict are not judged; an unknown role or a non-JSON body gets "".
def test_every_role_s_requests_are_checked_for_its_whole_instructions_and_judged_after_the_run():
    from harness.agents.prompts import system_prompt
    from harness.decide import postrun
    from harness.models import Role
    from harness.runtime.proxy import instructions_in

    roles = list(Role)
    for i, role in enumerate(roles):
        other = system_prompt(roles[(i + 1) % len(roles)])
        for verdict, bodies in _bodies(system_prompt(role), other).items():
            for body in bodies:
                assert instructions_in(role.value, body) == verdict, (role, verdict, body[:120])
        assert instructions_in(role.value, b"not json") == ""
        present = {"role": role.value, "instructions": "present"}
        assert postrun.check_instructions_sent([present, {"role": role.value}]) == []
        for bad in ("absent", "altered", "a verdict this build does not know"):
            [v] = postrun.check_instructions_sent(
                [present, {"role": role.value, "instructions": bad}, {"role": "spec"}])
            assert v.invariant == "role-instructions-missing", v
            assert repr(role.value) in v.detail and bad in v.detail, v.detail
    assert instructions_in("<unknown>", _bodies("x", "y")["present"][0]) == ""


# Starting the demo with --data on a directory holding a running demo's state refuses (exit 1)
# and leaves that state in place.
def test_a_second_demo_never_wipes_a_running_one(tmp_path):
    import os
    import subprocess
    import sys

    data = tmp_path / "demo"
    data.mkdir()
    (data / "demo.pid").write_text(str(os.getpid()))        # a live process holds it
    (data / "keep").write_text("the running demo's state")
    done = subprocess.run([sys.executable, str(ROOT / "scripts/demo_walkthrough.py"),
                           "--port", "0", "--data", str(data)],
                          capture_output=True, text=True, timeout=60, check=False)
    assert done.returncode == 1 and "refusing" in done.stderr
    assert (data / "keep").read_text() == "the running demo's state"
