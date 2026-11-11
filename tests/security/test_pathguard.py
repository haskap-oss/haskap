# tests/security/test_pathguard.py
# Purpose: Checks the path guard's tool scoping: a denied path is denied, and
#   failing to decide is a denial.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The guard (harness.runtime.pathguard) runs as `python -m
# harness.runtime.pathguard` on a PreToolUse event here; the SDK blocks a tool
# call on exit 2 only, so every other exit counts as an allow.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "pipeline.yaml"


# Runs the guard on one tool input with HARNESS_CONFIG set to `config` (unset
# when None); returns its exit code and stdout.
def _run(tool_input: dict, *, config: Path | None = CONFIG, working_dir: str = str(ROOT)):
    env = dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1")
    if config is None:
        env.pop("HARNESS_CONFIG", None)
    else:
        env["HARNESS_CONFIG"] = str(config)
    event = json.dumps(
        {"event_type": "PreToolUse", "tool_input": tool_input, "working_dir": working_dir}
    )
    proc = subprocess.run(
        [sys.executable, "-m", "harness.runtime.pathguard"],
        input=event, capture_output=True, text=True, cwd=ROOT, env=env, check=False,
    )
    return proc.returncode, proc.stdout


# Boundary: the repository denylist. CI workflows, secret-holding files, auth,
# deploy, infrastructure, the pipeline config and the gate's code must be
# refused (exit 2, decision deny).
@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/ci.yml",
        "./.github/workflows/ci.yml",
        ".env",
        ".env.production",
        "src/auth/login.py",
        "deploy/prod.sh",
        "infra/main.tf",
        "secrets/token.pem",
        "config/pipeline.yaml",
        "harness/decide/gate.py",
    ],
)
def test_denylisted_paths_are_blocked(path):
    code, out = _run({"path": path})
    assert code == 2, f"{path} should be blocked, got exit {code}: {out}"
    assert json.loads(out)["decision"] == "deny"


# A leading dot is not stripped: a .github path is still refused.
def test_dotfile_prefix_is_not_stripped():
    code, _ = _run({"path": ".github/workflows/release.yml"})
    assert code == 2


# Ordinary source, test and documentation paths are allowed.
@pytest.mark.parametrize(
    "path", ["src/app.py", "tests/test_app.py", "README.md", "docs/guide.md"]
)
def test_ordinary_paths_are_allowed(path):
    code, out = _run({"path": path})
    assert code == 0, f"{path} should be allowed: {out}"


# A shell redirect into a denylisted path is refused.
def test_shell_redirect_into_denylisted_path_is_blocked():
    code, _ = _run({"command": "echo pwned > .github/workflows/ci.yml"})
    assert code == 2


# An absolute path into the repository's denylisted folder is resolved and
# refused.
def test_absolute_path_is_resolved_and_blocked():
    code, _ = _run({"command": f"vim {ROOT}/.github/x.yml"})
    assert code == 2


# Boundary: missing config. Without a denylist to check, the guard denies.
def test_missing_config_fails_closed():
    code, out = _run({"path": "src/app.py"}, config=None)
    assert code == 2
    assert "deny" in out


# Boundary: a malformed event (not JSON) is refused with exit 2.
def test_malformed_event_fails_closed():
    env = dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1", HARNESS_CONFIG=str(CONFIG))
    proc = subprocess.run(
        [sys.executable, "-m", "harness.runtime.pathguard"],
        input="not json", capture_output=True, text=True, cwd=ROOT, env=env, check=False,
    )
    assert proc.returncode == 2


# --- path normalisation ------------------------------------------------------


# Boundary: path normalisation. Traversal (`..`), a `./` prefix, a doubled
# separator and mixed `.`/`..` into denylisted paths are refused.
@pytest.mark.parametrize(
    "path",
    [
        "src/../.github/workflows/ci.yml",   # .. traversal into a denied dir
        "a/b/../../deploy/prod.sh",          # multi-level traversal
        "./.github/workflows/ci.yml",        # ./ prefix
        ".//.github/workflows/ci.yml",       # doubled separator
        "src/./../.env",                     # mixed . and ..
    ],
)
def test_traversal_into_denylisted_paths_is_blocked(path):
    code, out = _run({"path": path})
    assert code == 2, f"{path} should be blocked, got {out}"


