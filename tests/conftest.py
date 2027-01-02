# tests/conftest.py
# Purpose: Suite-wide pytest setup: session isolation (read guard, scratch data and config
#   roots, no real credentials, loopback-only network), per-test resets of process-wide
#   state, and shared fixtures.
# Used by: pytest, which loads it for every test module under tests/ (scripts/run_tests.py
#   runs pytest).
# It also re-exports fixtures and hooks from tests/support (claude, copilot, kimi, glm_api, world,
#   ui, and the rootplugin hooks) so that every test module can use them.

from __future__ import annotations

import contextlib
import sys

import pytest

from harness.config import GateConfig, PipelineConfig
from harness.models import BuildResult, Diff, SuiteResults, Ticket
from tests.support.claude_fixture import (
    claude,  # noqa: F401 - Claude sign-in on the stand-in
)
from tests.support.copilot_fixture import (
    copilot,  # noqa: F401 - GitHub Copilot sign-in on the stand-in CLI
)
from tests.support.github_world import (  # noqa: F401 - fixtures shared by the GitHub tests
    ui,
    world,
)
from tests.support.glm_fixture import (
    glm_api,  # noqa: F401 - the GLM API on a loopback stand-in
)
from tests.support.kimi_fixture import kimi  # noqa: F401 - Kimi sign-in on stand-ins
from tests.support.rootplugin import (  # noqa: F401 - the run's root, its failing dirs, its browsers
    _browsers_end_with_their_module,
    _browsers_end_with_their_test,
    pytest_runtest_makereport,
    pytest_sessionfinish,
    pytest_terminal_summary,
)
from tests.support.rootplugin import pytest_configure as _root_configure

DI = "https://api.deepinfra.com/v1/openai"


