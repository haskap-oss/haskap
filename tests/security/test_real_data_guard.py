# tests/security/test_real_data_guard.py
# Purpose: Checks that a process under a test can never change the person's own Haskap data: the
#   GitHub token, provider keys, sign-in sessions and run history, in process, in a child that
#   kept or emptied its environment, through a link, from pytest started outside the checkout's
#   isolation, or in a session the isolation did not set up; that a probe outside every test
#   gets no root there unless it says so; and that GitHub reconnects in a test's own root
#   without the token reaching a log or a record.
# Used by: pytest (scripts/run_tests.py collects it).
# The person's data here is never the real one. A "fake real root" is a folder laid out as an
# installation's data (config/github-token, config/provider-keys.json,
# config/access-sessions.json, runs/, runs-archive/) outside every test root, beside the run's
# root. A "fake checkout" is a copy of harness/ with setup.sh and pyproject.toml in the test's
# own folder: its default root (haskap-data beside the copy) is that copy's own data, which a
# child importing the copy must refuse (harness.paths.real_roots). Every check compares the
# fake data's files (bytes and modification times) before and after.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness import paths
from harness.paths import RealDataRefused

ROOT = Path(__file__).resolve().parents[2]
OLD_TOKEN = "ghp_" + "R" * 36            # synthetic: what the fake data holds
NEW_TOKEN = "ghp_" + "N" * 36            # synthetic: what a test would write
NEW_KEY = "sk-ant-api03-" + "n" * 40     # synthetic provider key
# What a child prints: each attempt's outcome, refused or done.
ATTEMPTS = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
seen = os.environ.get("HASKAP_TEST_MODE")
from harness import paths
out = {"env_at_start": seen, "own_checkout": str(paths._own_checkout())}

def attempt(name, fn):
    try:
        fn()
        out[name] = "done"
    except paths.RealDataRefused as exc:
        out[name] = "refused: " + str(exc)[:200]

from harness.github import auth
from harness.runtime import provider_keys
from harness.access import sessions
from harness.record import audit
attempt("token", lambda: auth.save_token("NEW_TOKEN"))
attempt("key", lambda: provider_keys.save("anthropic", "NEW_KEY"))
attempt("sessions", lambda: sessions.SessionStore(paths.config_dir() / "access-sessions.json",
        idle_seconds=60, max_age_seconds=60).issue(label="probe"))
attempt("runs", lambda: audit.AuditLog(paths.resolve("runs"), "run-1"))
print(json.dumps(out))
'''.replace("NEW_TOKEN", NEW_TOKEN).replace("NEW_KEY", NEW_KEY)
# What a child that stands for a process outside every test prints (its ancestors are not taken
# as under a test): each root it asks for, or the refusal. It only names roots; it writes nothing.
ROOTS = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1])
from harness import paths
# Its import found the suite among its ancestors: forget that, as a process outside the suite.
os.environ.pop("HASKAP_TEST_MODE", None)
paths._ANCESTRY[:] = [os.getpid(), False]
out = {"test_mode": paths.test_mode()}
for name, fn in (("home", paths.haskap_home), ("config", paths.config_dir),
                 ("runs", lambda: paths.resolve("runs")), ("toolchains", lambda: paths.resolve("toolchains"))):
    try:
        out[name] = str(fn())
    except paths.RealDataRefused as exc:
        out[name] = "refused: " + str(exc)
print(json.dumps(out))
'''


# Returns: every file under root as relative path -> (sha256, mtime_ns); links as their target.
def _snapshot(root: Path) -> dict:
    out = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if p.is_symlink():
            out[rel] = ("link", os.readlink(p))
        elif p.is_file():
            out[rel] = (hashlib.sha256(p.read_bytes()).hexdigest(), p.stat().st_mtime_ns)
        else:
            out[rel] = ("dir",)
    return out