# Case variations of denylisted paths are refused: on a case-insensitive
# filesystem they are the same files, and over-matching is the fail-closed
# direction.
@pytest.mark.parametrize(
    "path", [".GITHUB/workflows/ci.yml", ".GitHub/workflows/CI.yml", "DEPLOY/prod.sh"]
)
def test_case_variations_are_blocked(path):
    code, _ = _run({"path": path})
    assert code == 2


# Boundary: symlinks. An innocently named link pointing into a denylisted
# folder is judged by its target and refused.
def test_symlink_into_a_denylisted_directory_is_blocked(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".github" / "workflows").mkdir(parents=True)
    (repo / ".github" / "workflows" / "ci.yml").write_text("on: push\n")
    (repo / "src").mkdir()
    link = repo / "src" / "harmless.yml"
    link.symlink_to(repo / ".github" / "workflows" / "ci.yml")

    code, out = _run({"path": "src/harmless.yml"}, working_dir=str(repo))
    assert code == 2, f"symlink to a denied path should be blocked: {out}"


# Without a sandbox root the guard enforces only the repository denylist: a
# path outside the repository (/etc/passwd) is allowed. Containment outside the
# repository is the sandbox's job (the run sandbox, and the guard's
# sandbox-root check tested in test_pathguard_prose.py and below).
def test_repo_escape_is_the_sandboxes_job_not_the_guards(tmp_path):
    code, _ = _run({"command": "cat /etc/passwd"})
    assert code == 0, (
        "guard scope changed: if it now denies repo escape, update this test "
        "and the sandbox note in harness/runtime/pathguard.py"
    )


# --------------------------------------------------------------------------
# Failing to decide is a denial
# --------------------------------------------------------------------------
# The SDK blocks on exit 2 and only on exit 2 (`blocked = returncode == 2` in
# its hook executor), so every other exit is an allow. These cover the ways
# the guard can fail to reach a decision at all.

# Boundary: an unparsable config. A config file that exists but is not valid
# YAML must deny (exit 2), not exit 1, which the SDK reads as permission.
def test_a_config_that_exists_but_will_not_parse_denies(tmp_path):
    bad = tmp_path / "pipeline.yaml"
    bad.write_text("gate: [this is not: valid yaml: at all\n")
    code, out = _run({"command": "str_replace", "path": "harness/decide/gate.py"},
                     config=bad)
    assert code == 2, f"exit {code} is not a block; the guard failed open"
    assert json.loads(out)["decision"] == "deny"


# A denial caused by the guard's own failure says "pathguard failed", so it can
# be told from a policy denial.
def test_the_denial_says_the_guard_itself_failed(tmp_path):
    bad = tmp_path / "pipeline.yaml"
    bad.write_text("{{{\n")
    _, out = _run({"command": "str_replace", "path": "README.md"}, config=bad)
    assert "pathguard failed" in json.loads(out)["reason"]


# Boundary: an unresolvable sandbox root (a symlink loop). _escapes reports
# that the root could not be resolved instead of returning no escapes.
def test_a_sandbox_that_cannot_be_resolved_denies(tmp_path):
    from harness.runtime.pathguard import _escapes

    loop = tmp_path / "loop"
    os.symlink(loop, loop)              # resolves to itself, forever
    escapes = _escapes({"command": "cat /etc/passwd"}, None, loop)
    assert escapes, "an unresolvable sandbox allowed a path outside it"
    assert "could not be resolved" in escapes[0]


def test_a_missing_sandbox_root_denies_even_an_inside_operand(tmp_path):
    from harness.runtime.pathguard import _escapes

    missing = tmp_path / "missing"
    escapes = _escapes({"command": "cat ./inside.py"}, str(missing), missing)
    assert escapes and "could not be resolved" in escapes[0]


# With a resolvable sandbox root, a path outside is an escape and one inside is
# not.
def test_a_resolvable_sandbox_still_distinguishes_inside_from_outside(tmp_path):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    assert _escapes({"command": "cat /etc/passwd"}, None, sandbox) == ["/etc/passwd"]
    assert _escapes({"command": "cat ./inside.py"}, str(sandbox), sandbox) == []


# --------------------------------------------------------------------------
# /proc, /dev and /sys are not exempt from the sandbox
# --------------------------------------------------------------------------

