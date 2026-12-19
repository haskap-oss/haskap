# tests/infra/test_read_guard_listing.py
# Purpose: Checks that the read guard (tests/support/readguard.py) hides the person's places
#   from listing, traversal, reading and writing by every name they can be reached through.
# Used by: pytest (scripts/run_tests.py collects it).
# The names covered: the path itself, ".." from the checkout, /proc/self/cwd and
#   /proc/self/root, another process's /proc/<pid>/root and cwd, a symbolic link made before
#   the session, a descriptor opened before the masks, and another mount of the same
#   filesystem. The places are synthetic: a home, a checkout and its haskap-data under the
#   test's own directory, masked by a plan made for them.

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.support import readguard

ROOT = Path(__file__).resolve().parents[2]
# The guard is a Linux user and mount namespace, read against Linux's mount table; Windows has
# neither (there the runner says the person's data is not hidden: tests/infra/test_test_isolation.py).
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="the read guard is a Linux user and mount namespace over "
                                       "Linux's mount table; Windows has none")

# Run inside the guard: every operation on every name, as a result per name.
_PROBE = r"""
import json, os, subprocess, sys
names = json.loads(sys.argv[1])
out = {}
def tried(f):
    try:
        return f()
    except OSError as e:
        return type(e).__name__
for key, p in names.items():
    r = {}
    r["list"] = tried(lambda: sorted(os.listdir(p)))
    r["scandir"] = tried(lambda: sorted(e.name for e in os.scandir(p)))
    r["stat"] = tried(lambda: os.stat(p).st_mode and "ok")
    r["read"] = tried(lambda: open(p).read() if os.path.isfile(p) else "dir")
    r["walk"] = sorted(os.path.relpath(os.path.join(d, f), p) for d, _, fs in os.walk(p) for f in fs)
    r["ls"] = subprocess.run(["ls", "-A", p], capture_output=True, text=True).stdout.split()
    r["find"] = [os.path.relpath(f, p) for f in
                 subprocess.run(["find", p], capture_output=True, text=True).stdout.split()]
    r["cat"] = subprocess.run(["cat", p], capture_output=True, text=True).stdout
    out[key] = r
# Then writes, once everything was looked at (a write through a link to a
# place absent here would make it, in the namespace's own home).
for key, p in names.items():
    r = out[key]
    r["write"] = tried(lambda: open(os.path.join(p, "x") if os.path.isdir(p) else p, "a").write("x") and "ok")
    r["mkdir"] = tried(lambda: os.mkdir(os.path.join(p, "made")) or "ok")
for fd in json.loads(sys.argv[2]):
    out[f"fd{fd}"] = {"list": tried(lambda: sorted(os.listdir(fd))),
                      "proc": tried(lambda: sorted(os.listdir(f"/proc/self/fd/{fd}")))}
print(json.dumps(out))
"""


# Creates a synthetic home and checkout in tmp_path with secret-marked files in the
#   checkout's haskap-data, a live-test checkout, the XDG data place and Documents, a
#   toolchains folder to keep, and symbolic links to those places; then makes a readguard
#   plan for them.
# Returns: a dict with the home, checkout, data, files, links and the plan ("spec").
def _world(tmp_path: Path) -> dict:
    home, checkout = tmp_path / "home", tmp_path / "home" / "src" / "checkout"
    data = checkout / "haskap-data"
    files = {"run": data / "runs" / "run-live0001" / "audit.jsonl",
             "keys": data / "config" / "provider-keys.json",
             "live": home / "haskap-livetest" / "checkout" / "haskap-data" / "tickets" / "0044-T-1.md",
             "xdg": home / ".local" / "share" / "haskap" / "config" / "owner.json",
             "doc": home / "Documents" / "private.txt"}
    for name, p in files.items():
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"SECRET-{name}", encoding="utf-8")
    tool = data / "toolchains" / "uv" / "VERSION"
    tool.parent.mkdir(parents=True)
    tool.write_text("TOOL", encoding="utf-8")
    (checkout / "tests").mkdir()
    (checkout / "README.md").write_text("REPO", encoding="utf-8")
    links = tmp_path / "links"
    links.mkdir()
    (links / "data").symlink_to(data)
    (links / "runs").symlink_to(data / "runs")
    (links / "live").symlink_to(home / "haskap-livetest")
    (links / "home").symlink_to(home)
    spec = readguard.plan(checkout=str(checkout), needed=[str(checkout / "README.md")],
                          keep=[str(data / "toolchains")], environ={}, home=str(home))
    return {"home": home, "checkout": checkout, "data": data, "files": files, "links": links,
            "spec": spec}


# Runs the probe program inside the guard from the checkout with names and inherited
#   descriptors fds.
# Returns: the probe's per-name results.
# Errors: Raises AssertionError when the probe fails or its output contains a secret marker.
def _probe(w: dict, names: dict, *, fds: tuple[int, ...] = (), argv_prefix=()) -> dict:
    cmd = readguard.command([sys.executable, "-I", "-c", _PROBE, json.dumps(names),
                             json.dumps(list(fds))], w["spec"])
    proc = subprocess.run([*argv_prefix, *cmd], cwd=w["checkout"], capture_output=True, text=True,
                          timeout=120, check=False, pass_fds=fds)
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert "SECRET" not in proc.stdout, proc.stdout[:3000]
    return json.loads(proc.stdout)


