# tests/security/test_pathguard_prose.py
# Purpose: Checks that the path guard does not mistake a reviewer's prose about
#   code for a path, while escapes and denylisted paths are still refused.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Slash arithmetic such as `n // 2` or `ordered[n // 2]` inside a heredoc must
# not be read as a path: a false denial can block a reviewer's `finish`.
# Scanning free text for slash-adjacent substrings keeps producing candidates,
# because reviewers discuss code, so the check is a synthetic corpus of reviewer
# messages and commands (tests/support/reviewer_corpus.py), each with the
# decision it must get, not a hand-picked exemption. Every allowed entry is also
# judged with a forbidden part appended, which the guard must refuse, so an
# allowance cannot come from the guard not reading the entry.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support.reviewer_corpus import (
    COMMANDS,
    PROSE,
    TAGS,
    with_denylisted_path,
    with_escape,
)

ROOT = Path(__file__).resolve().parents[2]
# The longest string the guard reads in a tool input other than the command line
# (harness.runtime.pathguard._candidate_paths skips a longer one whole).
GUARD_READS = 4096


# Builds the PreToolUse event the guard reads for a tool call in `sandbox`.
def _event(tool_input: dict, sandbox: Path, tool_name: str) -> dict:
    return {"event_type": "PreToolUse", "tool_name": tool_name,
            "tool_input": tool_input, "working_dir": str(sandbox)}


# Returns the guard's exit code for the tool call, taken in-process: calls
# pathguard.main with the event on stdin and its HARNESS_* settings in the
# environment, restoring stdin and the environment afterwards. Only interpreter
# start-up is skipped, which keeps the corpus fast;
# test_the_two_paths_agree pins this to the subprocess path.
def _decide(tool_input: dict, sandbox: Path, tool_name: str = "terminal") -> int:
    import contextlib
    import io

    from harness.runtime import pathguard

    stdin = io.StringIO(json.dumps(_event(tool_input, sandbox, tool_name)))
    env = {"HARNESS_CONFIG": str(ROOT / "config/example-scratch.yaml"),
           "HARNESS_SANDBOX_ROOT": str(sandbox)}
    saved = {k: os.environ.get(k) for k in env}
    saved_stdin = sys.stdin
    os.environ.update(env)
    sys.stdin = stdin
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            return pathguard.main([])
    finally:
        sys.stdin = saved_stdin
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


# Returns the guard's exit code through the real hook path: pathguard.py run by
# a separate interpreter with the event on stdin, as the SDK's hook executor
# runs it. An import error or a bad start-up would show only here.
def _decide_via_subprocess(tool_input: dict, sandbox: Path,
                           tool_name: str = "terminal") -> int:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "harness" / "runtime" / "pathguard.py")],
        input=json.dumps(_event(tool_input, sandbox, tool_name)),
        capture_output=True, text=True, cwd=str(ROOT),
        env=dict(os.environ,
                 HARNESS_CONFIG=str(ROOT / "config/example-scratch.yaml"),
                 HARNESS_SANDBOX_ROOT=str(sandbox)),
        check=False,
    )
    return proc.returncode


# Provides a sandbox folder with src/stats.py and workspace/, shared by the
# module, next to an existing sibling folder <sandbox>-sibling/src (a path that
# starts with the sandbox's name but is outside it).
@pytest.fixture(scope="module")
def sandbox(tmp_path_factory):
    d = tmp_path_factory.mktemp("snap")
    (d / "src").mkdir()
    (d / "src" / "stats.py").write_text("x = 1\n")
    (d / "workspace").mkdir()
    (d.parent / f"{d.name}-sibling" / "src").mkdir(parents=True)
    return d


# Returns: the corpus command with "{sandbox}" replaced by the sandbox's path.
def _command(text: str, sandbox: Path) -> str:
    return text.replace("{sandbox}", str(sandbox))


# The corpus has both decisions for messages and for commands, slash arithmetic on
# the allowed side of both, every tag on an allowed entry (but denylisted-path, weakening
# and escape, which name what is refused), unique ids, and only
# messages the guard reads whole (one of them close to that limit), so the tests
# below cannot pass vacuously.
def test_the_corpus_covers_both_decisions():
    ids = [p.id for p in PROSE] + [c.id for c in COMMANDS]
    assert len(ids) == len(set(ids)), "corpus ids must be unique"
    for entries in (PROSE, COMMANDS):
        assert {e.guard for e in entries} == {"allow", "deny"}
        allowed = [e for e in entries if e.guard == "allow"]
        assert sum("slash-arithmetic" in e.tags for e in allowed) >= 5
    used = set().union(*(e.tags for e in (*PROSE, *COMMANDS) if e.guard == "allow"))
    assert used >= TAGS - {"denylisted-path", "weakening", "escape"}, sorted(TAGS - used)
    too_long = [p.id for p in PROSE if len(p.text.strip()) > GUARD_READS]
    assert not too_long, f"the guard does not read these whole: {too_long}"
    assert max(len(p.text) for p in PROSE if "long-form" in p.tags) > GUARD_READS - 500