# Configures the session before collection so that it runs on isolated state.
# Side effects: Starts the read guard (may re-execute pytest under it); creates the run's
#   root and scratch archive, home, cache, config, state and data directories and points the
#   environment at them; removes exported provider credentials and *_API_KEY variables;
#   makes git ignore global and system config and allow file:// only; registers the
#   real-home check plugin; keeps litellm on its local cost map; installs test speedups.
#   Unless HASKAP_LIVE_PROVIDER_TESTS=1: sets HASKAP_LOCAL_ONLY, allows only the npm
#   registry host, points the npm cache at the checkout's test cache, and installs the
#   socket guard that refuses non-loopback connections.
# Errors: Raises pytest.UsageError through _read_guard and _sandbox_required.
@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    import os
    import tempfile

    from harness.runtime import credentials, egress_guard

    # Before anything else: the person's data out of sight (tests/support/readguard.py).
    _read_guard(config)
    # Next: a root of the run's own, and $TMPDIR in it, before anything below
    # (or any test) makes a temporary directory (tests/support/testroot.py).
    _root_configure(config)
    # The person's own Haskap places, named before the environment below moves
    # every place elsewhere: this process may not change them, and the session
    # fails if anything (a child process included) did (tests/support/realhome.py).
    from tests.support import realhome

    realhome.protect()
    config.pluginmanager.register(_RealHomeCheck(), "haskap-real-home")
    # Which form of the in-jail helpers the session runs (HASKAP_HELPERS: python, native;
    # tests/support/helper_backend.py).
    from tests.support import helper_backend

    helper_backend.install()
    live = os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") == "1"
    for name in credentials.credential_names():
        if not live:
            os.environ.pop(name, None)
    for name in list(os.environ):
        if name.endswith("_API_KEY") and not live:
            os.environ.pop(name, None)
    from pathlib import Path

    # The suite's own run archive: a test never reads or writes the person's
    # (~/haskap-runs). Set, not defaulted: an exported value (a developer's
    # shell naming their real directories) must not reach the tests either.
    os.environ["HASKAP_ARCHIVE_ROOT"] = tempfile.mkdtemp(prefix="haskap-test-archive-")
    # Relative copy and project roots, and fetched caches, are never in the
    # person's home either (otherwise ~/haskap-copies and a cache appear there).
    os.environ["HASKAP_ROOTS_HOME"] = tempfile.mkdtemp(prefix="haskap-test-home-")
    os.environ["XDG_CACHE_HOME"] = tempfile.mkdtemp(prefix="haskap-test-cache-")
    # Settings and state too, for the whole session: a module-scoped fixture
    # runs before the per-test isolation below and must not read or write the
    # person's ~/.config/haskap or ~/.local/state/haskap either.
    os.environ["XDG_CONFIG_HOME"] = tempfile.mkdtemp(prefix="haskap-test-config-")
    os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="haskap-test-state-")
    # The person's own GitHub Copilot CLI folder (COPILOT_HOME, else ~/.copilot), whose
    # extensions a Copilot CLI run given its extensions copies in: an empty one of the suite's.
    os.environ["COPILOT_HOME"] = tempfile.mkdtemp(prefix="haskap-test-copilot-")
    # And the data root (projects, working copies, run records, tickets,
    # managed clones: harness.paths.data_dir), never the person's
    # ~/.local/share/haskap. The pinned toolchains installed there are found
    # where they are (read-only), named before the data root moves.
    from tests.support.claude_fixture import toolchains_root

    os.environ.setdefault("HASKAP_TOOLCHAINS", str(toolchains_root()))
    os.environ.pop("HASKAP_DATA_HOME", None)
    os.environ["XDG_DATA_HOME"] = tempfile.mkdtemp(prefix="haskap-test-data-")
    # The suite keeps the layout under XDG_* (harness.paths: HASKAP_LAYOUT=xdg,
    # an explicit choice), which the tests move per test; never the checkout's
    # own haskap-data. A child whose environment kept HASKAP_HOME but not the
    # layout lands in the run's own root too, never the person's.
    os.environ["HASKAP_LAYOUT"] = "xdg"
    os.environ["HASKAP_HOME"] = tempfile.mkdtemp(prefix="haskap-test-root-")
    # What is used from another device is offered from the start (each test sets it again:
    # _remote_access_being_tested): the catalog is read once in a process, and a file that reads it
    # while it is collected must not leave it without those parts for every test after it.
    os.environ["HASKAP_TRY_REMOTE_ACCESS"] = "1"
    # git without the developer's ~/.gitconfig or /etc/gitconfig (signing,
    # hooks, insteadOf rewrites, a default branch, credential helpers), as the
    # harness's own git runs (harness.runtime.host_git), and over file:// only:
    # every repository a test clones or pushes to is a local one, so a URL
    # that would reach a real host fails instead of being fetched.
    os.environ["GIT_CONFIG_GLOBAL"] = os.devnull
    os.environ["GIT_CONFIG_NOSYSTEM"] = "1"
    os.environ["GIT_ALLOW_PROTOCOL"] = "file"
    _sandbox_required()
    os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    # harness sets this itself (harness/__init__.py); here too, for every
    # test's child process.
    os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
    from tests.support import speedups

    speedups.install()
    if not live:
        from harness.runtime.isolation import npm_registry_host

        os.environ["HASKAP_LOCAL_ONLY"] = "1"
        # Every provider restriction (harness.providers.route_policy) is in
        # force, as shipped (tests.support.policy_lift lifts one for a module
        # that tests a restricted path on stand-ins).
        # The Node checks install packages through the harness's registry
        # cache, which fetches what it lacks from npm: the one named host. The
        # cache is the checkout's test cache, kept across runs (each tarball is
        # checked against the fixture's lockfile, and written whole), so only
        # a machine's first run needs the registry; later ones run offline.
        os.environ.setdefault("HASKAP_NETWORK_ALLOW", npm_registry_host())
        cache = Path(os.environ.get("HASKAP_TEST_CACHE") or Path(__file__).resolve().parents[1] / ".pytest_cache")
        os.environ["HASKAP_NPM_CACHE"] = str(cache / "haskap-npm")
        egress_guard.install_socket_guard()


# Notes the session, whose exit code is known once every plugin has had its say (pytest_unconfigure).
_SESSION = pytest.StashKey[pytest.Session]()


def pytest_sessionstart(session):
    session.config.stash[_SESSION] = session


# Has this process end by the session's exit code though a test's server still has threads (harness.platform.leaving).
def pytest_unconfigure(config):
    from harness.platform import leaving

    session = config.stash.get(_SESSION, None)
    if session is not None:
        leaving.ended(SystemExit(int(session.exitstatus)))