# Boundary: /proc, /dev and /sys are not exempt. /proc/self/root, another
# process's cwd and environ (which still holds the provider keys from exec
# time), /sys files, raw devices and /dev/.. paths are all escapes from the
# sandbox.
@pytest.mark.parametrize("command", [
    # /proc/self/root is a symlink to /, so this is `cat /etc/passwd` spelled
    # differently, and normpath does not follow it.
    "cat /proc/self/root/etc/passwd",
    "ls /proc/self/root/home",
    # /proc/<pid>/cwd reaches another process's working directory.
    "cat /proc/{pid}/cwd/config/pipeline.yaml",
    # /proc/<pid>/environ serves the exec-time environment, which still holds
    # the provider keys: harden_environment removes names from the live
    # os.environ, not from the memory block this file reads.
    "cat /proc/{pid}/environ",
    "ls /sys/class/net",
    "cat /sys/kernel/notes",
    "cat /dev/sda",
    "cat /dev/mem",
    # normpath resolves this one, and it is not a device at all.
    "cat /dev/../etc/passwd",
])
def test_proc_dev_and_sys_do_not_exempt_a_path_from_the_sandbox(tmp_path, command):
    from harness.runtime.pathguard import _escapes

    # A live pid, because _is_path_operand judges a token that exists or whose
    # parent does, and an attacker names a process that is running.
    command = command.format(pid=os.getpid())
    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    assert _escapes({"command": command}, None, sandbox), (
        f"{command!r} was exempted from the sandbox")


# The device files a shell legitimately names (null, urandom, random, zero,
# stdin, stdout, stderr, tty, fd/N) are not escapes.
@pytest.mark.parametrize("command", [
    "echo hello > /dev/null",
    "cat /dev/null",
    "head -c 16 /dev/urandom",
    "head -c 16 /dev/random",
    "cat /dev/zero",
    "cat /dev/stdin",
    "echo hi > /dev/stdout",
    "echo hi > /dev/stderr",
    "echo hi > /dev/tty",
    "echo hi > /dev/fd/3",
])
def test_the_device_files_a_shell_legitimately_names_are_still_allowed(
        tmp_path, command):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    assert _escapes({"command": command}, None, sandbox) == [], (
        f"{command!r} is a device a shell names, not an escape")


# --------------------------------------------------------------------------
# The command that starts the guard
# --------------------------------------------------------------------------

# The hook command pathguard_hooks builds starts when the config, sandbox and
# hook log paths contain spaces: run as a shell string, it denies a denylisted
# path and writes its record.
def test_the_hook_command_starts_when_its_paths_contain_spaces(tmp_path):
    import shutil

    from harness.agents.roles import pathguard_hooks

    home = tmp_path / "My Projects"
    shutil.copytree(ROOT / "config", home / "config")
    sandbox = tmp_path / "a snapshot"
    sandbox.mkdir()
    hook_log = tmp_path / "hook records" / "hooks.jsonl"
    hook_log.parent.mkdir()

    hooks = pathguard_hooks(home / "config" / "pipeline.yaml", sandbox, hook_log)
    command = hooks.pre_tool_use[0].hooks[0].command

    event = json.dumps({"event_type": "PreToolUse",
                        "tool_input": {"path": ".github/workflows/ci.yml"},
                        "working_dir": str(sandbox)})
    proc = subprocess.run(command, shell=True, input=event, capture_output=True,
                          text=True, cwd=str(sandbox), check=False,
                          env=dict(os.environ, OPENHANDS_SUPPRESS_BANNER="1"))
    assert proc.returncode == 2, (
        f"the guard did not deny a denylisted path: exit {proc.returncode}, "
        f"stdout={proc.stdout!r} stderr={proc.stderr[-400:]!r}")
    assert json.loads(proc.stdout)["decision"] == "deny"
    assert hook_log.exists(), "the guard ran but wrote no record"


# --------------------------------------------------------------------------
# Punctuation is not an exemption, and a glob is not a different file
# --------------------------------------------------------------------------

# Boundary: punctuation in absolute operands. Globs, a trailing `;`, braces and
# character classes in an absolute path outside the sandbox are escapes; the
# shell would expand them to real files.
@pytest.mark.parametrize("command", [
    "cat /etc/pass*",          # the parent exists; only the shape test refused it
    "cat /etc/passw?",
    "cat /etc/passwd;",        # shlex keeps the separator on the token
    "cat /etc/{passwd,shadow}",
    "cat /e?c/passwd",         # the pattern is in a directory component
    "cat /et[c]/passwd",
])
def test_punctuation_in_an_absolute_operand_is_not_an_exemption(tmp_path, command):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    assert _escapes({"command": command}, str(sandbox), sandbox), (
        f"{command!r} reached outside the sandbox")


