# tests/installation/test_run_env.py
# Purpose: Checks the subprocess environment Haskap builds (run_env.subprocess_env):
#   the test command resolves however Haskap was launched, the tree under test is
#   importable, and credentials never reach a child.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Under `python -m harness.cli`, a shell=True command resolves through a PATH that
# need not contain the interpreter's own script folder, so the suite is run from a
# folder that is not the repository with an environment that carries nothing from
# this shell. Every subprocess spawn in harness/ and scripts/ is also checked, by
# reading the source, to pass an environment from subprocess_env or one built only
# from literals.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from harness.runtime import run_env
from harness.runtime.run_env import script_dirs, subprocess_env
from harness.runtime.testing import run_tests

ROOT = Path(__file__).resolve().parents[2]

# Nothing from the developer's shell. Not even PATH: this is the environment a
# subprocess gets when the harness was started by a service manager, a cron
# entry, or `python -m` from a directory nobody chose.
BARE_ENV: dict[str, str] = {}


# Provides, per test, a tiny project with one passing test, outside this
# repository.
@pytest.fixture
def foreign_project(tmp_path):
    (tmp_path / "test_thing.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )
    return tmp_path


# Checks that every script folder lies inside sys.prefix: a venv's bin/python is a
# symlink to the base interpreter, and following it would leave the venv. Skipped
# outside a venv.
def test_every_script_directory_belongs_to_the_running_environment():
    if sys.prefix == sys.base_prefix:
        pytest.skip("not running in a venv; the distinction does not exist here")
    prefix = Path(sys.prefix).resolve()
    for d in script_dirs():
        assert Path(d).exists(), d
        assert Path(d).resolve().is_relative_to(prefix), (
            f"{d} is outside the running environment ({prefix}); a symlink was "
            "followed out of the venv"
        )


# Checks that the interpreter's script folder comes first on PATH and the
# inherited entries follow.
def test_the_interpreter_script_dir_leads_the_path():
    env = subprocess_env({"PATH": "/usr/bin:/bin"})
    assert env["PATH"].split(os.pathsep)[0] == script_dirs()[0]
    # And the inherited entries survive: the suite needs git, make, node.
    assert env["PATH"].endswith("/usr/bin:/bin")


# Checks that applying subprocess_env twice gives the same PATH.
def test_it_is_idempotent():
    once = subprocess_env({"PATH": "/usr/bin"})
    assert subprocess_env(once)["PATH"] == once["PATH"]


# Checks that an empty environment gets a PATH of the script folders.
def test_a_bare_environment_still_gets_a_path():
    assert subprocess_env(BARE_ENV)["PATH"] == os.pathsep.join(script_dirs())


# Checks that `pytest -q` with shell=True resolves (no exit 127) and passes from a
# foreign folder with a bare environment.
def test_pytest_resolves_from_a_foreign_cwd_with_a_clean_environment(foreign_project):
    proc = subprocess.run(
        "pytest -q", shell=True, cwd=str(foreign_project),
        capture_output=True, text=True, env=subprocess_env(BARE_ENV), check=False,
    )
    assert proc.returncode != 127, (
        "the test command did not resolve: "
        + (proc.stdout + proc.stderr).strip().splitlines()[-1:][0]
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


# Checks the contrast: with a system-only PATH `pytest` is not found, so the test
# above is not passing by chance. Skipped where a system-wide pytest exists.
def test_without_the_fix_the_command_is_not_found(foreign_project):
    proc = subprocess.run(
        "pytest -q", shell=True, cwd=str(foreign_project),
        capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin"}, check=False,
    )
    if proc.returncode != 127:
        pytest.skip("a system-wide pytest exists; the contrast cannot be shown")
    assert "not found" in (proc.stdout + proc.stderr).lower()


# Checks the real entry point run_tests from "/" with a bare os.environ.
def test_run_tests_passes_from_a_foreign_cwd(foreign_project, monkeypatch):
    monkeypatch.chdir(Path(os.sep))          # cwd is not the repo
    # The test's own scratch Haskap folders stay named: the run's read scope looks them up.
    kept = {k: v for k, v in os.environ.items() if k.startswith(("HASKAP_", "XDG_"))}
    if sys.platform == "win32":     # where Windows is, and the person's folder: no Windows session lacks them
        kept.update({k: os.environ[k] for k in (*run_env.WINDOWS_SYSTEM_ENV, "USERPROFILE")
                     if k in os.environ})
    monkeypatch.setattr(os, "environ", {**BARE_ENV, **kept})
    results = run_tests(command="pytest -q", cwd=foreign_project, timeout=120)
    assert results.passed, results.summary


# Proves a provider key noted as a credential and exported in the shell does not
# reach the subprocess environment, whichever caller hardened first, and that
# nothing beyond PATH is added.
def test_provider_keys_do_not_reach_the_subprocess(monkeypatch):
    from harness.runtime.credentials import note_credential_names

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-should-not-be-here")
    note_credential_names(["ANTHROPIC_API_KEY"])
    env = subprocess_env()
    assert "ANTHROPIC_API_KEY" not in env, (
        "a credential reached the subprocess environment")
    # Still adds nothing of its own beyond PATH, which it is here to set.
    assert set(env) - set(os.environ) == set()


# Proves every GLM, Z.ai and Kimi key name is stripped, whether exported in the
# shell or passed in a base mapping.
def test_every_glm_and_kimi_key_name_is_stripped_however_it_got_there(monkeypatch):
    names = ("ZAI_API_KEY", "ZAI_CODING_API_KEY", "ZHIPUAI_API_KEY", "ZAI_AUTH_TOKEN",
             "ANTHROPIC_AUTH_TOKEN", "KIMI_API_KEY", "KIMI_CODE_API_KEY", "MOONSHOT_API_KEY")
    for n in names:
        monkeypatch.setenv(n, "secret-" + n)
    env = subprocess_env()
    assert [n for n in names if n in env] == []
    given = subprocess_env({n: "secret-" + n for n in names} | {"PATH": "/usr/bin"})
    assert [n for n in names if n in given] == []


# Proves a granted ANTHROPIC_AUTH_TOKEN reaches only that one subprocess
# environment: not os.environ, not the next call; an inherited token is still
# stripped, and the grant adds nothing else.
def test_a_granted_credential_reaches_only_the_process_it_was_granted_to(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    env = subprocess_env(grant={"ANTHROPIC_AUTH_TOKEN": "zai-key-for-one-process"})
    assert env["ANTHROPIC_AUTH_TOKEN"] == "zai-key-for-one-process"
    assert "ANTHROPIC_AUTH_TOKEN" not in os.environ
    assert "ANTHROPIC_AUTH_TOKEN" not in subprocess_env(), "a grant is not remembered"
    # A token that merely sits in the environment is still stripped; only the
    # grant's value is used, and it replaces whatever else was there.
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "inherited")
    assert "ANTHROPIC_AUTH_TOKEN" not in subprocess_env()
    assert subprocess_env(grant={"ANTHROPIC_AUTH_TOKEN": "granted"})["ANTHROPIC_AUTH_TOKEN"] \
        == "granted"
    # Nothing else comes with it.
    assert set(env) - set(subprocess_env()) == {"ANTHROPIC_AUTH_TOKEN"}


# Checks that a grant of a name that is not a known credential raises ValueError.
def test_a_grant_names_a_known_credential_or_is_refused():
    with pytest.raises(ValueError, match="not a known credential name"):
        subprocess_env(grant={"SOME_OTHER_VARIABLE": "x"})
    assert "SOME_OTHER_VARIABLE" not in subprocess_env()


# --------------------------------------------------------------------------
# The tree under test must be importable
# --------------------------------------------------------------------------

# Checks that the working folder is put first on PYTHONPATH as an absolute path, so
# it does not resolve against the child's own cwd.
def test_the_working_directory_is_on_pythonpath_and_absolute():
    env = subprocess_env(BARE_ENV, cwd="worktrees/example")
    assert Path(env["PYTHONPATH"].split(os.pathsep)[0]).is_absolute()


# Checks that no PYTHONPATH is set when no cwd is given.
def test_omitting_cwd_sets_no_pythonpath():
    assert "PYTHONPATH" not in subprocess_env(BARE_ENV)


# Checks that the working folder is prepended to an existing PYTHONPATH.
def test_an_existing_pythonpath_is_kept(tmp_path):
    env = subprocess_env({"PYTHONPATH": "/already/here"}, cwd=tmp_path)
    parts = env["PYTHONPATH"].split(os.pathsep)
    assert parts[0] == str(tmp_path.resolve())
    assert "/already/here" in parts


# Checks the contrast: a project whose conftest in tests/ imports its package fails
# with exit 4 without the root on PYTHONPATH (pytest's prepend mode adds tests/),
# and passes through run_tests with the scope supplied.
def test_without_the_cwd_on_pythonpath_that_project_fails(tmp_path):
    project = tmp_path / "copy"
    (project / "mypkg").mkdir(parents=True)
    (project / "mypkg" / "__init__.py").write_text("VALUE = 7\n", encoding="utf-8")
    (project / "tests").mkdir()
    (project / "tests" / "conftest.py").write_text("from mypkg import VALUE\n", encoding="utf-8")
    (project / "tests" / "test_it.py").write_text(
        "from mypkg import VALUE\n\ndef test_v():\n    assert VALUE == 7\n", encoding="utf-8"
    )
    proc = subprocess.run(
        "pytest -q", shell=True, cwd=str(project), capture_output=True, text=True,
        env=subprocess_env(BARE_ENV), check=False,   # note: no cwd= given
    )
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "mypkg" in proc.stdout + proc.stderr

    # And with the scope supplied, the same project passes.
    ok = run_tests(command="pytest -q", cwd=project, timeout=120)
    assert ok.passed, ok.summary


_NOT_PYTHON = {
    # Pure bash: `git init/config/add/commit` against a throwaway repo. It
    # holds no credential, imports nothing, and starts no interpreter that
    # could strip an environment. Its *caller*
    # (a test that seeds a scratch repository) is covered, which is where the
    # environment it receives is actually decided.
    "scripts/scratch_repo.sh",
    "dev/tools/scratch_repo.sh",
}


# Returns every Python file under harness/ and scripts/: the scripts bypass
# harness.cli.main and so get none of its hardening.
def _every_spawning_source():
    paths = sorted((ROOT / "harness").rglob("*.py"))
    paths += sorted((ROOT / "scripts").rglob("*.py"))
    paths += sorted((ROOT / "dev/tools").rglob("*.py"))
    return paths


# Checks that each _NOT_PYTHON exclusion exists, is not Python and starts no Python
# process, and that it is exactly the set of shell scripts under scripts/.
def test_the_only_uncovered_spawner_is_the_one_with_no_python_process():
    for name in _NOT_PYTHON:
        path = ROOT / name
        assert path.exists(), f"{name} is excluded but does not exist"
        assert path.suffix != ".py", f"{name} is Python; it cannot be excluded"
        assert "python" not in path.read_text(encoding="utf-8").lower(), (
            f"{name} starts a Python process, so it is no longer out of scope")

    shell_scripts = {p.relative_to(ROOT).as_posix()
                     for top in (ROOT / "scripts", ROOT / "dev/tools")
                     for p in top.rglob("*.sh")}
    assert shell_scripts == _NOT_PYTHON, (
        f"a shell script appeared that no one classified: "
        f"{shell_scripts ^ _NOT_PYTHON}")


# Proves every module that calls apply_saved_provider_keys also calls
# harden_environment (paired per module), so exported keys are taken out of
# os.environ; at least one loader (harness.cli) is found.
def test_anything_that_loads_credentials_also_hardens_them():
    import ast

    checked = 0
    for path in _every_spawning_source():
        src = path.read_text(encoding="utf-8")
        calls = {ast.unparse(c.func) for c in ast.walk(ast.parse(src))
                 if isinstance(c, ast.Call)}
        if not calls & {"apply_saved_provider_keys", "credentials.apply_saved_provider_keys"}:
            continue
        checked += 1
        assert calls & {"harden_environment", "credentials.harden_environment"}, (
            f"{path.relative_to(ROOT)} loads credentials into the private "
            "store but never takes them out of os.environ, so every "
            "subprocess it starts inherits them")
    assert checked >= 1, f"expected to find the credential loaders, saw {checked}"


# Returns True when an env= expression is a dict built only from literals, the
# module's own constant dicts and os.devnull, so nothing of os.environ reaches the
# spawn.
def _inherits_nothing(expr, tree) -> bool:
    import ast

    consts = {t.id: n.value for n in tree.body if isinstance(n, ast.Assign)
              for t in n.targets if isinstance(t, ast.Name)}

    # Returns True when an expression is a constant, os.devnull, a module constant
    # that is literal, or a dict of literals; `seen` stops reference cycles.
    def literal(e, seen=frozenset()) -> bool:
        if isinstance(e, ast.Constant) or ast.unparse(e) == "os.devnull":
            return True
        if isinstance(e, ast.Name) and e.id in consts and e.id not in seen:
            return literal(consts[e.id], seen | {e.id})
        if isinstance(e, ast.Dict):
            return all(k is None or literal(k, seen) for k in e.keys) and all(
                literal(v, seen) for v in e.values)
        return False

    return isinstance(expr, ast.Dict) and literal(expr)


# The functions that make an environment safe to hand a child: Haskap's own
# (strips every credential) and the confined one (an allowlist of names), which is
# what host_git._confined_env gives a git in a working copy; host_git._own_env is
# subprocess_env without GIT_* names, for a git with Haskap's own rights.
SANITIZERS = ("subprocess_env", "untrusted_environment", "_confined_env", "_own_env")

# Spawns reviewed one by one whose env= no syntactic rule can prove clean, by
# (file, enclosing function), each with why it inherits nothing it should not.
REVIEWED = {
    # timed() of a developer's benchmark of the sandbox helpers (run by hand, never by Haskap):
    # every helper it times is started with the fixed dict main() writes (PATH, LANG, TMPDIR and
    # the fake services' sockets), nothing of its own environment.
    ("harness/platform/shared/sandbox-helpers/bench.py", "timed"),
    # Haskap's workspace worker (standard library only, copied into a scratch folder and
    # started -I -S -B): it runs one command with the environment it was started with, which
    # harness.runtime.confined_driver.run built from subprocess_env(harness_tools=False), with
    # PATH set to the request's (a fixed system PATH by default).
    ("harness/haskap_agents/workspace_driver.py", "run"),
    # popen() starts Haskap's Windows launcher with the broker's own START_ENV (no token) plus
    # only Windows' system names (SystemRoot, windir, SystemDrive, LOCALAPPDATA, TEMP, TMP) and a
    # PATH of Haskap's interpreter folder and System32; the program's environment goes by handle.
    ("harness/platform/windows/windows_jail.py", "popen"),
    # main() of the Kimi relay (standard library only, copied into the folder its Windows sandbox
    # is given) starts the Kimi Code server as its child inside that sandbox, with the relay's
    # own environment: kimi_server._env's literal names, which the jail's plan gives it.
    ("harness/subscription/kimi_relay.py", "main"),
    # main() of Codex's tool bridge on Windows (standard library only, copied into Codex's home)
    # starts Codex's app server as its child inside the same sandbox, with the bridge's own
    # environment: codex_runtime._base_env's literal names, which the jail's plan gives it.
    ("harness/subscription/codex_mcp_http.py", "main"),
    # main() of the Windows check starts the launcher with only Windows' system names
    # (SystemRoot, windir, LOCALAPPDATA, TEMP, TMP) from the person's own shell.
    ("scripts/windows_check.py", "main"),
    # _kill_group() ends a timed-out extraction command's tree on Windows with taskkill, given
    # only SystemRoot (where Windows is; Windows' own tools need it). The module runs in a jail
    # from copies of its files, so it imports no subprocess_env.
    ("harness/extract/executor.py", "_kill_group"),
    # _controls() runs the Seatbelt probe children with a literal three-key env
    # (PATH/HOME/TMPDIR into its own temporary folder) plus FIXTURE_ENVIRONMENT;
    # nothing from os.environ is inherited.
    ("harness/platform/macos/macos_seatbelt.py", "_controls"),
    # _run_turn() starts the Seatbelt-jailed Claude CLI with the command and env
    # self._command() built (its own minimal policy env; no inherited credentials).
    ("harness/subscription/claude_runtime.py", "_run_turn"),
    # kimi_controls() receives the literal probe env from macos_seatbelt._controls
    # and passes it on unchanged; nothing from os.environ is inherited.
    ("harness/subscription/kimi_macos.py", "kimi_controls"),
    # _check() runs the verified CLI's --version with native_claude.environment(),
    # the same allowlist (USER, LOGNAME, LANG, LC_ALL, TMPDIR, fixed switches).
    ("harness/subscription/native_claude.py", "_check"),
    # chat_catalog() reads the pinned Codex CLI's bundled model list with the
    # caller's fixed allowlist env; nothing is inherited.
    ("harness/subscription/native_codex.py", "chat_catalog"),
    # environment() is an allowlist (USER, LOGNAME, LANG, LC_ALL, TMPDIR and fixed switches).
    ("harness/subscription/native_claude.py", "installed"),
    # run() is the saved machine's side of a remote entry run (standard library only, no
    # Haskap import there): it starts the jail with exactly the request's env, which home built
    # as a local launch's (harness.entries.broker: subprocess_env of the checked launch plus the
    # grant tokens); nothing of the machine's own environment is passed.
    ("harness/entries/remote_agent.py", "run"),
    # The same agent's container daemon there: a fixed PATH and, when its run has a limit, only
    # the user's bus variables (XDG_RUNTIME_DIR, DBUS_SESSION_BUS_ADDRESS) that systemd-run
    # needs to make its scope; nothing else of the machine's environment.
    ("harness/entries/remote_agent.py", "_start_daemon"),
    # The same agent's appliance pulls: `docker pull` with the machine user's own environment
    # (their proxy and Docker settings, which the machine's own daemon pulls through) plus
    # DOCKER_HOST. Haskap's own keys and sign-ins never reach a machine (only the run's grant
    # token, which this does not hold), so nothing of Haskap's is inherited.
    ("harness/entries/remote_agent.py", "_start_appliance"),
    # The Linux VM link's side here starts its transport (wsl.exe or the machine's ssh) with
    # its own environment, which is already the narrowed one its caller started it with
    # (vm_session._popen and local_vm: the backend's subprocess_env), never Haskap's whole one.
    ("harness/machines/vm_link.py", "client"),
    # Its side in the guest runs the session's command as sshd would, with the guest login's
    # own environment (the commands name what Haskap's side there needs: guest_env). It runs
    # inside the Linux VM, where none of Haskap's keys or sign-ins on this PC exist.
    ("harness/machines/vm_link.py", "serve"),
    # The Windows jail's terminal (standard library only, run as a program inside the jail):
    # it starts the jailed program on its console with the environment the jail itself was
    # given, which the launcher already built from subprocess_env; nothing else is there.
    ("harness/platform/windows/windows_terminal.py", "main"),
    # The extracted agents' executors (standard library only: harness.host.extracted stages
    # them into the entry's jail, where nothing of Haskap's run_env can be imported). They run
    # the agent's commands, Codex's code-mode host, its apply_patch and its hooks as the
    # upstream agent does, with the environment they were started with: in the jail, the
    # broker's launch environment (subprocess_env of the checked launch); outside it, the
    # fidelity checks' scratch runs against the scripted stand-ins.
    ("harness/extract/executor.py", "run"),
    ("harness/extract/code_mode.py", "__init__"),
    ("harness/extract/images.py", "prepare"),
    ("harness/extract/responses_agent.py", "start"),
    ("harness/extract/responses_agent.py", "run_hooks"),
    ("harness/extract/responses_agent.py", "_apply_patch"),
}


# Returns the innermost function of tree holding line `lineno`, or None at module level.
def _function_at(tree, lineno: int):
    import ast

    found = None
    for fn in ast.walk(tree):
        if (isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.lineno <= lineno <= fn.end_lineno
                and (found is None or fn.lineno >= found.lineno)):
            found = fn
    return found


# Returns True when the env= name is assigned, in the same function, from a sanitizer or
# from another name that is, and never straight from os.environ.
def _sanitized_name(expr, fn) -> bool:
    import ast

    if fn is None or not isinstance(expr, ast.Name):
        return False
    values: dict[str, list] = {}
    for node in ast.walk(fn):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    values.setdefault(target.id, []).append(node.value)

    def clean(name, seen=frozenset()) -> bool:
        for value in values.get(name, []):
            text = ast.unparse(value)
            if "os.environ" in text or "getenv" in text:
                continue
            if any(s in text for s in SANITIZERS):
                return True
            if any(isinstance(n, ast.Name) and n.id not in seen and n.id != name and clean(n.id, seen | {name})
                   for n in ast.walk(value)):
                return True
        return False

    return clean(expr.id)


# Returns True when env= is a dict literal that never reads os.environ (its values are
# the child's own paths and constants).
def _fixed_dict(expr) -> bool:
    import ast

    text = ast.unparse(expr)
    return isinstance(expr, ast.Dict) and "os.environ" not in text and "getenv" not in text


# Proves every subprocess call in harness/ and scripts/ passes env=, built by
# subprocess_env (or the confined allowlist) or only from fixed values, so no spawn
# inherits os.environ with its credentials; the few reviewed exceptions are named in
# REVIEWED with their reasons; at least 16 call sites are found.
def test_no_subprocess_anywhere_inherits_a_raw_environment():
    import ast

    SPAWNS = {"run", "Popen", "check_output", "check_call", "call"}
    seen = 0
    for path in _every_spawning_source():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        rel = path.relative_to(ROOT).as_posix()
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call)
                    and isinstance(call.func, ast.Attribute)
                    and call.func.attr in SPAWNS
                    and isinstance(call.func.value, ast.Name)
                    and call.func.value.id == "subprocess"):
                continue
            seen += 1
            fn = _function_at(tree, call.lineno)
            if (rel, fn.name if fn else "") in REVIEWED:
                continue
            kwargs = {k.arg: k.value for k in call.keywords}
            where = f"{rel} line {call.lineno}"
            assert "env" in kwargs, (
                f"{where}: spawns without env=, so it inherits os.environ "
                "whole -- credentials included")
            env = kwargs["env"]
            assert (any(s in ast.unparse(env) for s in SANITIZERS)
                    or _inherits_nothing(env, tree) or _fixed_dict(env)
                    or _sanitized_name(env, fn)), (
                f"{where}: passes an env that does not come from "
                "subprocess_env, which is what strips credentials")
    # A floor, not an exact count: the point is that the walk found the call
    # sites at all. A refactor that silently matched nothing would otherwise
    # pass this test while asserting nothing.
    assert seen >= 16, f"expected the walk to find the spawns, saw {seen}"


