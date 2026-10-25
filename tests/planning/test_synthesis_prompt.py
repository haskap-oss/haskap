# tests/planning/test_synthesis_prompt.py
# Purpose: Checks what reaches the synthesiser's prompt and what happens when a candidate's diff
#   cannot fit.
# Used by: pytest (scripts/run_tests.py collects it); its helpers are also imported by
#   tests/review_gate/test_escalation_synthesis.py and tests/review_gate/test_review_fixes.py.
# The gate refuses a candidate that touches a denylisted path, but it runs after synthesis, so a
# large denylisted file (such as a regenerated uv.lock) in the synthesis prompt can overflow the
# synthesiser's context for a candidate that could never ship. Three properties: denylisted paths
# are not in the prompt, an oversized diff is bounded rather than sent whole, and neither removal
# is silent.

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from harness.agents import sdk_stages
from harness.agents.sdk_stages import (
    MAX_SYNTHESIS_DIFF_CHARS,
    SYNTHESIS_CHARS_PER_TOKEN,
    make_stages,
)
from harness.models import (
    Approach,
    BuildResult,
    Diff,
    ReviewVerdict,
    Role,
    SuiteResults,
    Verdict,
)
from harness.record.audit import AuditLog

ROOT = Path(__file__).resolve().parents[2]


