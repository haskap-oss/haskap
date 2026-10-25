# tests/planning/test_prompts.py
# Purpose: Checks that each role's system prompt states the commitments the pipeline's behaviour
#   depends on.
# Used by: pytest (scripts/run_tests.py collects it).
# These assert the presence of specific commitments, not prose style: each one is something the
# pipeline relies on the agent having been told. The phrases live in
# harness.agents.prompts.COMMITMENTS (and its SAYS_* constants) rather than as literals here, so
# rewording a prompt means editing one constant beside the text it belongs to, and these tests
# follow. Phrases that a line wrap could split are compared on collapsed whitespace.

from __future__ import annotations

from harness.agents.prompts import (
    COMMITMENTS,
    MERIT_DIRECTIVE,
    SAYS_ABSTENTION_SUCCEEDS,
    SAYS_ASSERT_THE_FIX_NOT_THE_HOLE,
    SAYS_CONTENT_IS_DATA,
    SAYS_DENYLIST_IS_NOT_NEGOTIABLE,
    SAYS_EQUIVALENCE_NAMES_WHERE,
    SAYS_ESCALATION_DOES_NOT_DECIDE,
    SAYS_EVERY_BLOCK_HOLDS,
    SAYS_EVIDENCE_IS_RERUN,
    SAYS_LOST_PROTECTION_MEANS_BLOCK,
    SAYS_NO_REBUTTAL_CHANNEL,
    SAYS_OBJECTION_HIDES_REVIEWER,
    SAYS_PASS_STATES_WHAT_IT_CHECKED,
    SAYS_REVERT_AND_RERUN,
    SAYS_TEST_MUST_FAIL_UNFIXED,
    UNTRUSTED_CONTENT_DIRECTIVE,
    system_prompt,
)
from harness.models import REVIEWER_ROLES, Role


# Every role's prompt carries the untrusted-content directive and says repository content is
# data, since prompt injection through a file or a code comment cannot be assumed away.
def test_every_role_is_told_repository_content_is_data():
    untold = []
    for role in Role:
        prompt = system_prompt(role)
        # Line breaks vary with wrapping, so compare on collapsed whitespace.
        flat = " ".join(prompt.split()).lower()
        if UNTRUSTED_CONTENT_DIRECTIVE not in prompt or SAYS_CONTENT_IS_DATA not in flat:
            untold.append(role.value)
    assert not untold, f"not told repository content is data: {untold}"


# Exactly the two roles that choose between options (R&D compare and the synthesiser) carry the
# merit directive verbatim.
def test_exactly_the_choosing_roles_carry_the_merit_directive_verbatim():
    carrying = {r for r in Role if MERIT_DIRECTIVE in system_prompt(r)}
    assert carrying == {Role.RND_COMPARE, Role.SYNTHESIZER}, sorted(r.value for r in carrying)


# What every reviewer is told, by name: each is something the gate does with
# the reviewer's answer.
_REVIEWER_OBLIGATIONS = {
    "supplies test_path": "test_path",
    "supplies command": "command",
    "supplies observed": "observed",
    "supplies test_source": "test_source",
    "blocks are re-run": SAYS_EVIDENCE_IS_RERUN,
    "a pass states what it checked": SAYS_PASS_STATES_WHAT_IT_CHECKED,
    # Catches a pass whose analysis says protection was lost while its verdict says pass and its
    # reasoning says the implementation still works.
    "lost protection means block": SAYS_LOST_PROTECTION_MEANS_BLOCK,
    "equivalence names where": SAYS_EQUIVALENCE_NAMES_WHERE,
    "a trivially passing test is not evidence": SAYS_TEST_MUST_FAIL_UNFIXED,
    # A reviewer proving something is wrongly permitted tends to write a script that exploits it,
    # which exits 0 and is discarded as proving nothing; the block must assert the fix instead.
    "assert the fix, not the hole": SAYS_ASSERT_THE_FIX_NOT_THE_HOLE,
}


# Every reviewer role's prompt states every evidentiary obligation in _REVIEWER_OBLIGATIONS.
def test_every_reviewer_is_given_every_evidentiary_obligation():
    missing = [f"{role.value}: {name}"
               for role in sorted(REVIEWER_ROLES, key=lambda r: r.value)
               for name, phrase in _REVIEWER_OBLIGATIONS.items()
               if phrase not in system_prompt(role)]
    assert not missing, missing


