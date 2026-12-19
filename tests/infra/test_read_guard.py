# tests/infra/test_read_guard.py
# Purpose: Checks that the suite cannot read the person's data (tests/support/readguard.py):
#   their Haskap places (the checkout's haskap-data, the XDG folders), a live instance's
#   data (~/haskap-livetest) and the provider CLIs' sign-ins are empty in the tests'
#   namespace, while the pinned toolchains and the repository stay readable.
# Used by: pytest (scripts/run_tests.py collects it).
# Each check uses synthetic places of its own or the mount table; nothing of the person's is
#   read to prove it.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support import readguard

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().relative_to(ROOT).as_posix()
# The guard is a Linux user and mount namespace (readguard.usable); Windows has none, and there
# the runner says the person's data is not hidden instead (tests/infra/test_test_isolation.py).
NAMESPACES = pytest.mark.skipif(sys.platform == "win32",
                                reason="the read guard is a Linux user and mount namespace; "
                                       "Windows has none")


# Checks that this session (started by scripts/run_tests.py or by pytest starting itself
#   again) runs under a verified plan whose home is the account's, that the checkout's
#   haskap-data, ~/haskap-livetest and the Codex and Claude sign-ins are hidden, nothing in
#   the home is exposed, and the kept toolchains are readable but not writable.
@NAMESPACES
def test_this_session_runs_with_the_persons_data_hidden():
    spec = json.loads(os.environ[readguard.ENV])
    assert readguard.verify(spec) == []
    home = Path(readguard._account_home())
    assert spec["home"] == os.path.realpath(home)
    for place in (ROOT / "haskap-data", home / "haskap-livetest", home / ".codex", home / ".claude",
                  home / ".claude.json"):
        assert _hidden(spec, os.path.realpath(place)), place
    assert readguard.exposed(str(home)) == []
    # The pinned toolchains are bound back, read-only.
    for kept in spec["keep"]:
        assert os.listdir(kept) is not None and not os.access(kept, os.W_OK)


# Returns: True when place is hidden by spec: inside the hidden home and outside every
#   folder bound back, or masked itself.
def _hidden(spec: dict, place: str) -> bool:
    bound = [k for k, _ in spec["home_keep"]]
    if spec["home"] and readguard._within(place, spec["home"]) and not any(
            readguard._within(place, k) for k in bound):
        return True
    return place in spec["dirs"] or place in spec["files"]


_PROBE = r"""
import json, os, subprocess, sys
out = {}
for name, path in json.loads(sys.argv[1]).items():
    try:
        with open(path) as f:
            out[name] = f.read()
    except OSError as e:
        out[name] = "error: " + type(e).__name__
for name, path in json.loads(sys.argv[2]).items():
    try:
        with open(path, "w") as f:
            f.write("x")
        out[name] = "written"
    except OSError as e:
        out[name] = "error: " + type(e).__name__
cat = subprocess.run(["cat", json.loads(sys.argv[1])["ticket"]], capture_output=True, text=True)
out["cat"] = cat.stdout
git = subprocess.run(["git", "-C", sys.argv[3], "log", "--oneline"], capture_output=True, text=True)
out["git"] = git.stdout + str(git.returncode)
print(json.dumps(out))
"""


