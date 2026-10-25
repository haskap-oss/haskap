# tests/review_gate/test_change_scope_spelling.py
# Purpose: Checks that a protected or denylisted path cannot leave the blocking list of a
#   candidate's scope (harness.decide.change_scope.classify), nor the gate's protected inputs
#   (harness.decide.gate.protected_hits, which both share), by being spelled another way, on
#   either side: "./", a leading, trailing or doubled "/", "." and ".." parts, a backslash, git's
#   quoting, or other letter case; and that the same spelling rules do not make a nearby path
#   blocked or a declared path out of scope.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest

from harness.decide.change_scope import UNSANCTIONED, classify
from harness.decide.gate import canonical_path, protected_hits

# One protected file, as the ticket might name it, and as a diff path might spell it.
ENTRY_SPELLINGS = ["config/secrets.env", "./config/secrets.env", "/config/secrets.env",
                   "config//secrets.env", "config/secrets.env/", "src/../config/secrets.env",
                   "./config/./secrets.env", "Config/Secrets.ENV", "config\\secrets.env",
                   " config/secrets.env "]
PATH_SPELLINGS = ["config/secrets.env", "./config/secrets.env", "config//secrets.env",
                  "a/../config/secrets.env", "CONFIG/secrets.env", '"config/secrets.env"']

# The one canonical spelling of that file. classify/protected_hits normalise the ticket-entry
# side and the diff-path side independently (harness.decide.gate.canonical_path), so varying one
# side while the other is canonical covers every spelling on each side; the full entry×path cross
# product would exercise no further interaction. Each case varies one side, the other fixed.
CANON = "config/secrets.env"
SPELLINGS = [("entry", s) for s in ENTRY_SPELLINGS] + [("path", s) for s in PATH_SPELLINGS]
# A few combinations with BOTH sides oddly spelled at once (every normalisation trick on a different
# side): a guard that the two normalisations compose and neither side's spelling defeats the other's,
# so collapsing the full cross product above does not hide an interaction or precedence defect.
COMBINED = [("src/../config/secrets.env", "a/../config/secrets.env"), ("Config\\Secrets.ENV", "CONFIG/secrets.env"),
            (" config/secrets.env ", "./config//secrets.env"), ("./config/./secrets.env", '"config/secrets.env"')]


# A protected file blocks the candidate whichever way the ticket spells it and whichever way the
# changed path is spelled (said in one spelling, its letters as changed); the reason names the
# protected input.
@pytest.mark.parametrize("side,spelling", SPELLINGS)
def test_a_protected_path_blocks_in_any_spelling(side, spelling):
    entry, path = (spelling, CANON) if side == "entry" else (CANON, spelling)
    out = classify([path, "src/app.py"], declared=["src/app.py"], protected=[entry])
    assert [b["path"].casefold() for b in out["blocking"]] == ["config/secrets.env"], (side, spelling, out)
    assert "protected input" in out["blocking"][0]["reason"]
    assert "(config/secrets.env)" in out["blocking"][0]["reason"].casefold()
    assert out["files"][1] == {"path": "src/app.py", "class": "in_task_scope",
                               "reason": "the task names it", "blocking": False}


# A protected folder covers every file under it, whatever the spelling of either side.
@pytest.mark.parametrize("entry", ["config/", "./config", "/Config//", "src/../config"])
def test_a_protected_folder_covers_what_is_under_it(entry):
    out = classify(["./config/deep/key.pem", "configuration.md"], protected=[entry])
    assert [b["path"] for b in out["blocking"]] == ["config/deep/key.pem"], out


# A denylisted path the final checks refused blocks in any spelling too.
@pytest.mark.parametrize("side,spelling", SPELLINGS)
def test_a_denylisted_path_blocks_in_any_spelling(side, spelling):
    entry, path = (spelling, CANON) if side == "entry" else (CANON, spelling)
    out = classify([path], denylisted=[entry])
    assert [(b["path"].casefold(), b["reason"]) for b in out["blocking"]] == [
        ("config/secrets.env", "a denylisted path changed")], (side, spelling, out)


# Both sides oddly spelled at once still reach the same protected file and block (the two
# normalisations compose), through classify and the gate's own protected_hits.
@pytest.mark.parametrize("entry,path", COMBINED)
def test_a_protected_path_blocks_when_both_sides_are_oddly_spelled(entry, path):
    out = classify([path, "src/app.py"], declared=["src/app.py"], protected=[entry])
    assert [b["path"].casefold() for b in out["blocking"]] == ["config/secrets.env"], (entry, path, out)
    assert [f.casefold() for f, _ in protected_hits([path], [entry])] == ["config/secrets.env"], (entry, path)


# The rules do not reach further than the path: a sibling whose name only starts the same is not
# blocked, and a declared file spelled another way is still in the task's scope; a criterion's
# "only" limit is matched in the same spelling.
def test_the_spelling_rules_block_nothing_else():
    out = classify(["config/secrets.env.example", "configs/secrets.env", "./src//app.py"],
                   declared=["./src/app.py"], protected=["config/secrets.env"],
                   denylisted=["config/secrets.env"])
    assert out["blocking"] == []
    assert out["in_task_scope"] == ["src/app.py"]
    assert out[UNSANCTIONED] == ["config/secrets.env.example", "configs/secrets.env"]
    limited = classify(["./README.md", "docs/../README.md"], only=["/README.md"])
    assert limited["blocking"] == [] and [f["path"] for f in limited["files"]] == ["README.md", "README.md"]


# The gate's own protected inputs (the final checks' protected_files rule) use the same spelling
# rules: an oddly spelled ticket entry still protects the file, in any spelling of the path.
@pytest.mark.parametrize("side,spelling", SPELLINGS)
def test_the_gate_protects_an_oddly_spelled_entry(side, spelling):
    entry, path = (spelling, CANON) if side == "entry" else (CANON, spelling)
    hits = protected_hits([path, "src/app.py"], [entry])
    assert [(f.casefold(), e.casefold()) for f, e in hits] == [("config/secrets.env",) * 2], (side, spelling, hits)


# The one spelling: what canonical_path makes of each form, and a folder entry covering what is
# under it without reaching a sibling.
def test_one_spelling_for_the_gate_and_the_scope():
    assert {canonical_path(p) for p in ENTRY_SPELLINGS if p.islower() or "\\" in p} == {"config/secrets.env"}
    assert canonical_path("../../etc/passwd") == "etc/passwd" and canonical_path("./") == ""
    assert protected_hits(["config/deep/key.pem", "configs/x", "config.md"], ["./Config//"]) == (
        ("config/deep/key.pem", "Config"),)