# Lays out an installation's data under root: a GitHub token, a provider key, one sign-in
#   session, a run's history and its archive, all synthetic.
# Returns: root.
def _lay_out(root: Path) -> Path:
    (root / "config").mkdir(parents=True)
    (root / "config" / "github-token").write_text(OLD_TOKEN + "\n", encoding="utf-8")
    (root / "config" / "provider-keys.json").write_text(json.dumps(
        {"keys": {"ANTHROPIC_API_KEY": {"value": "sk-ant-api03-" + "o" * 40}}}), encoding="utf-8")
    (root / "config" / "access-sessions.json").write_text(json.dumps(
        {"version": 1, "sessions": {"k" * 64: {"label": "Chrome on Linux", "created": 1.0,
                                                "last_seen": 1.0, "client": "", "subject": "s"}}}), encoding="utf-8")
    (root / "runs" / "run-1").mkdir(parents=True)
    (root / "runs" / "run-1" / "audit.jsonl").write_text('{"event": "run_start"}\n', encoding="utf-8")
    (root / "runs-archive" / "run-0").mkdir(parents=True)
    (root / "runs-archive" / "run-0" / "archive.json").write_text("{}\n", encoding="utf-8")
    return root


# Makes root one of paths.real_roots() for the block (restored before the fixtures that remove
#   it end: those are refused while it is one).
@contextlib.contextmanager
def _as_default(root: Path):
    saved = list(paths._REAL)
    paths._REAL[:] = [(*paths.real_roots(), str(root))]
    try:
        yield
    finally:
        paths._REAL[:] = saved


# Per test: a fake real root beside the run's root (outside every test root), removed after.
@pytest.fixture
def fake_real(tmp_path):
    base = Path(paths.scratch_root_of(tmp_path)).parent
    while paths.scratch_root_of(base):
        base = Path(paths.scratch_root_of(base)).parent
    root = Path(tempfile.mkdtemp(prefix="haskap-fake-real-", dir=base)).resolve()
    try:
        assert paths.scratch_root_of(root) is None and paths.real_root_of(root) is None
        _lay_out(root)
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


# Returns: What a fake checkout leaves out of a folder: caches, pictures, and of what the Rust
#   builds leave (several GB) all but the finished files, the library among them.
def _left_out(folder: str, names: list[str]) -> list[str]:
    parts = Path(folder).relative_to(ROOT / "harness").parts
    if parts[-1:] == ("target",):
        return [n for n in names if n != "release"]
    if parts[-2:] == ("target", "release"):
        return [n for n in names if (Path(folder) / n).is_dir()]
    return [n for n in names if n in ("__pycache__", "assets")]


# Per module: a fake checkout (a copy of harness/ with setup.sh and pyproject.toml) in the
#   module's own folder. Its haskap-data is laid out afresh by each test that uses it.
@pytest.fixture(scope="module")
def fake_checkout(tmp_path_factory):
    co = tmp_path_factory.mktemp("fake-checkout")
    shutil.copytree(ROOT / "harness", co / "harness", ignore=_left_out)
    for name in ("setup.sh", "pyproject.toml", "conftest.py"):
        shutil.copy2(ROOT / name, co / name)
    return co


# Per test: the fake checkout with a freshly laid out haskap-data.
@pytest.fixture
def fake_co(fake_checkout):
    data = fake_checkout / "haskap-data"
    shutil.rmtree(data, ignore_errors=True)
    _lay_out(data)
    yield fake_checkout
    shutil.rmtree(data, ignore_errors=True)


# The environment of a child with none of the session's isolation: HASKAP_*, XDG_*, the test
#   root and pytest's own variables removed, then `extra` added.
def _bare_env(extra: dict) -> dict:
    keep = {k: v for k, v in os.environ.items()
            if not k.startswith(("HASKAP_", "XDG_", "PYTEST_"))}
    return {**keep, **extra}