# Pytest plugin that fails the session when the person's own Haskap places
#   (tests/support/realhome.py) changed during the run, and reports what changed and which
#   processes may have changed them.
class _RealHomeCheck:
    # Records the changes to the real Haskap places and, if there are any, sets the exit
    #   status to failed and records an explanation that leaves this run's own processes
    #   out.
    @pytest.hookimpl(tryfirst=True)
    def pytest_sessionfinish(self, session):
        from tests.support import realhome

        changed = realhome.changes()
        session.config._haskap_real_home_changes = changed
        if changed:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            # When, and who else may have: this run's processes (a worker's
            # parent is scripts/run_tests.py) are left out.
            import os

            run = os.getppid() if os.environ.get("HASKAP_TEST_QUEUE") else os.getpid()
            session.config._haskap_real_home_why = realhome.explain(changed, exclude=run)

    # Prints the recorded changes, and their explanation, as a red section of the terminal
    #   summary.
    def pytest_terminal_summary(self, terminalreporter, config):
        changed = getattr(config, "_haskap_real_home_changes", [])
        if changed:
            terminalreporter.section("the person's own Haskap places changed during this run", red=True)
            for line in changed:
                terminalreporter.line(line, red=True)
            for line in getattr(config, "_haskap_real_home_why", []):
                terminalreporter.line(line)


# Makes the session run with the person's Haskap places, live instances' data and provider
#   sign-ins hidden (tests/support/readguard.py).
# Returns: Nothing. Returns at once for the live provider tests
#   (HASKAP_LIVE_PROVIDER_TESTS=1), which need the real sign-ins.
# Errors: Raises pytest.UsageError when the process says it runs inside the guard but
#   readguard finds problems, or when the guard cannot be used and
#   HASKAP_SANDBOX_TESTS=required.
# Side effects: When the guard is usable and this process was started as pytest, replaces
#   the process (os.execv) with the same pytest command run inside the guard. Otherwise
#   writes a warning to stderr.
def _read_guard(config) -> None:
    import os
    import sys
    from pathlib import Path

    from tests.support import readguard

    if os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") == "1":
        return
    root = str(Path(__file__).resolve().parents[1])
    if os.environ.get(readguard.ENV):
        problems = readguard.started_problems(root)
        if problems:
            raise pytest.UsageError("the person's data is not hidden from this session: "
                                    + "; ".join(problems[:5]))
        return
    argv = list(getattr(sys, "orig_argv", []))
    why = readguard.usable()
    if not why and any("pytest" in a for a in argv[1:3]):
        spec = readguard.host_plan(root, tmp=os.environ.get("HASKAP_TEST_TMP", ""))
        capture = config.pluginmanager.getplugin("capturemanager")
        if capture is not None:
            capture.stop_global_capturing()
        sys.stdout.flush()
        sys.stderr.flush()
        cmd = readguard.command([sys.executable, *argv[1:]], spec)
        os.execv(cmd[0], cmd)
    if os.environ.get("HASKAP_SANDBOX_TESTS", "") == "required":
        raise pytest.UsageError(f"the person's data cannot be hidden from the tests here ({why or 'not started as pytest'})")
    sys.stderr.write(f"warning: the person's data is not hidden from these tests ({why or 'not started as pytest'})\n")


# When HASKAP_SANDBOX_TESTS=required (the release check), stops the run unless the agents'
#   sandbox (bubblewrap) and Landlock ABI 6 are available, so no sandboxed test can skip
#   unnoticed.
# Errors: Raises pytest.UsageError that names what is missing.
def _sandbox_required() -> None:
    import os

    if os.environ.get("HASKAP_SANDBOX_TESTS", "") != "required":
        return
    from harness.runtime import confine, sandbox

    ok, why = sandbox.available()
    abi = confine.abi()
    missing = [m for m, bad in ((f"the sandbox ({why})", not ok),
                                (f"Landlock ABI 6 (this kernel has {abi})", abi < 6)) if bad]
    if missing:
        raise pytest.UsageError("HASKAP_SANDBOX_TESTS=required, but this computer lacks "
                                + " and ".join(missing)
                                + ": install bubblewrap and run on a kernel with Landlock ABI 6, "
                                "or unset HASKAP_SANDBOX_TESTS to let those tests skip")