# Returns: A unified diff shaped like git's, one file per (path, size) with a body of about size
#   characters.
def _patch_for(paths_and_sizes):
    out = []
    for path, size in paths_and_sizes:
        body = "".join(f"+line {i} of {path}\n" for i in range(max(size // 24, 1)))
        out.append(
            f"diff --git a/{path} b/{path}\n"
            f"--- a/{path}\n+++ b/{path}\n@@ -0,0 +1 @@\n{body}"
        )
    return "".join(out)


# Returns: config with uv.lock added to the gate's denylist (the shipped denylist has it, the test
#   fixture's does not); added here so this file's subject stays visible.
def _with_lockfiles_denylisted(config):
    gate = config.gate.model_copy(
        update={"denylist_paths": (*config.gate.denylist_paths, "uv.lock")})
    return config.model_copy(update={"gate": gate})


# Returns: A passing BuildResult from builder-a whose diff is patch over files.
def _build(patch: str, files: tuple[str, ...]) -> BuildResult:
    return BuildResult(
        builder_id="builder-a", approach_id="A0", branch="harness/run/a-1",
        model="openai/gpt-5.4", family="openai",
        diff=Diff(patch=patch, files=files, lines_changed=patch.count("\n")),
        test_results=SuiteResults(passed=True, command="pytest", summary="ok"),
        worktree_path="/tmp/x",
    )


# Stand-in review outcome: one passing security verdict, no missing roles.
class _Outcome:
    # Sets the single verdict and the expected reviewer count.
    def __init__(self):
        self.verdicts = (
            ReviewVerdict(
                role=Role.SECURITY_REVIEWER, verdict=Verdict.PASS, reasoning="r",
                model="anthropic/claude-sonnet-4-6", family="anthropic",
                diff_sha256="0" * 64,
            ),
        )
        self.missing_roles = ()
        self.expected_reviewers = 1


# Runs stages.synthesize() with the synthesiser's model call replaced.
# Returns: The message the synthesiser was sent.
# Side effects: Patches sdk_stages.run_traced_role; writes an audit log under tmp_path.
def _synthesis_prompt(monkeypatch, config, tmp_path, build) -> str:
    seen = {}

    # Stand-in for run_traced_role: records the message and answers merge.
    async def fake_role(**kwargs):
        seen["message"] = kwargs["message"]
        return MagicMock(action="merge", selected_branches=[build.branch],
                         rationale="r", revision_instructions="",
                         merge_plan=""), MagicMock()

    monkeypatch.setattr(sdk_stages, "run_traced_role", fake_role)
    stages = make_stages(
        config=config, config_path=ROOT / "config/pipeline.yaml",
        run_id="run-test", audit=AuditLog(tmp_path, "run-test"),
        approaches=[Approach(id="A0", summary="s", tradeoffs="t")],
    )
    ticket = MagicMock(id="T-1", problem="p", expected_files=("harness/x.py",),
                       definition_of_done="d", constraints="")
    asyncio.run(stages.synthesize(ticket, [build], [_Outcome()], 1))
    return seen["message"]


# A denylisted file's body is kept out of the synthesis prompt while the reviewable file stays.
def test_a_denylisted_path_is_not_in_the_synthesis_prompt(
        monkeypatch, config, tmp_path):
    # Deliberately small: well under the size bound, so only the denylist can keep the lockfile out
    # of the prompt.
    patch = _patch_for([("harness/record/budget.py", 400), ("uv.lock", 2_000)])
    assert len(patch) < MAX_SYNTHESIS_DIFF_CHARS, "the size bound could mask this"
    prompt = _synthesis_prompt(
        monkeypatch, _with_lockfiles_denylisted(config), tmp_path,
        _build(patch, ("harness/record/budget.py", "uv.lock")))

    assert "line 10 of uv.lock" not in prompt, "the lockfile body reached the prompt"
    assert "line 10 of harness/record/budget.py" in prompt, (
        "the reviewable file was dropped too")


# A withheld denylisted path is named on a NOT SHOWN line rather than silently removed, so the
# synthesiser does not read an absent change as one not made.
def test_a_withheld_path_is_named_rather_than_silently_removed(
        monkeypatch, config, tmp_path):
    patch = _patch_for([("harness/record/budget.py", 400), ("uv.lock", 2_000)])
    prompt = _synthesis_prompt(
        monkeypatch, _with_lockfiles_denylisted(config), tmp_path,
        _build(patch, ("harness/record/budget.py", "uv.lock")))

    line = next((x for x in prompt.splitlines() if "NOT SHOWN" in x), "")
    assert "withheld as denylisted" in line, f"no withholding stated: {line!r}"
    assert "uv.lock" in line, f"the withheld path was not named: {line!r}"


# A diff far over the per-candidate bound is cut and the omission stated, even with nothing
# denylisted (the gate's max_diff_lines runs afterwards and cannot help).
def test_an_oversized_diff_is_bounded_even_with_nothing_denylisted(
        monkeypatch, config, tmp_path):
    paths = [(f"harness/mod_{i}.py", 30_000) for i in range(8)]
    patch = _patch_for(paths)
    assert len(patch) > 3 * MAX_SYNTHESIS_DIFF_CHARS, "fixture is not oversized"

    prompt = _synthesis_prompt(
        monkeypatch, config, tmp_path,
        _build(patch, tuple(p for p, _ in paths)))

    # The bound is per candidate; the rest of the prompt is ticket and
    # verdicts, so a generous ceiling still proves the diff was cut.
    assert len(prompt) < MAX_SYNTHESIS_DIFF_CHARS * 2, (
        f"prompt is {len(prompt):,} chars; the diff was not bounded")
    assert "omitted for size" in prompt, "the omission was not stated"


# The omitted-for-size line names the files left out (checked for the last file, mod_7.py).
def test_the_synthesiser_is_told_which_files_were_omitted_for_size(
        monkeypatch, config, tmp_path):
    paths = [(f"harness/mod_{i}.py", 30_000) for i in range(8)]
    prompt = _synthesis_prompt(
        monkeypatch, config, tmp_path,
        _build(_patch_for(paths), tuple(p for p, _ in paths)))

    line = next(x for x in prompt.splitlines() if "omitted for size" in x)
    assert "mod_7.py" in line, f"the dropped file was not named: {line}"


# One file larger than the whole bound is cut, with the cut stated, rather than dropped.
@pytest.mark.parametrize("size", [MAX_SYNTHESIS_DIFF_CHARS * 3])
def test_one_file_larger_than_the_whole_budget_is_cut_not_dropped(
        monkeypatch, config, tmp_path, size):
    prompt = _synthesis_prompt(
        monkeypatch, config, tmp_path,
        _build(_patch_for([("harness/big.py", size)]), ("harness/big.py",)))

    assert "line 10 of harness/big.py" in prompt, "the whole file was dropped"
    assert "cut off at" in prompt, "the truncation was not stated"
    assert len(prompt) < MAX_SYNTHESIS_DIFF_CHARS * 2


# The per-candidate bound times the configured builder count, at SYNTHESIS_CHARS_PER_TOKEN, fits
# a 200k-token window less the synthesiser's output reservation; a fourth builder or a larger
# max_output_tokens fails here instead of in a run.
def test_the_synthesis_bound_fits_the_configured_builder_count():
    from harness.config import load_config
    from harness.models import Role

    cfg = load_config(ROOT / "config/pipeline.yaml")
    synth = cfg.roles[Role.SYNTHESIZER]

    worst_input = (
        len(cfg.builders) * MAX_SYNTHESIS_DIFF_CHARS // SYNTHESIS_CHARS_PER_TOKEN
    )
    # The smallest context window among the synthesiser's chain. Stated here
    # rather than read from a provider: it is the floor we are willing to
    # design against, and a model with less should fail this test loudly.
    context_window = 200_000
    usable = context_window - synth.max_output_tokens

    assert worst_input < usable, (
        f"{len(cfg.builders)} builders x {MAX_SYNTHESIS_DIFF_CHARS:,} chars is "
        f"~{worst_input:,} input tokens against {usable:,} usable "
        f"({context_window:,} window - {synth.max_output_tokens:,} reserved "
        f"for output). Lower MAX_SYNTHESIS_DIFF_CHARS or the builder count.")