# Checks that planted secrets (a live ticket, sign-ins, provider keys, an SSH key, a live
#   copy's git history) cannot be read by a process inside the guard or its cat and git
#   children, that the toolchains and repository can be read, and that writes to hidden or
#   kept places fail.
@NAMESPACES
def test_planted_places_are_empty_to_every_process_inside(tmp_path):
    home, checkout = tmp_path / "home", tmp_path / "checkout"
    live = home / "haskap-livetest" / "checkout" / "haskap-data"
    planted = {
        "ticket": live / "tickets" / "0044-T-1.md",
        "codex": home / ".codex" / "auth.json",
        "claude": home / ".claude.json",
        "xdg": home / ".local" / "share" / "haskap" / "config" / "provider-keys.json",
        "keys": checkout / "haskap-data" / "config" / "provider-keys.json",
        "ssh": home / ".ssh" / "id_ed25519",
    }
    for name, p in planted.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"SECRET-{name}", encoding="utf-8")
    copy = live / "copies" / "notes"
    copy.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(copy)], check=True)
    subprocess.run(["git", "-C", str(copy), "commit", "-q", "--allow-empty", "-m", "SECRET-commit"], check=True)
    tool = checkout / "haskap-data" / "toolchains" / "uv" / "VERSION"
    tool.parent.mkdir(parents=True)
    tool.write_text("TOOL", encoding="utf-8")
    repo = checkout / "README.md"
    repo.write_text("REPO", encoding="utf-8")
    spec = readguard.plan(checkout=str(checkout), needed=[str(checkout / "README.md")],
                          keep=[str(checkout / "haskap-data" / "toolchains")], environ={}, home=str(home))
    reads = {**{k: str(v) for k, v in planted.items()}, "tool": str(tool), "repo": str(repo)}
    writes = {"w_live": str(live / "tickets" / "new.md"), "w_tool": str(tool.parent / "x"),
              "w_keys": str(checkout / "haskap-data" / "config" / "x")}
    proc = subprocess.run(readguard.command([sys.executable, "-I", "-c", _PROBE, json.dumps(reads),
                                             json.dumps(writes), str(copy)], spec),
                          capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert "SECRET" not in proc.stdout, out
    assert out["tool"] == "TOOL" and out["repo"] == "REPO"
    assert all(out[k].startswith("error") for k in writes), out
    assert all(not p.exists() for p in map(Path, writes.values()))
    # Outside the namespace nothing changed.
    assert all(p.read_text(encoding="utf-8") == f"SECRET-{n}" for n, p in planted.items())


_TWICE = r"""
import json, os, sys
from tests.support import readguard

def look():
    out = {}
    for name, path in json.loads(sys.argv[1]).items():
        try:
            with open(path) as f:
                out[name] = f.read()
        except OSError as e:
            out[name] = "error: " + type(e).__name__
    return out

first = look()
print("ready", flush=True)
sys.stdin.readline()
out = {"first": first, "then": look(), "verify": readguard.verify(), "exposed": readguard.exposed(sys.argv[2])}
for name, path in (("w_checkout", "written-inside.txt"), ("w_home", os.path.join(sys.argv[2], "x"))):
    try:
        with open(path, "w") as f:
            f.write("INSIDE")
        out[name] = "written"
    except OSError as e:
        out[name] = "error: " + type(e).__name__
print(json.dumps(out))
"""


# Replaces path with text the way Claude Code saves ~/.claude.json: written beside it, then
#   renamed over it.
def _replace(path: Path, text: str) -> None:
    tmp = path.with_name(path.name + ".tmp-1234")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# Checks that sign-ins the host replaces and a place that appears in the home during a
#   session stay hidden, that the checkout under the home stays readable and writable from
#   its working directory and sees host files, and that writes elsewhere in the home stay in
#   the namespace.
@NAMESPACES
def test_a_file_the_host_replaces_during_the_session_stays_hidden(tmp_path):
    home = tmp_path / "home"
    checkout = home / "Documents" / "checkout"
    planted = {
        "claude": home / ".claude.json",
        "codex": home / ".codex" / "auth.json",
        "keys": checkout / "haskap-data" / "config" / "provider-keys.json",
        "live": home / "haskap-livetest" / "checkout" / "haskap-data" / "tickets" / "0044-T-1.md",
    }
    for name, p in planted.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"SECRET-{name}", encoding="utf-8")
    tool = checkout / "haskap-data" / "toolchains" / "uv" / "VERSION"
    tool.parent.mkdir(parents=True)
    tool.write_text("TOOL", encoding="utf-8")
    (checkout / "README.md").write_text("REPO", encoding="utf-8")
    spec = readguard.plan(checkout=str(checkout), needed=[], keep=[str(tool.parents[1])], environ={},
                          home=str(home))
    later = home / "haskap-livetest2" / "ticket.md"
    reads = {**{k: str(v) for k, v in planted.items()}, "later": str(later), "tool": str(tool),
             "repo": "README.md", "keys_here": "haskap-data/config/provider-keys.json",
             "from_host": "from-host.txt"}
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen(readguard.command([sys.executable, "-I", "-c",
                                               f"import sys; sys.path.insert(0, {str(ROOT)!r}); exec({_TWICE!r})",
                                               json.dumps(reads), str(home)], spec),
                            cwd=checkout, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "ready", proc.stderr.read()
        # On the host, during the session.
        for name in ("claude", "codex", "keys"):
            _replace(planted[name], f"SECRET-{name}-replaced")
        later.parent.mkdir()
        later.write_text("SECRET-later", encoding="utf-8")
        (checkout / "from-host.txt").write_text("HOST", encoding="utf-8")
        out, err = proc.communicate("go\n", timeout=60)
    finally:
        proc.kill()
    assert proc.returncode == 0, err
    got = json.loads(out)
    assert "SECRET" not in out, got
    assert all(got[when][k].startswith("error") for when in ("first", "then")
               for k in (*planted, "keys_here")), got
    assert got["then"]["tool"] == "TOOL" and got["then"]["repo"] == "REPO"
    assert got["then"]["from_host"] == "HOST"
    assert got["verify"] == [] and got["exposed"] == [], got
    assert got["w_checkout"] == "written" and (checkout / "written-inside.txt").read_text(encoding="utf-8") == "INSIDE"
    # What is written in the home stays in the namespace.
    assert got["w_home"] == "written" and not (home / "x").exists()
    assert planted["claude"].read_text(encoding="utf-8") == "SECRET-claude-replaced"


# Checks that a directory descriptor handed down from before the masks is closed by the
#   launcher (fchdir fails with "Bad file descriptor"), and that readguard.verify reports a
#   place the plan says was bound back but is not there.
@NAMESPACES
def test_a_way_in_from_before_the_masks_is_refused(tmp_path):
    home = tmp_path / "home"
    checkout = home / "checkout"
    (checkout / "haskap-data" / "config").mkdir(parents=True)
    (checkout / "haskap-data" / "config" / "provider-keys.json").write_text("SECRET", encoding="utf-8")
    spec = readguard.plan(checkout=str(checkout), needed=[], keep=[], environ={}, home=str(home))
    fd = os.open(checkout, os.O_RDONLY | os.O_DIRECTORY)
    probe = ("import json, os, sys; sys.path.insert(0, sys.argv[2]); from tests.support import readguard; "
             "spec = json.loads(os.environ[readguard.ENV]); ok = readguard.verify(); "
             "spec['home_keep'].append([os.path.join(spec['home'], 'gone'), 'ro']); gone = readguard.verify(spec); "
             "exec('try:\\n os.fchdir(int(sys.argv[1])); way = \\'entered\\'\\nexcept OSError as e:\\n way = e.strerror'); "
             "print(json.dumps([ok, gone, way, readguard.verify()]))")
    try:
        proc = subprocess.run(readguard.command([sys.executable, "-I", "-c", probe, str(fd), str(ROOT)], spec),
                              cwd=tmp_path, pass_fds=(fd,), capture_output=True, text=True, timeout=60,
                              check=False)
    finally:
        os.close(fd)
    assert proc.returncode == 0, proc.stderr
    ok, gone, way, after = json.loads(proc.stdout)
    assert ok == []
    assert gone == [f"{home / 'gone'} was not bound back"], gone
    assert way == "Bad file descriptor" and after == [], (way, after)


# Checks that a child pytest whose environment names the guard variable without the masks
#   stops, naming the unmasked place.
@NAMESPACES
def test_a_session_that_only_says_it_is_guarded_is_refused(tmp_path):
    unmasked = tmp_path / "haskap-data"
    unmasked.mkdir()
    unmasked.chmod(0o555)               # empty and read-only, as a mask is: only the mount says
    env = {**os.environ, readguard.ENV: json.dumps({"dirs": [str(unmasked)], "files": [], "keep": []})}
    env.pop("HASKAP_TEST_ROOT", None)
    env.pop("HASKAP_TEST_QUEUE", None)
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                          f"{HERE}::test_this_session_runs_with_the_persons_data_hidden"],
                         cwd=ROOT, env=env, capture_output=True, text=True, timeout=300, check=False)
    assert out.returncode != 0
    assert "is not hidden from this session" in out.stdout + out.stderr
    assert str(unmasked) in out.stdout + out.stderr