# Autouse, module scope: restores the process environment after each module, so the dummy
#   configuration the stand-ins (tests.support.standin.isolate) set cannot leak into another
#   test file. Module scope because some modules start one stand-in for all their tests from
#   inside a test's fixtures.
@pytest.fixture(autouse=True, scope="module")
def _environment_restored():
    import os

    before = dict(os.environ)
    yield
    os.environ.clear()
    os.environ.update(before)


# Per test on Windows: tmp_path named t0, t1, ... rather than after the test (pytest's 30
#   characters). Windows' temp folder is a long path, and a Unix socket's path there may have
#   107 bytes at most, which a test's socket in its tmp_path would pass.
if sys.platform == "win32":
    @pytest.fixture
    def tmp_path(tmp_path_factory):
        return tmp_path_factory.mktemp("t")

    # A test's folder for a broker's sockets is made under /tmp or /var/tmp, short paths on
    #   Linux and macOS; Windows has neither (C:\tmp is not made), and its temporary folder is
    #   short enough for those sockets: tempfile.mkdtemp(dir="/tmp") is made there.
    import tempfile as _tempfile

    _mkdtemp = _tempfile.mkdtemp

    def _mkdtemp_windows(suffix=None, prefix=None, dir=None):
        if dir in ("/tmp", "/tmp/", "/var/tmp", "/var/tmp/"):
            dir = None
        return _mkdtemp(suffix, prefix, dir)

    _tempfile.mkdtemp = _mkdtemp_windows


# Autouse, per test: points XDG_STATE_HOME (publication records) and XDG_CONFIG_HOME (the
#   GitHub token) at fresh temporary directories, and the person's SSH settings (which Settings,
#   Machines offers computers from) at a file that is not there.
@pytest.fixture(autouse=True)
def _own_state_dir(tmp_path_factory, monkeypatch):
    from harness.machines import ssh_config

    config = tmp_path_factory.mktemp("config")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("state")))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.setattr(ssh_config, "file", lambda: config / "ssh" / "config")


# Autouse, per test: a sandbox starts as on a desktop, also where the tests were started in a text console or over SSH, whose
#   group of programs a sandbox leaves (harness.runtime.jail_scope; tests/runtime/test_jail_scope.py has that).
@pytest.fixture(autouse=True)
def _in_no_login(monkeypatch):
    from harness.runtime import own_group

    monkeypatch.setattr(own_group, "of_login", lambda: "")


# Autouse, per test: no browser's language has been seen yet, so one test's page in French does
#   not make the next test's messages French.
@pytest.fixture(autouse=True)
def _no_language_seen(monkeypatch):
    from harness.runtime import language

    monkeypatch.setattr(language, "_browser", "")
    monkeypatch.setattr(language, "_browser_any", "")


# Autouse, per test: gives harness.runtime.credentials fresh copies of its process-wide
#   stores, so credentials an in-process CLI run imported do not appear connected in the
#   next test.
# The Experiments (Crews, voice calls and custom entries: harness.experiments) are on in every test, as
# most tests of those features need; tests/installation/test_experiments.py and
# tests/custom_entries/test_custom_entries_off.py check them off.
@pytest.fixture(autouse=True)
def _experiments_on(monkeypatch, request):
    if request.node.get_closest_marker("experiments_off"):
        return
    from harness import experiments

    monkeypatch.setattr(experiments, "on", lambda: True)


# The agents of a text chat write one at a time in tests (groupchat.PARALLEL 1: each wave in the
# order named), so a test's scripted replies go to the agents as it lists them; a test of agents
# writing at once is marked agents_at_once.
@pytest.fixture(autouse=True)
def _agents_one_at_a_time(monkeypatch, request):
    if request.node.get_closest_marker("agents_at_once"):
        return
    from harness.haskap_agents import groupchat

    monkeypatch.setattr(groupchat, "PARALLEL", 1)


# Every agent acts on its own (its Acts on its own pill on: harness.haskap_agents.acting), for the
# tests of agents joining in by themselves; by default each asks the person first.
@pytest.fixture
def acting_on(monkeypatch):
    from harness.haskap_agents import acting

    monkeypatch.setattr(acting, "on", lambda aid: True)