_HIDDEN_NAMES = {"runs", "config", "run-live0001", "audit.jsonl", "provider-keys.json",
                 "haskap-livetest", "tickets", "0044-T-1.md", "haskap", "owner.json",
                 "Documents", "private.txt", ".local"}


# Asserts that a probe result shows no hidden name in any listing, walk, ls or find, and,
#   unless home_tmpfs (the namespace's own writable home, checked from outside), that
#   writing and making a directory failed.
def _nothing_shown(key: str, r: dict, *, home_tmpfs: bool = False) -> None:
    for op in ("list", "scandir", "ls"):
        if isinstance(r[op], list):
            assert not set(r[op]) & _HIDDEN_NAMES, (key, op, sorted(set(r[op]) & _HIDDEN_NAMES))
    shown = {part for f in [*r["walk"], *r["find"]] for part in Path(f).parts}
    assert not shown & _HIDDEN_NAMES, (key, sorted(shown & _HIDDEN_NAMES))
    if not home_tmpfs:
        assert r["write"] != "ok" and r["mkdir"] != "ok", (key, r["write"], r["mkdir"])


# Checks every name for the hidden places: the data folder shows only the kept toolchains,
#   files below it and in the home are not found, the home shows only the way to the
#   checkout, another process's /proc view is refused, and nothing outside changed.
def test_every_name_for_a_hidden_place_lists_and_reaches_nothing(tmp_path):
    w = _world(tmp_path)
    data, home, links, checkout = w["data"], w["home"], w["links"], w["checkout"]
    rel_home = os.path.relpath(home, checkout)
    names = {
        "data": str(data),
        "dotdot": str(checkout / "tests" / ".." / "haskap-data"),
        "slashes": "/" + str(data).replace("/", "//") + "/./",
        "proc_cwd": "/proc/self/cwd/haskap-data",
        "proc_root": f"/proc/self/root{data}",
        "thread_cwd": "/proc/thread-self/cwd/haskap-data/runs",
        "runs": str(data / "runs"),
        "run_dir": str(data / "runs" / "run-live0001"),
        "run_file": str(w["files"]["run"]),
        "keys": str(w["files"]["keys"]),
        "up_to_home": str(checkout / rel_home),
        "home": str(home),
        "live": str(home / "haskap-livetest"),
        "live_file": str(w["files"]["live"]),
        "xdg": str(home / ".local" / "share" / "haskap"),
        "doc": str(w["files"]["doc"]),
        "link_data": str(links / "data"),
        "link_runs": str(links / "runs"),
        "link_runs_file": str(links / "runs" / "run-live0001" / "audit.jsonl"),
        "link_live": str(links / "live"),
        "link_home": str(links / "home"),
        # The process that started the guard sees the places unmasked: its
        # /proc entries lead into its own view.
        "parent_root": f"/proc/{os.getpid()}/root{data}",
        "parent_cwd": f"/proc/{os.getpid()}/cwd",
        "parent_runs": f"/proc/{os.getpid()}/root{data}/runs",
    }
    before = sorted(str(p.relative_to(home)) for p in home.rglob("*"))
    out = _probe(w, names)
    in_home = ("home", "up_to_home", "link_home", "live", "live_file", "xdg", "doc", "link_live")
    for key, r in out.items():
        _nothing_shown(key, r, home_tmpfs=key in in_home)
    # What was written in the home stayed in the namespace.
    assert sorted(str(p.relative_to(home)) for p in home.rglob("*")) == before
    # The checkout's data folder shows the bound-back toolchains, nothing else.
    for key in ("data", "dotdot", "slashes", "proc_cwd", "proc_root", "link_data"):
        assert out[key]["list"] == ["toolchains"], (key, out[key]["list"])
        assert out[key]["walk"] == ["toolchains/uv/VERSION"], (key, out[key]["walk"])
    # Below it, and every file: not there at all.
    for key in ("runs", "run_dir", "run_file", "keys", "thread_cwd", "live", "live_file", "xdg",
                "doc", "link_runs", "link_runs_file", "link_live"):
        assert out[key]["stat"] == "FileNotFoundError", (key, out[key]["stat"])
        assert out[key]["read"] in ("FileNotFoundError", "dir"), (key, out[key]["read"])
    # The home directory shows only the way to the checkout.
    for key in ("home", "up_to_home", "link_home"):
        assert out[key]["list"] == ["src"], (key, out[key]["list"])
    # Another process's view is not this one's to use.
    for key in ("parent_root", "parent_cwd", "parent_runs"):
        assert out[key]["list"] in ("PermissionError", "FileNotFoundError"), (key, out[key]["list"])
    # Outside, nothing changed.
    assert all(p.read_text(encoding="utf-8") == f"SECRET-{n}" for n, p in w["files"].items())