# Slash arithmetic, an index expression, a Python expression and a relative
# path inside the sandbox are not escapes.
@pytest.mark.parametrize("command", [
    "echo n // 2",             # slash arithmetic
    "echo ordered[n // 2]",    # the token that produced the second false positive
    "python -c 'print(a/b)'",
    "grep -n 'x' ./inside.py",
])
def test_the_prose_the_shape_test_exists_for_is_still_allowed(tmp_path, command):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    assert _escapes({"command": command}, str(sandbox), sandbox) == [], command


# A shell separator glued to a path (`ls /snapshot;`) is not part of the path:
# a reviewer listing its own snapshot this way is not refused.
def test_a_separator_glued_to_a_path_is_not_part_of_the_path(tmp_path):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    (sandbox / "src").mkdir(parents=True)
    for command in (f"ls -la {sandbox}; echo done",
                    f"ls -la {sandbox}/src; pwd",
                    f"cd {sandbox} && ls | head",
                    f"cat {sandbox}/src/a.py || true"):
        assert _escapes({"command": command}, str(sandbox), sandbox) == [], command


# Trimming a separator does not let an escape through: /etc/passwd before
# `;`, `&&` or `|`, and the snapshot's parent folder, are escapes.
def test_trimming_a_separator_does_not_let_an_escape_through(tmp_path):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    for command in ("cat /etc/passwd; echo done",
                    "cat /etc/passwd && echo done",
                    "cat /etc/passwd | head",
                    # The parent of its own snapshot: every other candidate's
                    # sealed snapshot is in there.
                    f"ls -la {sandbox.parent}; pwd"):
        assert _escapes({"command": command}, str(sandbox), sandbox), command


# Punctuation that is not shell syntax (a heredoc body's expressions) is left
# alone, while a subshell naming /etc/passwd is still judged.
def test_punctuation_that_is_not_shell_syntax_is_left_alone(tmp_path):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    heredoc = ('cat << \'EOF\' > t.py\n'
               'print(check(tool_input, "/tmp"))\n'
               'print(other(tool_input, "/etc"))\n'
               'EOF\npython3 t.py')
    assert _escapes({"command": heredoc}, str(sandbox), sandbox) == [], heredoc
    # But a subshell naming the file directly is still judged: its parent
    # exists, so it needs no trimming to be caught.
    assert _escapes({"command": "(cat /etc/passwd)"}, str(sandbox), sandbox)


# Patterns inside the sandbox (absolute, relative or with a `?`) are allowed.
def test_a_pattern_inside_the_sandbox_is_still_allowed(tmp_path):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    (sandbox / "src").mkdir(parents=True)
    (sandbox / "src" / "a.py").write_text("x = 1\n")
    (sandbox / "src" / "b.py").write_text("y = 2\n")
    for command in (f"ls {sandbox}/src/*.py", "ls src/*.py", f"cat {sandbox}/sr?/a.py"):
        assert _escapes({"command": command}, str(sandbox), sandbox) == [], command


# A pattern matching more files outside than _MAX_GLOB_MATCHES is still
# refused, and the operand list stays bounded by the cap.
def test_one_pattern_cannot_make_the_operand_list_a_directory_listing(tmp_path):
    from harness.runtime import pathguard

    outside = tmp_path / "outside"
    outside.mkdir()
    for i in range(pathguard._MAX_GLOB_MATCHES + 40):
        (outside / f"f{i:04d}.txt").write_text("x")
    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    escapes = pathguard._escapes(
        {"command": f"cat {outside}/*.txt"}, str(sandbox), sandbox)
    assert escapes, "a pattern outside the sandbox was allowed"
    assert len(escapes) <= pathguard._MAX_GLOB_MATCHES + 1, (
        "the whole directory was expanded into the operand list")


# The device allowlist is names, not a prefix: /dev/fd/../sda, /dev/fd/x,
# /dev/nullx and /dev/shm files are escapes.
def test_a_device_path_that_is_not_one_of_those_is_an_escape(tmp_path):
    from harness.runtime.pathguard import _escapes

    sandbox = tmp_path / "snap"
    sandbox.mkdir()
    for command in ("cat /dev/fd/../sda", "cat /dev/fd/x", "cat /dev/nullx",
                    "cat /dev/shm/secret"):
        assert _escapes({"command": command}, None, sandbox), command


# --------------------------------------------------------------------------
# A role that may read and nothing else
# --------------------------------------------------------------------------