@pytest.fixture(autouse=True)
def _own_credential_store(monkeypatch):
    from harness.runtime import credentials

    monkeypatch.setattr(credentials, "_SECRETS", dict(credentials._SECRETS))
    monkeypatch.setattr(credentials, "_EXPORTED", set(credentials._EXPORTED))
    monkeypatch.setattr(credentials, "_CREDENTIAL_NAMES", set(credentials._CREDENTIAL_NAMES))
    monkeypatch.setattr(credentials, "_SOURCES", dict(credentials._SOURCES))
    monkeypatch.setattr(credentials, "_GEN_OF", dict(credentials._GEN_OF))


# Autouse, per test: resets provider_keys._COMMAND_LINE, so a test that ran `harness run`
#   in-process does not make the next test judge connections by the shell's exported keys.
@pytest.fixture(autouse=True)
def _own_command_line_flag(monkeypatch):
    from harness.runtime import provider_keys

    monkeypatch.setattr(provider_keys, "_COMMAND_LINE", [False])


# Autouse, per test: a gateway container name of this test process's own, so no test inspects,
#   restarts, starts or stops the person's real gateway (remote_access.CONTAINER, "haskap-gateway").
@pytest.fixture(autouse=True)
def _own_gateway_container(monkeypatch):
    import os

    from harness.runtime import remote_access

    monkeypatch.setattr(remote_access, "CONTAINER", f"haskap-gateway-test-{os.getpid()}")


# Autouse, per test: another device may open Haskap (remote_access.TRY_ENV), so what is not ready for
#   people yet stays tested; the tests of its being off take this away again.
@pytest.fixture(autouse=True)
def _remote_access_being_tested(monkeypatch):
    from harness.runtime import remote_access

    monkeypatch.setenv(remote_access.TRY_ENV, "1")


# Autouse, per test: a fresh request ledger for this process (request_limit.STATE), so one
#   test's counted requests and held tokens never reach the next test's calls.
@pytest.fixture(autouse=True)
def _own_request_ledger(monkeypatch):
    from harness.subscription import request_limit

    monkeypatch.setattr(request_limit, "STATE", request_limit._State())


# Autouse, per test: closes and clears conversation._LIVE (the process’s live in-process
#   sessions), so a session a prior test left open never makes a later test’s close_idle()
#   reap it and fail an assertion like `close_idle() == []`. Some conversation tests already do
#   this clear by hand in their own fixtures; this makes every test order-independent.
# Autouse, per test: no Crews node (harness.crews.node.current) outlives the test, so the next
#   one's UI server starts its own, in its own configuration directory.
@pytest.fixture(autouse=True)
def _own_crews_node():
    import sys

    yield
    mod = sys.modules.get("harness.crews.node")
    if mod is not None:
        mod.stop_current()


@pytest.fixture(autouse=True)
def _own_live_sessions():
    from harness.haskap_agents import conversation

    def clear():
        for conv in list(conversation._LIVE.values()):
            # A stray session from a prior test must never fail this test’s teardown.
            with contextlib.suppress(Exception):
                conv.close()
        conversation._LIVE.clear()

    clear()
    yield
    clear()


# Autouse, per test: when harness.subscription.plan_role is loaded, gives it empty _gates
#   and _throttled maps, so one test's rate refusal or gate does not make a later test wait.
@pytest.fixture(autouse=True)
def _own_plan_gates(monkeypatch):
    import sys

    plan_role = sys.modules.get("harness.subscription.plan_role")
    if plan_role is not None:
        monkeypatch.setattr(plan_role, "_gates", {})
        monkeypatch.setattr(plan_role, "_throttled", {})


_CONTEXT_VARS: tuple[int, list] = (0, [])


# Returns: every ContextVar defined in a loaded harness module. The list is cached and
#   searched again only when the number of loaded modules changed.
def _harness_context_vars() -> list:
    import contextvars
    import sys

    global _CONTEXT_VARS
    if _CONTEXT_VARS[0] != len(sys.modules):
        found = []
        for name, mod in list(sys.modules.items()):
            if name == "harness" or name.startswith("harness."):
                found += [v for v in vars(mod).values()
                          if isinstance(v, contextvars.ContextVar) and v not in found]
        _CONTEXT_VARS = (len(sys.modules), found)
    return _CONTEXT_VARS[1]