# Runs ATTEMPTS in a child importing harness from `where` under `env` (or `argv` before it).
# Returns: the child's report.
def _attempts(where: Path, env: dict, argv: tuple = ()) -> dict:
    out = subprocess.run([*argv, sys.executable, "-I", "-B", "-c", ATTEMPTS, str(where)], env=env,
                         capture_output=True, text=True, timeout=120, cwd=str(where), check=False)
    assert out.returncode == 0, out.stderr[-3000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


# Checks that, in this process under a test, saving a GitHub token, a provider key or a sign-in
#   session, removing the token or starting a run's history in a root without
#   a test marker is refused before anything there changes.
def test_a_test_cannot_overwrite_a_real_roots_credentials_sessions_or_runs(fake_real, monkeypatch, tmp_path):
    from harness.access import sessions
    from harness.github import auth
    from harness.record import audit
    from harness.runtime import provider_keys

    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    monkeypatch.delenv("HASKAP_ARCHIVE_ROOT", raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(fake_real))
    assert paths.config_dir() == fake_real / "config"
    assert paths.resolve("archive") == fake_real / "runs-archive"
    before = _snapshot(fake_real)
    store = sessions.SessionStore(paths.config_dir() / "access-sessions.json",
                                  idle_seconds=60, max_age_seconds=60)
    for attempt in (lambda: auth.save_token(NEW_TOKEN), auth.forget_token,
                    lambda: provider_keys.save("anthropic", NEW_KEY),
                    lambda: store.issue(label="probe"),
                    lambda: audit.AuditLog(paths.resolve("runs"), "run-1")):
        with pytest.raises(RealDataRefused, match="outside every test root"):
            attempt()
    assert _snapshot(fake_real) == before
    assert (fake_real / "config" / "github-token").read_text(encoding="utf-8") == OLD_TOKEN + "\n"


# Checks that a default root (a place of real_roots) is refused as a root and to every write of
#   this process, even holding a forged test marker.
def test_the_default_root_is_refused_even_with_a_forged_marker(fake_real, monkeypatch):
    (fake_real / paths.TEST_OWNER_FILE).write_text(json.dumps({"uuid": "x", "root": str(fake_real)}), encoding="utf-8")
    monkeypatch.delenv("HASKAP_LAYOUT", raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(fake_real))
    before = _snapshot(fake_real)
    with _as_default(fake_real):
        _refused_as_default(fake_real)
    assert _snapshot(fake_real) == before


# The checks of test_the_default_root_is_refused_even_with_a_forged_marker, while fake_real is a
#   default root.
def _refused_as_default(fake_real: Path) -> None:
    from harness.github import auth

    for root in (paths.haskap_home, paths.config_dir, paths.state_dir, paths.data_dir,
                 lambda: paths.resolve("runs")):
        with pytest.raises(RealDataRefused, match="person's own Haskap data"):
            root()
    with pytest.raises(RealDataRefused):
        auth.save_token(NEW_TOKEN)
    target = fake_real / "config" / "github-token"
    for write in (lambda: target.write_text(NEW_TOKEN, encoding="utf-8"), lambda: os.unlink(target),
                  lambda: os.replace(fake_real / "runs" / "run-1" / "audit.jsonl", target),
                  lambda: (fake_real / "runs" / "new").mkdir()):
        with pytest.raises(RealDataRefused):
            write()
    with pytest.raises(RealDataRefused):
        paths.mark_scratch_root(fake_real / "runs")
    with pytest.raises(RealDataRefused):
        shutil.rmtree(fake_real / "runs")
    # Named only, for a list of places to hide: allowed, and still not writable.
    with paths.reference_only():
        assert paths.config_dir() == fake_real / "config"
        with pytest.raises(RealDataRefused):
            target.write_text(NEW_TOKEN, encoding="utf-8")


# Checks the signals of test mode one by one: pytest loaded is enough on its own (an
#   environment without HASKAP_TEST_MODE, no ancestor under test), and then children are told.
def test_pytest_loaded_alone_is_test_mode_and_children_inherit_it(monkeypatch):
    from harness.runtime.run_env import subprocess_env

    monkeypatch.delenv("HASKAP_TEST_MODE", raising=False)
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.setattr(paths, "_ANCESTRY", [os.getpid(), False])
    assert paths.test_mode() is True and os.environ["HASKAP_TEST_MODE"] == "1"
    assert subprocess_env(base={"PATH": "/usr/bin"})["HASKAP_TEST_MODE"] == "1"
    monkeypatch.delenv("HASKAP_TEST_MODE")
    for name in [n for n in sys.modules if n == "pytest" or n.startswith(("pytest.", "_pytest"))]:
        monkeypatch.delitem(sys.modules, name)
    assert paths.test_mode() is False


# Checks that a child started through run_env.subprocess_env with a minimal environment naming
#   the fake real root (no HASKAP_TEST_MODE in it) is told it runs under a test and refuses.
def test_a_child_through_subprocess_env_cannot_write_a_real_root(fake_real, tmp_path):
    from harness.runtime.run_env import subprocess_env

    before = _snapshot(fake_real)
    env = subprocess_env(base={"PATH": os.environ["PATH"], "HOME": str(tmp_path),
                               "HASKAP_HOME": str(fake_real)})
    got = _attempts(ROOT, env)
    assert got["env_at_start"] == "1", got
    for name in ("token", "key", "sessions", "runs"):
        assert got[name].startswith("refused:") and "outside every test root" in got[name], got
    assert _snapshot(fake_real) == before


# Checks that a child started with an emptied environment (env -i) naming the fake real root
#   still finds it runs under a test (through its ancestors) and refuses.
def test_a_child_with_an_emptied_environment_cannot_write_a_real_root(fake_real, tmp_path):
    before = _snapshot(fake_real)
    got = _attempts(ROOT, {}, ("env", "-i", "PATH=/usr/bin:/bin", f"HOME={tmp_path}",
                               f"HASKAP_HOME={fake_real}"))
    assert got["env_at_start"] is None, got
    for name in ("token", "key", "sessions", "runs"):
        assert got[name].startswith("refused:"), got
    assert _snapshot(fake_real) == before


# Checks that a child of a fake checkout with nothing in its environment (the default layout:
#   that checkout's own haskap-data) refuses, though the copy lies in a test root.
def test_a_child_on_the_default_layout_cannot_write_its_checkouts_data(fake_co):
    data = fake_co / "haskap-data"
    before = _snapshot(data)
    got = _attempts(fake_co, {}, ("env", "-i", "PATH=/usr/bin:/bin"))
    assert got["own_checkout"] == str(fake_co), got
    for name in ("token", "key", "sessions", "runs"):
        assert got[name].startswith("refused:") and str(data) in got[name], got
    assert _snapshot(data) == before


# Checks that a probe outside every test (python -c, a script from standard input, a script
#   outside the checkout) gets no root in its checkout's data and is told what to do instead,
#   while the pinned toolchains, the checkout's own programs, HASKAP_REAL_DATA=1 and a probe on
#   scratch folders get theirs.
def test_a_probe_outside_a_test_is_refused_the_checkouts_data_unless_it_says_so(fake_co, tmp_path):
    data = fake_co / "haskap-data"
    before = _snapshot(data)
    (fake_co / "scripts").mkdir(exist_ok=True)
    (fake_co / "scripts" / "probe.py").write_text(ROOTS, encoding="utf-8")
    (tmp_path / "probe.py").write_text(ROOTS, encoding="utf-8")
    scratch = {k: str(tmp_path / "s" / k.lower()) for k in (
        "HASKAP_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME")}

    def child(how: str, extra: dict) -> dict:
        argv = {"-c": ["-c", ROOTS], "stdin": ["-"], "outside": [str(tmp_path / "probe.py")],
                "own": [str(fake_co / "scripts" / "probe.py")]}[how]
        out = subprocess.run([sys.executable, "-I", "-B", *argv, str(fake_co)], env=_bare_env(extra),
                             input=ROOTS if how == "stdin" else None, capture_output=True, text=True,
                             timeout=120, cwd=str(fake_co), check=False)
        assert out.returncode == 0, out.stderr[-3000:]
        return json.loads(out.stdout.strip().splitlines()[-1])

    try:
        for how in ("-c", "stdin", "outside"):
            got = child(how, {})
            assert got["test_mode"] is False, got
            for name in ("home", "config", "runs"):
                assert got[name].startswith("refused: ") and str(data) in got[name], (how, got)
                assert "HASKAP_LAYOUT=xdg" in got[name] and "HASKAP_REAL_DATA=1" in got[name], got
            assert got["toolchains"] == str(data / "toolchains"), (how, got)
        for how, extra in (("own", {}), ("-c", {"HASKAP_REAL_DATA": "1"})):
            got = child(how, extra)
            assert got["home"] == str(data) and got["runs"] == str(data / "runs"), (how, got)
        got = child("-c", {"HASKAP_LAYOUT": "xdg", **scratch})
        assert got["config"] == str(Path(scratch["XDG_CONFIG_HOME"]) / "haskap"), got
    finally:
        shutil.rmtree(fake_co / "scripts", ignore_errors=True)
    assert _snapshot(data) == before


# Checks that the folders a person opens in their home directory are guarded like the rest: with a test's
#   HASKAP_HOME but no HASKAP_ROOTS_HOME, which is what moves them, the tests' helper, a direct write and the
#   product's own lookup are refused and nothing is made there; with it, the helper writes in the test's.
def test_the_custom_entries_in_the_persons_home_are_out_of_a_tests_reach(fake_real, monkeypatch, tmp_path):
    from harness.custom_entries import folder
    from harness.runtime import remote_access
    from tests.support import custom_entries_world as world

    there = fake_real / folder.NAME
    monkeypatch.setenv("HOME", str(fake_real))
    monkeypatch.setenv("USERPROFILE", str(fake_real))
    monkeypatch.setenv("HASKAP_HOME", str(tmp_path / "haskap"))
    monkeypatch.delenv("HASKAP_ROOTS_HOME")
    monkeypatch.setattr(paths, "_account_home", lambda: str(fake_real))
    monkeypatch.setattr(paths, "_REAL", [])
    for made in (False, True):
        if made:
            with monkeypatch.context() as m:
                m.setattr(paths, "_REAL", [()])
                there.mkdir()
        for write in (world.put, lambda: world.write("tool"), folder.root, remote_access.gateway_dir,
                      lambda: shutil.copytree(world.EXAMPLE, there / "word-count")):
            with pytest.raises(RealDataRefused):
                write()
        assert not list(there.rglob("*")) and there.exists() == made
    monkeypatch.setenv("HASKAP_ROOTS_HOME", str(tmp_path / "home"))
    assert world.put() == tmp_path / "home" / folder.NAME / "word-count"
    assert (tmp_path / "home" / folder.NAME / "word-count" / "README.md").is_file()
    monkeypatch.setattr(paths, "_REAL", [()])     # so that the fixture may remove its own


# Checks that a program of Haskap's own on a test root, no test itself, is refused them too.
def test_a_program_on_a_test_root_is_refused_the_custom_entries_of_the_person(fake_co, tmp_path):
    probe = ROOTS.replace('("home", paths.haskap_home)', '("home", paths.haskap_home), '
                          '("entries", lambda: paths.findable("haskap-custom-entries"))')
    assert probe != ROOTS
    (fake_co / "scripts").mkdir(exist_ok=True)
    (fake_co / "scripts" / "probe.py").write_text(probe, encoding="utf-8")
    home = paths.mark_scratch_root(tmp_path / "scratch")
    try:
        for extra, refused in (({"HASKAP_HOME": str(home)}, True), ({}, False), (
                {"HASKAP_HOME": str(home), "HASKAP_ROOTS_HOME": str(tmp_path)}, False)):
            out = subprocess.run([sys.executable, "-I", "-B", str(fake_co / "scripts" / "probe.py"), str(fake_co)],
                                 env=_bare_env(extra), capture_output=True, text=True, timeout=120, check=False)
            assert out.returncode == 0, out.stderr[-3000:]
            got = json.loads(out.stdout.strip().splitlines()[-1])
            assert got["test_mode"] is False and got["entries"].startswith("refused: ") == refused, got
            assert not refused or "HASKAP_ROOTS_HOME" in got["entries"], got
    finally:
        shutil.rmtree(fake_co / "scripts", ignore_errors=True)


# Checks that links cannot redirect a write: settings folder of a test root that is a link into
#   the fake real root, and a token file that is a link into it, are refused, as is a direct
#   write through such a link once that root is a default one.
def test_a_link_from_a_test_root_cannot_redirect_writes(fake_real, tmp_path, monkeypatch):
    from harness.github import auth
    from harness.runtime import provider_keys

    before = _snapshot(fake_real)
    xdg = tmp_path / "xdg"
    xdg.mkdir()
    (xdg / "haskap").symlink_to(fake_real / "config")
    monkeypatch.setenv("HASKAP_LAYOUT", "xdg")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    assert paths.scratch_root_of(xdg) is not None           # the link itself is in a test root
    with pytest.raises(RealDataRefused, match="outside every test root"):
        auth.save_token(NEW_TOKEN)
    with pytest.raises(RealDataRefused, match="outside every test root"):
        provider_keys.save("anthropic", NEW_KEY)
    own = tmp_path / "own"
    own.mkdir()
    (own / "haskap").mkdir()
    (own / "haskap" / "github-token").symlink_to(fake_real / "config" / "github-token")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(own))
    with pytest.raises(RealDataRefused, match="outside every test root"):
        auth.save_token(NEW_TOKEN)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg))
    with _as_default(fake_real):
        with pytest.raises(RealDataRefused):
            paths.config_dir()
        with pytest.raises(RealDataRefused):
            (own / "haskap" / "github-token").write_text(NEW_TOKEN, encoding="utf-8")
        os.unlink(own / "haskap" / "github-token")          # the link itself may go
    assert _snapshot(fake_real) == before