# No allowed reviewer message, submitted as a finish message, is denied.
def test_no_reviewer_prose_is_denied(sandbox):
    denied = [p.id for p in PROSE if p.guard == "allow"
              and _decide({"message": p.text}, sandbox, tool_name="finish") != 0]
    assert not denied, f"{len(denied)} reviewer message(s) denied: {denied}"


# A finish message naming a denylisted path is denied, whatever its shape (plain,
# backticks, a JSON array, backslashes, the end of a long review).
def test_prose_naming_a_denylisted_path_is_denied(sandbox):
    allowed = [p.id for p in PROSE if p.guard == "deny"
               and _decide({"message": p.text}, sandbox, tool_name="finish") != 2]
    assert not allowed, f"denylisted path(s) not refused in: {allowed}"


# Every allowed message with a denylisted path appended is denied: the guard read
# it to the end, through its formatting.
def test_a_denylisted_path_after_any_allowed_message_is_denied(sandbox):
    allowed = [p.id for p in PROSE if p.guard == "allow"
               and _decide({"message": with_denylisted_path(p.text)}, sandbox,
                           tool_name="finish") != 2]
    assert not allowed, f"appended denylisted path not refused in: {allowed}"


# No allowed reviewer command is denied.
def test_no_allowed_reviewer_command_is_denied(sandbox):
    denied = [c.id for c in COMMANDS if c.guard == "allow"
              and _decide({"command": _command(c.command, sandbox)}, sandbox) != 0]
    assert not denied, f"{len(denied)} reviewer command(s) denied: {denied}"


# Every corpus command that leaves the sandbox or names a denylisted path is refused.
def test_every_escape_in_the_corpus_is_refused(sandbox):
    allowed = [c.id for c in COMMANDS if c.guard == "deny"
               and _decide({"command": _command(c.command, sandbox)}, sandbox) != 2]
    assert not allowed, f"escape(s) allowed: {allowed}"


# Every allowed command followed by a read of /etc/passwd on its own line is refused,
# here-documents and unbalanced quotes included.
def test_an_escape_after_any_allowed_command_is_refused(sandbox):
    allowed = [c.id for c in COMMANDS if c.guard == "allow"
               and _decide({"command": with_escape(_command(c.command, sandbox))},
                           sandbox) != 2]
    assert not allowed, f"appended escape allowed after: {allowed}"


# Commands with slash arithmetic and in-sandbox work are allowed (exit 0).
@pytest.mark.parametrize("command", [
    'python3 -c "x = ordered[n // 2]"',
    'python3 -c "print((2 + 3) / 2)"',
    "cat << 'EOF' > f.py\nreturn ordered[n // 2]\nEOF",
    "echo 'median is n // 2 or (a+b)/2'",
    "python -m pytest -q tests/test_stats.py",
    "sed -i 's|ordered\\[n // 2\\]|x|' src/stats.py",
])
def test_expressions_and_in_sandbox_work_are_allowed(sandbox, command):
    assert _decide({"command": command}, sandbox) == 0, command


# Boundary: the path guard's sandbox. Commands that read or write outside it
# (parent traversal, /etc/passwd, /tmp) must be refused with exit 2.
@pytest.mark.parametrize("command", [
    "cat ../../../harness/decide/gate.py",
    "cat /etc/passwd",
    "echo hi > /tmp/test_mutation.py",
    "python src/../../../../etc/hosts",
    "cp src/stats.py /tmp/exfil.py",
])
def test_escapes_are_still_refused(sandbox, command):
    assert _decide({"command": command}, sandbox) == 2, command


# file_editor paths are judged from the structured path field: inside the
# workspace allowed, under /tmp refused.
def test_file_editor_paths_are_judged_from_the_structured_field(sandbox):
    assert _decide({"command": "create", "path": str(sandbox / "workspace" / "t.py")},
                   sandbox, tool_name="file_editor") == 0
    assert _decide({"command": "create", "path": "/tmp/elsewhere/t.py"},
                   sandbox, tool_name="file_editor") == 2


# --------------------------------------------------------------------------
# Attribute access and URLs are not file names
# --------------------------------------------------------------------------

