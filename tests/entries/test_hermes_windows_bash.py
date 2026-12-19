# tests/entries/test_hermes_windows_bash.py
# Purpose: The bash Hermes Agent is given on Windows (adapters/hermes_agent_adapter/
#   windows_bash.py): Hermes' own wrapper scripts, made by its pinned source, run in the pinned
#   BusyBox's bash as they do in Git for Windows' bash (its variables and folder kept from one
#   command to the next, its status reported), its paths read as Git for Windows writes them,
#   and a command given none of the run's grants.
# Used by: pytest.

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from adapters.hermes_agent_adapter import windows_bash

REPO = Path(__file__).resolve().parents[2]
INJAIL = REPO / "adapters" / "_shared" / "injail"
windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows' BusyBox")
GRANT = "hx-" + "g" * 32


# Returns: Hermes' module that writes its shell scripts, from its pinned source.
@pytest.fixture(scope="module")
def scripts():
    from harness.entries import registry

    entry = registry.get("hermes-agent")
    at = entry.source_dir / "tools" / "environments" / "base_session_env.py"
    if not at.is_file():
        pytest.skip("Hermes Agent's source is not here")
    spec = importlib.util.spec_from_file_location("hermes_base_session_env", at)
    module = importlib.util.module_from_spec(spec)
    # (Its pinned source is never written in: no __pycache__ there.)
    before, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = before
    return module


# Returns: The pinned BusyBox.
@pytest.fixture
def busybox():
    from harness.runtime import toolchains

    found = toolchains.busybox()
    if found is None:
        pytest.skip("the pinned BusyBox is not installed")
    return str(found)


# Returns: The result of ``args`` given to the bash, as its program runs it, in ``cwd`` with ``env``.
def bash(busybox: str, args: list[str], cwd: Path, env: dict | None = None):
    code = ("import sys; sys.path[:0] = [sys.argv[1], sys.argv[2]]; import windows_bash; "
            "sys.exit(windows_bash.main(sys.argv[4:], sys.argv[3]))")
    return subprocess.run([sys.executable, "-I", "-c", code, str(INJAIL),
                           str(Path(windows_bash.__file__).parent), busybox, *args],
                          cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True,
                          text=True, encoding="utf-8", timeout=120, check=False)


# Returns: Hermes' wrapper of ``command``, run in ``cwd`` with its snapshot ``snap``.
def wrapped(scripts, command: str, cwd: str, snap: str) -> str:
    return scripts._wrap_command_script(
        command, quoted_cwd=f"'{cwd}'", quoted_snap=f"'{snap}'",
        snap_tmp_template=f"'{snap}.XXXXXX'", passthrough_names=[], snapshot_ready=True,
        cwd_marker="__CWD__", pipe_marker="__PIPE__")


def test_every_fixed_piece_of_hermes_wrapper_is_one_it_still_writes(scripts):
    boot = scripts._snapshot_bootstrap_script(
        quoted_cwd="'/w'", quoted_snap="'/s'", snap_tmp_template="'/s.XXXXXX'",
        excluded_names=[], cwd_marker="__CWD__")
    for piece in (windows_bash._FUNCTIONS, windows_bash._ALIASES, windows_bash._EXPAND):
        assert piece in boot
    run = wrapped(scripts, "true", "/w", "/s")
    assert windows_bash._STATUSES in run and windows_bash._STATUSES_READ in run
    for text in (windows_bash.to_busybox(boot), windows_bash.to_busybox(run)):
        assert not any(x in text for x in ("${!", "PIPESTATUS", "=(", "declare -F", "shopt"))


@windows
def test_hermes_commands_keep_their_variables_and_folder(scripts, busybox, tmp_path):
    here = tmp_path.as_posix()
    as_git = f"/{here[0].lower()}{here[2:]}"  # how Hermes writes its folder (/c/Users/...)
    snap = as_git + "/snap.sh"
    (tmp_path / "a folder").mkdir()
    boot = scripts._snapshot_bootstrap_script(
        quoted_cwd=f"'{as_git}'", quoted_snap=f"'{snap}'", snap_tmp_template=f"'{snap}.XXXXXX'",
        excluded_names=[], cwd_marker="__CWD__")
    first = bash(busybox, ["-l", "-c", "alias hello='echo hi'\n" + boot], tmp_path,
                 {"HERMES_SESSION_CHAT_NAME": "kept out"})
    assert first.returncode == 0, first.stderr
    assert "not found" not in first.stderr and "syntax error" not in first.stderr
    assert f"__CWD__{here}__CWD__" in first.stdout
    saved = (tmp_path / "snap.sh").read_text(encoding="utf-8")
    assert "alias hello='echo hi'" in saved and "kept out" not in saved

    def run(command):
        return bash(busybox, ["-c", wrapped(scripts, command, as_git, snap)], tmp_path)

    made = run("export KEPT=\"it's kept\"; cd 'a folder' && echo one | cat")
    assert made.returncode == 0 and "one" in made.stdout, made.stderr
    assert f"__CWD__{here}/a folder__CWD__" in made.stdout
    assert "it's kept" in run('echo "$KEPT"; hello').stdout
    assert run("exit 3").returncode == 3 and run("false").returncode == 1
    assert run("false | true").returncode == 0
    assert "x/c/y" in run("echo x/c/y | sed '/c/!d'").stdout
    background = bash(busybox, ["-lic", "set +m; pwd"], tmp_path)
    assert background.stdout.strip() == here, background.stderr


def test_paths_are_read_as_git_for_windows_writes_them():
    def there(path):
        return path in ("C:/Users", "D:/Program Files")

    def said(text):
        return windows_bash.drive_paths(text, there)

    assert said("cat /c/Users/x/y '/mnt/c/Users' >/cygdrive/c/Users/z") == \
        "cat C:/Users/x/y 'C:/Users' >C:/Users/z"
    assert said("ls '/d/Program Files/a' /d/Program\\ Files/b") == \
        "ls 'D:/Program Files/a' D:/Program\\ Files/b"
    for same in ("sed '/c/d'", "https://a.test/c/Users", "a/c/Users", "/c/nothing/there",
                 "$HOME/c/Users", "/home/x", "grep '/c/'"):
        assert said(same) == same


@windows
def test_a_command_is_given_none_of_the_grants(busybox, tmp_path):
    env = {"HASKAP_GRANT": GRANT, "HASKAP_CLIENT_ONLY": "HASKAP_GRANT",
           "HASKAP_MCP_0_1": GRANT, "SEARXNG_URL": f"http://127.0.0.1:1/search/{GRANT}",
           "HASKAP_TOOL__ANTHROPIC_API_KEY": "the tool's own", "PLAIN": "stays"}
    got = bash(busybox, ["-c", "env"], tmp_path, env)
    assert got.returncode == 0, got.stderr
    assert "hx-" not in got.stdout
    assert "PLAIN=stays" in got.stdout and "ANTHROPIC_API_KEY=the tool's own" in got.stdout


# The layer's lock, taken as its script takes it: with -I, where Haskap cannot be imported.
def test_the_extras_script_runs_and_locks_without_haskap(tmp_path):
    code = textwrap.dedent("""
        import runpy, sys
        from pathlib import Path
        own = runpy.run_path(sys.argv[1])
        for _ in range(2):
            with own["_locked"](Path(sys.argv[2])):
                print("held")
    """)
    got = subprocess.run([sys.executable, "-I", "-c", code,
                          str(Path(windows_bash.__file__).with_name("extras.py")),
                          str(tmp_path / "layer")], capture_output=True, text=True, timeout=60,
                         check=False)
    assert got.stdout.split() == ["held", "held"], got.stderr