# Proves GITHUB_TOKEN is stripped in a process that never imported
# harness.github.auth.
def test_a_process_that_never_imported_the_github_code_still_strips_its_token():
    import subprocess as sp
    import sys

    code = ("import os, sys; os.environ['GITHUB_TOKEN'] = 'ghp_x'; "
            "from harness.runtime.run_env import subprocess_env; "
            "assert 'harness.github.auth' not in sys.modules; "
            "print('GITHUB_TOKEN' in subprocess_env())")
    out = sp.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                 cwd=str(Path(__file__).resolve().parents[2]))
    assert out.stdout.strip() == "False"


# Checks that with harness_tools=False the application's PATH drops Haskap's
# script folders, credentials are still stripped, and a suite still gets them.
def test_an_application_gets_the_machine_s_tools_not_the_harness_s(monkeypatch):
    from harness.runtime import credentials
    from harness.runtime.run_env import script_dirs, subprocess_env

    monkeypatch.setattr(credentials, "_CREDENTIAL_NAMES", {"ANTHROPIC_API_KEY"})
    base = {"PATH": os.pathsep.join([*script_dirs(), "/usr/bin", "/bin"]),
            "ANTHROPIC_API_KEY": "sk-ant-not-for-the-app-000000"}
    env = subprocess_env(base=base, harness_tools=False)
    assert env["PATH"].split(os.pathsep) == ["/usr/bin", "/bin"]
    assert "ANTHROPIC_API_KEY" not in env
    assert subprocess_env(base=base)["PATH"].split(os.pathsep)[0] in script_dirs(), \
        "a suite still gets ours"