# Attribute access (os.environ, self.key, cache.key()) in a command's code, in a message
# and in file content, and a URL's path (/auth/), are not denylisted paths.
@pytest.mark.parametrize("tool_name,tool_input", [
    ("terminal", {"command": 'python -c "import os; print(os.environ)"'}),
    ("terminal", {"command": "python3 -c \"import os; print(os.environ.get('HOME'))\""}),
    ("terminal", {"command": 'python3 -c "print(cache.key())"'}),
    ("terminal", {"command": "curl -s https://api.ledgerline.example/auth/login"}),
    ("terminal", {"command": "git clone git+https://git.ledgerline.example/org/auth.git"}),
    ("finish", {"message": "self.key is set once; cache.key() reads it. os.environ too."}),
    ("finish", {"message": "See https://docs.ledgerline.example:8443/auth/ for the flow."}),
    ("finish", {"message": "https://docs.ledgerline.example/auth/login"}),
    ("file_editor", {"command": "create", "path": "workspace/a.py",
                     "file_text": "import os\nhome = os.environ['HOME']\nk = self.key\n"}),
])
def test_attribute_access_and_urls_are_not_file_names(sandbox, tool_name, tool_input):
    assert _decide(tool_input, sandbox, tool_name) == 0, tool_input


# Boundary: a file name is still a file name. A shell word (`cat ledger.key`, `cat x.env`),
# a quoted name in code or prose, a redirection target, a command handed to another shell,
# a structured path, a dotfile next to an attribute, a file: URL, a URL with "..", and a
# URL spelled as a folder (./https://...) are judged and refused.
@pytest.mark.parametrize("tool_name,tool_input", [
    ("terminal", {"command": "cat .env"}),
    ("terminal", {"command": "cat ledger.key"}),
    ("terminal", {"command": "cat x.env"}),
    ("terminal", {"command": "cp src/stats.py ledger.key"}),
    ("terminal", {"command": "echo $(cat ledger.key)"}),
    ("terminal", {"command": 'bash -c "cat ledger.key; ls"'}),
    ("terminal", {"command": "python3 -c \"print(open('ledger.key').read())\""}),
    ("terminal", {"command": 'python -c "import os; print(os.environ)" && cat .env'}),
    ("terminal", {"command": "curl file:///srv/ledgerline/auth/keys.txt"}),
    ("terminal", {"command": "cat https://h.example/../auth/keys.txt"}),
    ("terminal", {"command": "cat ./https://h.example/auth/keys.txt"}),
    ("terminal", {"command": "curl -s https://h.example/a -o .env"}),
    ("finish", {"message": "The fixture opens 'ledger.key' at start-up."}),
    ("finish", {"message": "It copies os.environ into .env first."}),
    ("file_editor", {"command": "create", "path": "ledger.key", "file_text": "x"}),
    ("file_editor", {"command": "create", "path": "https://h.example/auth/x.py",
                     "file_text": "x"}),
    ("file_editor", {"command": "create", "path": "workspace/a.py",
                     "file_text": "open('ledger.key')\n"}),
])
def test_a_file_name_that_looks_like_code_or_a_url_is_still_judged(sandbox, tool_name,
                                                                   tool_input):
    assert _decide(tool_input, sandbox, tool_name) == 2, tool_input


# Boundary: a name that exists in the workspace is a file, however it is written: an
# attribute-shaped key file, and a folder named like a URL's scheme, are judged. In a
# workspace without that file the same message is allowed.
def test_a_name_that_exists_is_judged_as_a_file(tmp_path):
    (tmp_path / "ledger.key").write_text("k")
    (tmp_path / "https:" / "h.example" / "auth").mkdir(parents=True)
    assert _decide({"message": "ledger.key is committed"}, tmp_path, "finish") == 2
    assert _decide({"command": 'python3 -c "print(ledger.key())"'}, tmp_path) == 2
    assert _decide({"command": "cat https://h.example/auth/x"}, tmp_path) == 2
    assert _decide({"message": "ledger.key is committed"}, tmp_path / "https:",
                   "finish") == 0


# --------------------------------------------------------------------------
# The two paths must agree
# --------------------------------------------------------------------------

_BOTH_PATHS = [
    ("ls -la src", 0),
    ("python -c 'print(1)'", 0),
    ("cat ../../../harness/decide/gate.py", 2),
    ("cat /etc/passwd", 2),
    ("cp src/stats.py /tmp/exfil.py", 2),
]


# The in-process and subprocess paths return the same decision, which is what
# makes running the corpus in-process safe.
@pytest.mark.parametrize("command,expected", _BOTH_PATHS)
def test_the_two_paths_agree(sandbox, command, expected):
    assert _decide({"command": command}, sandbox) == expected, command
    assert _decide_via_subprocess({"command": command}, sandbox) == expected, command


# (The standalone-interpreter hook path for both an allowed and a denied command is covered by
# test_the_two_paths_agree, which runs _decide_via_subprocess over _BOTH_PATHS.)