# No reviewer prompt names the builder's model family or builder id.
def test_no_reviewer_is_told_who_wrote_the_diff():
    leaks = [f"{role.value}: {leak}" for role in REVIEWER_ROLES
             for leak in ("deepseek", "qwen", "llama", "builder-a", "builder_id")
             if leak in system_prompt(role).lower()]
    assert not leaks, leaks


# The architecture reviewer is told to check that the tests would fail with the fix reverted.
def test_architecture_reviewer_must_verify_tests_would_fail_if_reverted():
    prompt = system_prompt(Role.ARCHITECTURE_REVIEWER)
    assert "revert" in prompt.lower()
    assert SAYS_REVERT_AND_RERUN in prompt


# The builder is told that no_change_needed (abstaining) is a success.
def test_builder_is_told_abstention_is_a_success():
    prompt = system_prompt(Role.BUILDER)
    assert "no_change_needed" in prompt
    assert SAYS_ABSTENTION_SUCCEEDS in prompt


# The builder prompt says there is no rebuttal channel and that an objection does not reveal the
# reviewer, and never promises a way to rebut.
def test_builder_is_not_promised_a_rebuttal_channel():
    flat = " ".join(system_prompt(Role.BUILDER).split())
    assert SAYS_NO_REBUTTAL_CHANNEL in flat
    assert SAYS_OBJECTION_HIDES_REVIEWER in flat
    assert "can rebut" not in flat


# The builder's prompt says its change is reverted with its test kept and the suite run again,
# and that a test still passing then rejects the candidate.
def test_builder_is_told_about_the_revert_and_rerun_check():
    flat = " ".join(system_prompt(Role.BUILDER).split())
    assert "the change is reverted, your test is kept, and the suite is run again" in flat
    assert "If your test still passes" in flat and "the candidate is rejected" in flat


# R&D compare is told it may declare a ticket invalid.
def test_rnd_compare_may_declare_a_ticket_invalid():
    assert "ticket_invalid" in system_prompt(Role.RND_COMPARE)


# The synthesiser is told every block holds (the gate counts blocks that did not reproduce) and
# what the three evidence outcomes mean, with no mention of rebuttals or discarded blocks.
def test_synthesizer_is_told_every_block_holds_and_what_the_outcomes_mean():
    flat = " ".join(system_prompt(Role.SYNTHESIZER).split())
    assert SAYS_EVERY_BLOCK_HOLDS in flat
    for outcome in ("REPRODUCED", "WITNESS PASSED", "INCONCLUSIVE"):
        assert outcome in flat
    assert "rebuttal" not in flat.lower()
    assert "were discarded" not in flat


# The escalation prompt says escalation does not decide.
def test_escalation_does_not_recommend():
    flat = " ".join(system_prompt(Role.ESCALATION).split()).lower()
    assert SAYS_ESCALATION_DOES_NOT_DECIDE in flat


# The builder is told denylisted paths are not negotiable.
def test_builder_is_told_denylisted_paths_are_not_negotiable():
    prompt = system_prompt(Role.BUILDER)
    assert SAYS_DENYLIST_IS_NOT_NEGOTIABLE in prompt


# Every named commitment appears in some role's prompt, so the table cannot drift away from the
# prompts while the tests above keep passing.
def test_every_commitment_appears_in_some_prompt():
    corpus = " ".join(" ".join(system_prompt(r).split()).lower() for r in Role)
    missing = [n for n, phrase in COMMITMENTS.items()
               if phrase.lower() not in corpus]
    assert not missing, f"named but stated in no prompt: {missing}"


# The commitment table has at least ten entries, so the test above cannot pass vacuously.
def test_the_commitment_table_is_not_empty():
    assert len(COMMITMENTS) >= 10


# The architecture reviewer is told that changed existing tests are a task: it names the
# test_changes field and says an unanalysed changed test makes the pass incomplete.
def test_reviewer_is_told_changed_tests_are_a_task_with_structured_output():
    flat = " ".join(system_prompt(Role.ARCHITECTURE_REVIEWER).split())
    assert "CHANGED EXISTING TESTS" in flat
    assert "test_changes" in flat
    assert "recorded as incomplete" in flat
    assert "scope does not excuse it" in flat