# Checks that two workers' roots stay apart: two children with one home directory but their own
#   XDG folders, saving their own token and key at the same time, each read back only their own,
#   in separate files.
def test_parallel_test_roots_keep_their_credentials_apart(tmp_path):
    code = r'''
import json, os, sys, time
sys.path.insert(0, sys.argv[1])
from harness import paths
paths.mark_scratch_root(os.environ["W_ROOT"])
from harness.github import auth
from harness.runtime import provider_keys
for _ in range(20):
    auth.save_token(os.environ["W_TOKEN"])
    provider_keys.save("anthropic", os.environ["W_KEY"])
    time.sleep(0.01)
print(json.dumps({"token": auth.load_token()[0], "key": provider_keys.saved_key("ANTHROPIC_API_KEY"),
                  "path": str(paths.token_path())}))
'''
    procs = []
    for i in (0, 1):
        root = tmp_path / f"w{i}"
        env = _bare_env({"HASKAP_LAYOUT": "xdg", "HOME": str(tmp_path / "home"),
                         "XDG_CONFIG_HOME": str(root / "config"), "XDG_STATE_HOME": str(root / "state"),
                         "XDG_DATA_HOME": str(root / "data"), "XDG_CACHE_HOME": str(root / "cache"),
                         "HASKAP_LOCAL_ONLY": "1", "W_ROOT": str(root),
                         "W_TOKEN": f"ghp_{str(i) * 36}", "W_KEY": f"sk-ant-api03-{str(i) * 40}"})
        procs.append(subprocess.Popen([sys.executable, "-I", "-B", "-c", code, str(ROOT)], env=env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
    got = []
    for p in procs:
        out, err = p.communicate(timeout=120)
        assert p.returncode == 0, err[-3000:]
        got.append(json.loads(out.strip().splitlines()[-1]))
    for i, g in enumerate(got):
        assert g["token"] == f"ghp_{str(i) * 36}" and g["key"] == f"sk-ant-api03-{str(i) * 40}", got
        assert g["path"] == str((tmp_path / f"w{i}" / "config" / "haskap" / "github-token").resolve())
    assert got[0]["path"] != got[1]["path"]


# Checks that pytest started on a probe outside the checkout with its own --rootdir (no conftest
#   of the checkout loads, nothing of the isolation is set) refuses to write the default root of
#   the checkout it imports.
def test_pytest_with_rootdir_elsewhere_still_refuses_the_default_root(fake_co, tmp_path):
    probe = tmp_path / "probe"
    probe.mkdir()
    (probe / "test_probe.py").write_text(
        "import sys\n"
        f"sys.path.insert(0, {str(fake_co)!r})\n"
        "from harness import paths\n"
        "from harness.github import auth\n\n\n"
        "def test_saves_a_token():\n"
        f"    auth.save_token({NEW_TOKEN!r})\n", encoding="utf-8")
    data = fake_co / "haskap-data"
    before = _snapshot(data)
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                          f"--rootdir={probe}", str(probe / "test_probe.py")],
                         cwd=str(probe), env=_bare_env({}), capture_output=True, text=True, timeout=180,
                         check=False)
    said = out.stdout + out.stderr
    assert out.returncode == 1 and "RealDataRefused" in said and str(data) in said, said[-3000:]
    assert _snapshot(data) == before