# The UI's own spawn (UIState.popen, every child's default): without an env it gives
# subprocess_env (no credential this process holds), with one it gives exactly that.
def test_the_ui_s_spawn_never_hands_on_its_own_environment(tmp_path, monkeypatch):
    import json

    from harness.config import load_config
    from harness.ui import server

    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-not-for-a-child-000000")
    config = load_config(ROOT / "config/pipeline.yaml").model_copy(
        update={"runs_root": tmp_path / "runs"})
    state = server.UIState(config=config, config_path=ROOT / "config/pipeline.yaml",
                           tickets_root=tmp_path / "tickets")
    argv = [sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"]

    # Returns: The environment the child of argv saw, started by state.popen with kw.
    def seen(**kw) -> dict:
        p = state.popen(argv, stdout=subprocess.PIPE, text=True, **kw)
        out, _ = p.communicate(timeout=60)
        assert p.returncode == 0
        return json.loads(out)

    assert "ANTHROPIC_API_KEY" not in seen()
    given = {**subprocess_env(), "HASKAP_GIVEN_TO_THIS_CHILD": "yes"}
    # Python itself may add LC_CTYPE (its C locale coercion); nothing else is added.
    got = seen(env=given)
    assert {k: got[k] for k in given} == given and set(got) - set(given) <= {"LC_CTYPE"}


# On Windows the variables naming where Windows is are kept, from an explicit base too: without
# SYSTEMROOT a child cannot load Winsock (WSAEPROVIDERFAILUREINIT, failed name lookups).
def test_windows_keeps_where_windows_is(monkeypatch):
    monkeypatch.setattr(run_env.sys, "platform", "win32")
    monkeypatch.setenv("SYSTEMROOT", r"C:\Windows")
    monkeypatch.setenv("WINDIR", r"C:\Windows")
    env = run_env.subprocess_env({"PATH": r"C:\bin"}, harness_tools=False)
    assert env["SYSTEMROOT"] == r"C:\Windows" and env["WINDIR"] == r"C:\Windows"
    # One the caller gave, in any case, stays as given.
    env = run_env.subprocess_env({"PATH": r"C:\bin", "SystemRoot": r"D:\Win"})
    assert env["SystemRoot"] == r"D:\Win" and "SYSTEMROOT" not in env