# Autouse, per test: restores every harness ContextVar (checkpoint mode, run directory,
#   billing, delegation, research and others) to its value before the test, so an in-process
#   CLI run does not leave the next test inside that run.
@pytest.fixture(autouse=True)
def _own_run_context():
    before = [(v, v.get()) for v in _harness_context_vars()]
    yield
    for var, value in before:
        if var.get() is not value:
            var.set(value)


# Per test, for the tests of searching (`pytest.mark.usefixtures("web_search_on")`): Web search
#   turned on in Settings > Web search, as a person turns it on (it is off until then). Saved
#   now, and read as on from any settings file of the test that has no switch saved (a test's
#   world may move the configuration folder after this fixture ran); a saved switch is kept.
@pytest.fixture
def web_search_on(monkeypatch):
    from harness.runtime import search_settings

    assert search_settings.save({"enabled": True})["ok"]
    read = search_settings._read
    monkeypatch.setattr(search_settings, "_read", lambda: {"enabled": True, **read()})


# Autouse, per test: after the test's own fixtures are torn down, fails the test when a UI
#   it started and closed still has turns of Haskap, runs, publishers or marked processes
#   running (tests.support.ui_leaks.check stops what it finds).
@pytest.fixture(autouse=True)
def _ui_leak_guard():
    yield
    from tests.support import ui_leaks

    left = ui_leaks.check()
    if left:
        pytest.fail("a UI this test started left work running after it was closed "
                    "(stopped now): " + "; ".join(left), pytrace=False)


# Autouse, module scope: the same check at the module's end, for a UI that a module-scoped
#   fixture started and closed.
@pytest.fixture(autouse=True, scope="module")
def _ui_leak_guard_module():
    yield
    from tests.support import ui_leaks

    left = ui_leaks.check()
    if left:
        pytest.fail("a UI this module started left work running after it was closed "
                    "(stopped now): " + "; ".join(left), pytrace=False)


# Autouse, module scope: closes the conversations with Haskap's own agent that the module left
#   open in this process (harness.haskap_agents.conversation._LIVE: each holds its session and
#   its tool server's socket and accept thread), so a worker that runs many modules does not
#   keep every one of them to its end. Then no Codex app-server the module started may still run
#   (tests.support.procs.codex_runtimes): one that does is stopped and fails the module, so it
#   is said where it was left, never counted by a later module's check of what it started.
@pytest.fixture(autouse=True, scope="module")
def _live_conversations_closed():
    from tests.support import procs

    before = procs.codex_runtimes()
    yield
    import contextlib
    import sys
    import time

    from tests.support import testroot

    conversation = sys.modules.get("harness.haskap_agents.conversation")
    for conv in list(getattr(conversation, "_LIVE", {}).values()):
        with contextlib.suppress(Exception):
            conv.close()
    left = {pid: got for pid, got in procs.codex_runtimes().items()
            if before.get(pid, (None,))[0] != got[0]}
    if not left:
        return
    for pid, (start, _argv) in left.items():
        testroot.signal_verified(pid, start, testroot.KILL, group=True)
    # Each is killed through a pidfd; its sandbox's own process ends with its parent's death
    # signal, which the kernel delivers after the kill: waited for, as switchgate.kill_tree does.
    deadline = time.monotonic() + 10
    while (set(left) & set(procs.codex_runtimes())) and time.monotonic() < deadline:
        time.sleep(0.01)
    pytest.fail("a Codex runtime this module started still ran after it ended (stopped now): "
                + "; ".join(f"{pid} {' '.join(argv)[:300]}" for pid, (_s, argv) in left.items()),
                pytrace=False)


# Autouse, per test: sets a git author and committer identity, so commits do not depend on
#   the developer's git config.
@pytest.fixture(autouse=True)
def _git_identity(monkeypatch):
    for name in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(name, "haskap-test")
    for name in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(name, "test@haskap.invalid")


# Per test: a PipelineConfig on tmp_path with a small gate.
@pytest.fixture
def config(tmp_path) -> PipelineConfig:
    return PipelineConfig(
        repo_path=tmp_path,
        # Required: it lives in config/pipeline.yaml and nowhere else, so
        # nothing hands it out by default.
        test_command="pytest -q",
        gate=GateConfig(
            max_diff_files=5,
            max_diff_lines=100,
            denylist_paths=(".github/**", "**/auth/**", "**/*.pem"),
            required_checks=("tests", "secrets_scan"),
        ),
    )