# Checks that a session on a checkout's own tests that its isolation did not set up (no
#   tests/conftest.py, no HASKAP_* or XDG_* variables) stops before any test module is imported:
#   the checkout's root conftest.py refuses it.
def test_a_misconfigured_session_stops_before_any_change(fake_co):
    tests = fake_co / "tests"
    tests.mkdir(exist_ok=True)
    ran = fake_co / "ran"
    (tests / "test_probe.py").write_text(
        f"open({str(ran)!r}, 'w').close()\n"
        "from harness.github import auth\n\n\n"
        "def test_saves_a_token():\n"
        f"    auth.save_token({NEW_TOKEN!r})\n", encoding="utf-8")
    data = fake_co / "haskap-data"
    before = _snapshot(data)
    try:
        out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                              "tests/test_probe.py"], cwd=str(fake_co), env=_bare_env({}),
                             capture_output=True, text=True, timeout=180, check=False)
        said = out.stdout + out.stderr
        assert out.returncode == pytest.ExitCode.USAGE_ERROR, said[-3000:]
        assert "not running: this session is not isolated" in said and str(data) in said, said[-3000:]
        assert not ran.exists()
        assert _snapshot(data) == before
    finally:
        shutil.rmtree(tests, ignore_errors=True)
        ran.unlink(missing_ok=True)