# Returns: the current environment without the read guard, test root, queue and worker
#   variables.
def _without_guard() -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in (readguard.ENV, "HASKAP_TEST_ROOT", "HASKAP_TEST_QUEUE", "HASKAP_TEST_WORKER")}
    return env


# Checks that a plain pytest started without the guard runs the session check inside it and
#   passes.
@NAMESPACES
def test_plain_pytest_starts_itself_in_the_guard():
    out = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                          f"{HERE}::test_this_session_runs_with_the_persons_data_hidden"],
                         cwd=ROOT, env=_without_guard(), capture_output=True, text=True, timeout=300,
                         check=False)
    assert out.returncode == 0, out.stdout[-3000:] + out.stderr[-2000:]
    assert "1 passed" in out.stdout


# Checks that scripts/run_tests.py with two workers, started without the guard, runs the
#   session check inside it and passes.
@NAMESPACES
def test_the_runners_workers_start_in_the_guard():
    out = subprocess.run([sys.executable, "scripts/run_tests.py", "-n", "2", "--min-free-gb", "0",
                          f"{HERE}::test_this_session_runs_with_the_persons_data_hidden"],
                         cwd=ROOT, env=_without_guard(), capture_output=True, text=True, timeout=600,
                         check=False)
    assert out.returncode == 0, out.stdout[-3000:] + out.stderr[-2000:]
    assert "1 passed" in out.stdout