# Per test: a well-formed ticket T-1 against tmp_path (the config fixture's repo_path). It
#   writes src/paginate.py first, because run_ticket validates the ticket before building
#   and a ticket that names a missing file is malformed.
@pytest.fixture
def ticket(tmp_path) -> Ticket:
    paginate = tmp_path / "src" / "paginate.py"
    paginate.parent.mkdir(parents=True, exist_ok=True)
    paginate.write_text("def page(n):\n    end = n - 1\n    return end\n", encoding="utf-8")
    return Ticket(
        id="T-1",
        problem="Fix the off-by-one in the paginator.",
        expected_files=("src/paginate.py",),
        definition_of_done="Paginator returns the final page; regression test added.",
    )


# Per test: a two-line Diff that changes src/paginate.py.
@pytest.fixture
def diff() -> Diff:
    return Diff(
        patch="--- a/src/paginate.py\n+++ b/src/paginate.py\n-    end = n - 1\n+    end = n\n",
        files=("src/paginate.py",),
        lines_changed=2,
    )


# Per test: a passing BuildResult from builder-a carrying the diff fixture.
@pytest.fixture
def build(diff) -> BuildResult:
    return BuildResult(
        builder_id="builder-a",
        approach_id="A1",
        branch="harness/run-1/7f3a9c",
        model="openai/gpt-5.6-terra",
        family="openai",
        diff=diff,
        test_results=SuiteResults(passed=True, command="pytest -q", summary="12 passed"),
        worktree_path="/tmp/worktrees/builder-a",
    )


# Per test: the real UI started on the stand-ins (tests/support/standin.py) in tmp_path,
#   yielded as the start_ui dict plus "tmp".
# Side effects: Records the stand-in environment variables so monkeypatch restores them. On
#   teardown shuts the HTTP server down, stops runs and the sign-in stand-in, waits for (or
#   kills) every process the UI started, and removes the switches directory.
@pytest.fixture
def journey(tmp_path, monkeypatch):
    import os
    import shutil

    from harness.github import client as gh_client
    from tests.support import standin

    for name in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "ANTHROPIC_API_KEY",
                 "OPENAI_API_KEY", "OPENHANDS_SUPPRESS_BANNER", "HASKAP_JOURNEY_BARE",
                 "HASKAP_JOURNEY_HOLD", "HASKAP_JOURNEY_DELEGATE", "HASKAP_JOURNEY_BLOCK", "HASKAP_JOURNEY_SPEC_HOLD",
                 "HASKAP_JOURNEY_SPEC_FAIL", "HASKAP_JOURNEY_AUTH_FAIL", "HASKAP_JOURNEY_PUBLISH_FAIL",
                 "HASKAP_DEMO_CAREFUL", "HASKAP_DEMO_LARGE", "HASKAP_DEMO_KIMI_EXHAUSTED",
                 "HASKAP_DEMO_KIMI_REFUSED", "HASKAP_JOURNEY_GOOD_KEY",
                 "HASKAP_PROVIDER_ENDPOINTS", "HASKAP_SCRIPTED_TOKENS"):
        monkeypatch.setenv(name, os.environ.get(name, ""))
    monkeypatch.setattr(gh_client, "urllib_transport", gh_client.urllib_transport)
    switches = standin.switches_dir("journey", tmp_path.name)
    started = standin.start_ui(tmp_path, switches)
    yield {**started, "tmp": tmp_path}
    started["httpd"].shutdown()
    started["httpd"].server_close()
    standin.stop_runs(started)
    standin.stop_signin(started)
    shutil.rmtree(switches, ignore_errors=True)


# Per test: saves a dummy Anthropic key and a Haskap’s profile in the test's
#   configuration, because a conversation does not open without a saved Haskap’s model
#   (harness.runtime.agent_profiles).
@pytest.fixture
def planner_ready():
    from harness.runtime import agent_profiles, provider_keys

    provider_keys.save("anthropic", "sk-ant-test-planner-key-000000000000")
    agent_profiles.save("spec", {"route": "anthropic", "model": "anthropic/claude-opus-5"}, [])