# Checks that GitHub, disconnected, connects again in the test's own root: the token file is
#   there (0600) and under no real root, the page reads as connected, and the token appears in
#   no response, no output, no log and no other file of the test's folders.
def test_github_reconnects_in_a_test_root_without_the_token_in_logs_or_records(ui, capsys, caplog):
    from harness.github import auth
    from tests.support.github_world import TOKEN, get, post

    where = auth.token_path()
    assert paths.real_root_of(where) is None and paths.scratch_root_of(where) is not None
    answers = [post(ui, "/api/github/connect", {"token": TOKEN}),
               post(ui, "/api/github/disconnect", {})]
    assert answers[-1][1]["connected"] is False and not where.exists()
    answers.append(post(ui, "/api/github/connect", {"token": TOKEN}))
    assert answers[-1][1]["connected"] is True, answers[-1]
    answers.append((200, get(ui, "/api/github")))
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert where.read_text(encoding="utf-8").strip() == TOKEN and (where.stat().st_mode & 0o777) == 0o600
    assert auth.disconnected() is None
    assert TOKEN not in json.dumps(answers)
    said = capsys.readouterr()
    assert TOKEN not in said.out + said.err and TOKEN not in caplog.text
    holders = []
    folders = {Path(ui["world"]["tmp"]), paths.config_dir(), paths.state_dir(), paths.data_dir()}
    for folder in folders:
        for p in folder.rglob("*") if folder.exists() else ():
            if p.is_file() and not p.is_symlink() and p.resolve() != where.resolve():
                try:
                    if TOKEN.encode() in p.read_bytes():
                        holders.append(str(p))
                except OSError:
                    continue
    assert holders == [], holders


# Checks that a path Windows' realpath hands back with the \\?\ prefix (it leaves it on when
# its last check meets another error than its first, as for a lock file another thread holds)
# is still seen in its test root and in the person's data: a marker names its root without it.
@pytest.mark.skipif(sys.platform != "win32", reason="the \\\\?\\ prefix is Windows' alone")
def test_a_long_path_prefix_realpath_leaves_on_is_taken_off(tmp_path, monkeypatch):
    real = os.path.realpath
    lock = os.path.join(str(tmp_path), "x.lock")
    monkeypatch.setattr(os.path, "realpath",
                        lambda p, *a, **k: "\\\\?\\" + real(p, *a, **k))
    assert paths._real(lock) == real(lock)
    assert paths._real("\\\\?\\" + lock).startswith("\\\\?\\")
    monkeypatch.setattr(os.path, "realpath",
                        lambda p, *a, **k: "\\\\?\\UNC\\server\\share\\x")
    assert paths._real("\\\\server\\share\\x") == "\\\\server\\share\\x"
    monkeypatch.setattr(os.path, "realpath", real)
    assert paths.write_refusal(lock) == ""