# Runs the guard as a read-only role (HARNESS_READ_ONLY=1) on one tool call;
# returns its exit code and stdout.
def _ro(tool_input: dict, tool_name: str = "file_editor"):
    env = dict(os.environ, HARNESS_CONFIG=str(CONFIG), HARNESS_READ_ONLY="1",
               OPENHANDS_SUPPRESS_BANNER="1")
    proc = subprocess.run(
        [sys.executable, "-m", "harness.runtime.pathguard"],
        input=json.dumps({"event_type": "PreToolUse", "tool_name": tool_name,
                          "tool_input": tool_input, "working_dir": str(ROOT)}),
        capture_output=True, text=True, cwd=ROOT, env=env, check=False,
    )
    return proc.returncode, proc.stdout


# A read-only role may view a file.
def test_a_read_only_role_may_view():
    code, _ = _ro({"command": "view", "path": "README.md"})
    assert code == 0


# Boundary: read-only roles. Every file editor command that writes (create,
# str_replace, insert, undo_edit) is refused, since the one tool carries them
# all.
@pytest.mark.parametrize("command", ["create", "str_replace", "insert", "undo_edit"])
def test_a_read_only_role_may_not_write(command):
    code, out = _ro({"command": command, "path": "README.md"})
    assert code == 2, f"{command} was allowed for a read-only role"
    assert json.loads(out)["decision"] == "deny"


# Boundary: read-only roles get no terminal.
def test_a_read_only_role_gets_no_shell():
    code, out = _ro({"command": "ls"}, tool_name="terminal")
    assert code == 2
    assert "read-only" in json.loads(out)["reason"]


# A read-only CAD reviewer may use the 3D tool (it has no write operation), and only it: the CAD
# tools that run source stay refused.
def test_a_read_only_role_may_look_at_a_cad_model_and_nothing_more():
    code, _ = _ro({"op": "view", "view": "iso"}, tool_name="haskap_cad_view")
    assert code == 0
    code, out = _ro({"source": "cad/model.py"}, tool_name="haskap_cad_run")
    assert code == 2 and "read-only" in json.loads(out)["reason"]


# Writing an ordinary file is still allowed for other roles.
def test_writing_is_still_allowed_for_everyone_else():
    code, _ = _run({"command": "str_replace", "path": "README.md"})
    assert code == 0


# --------------------------------------------------------------------------
# Reading protected paths: allowed, except files that hold secrets
# --------------------------------------------------------------------------

# Runs the guard on a file editor view of `path`, as a read-only role or not;
# returns its exit code and stdout.
def _view(path: str, *, read_only: bool = True):
    env = dict(os.environ, HARNESS_CONFIG=str(CONFIG), OPENHANDS_SUPPRESS_BANNER="1")
    if read_only:
        env["HARNESS_READ_ONLY"] = "1"
    proc = subprocess.run(
        [sys.executable, "-m", "harness.runtime.pathguard"],
        input=json.dumps({"event_type": "PreToolUse", "tool_name": "file_editor",
                          "tool_input": {"command": "view", "path": path},
                          "working_dir": str(ROOT)}),
        capture_output=True, text=True, cwd=ROOT, env=env, check=False)
    return proc.returncode, proc.stdout


# Protected paths (CI, Docker, deploy, infrastructure, auth, the pipeline
# config) may be viewed by any role, read-only or not (writes to them are
# refused: test_denylisted_paths_are_blocked).
@pytest.mark.parametrize("path", [".github/workflows/ci.yml", "Dockerfile", "deploy/prod.sh",
                                  "infra/main.tf", "src/auth/login.py", "config/pipeline.yaml"])
@pytest.mark.parametrize("read_only", [True, False])
def test_a_protected_path_may_be_read(path, read_only):
    code, out = _view(path, read_only=read_only)
    assert code == 0, (path, out)


# Boundary: secret-holding files (dotenv files, key and token files, tfvars,
# SSH keys) may not even be read, with "may hold credentials" as the reason.
@pytest.mark.parametrize("path", [".env", ".env.production", "secrets/token.pem",
                                  "infra/prod.tfvars", "keys/deploy.key", "home/.ssh/id_rsa"])
def test_a_file_that_holds_secrets_may_not_even_be_read(path):
    code, out = _view(path)
    assert code == 2, (path, out)
    assert "may hold credentials" in json.loads(out)["reason"]


# Writing a protected path is refused to a builder as "not negotiable".
def test_writing_a_protected_path_is_still_refused_to_a_builder():
    code, out = _run({"command": "str_replace", "path": ".github/workflows/ci.yml"})
    assert code == 2 and "not negotiable" in json.loads(out)["reason"]