# Checks that started_problems names the home as not masked when an exported plan names no
#   places, that exposed finds a sign-in file by name, and that this session's own plan
#   passes the same check.
@NAMESPACES
def test_an_exported_spec_that_leaves_places_out_is_refused(tmp_path, monkeypatch):
    started = os.environ[readguard.ENV]
    home = tmp_path / "home"
    (home / "haskap-livetest" / "checkout").mkdir(parents=True)
    monkeypatch.setenv(readguard.ENV, json.dumps({"dirs": [], "files": [], "keep": []}))
    got = readguard.started_problems(str(tmp_path / "checkout"), home=str(home))
    assert got == [f"{home} is not masked"], got
    # The sign-ins are looked for by name too, whatever a spec bound back.
    (home / ".claude.json").write_text("SECRET", encoding="utf-8")
    (home / ".codex").mkdir()
    assert readguard.exposed(str(home)) == [f"{home / '.claude.json'} is not masked"]   # .codex: empty
    # This session's own start passes the same check against the real home.
    monkeypatch.setenv(readguard.ENV, started)
    assert readguard.started_problems(str(ROOT)) == []


# A checkout that is a linked worktree (its .git a file naming its folder under the main
# repository's .git/worktrees/) has that repository's .git found for it, so git answers inside
# the guard; a checkout with a .git folder of its own, or none, needs nothing more.
def test_a_linked_worktree_s_git_folders_are_found(tmp_path):
    main_git = tmp_path / "main" / ".git"
    (main_git / "worktrees" / "wt").mkdir(parents=True)
    (main_git / "worktrees" / "wt" / "commondir").write_text("../..\n", encoding="utf-8")
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {main_git / 'worktrees' / 'wt'}\n", encoding="utf-8")
    assert readguard.git_dirs(str(wt)) == [os.path.realpath(main_git)]
    own = tmp_path / "own"
    (own / ".git").mkdir(parents=True)
    assert readguard.git_dirs(str(own)) == []
    assert readguard.git_dirs(str(tmp_path / "none")) == []