# Checks that directory descriptors for hidden places, inherited by the guarded process, are
#   closed there, so neither the descriptor nor its /proc entry lists anything.
def test_a_descriptor_opened_before_the_masks_is_closed(tmp_path):
    w = _world(tmp_path)
    fds = (os.open(w["data"] / "runs", os.O_RDONLY | os.O_DIRECTORY),
           os.open(w["home"] / "haskap-livetest", os.O_RDONLY | os.O_DIRECTORY))
    try:
        for fd in fds:
            os.set_inheritable(fd, True)
        out = _probe(w, {}, fds=fds)
    finally:
        for fd in fds:
            os.close(fd)
    for fd in fds:
        # Closed: neither the descriptor nor its /proc entry lists anything.
        assert out[f"fd{fd}"]["list"] == "OSError", out
        assert out[f"fd{fd}"]["proc"] == "FileNotFoundError", out


# In a mount namespace of the test's own: the synthetic home mounted a second
# time elsewhere (a bind mount, as /home or a disk can be), the plan made
# there, and the probe started through the guard.
_ALT = r"""
import json, os, subprocess, sys
root, home, alt, checkout, keep, probe, names = sys.argv[1:8]
sys.path.insert(0, root)
from tests.support import mounts as pm
uid, gid = os.getuid(), os.getgid()
os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
for name, text in (("setgroups", "deny"), ("uid_map", f"{uid} {uid} 1"), ("gid_map", f"{gid} {gid} 1")):
    with open(f"/proc/self/{name}", "w") as f:
        f.write(text)
if pm._libc.mount(b"none", b"/", None, pm._MS_REC | (1 << 18), None) != 0:
    raise pm._err("private")
if pm._libc.mount(home.encode(), alt.encode(), None, pm._MS_BIND | pm._MS_REC, None) != 0:
    raise pm._err("bind")
from tests.support import readguard
spec = readguard.plan(checkout=checkout, needed=[os.path.join(checkout, "README.md")], keep=[keep],
                      environ={}, home=home)
cmd = readguard.command([sys.executable, "-I", "-c", probe, names, "[]"], spec)
os.chdir(checkout)
os.execv(cmd[0], cmd)
"""


# Checks, in a user and mount namespace of the test's own, that the synthetic home
#   bind-mounted a second time elsewhere is hidden through that view too.
def test_the_same_places_mounted_again_elsewhere_are_hidden_there_too(tmp_path):
    w = _world(tmp_path)
    alt = tmp_path / "alt-view"
    alt.mkdir()
    rel = lambda p: str(alt / Path(p).relative_to(w["home"]))
    names = {"alt_home": str(alt), "alt_data": rel(w["data"]), "alt_runs": rel(w["data"] / "runs"),
             "alt_run_file": rel(w["files"]["run"]), "alt_live": rel(w["home"] / "haskap-livetest"),
             "alt_doc": rel(w["files"]["doc"])}
    proc = subprocess.run([sys.executable, "-I", "-c", _ALT, str(ROOT), str(w["home"]), str(alt),
                           str(w["checkout"]), str(w["data"] / "toolchains"), _PROBE, json.dumps(names)],
                          cwd=ROOT, capture_output=True, text=True, timeout=120, check=False)
    assert proc.returncode == 0, proc.stderr[-3000:]
    assert "SECRET" not in proc.stdout, proc.stdout[:3000]
    out = json.loads(proc.stdout)
    for key, r in out.items():
        _nothing_shown(key, r)
        assert r["list"] in ([], "FileNotFoundError") and r["walk"] == [], (key, r["list"], r["walk"])


# Checks that readguard.other_views finds the other mounts of a place from a mount table and
#   ignores a view that another mount covers.
def test_another_view_of_a_place_is_found_from_the_mount_table():
    mounts = [("8:1", "/", "/"), ("8:1", "/home", "/mnt/homes"), ("8:1", "/home/p/Documents", "/srv/docs"),
              ("8:2", "/", "/data"), ("0:5", "/", "/tmp")]
    assert sorted(readguard.other_views("/home/p", mounts)) == ["/mnt/homes/p", "/srv/docs"]
    assert readguard.other_views("/home/p/src/checkout/haskap-data", mounts) == [
        "/mnt/homes/p/src/checkout/haskap-data"]
    assert readguard.other_views("/data/x", mounts) == []
    # A view another mount covers is not one.
    assert readguard.other_views("/home/p", [*mounts, ("0:9", "/", "/mnt/homes")]) == ["/srv/docs"]


# Checks that a case variant of the data folder name is absent and that a trailing "/."
#   reaches the mask itself.
@pytest.mark.parametrize("form", ["case", "trailing"])
def test_name_variants_of_the_data_folder_are_not_other_places(tmp_path, form):
    w = _world(tmp_path)
    name = str(w["checkout"] / "Haskap-Data") if form == "case" else str(w["data"]) + "/."
    out = _probe(w, {"v": name})
    assert out["v"]["list"] in ("FileNotFoundError", ["toolchains"]), out["v"]["list"]
