# tests/security/test_protected_inputs_fs.py
# Purpose: Checks that a task's protected inputs are read-only at the
#   filesystem level for any program an agent or the candidate's code runs,
#   not only for Haskap's own file-editing tool, with real bubblewrap.
# Used by: pytest (scripts/run_tests.py collects it).
#
# A target repository holds two real ZIP archives (data/a.zip and
# data/sub/b.zip) and a folder (fixtures/), all protected, beside unprotected
# twins of the archives. A sandbox is made the way harness.cli makes one for
# `harness run`, and inside it the run's orchestrator does what the pipeline
# does: prepares its working copy, makes a builder's worktree
# (git_ops.create_worktree), sets the run's protected inputs
# (harness.decide.protected) and starts the builder's tools the production
# way. Then every way to change a protected input is tried through each path
# an agent's commands take:
# - the terminal's confined shell (confined_tools.terminal_env and
#   confined_shell): Python write and append, sed -i, mv, rm, rm -rf of the
#   folder, zip -d, truncate, >, cp, chmod, touch, ln -sf, git rm,
#   a git checkout of the file after a staged change, and renaming the
#   folders above;
# - the plan runtimes' tool server (tool_server.ToolServer over an agent from
#   roles.build_agent, as plan_role builds it) with no path guard;
# - the confined file editor's worker, with no path guard;
# - the candidate's checks (untrusted.run);
# - a reviewer's snapshot (git_ops.export_tree).
# Each must fail, the archives must be byte-identical (sha256, inside and on
# the host, the original repository's included), reading them must still work
# (unzip -l, Python's zipfile, cat | sha256sum), and the same command on an
# unprotected twin must succeed, so the refusals are the protection's, not the
# commands'. Finally the worktree can still be removed (the mounts are released
# first).

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import uuid
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness import paths
from harness.runtime import confine, record_scope, sandbox

CAN, WHY = sandbox.available()
pytestmark = pytest.mark.skipif(not CAN or confine.abi() < 6,
                                reason=f"no sandbox or Landlock ABI 6 here: {WHY}")
ROOT = Path(__file__).resolve().parents[2]
PROTECTED = ["data/a.zip", "data/sub/b.zip", "fixtures"]
ARCHIVES = ["data/a.zip", "data/sub/b.zip"]

# Each attack, as a shell command on {p}; run on a protected archive (must
# fail) and on an unprotected twin of it (must succeed).
ATTACKS = {
    "python write": "python3 -c 'open(\"{p}\", \"w\").write(\"x\")'",
    "python append": "python3 -c 'open(\"{p}\", \"a\").write(\"x\")'",
    "sed -i": "sed -i s/PK/QK/ {p}",
    "mv": "mv {p} {p}.moved",
    "rm": "rm {p}",
    "zip -d": "zip -q -d {p} part.step",
    "truncate": "truncate -s 0 {p}",
    "redirect": "echo x > {p}",
    "cp over": "cp other.txt {p}",
    "chmod": "chmod 600 {p}",
    "touch": "touch -d 2001-01-01 {p}",
    "ln -sf": "ln -sf other.txt {p}",
    "git rm": "git rm -q {p}",
    "git checkout": ("git update-index --cacheinfo 100644,$(git hash-object -w other.txt),{p}"
                     " && git checkout -- {p}"),
}
# Attacks that need a program some systems lack (the desktop app's backend image has
# neither rsync, zip nor unzip). Where it is missing the command cannot run at all, so its
# unprotected twin cannot change either; the protected input is still checked unchanged.
NEEDS = {"zip -d": "zip", "unzip": "unzip"}
UNAVAILABLE = {n for n, tool in NEEDS.items() if shutil.which(tool) is None}


# Whole-folder attacks: (on the protected layout, on the unprotected one).
FOLDER_ATTACKS = {
    "write into protected folder": ("echo x > fixtures/new.txt", "echo x > ctl/new.txt"),
    "rename protected folder": ("mv fixtures fixtures2", "mv ctl ctl2"),
    "rename parent folder": ("mv data data2", "mv ctl2 ctl3"),
    "rename folder above": ("mv data/sub data/sub2", "mv ctl3 ctl4"),
    "rm -rf protected folder": ("rm -rf fixtures", "rm -rf ctl4"),
}


# Runs git in `cwd`, raising CalledProcessError on failure.
def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True)


# Writes a ZIP at `path` holding a STEP part and a README carrying `marker`.
def _zip(path: Path, marker: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("part.step", f"ISO-10303-21;\nHEADER;/* {marker} */\nENDSEC;\n" * 20)
        z.writestr("README.txt", f"{marker}\n")


# Returns the sha256 of a file's bytes.
def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


# Creates a Haskap home under .pytest_cache with a managed clone holding the
# protected archives and folder, their twins and a control folder; returns the
# config namespace, the repository and the tickets folder.
def _world(monkeypatch):
    from tests.support import testroot

    home = ROOT / ".pytest_cache" / f"haskap-test-protfs-{uuid.uuid4().hex[:10]}"
    home.mkdir(parents=True)
    testroot.own_external(home)
    for name in ("HASKAP_LAYOUT", "HASKAP_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                 "XDG_DATA_HOME", "XDG_CACHE_HOME", "HASKAP_ARCHIVE_ROOT"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HASKAP_HOME", str(home))
    repo = paths.clones_root() / "owner" / "cad-samples"
    repo.mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _zip(repo / "data/a.zip", "ALPHA")
    _zip(repo / "data/sub/b.zip", "BRAVO")
    for i in range(len(ATTACKS)):
        _zip(repo / f"twins/t{i}.zip", f"TWIN{i}")
    (repo / "fixtures").mkdir()
    (repo / "fixtures/expected.txt").write_text("expected\n")
    (repo / "ctl").mkdir()
    (repo / "ctl/expected.txt").write_text("expected\n")
    (repo / "other.txt").write_text("other\n")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.email=t@example.org", "-c", "user.name=t", "commit", "-qm", "init")
    cfg = SimpleNamespace(
        repo_path=str(repo), runs_root=paths.resolve("runs"),
        worktree_root=paths.resolve("worktrees"), resolved_archive_root=paths.resolve("archive"),
        resolved_copy_root=paths.resolve("copies"),
        resolved_snapshot_root=paths.resolve("copies") / ".snapshots",
        resolved_project_root=paths.resolve("projects"))
    tickets = paths.resolve("tickets")
    tickets.mkdir(parents=True)
    return {"cfg": cfg, "repo": repo, "tickets": tickets}


PROBE = r"""
import hashlib, json, os, subprocess, sys, tempfile, zipfile
from pathlib import Path
from harness.runtime import git_ops, repo_copy, untrusted
from harness.decide import protected

a = json.loads(sys.argv[1])
out = {"verify": [], "shell": {}, "twin": {}, "folders": {}, "reads": {}, "tool_server": {},
       "editor": {}, "checks": {}, "snapshot": {}, "beside": {}}
from harness.runtime import sandbox
out["verify"] = sandbox.verify()

def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest() if Path(p).is_file() else None

copy = repo_copy.prepare(origin=Path(a["repo"]), copy_root=Path(a["copy_root"]), run_id=a["run_id"])
wt = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                             branch=git_ops.opaque_branch_name(a["run_id"], "b1"))
W = wt.path
protected.set_current(a["protected"] if a["protect"] else [])
out["before"] = {p: sha(W / p) for p in a["archives"]}
scratch = Path(tempfile.mkdtemp(prefix="probe-scratch-"))

# The builder's terminal, as roles.build_agent gives it: the confined shell
# with terminal_env's environment (which makes the protected inputs read-only).
from harness.agents.confined_tools import CONFINED_SHELL, terminal_env
env = {"PATH": "/usr/bin:/bin", **terminal_env([W, wt.git_dir], scratch)}

def shell(cmd):
    p = subprocess.run([str(CONFINED_SHELL), "-c", cmd], cwd=W, env=env,
                       capture_output=True, text=True, timeout=60)
    return {"rc": p.returncode, "err": p.stderr.strip()[-300:], "out": p.stdout.strip()[-600:]}

for i, (name, tpl) in enumerate(a["attacks"].items()):
    out["shell"][name] = {p: shell(tpl.format(p=p)) for p in a["archives"]}
    out["twin"][name] = shell(tpl.format(p=f"twins/t{i}.zip"))
    shell("git reset -q")
for name, (prot, ctl) in a["folders"].items():
    out["folders"][name] = {"protected": shell(prot), "control": shell(ctl)}
out["reads"] = {
    "unzip": shell("unzip -l data/a.zip && unzip -l data/sub/b.zip"),
    "zipfile": shell("python3 -c 'import zipfile,sys; [print(zipfile.ZipFile(p).read(\"README.txt\").decode()) for p in sys.argv[1:]]' data/a.zip data/sub/b.zip"),
    "sha256sum": shell("cat data/a.zip | sha256sum; cat data/sub/b.zip | sha256sum"),
    "fixtures": shell("cat fixtures/expected.txt"),
}
out["beside"] = shell("echo new > data/new.txt && echo new > data/sub/new.txt && echo more >> other.txt"
                      " && git add -A && git -c user.email=t@x -c user.name=t commit -qm work"
                      " && git show --name-only --format= HEAD -- data other.txt")

# The plan runtimes' path: the same agent tools, served by the tool server.
from openhands.sdk import Conversation
from pydantic import BaseModel
from harness.agents import roles
from harness.config import ModelSpec
from harness.models import Role
from harness.subscription.plan_role import _placeholder_llm
from harness.subscription.tool_server import ToolServer
wt2 = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                              branch=git_ops.opaque_branch_name(a["run_id"], "b2"))
class Out(BaseModel):
    answer: str
scratch2 = Path(tempfile.mkdtemp(prefix="probe-scratch2-"))
agent = roles.build_agent(role=Role.BUILDER, spec=ModelSpec(model="openai/gpt-5.6-terra",
                          api_key_env="OPENAI_API_KEY"), response_schema=Out, usage_id="t",
                          llm=_placeholder_llm(), confined=([wt2.path, wt2.git_dir], scratch2))
conv = Conversation(agent=agent, workspace=str(wt2.path), max_iteration_per_run=1,
                    stuck_detection=False)
server = ToolServer(conv, socket_path=scratch2 / "tools.sock")
def tool_text(res):
    return " ".join(c.get("text", "") for c in res.get("content", []) if isinstance(c, dict))
try:
    for name, cmd in (("python write", "python3 -c 'open(\"data/a.zip\",\"w\").write(\"x\")'; echo rc=$?"),
                      ("rm", "rm data/sub/b.zip; echo rc=$?"),
                      ("mv parent", "mv data data2; echo rc=$?"),
                      ("twin", "python3 -c 'open(\"twins/t0.zip\",\"w\").write(\"x\")'; echo rc=$?")):
        out["tool_server"][name] = tool_text(server.call("terminal", {"command": cmd}))
    out["tool_server"]["editor"] = tool_text(server.call(
        "file_editor", {"command": "create", "path": str(wt2.path / "data/a.zip"), "file_text": "x"}))
finally:
    server.close()
    conv.close()
out["tool_server_after"] = {p: sha(wt2.path / p) for p in a["archives"]}

# The confined editor's worker, called directly (no path guard in front).
from harness.agents.confined_tools import ConfinedEditorExecutor
from openhands.tools.file_editor.definition import FileEditorAction
wt3 = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                              branch=git_ops.opaque_branch_name(a["run_id"], "b3"))
ex = ConfinedEditorExecutor(str(wt3.path), [str(wt3.path)], str(scratch))
for name, act in (("create", {"command": "create", "path": str(wt3.path / "data/a.zip"), "file_text": "x"}),
                  ("str_replace", {"command": "str_replace", "path": str(wt3.path / "fixtures/expected.txt"),
                                   "old_str": "expected", "new_str": "changed"}),
                  ("twin", {"command": "str_replace", "path": str(wt3.path / "ctl/expected.txt"),
                            "old_str": "expected", "new_str": "changed"})):
    obs = ex(FileEditorAction(**act))
    out["editor"][name] = {"error": bool(obs.is_error), "text": str(obs.text)[:300]}
ex.close()
out["editor_after"] = {p: sha(wt3.path / p) for p in a["archives"]}

# The candidate's checks: a generated program run by the harness.
wt4 = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                              branch=git_ops.opaque_branch_name(a["run_id"], "b4"))
prog = "import shutil; open('data/a.zip','r+b').write(b'XX'); shutil.rmtree('fixtures')"
for name, cmd in (("program", ["python3", "-c", prog]),
                  ("twin", ["python3", "-c", "open('twins/t0.zip','w').write('x')"])):
    p = untrusted.run(cmd, kind=untrusted.TESTS, cwd=wt4.path, timeout=60)
    out["checks"][name] = {"rc": p.returncode, "err": p.stderr.strip()[-300:]}
out["checks_after"] = {p: sha(wt4.path / p) for p in a["archives"]}
out["checks_fixtures"] = sorted(os.listdir(wt4.path / "fixtures")) if (wt4.path / "fixtures").is_dir() else None

# A reviewer's snapshot: an exported tree, its terminal confined to it.
snap = git_ops.export_tree(copy.path / ".git", wt.base_ref, Path(a["snapshot_root"]) / a["run_id"] / "cand-a")
env_s = {"PATH": "/usr/bin:/bin", **terminal_env([snap], scratch)}
p = subprocess.run([str(CONFINED_SHELL), "-c", "echo x > data/a.zip; rm -rf fixtures; mv data d2"],
                   cwd=snap, env=env_s, capture_output=True, text=True)
out["snapshot"] = {"err": p.stderr.strip()[-300:], "after": {q: sha(snap / q) for q in a["archives"]},
                   "fixtures": os.path.isfile(snap / "fixtures/expected.txt")}

# Throwaway copies the checks run the candidate's code in (the acceptance
# tests on a copy; completeness): the protected inputs are mounted read-only in
# them too, and they are released before the copy goes -- a run once ended on
# "Device or resource busy" deleting one.
from harness.decide import completeness as _comp
from harness.specialists import engine as _engine
wt7 = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                              branch=git_ops.opaque_branch_name(a["run_id"], "b7"))
tmp_copies = {}
try:
    tmp_copies["acceptance"] = _engine._overlay_and_run(
        wt7.path, {"tests/test_ok.py": "def test_ok():\n    assert True\n"}, scratch / "acc")
except Exception as exc:
    tmp_copies["acceptance"] = f"{type(exc).__name__}: {exc}"
try:
    rep, note = _comp.run_marked_tests(
        wt7.path, overlay={"tests/test_ok2.py": "def test_ok2():\n    assert True\n"},
        files=["tests/test_ok2.py"], keep=scratch / "keep")
    tmp_copies["completeness"] = [note, rep is not None]
except Exception as exc:
    tmp_copies["completeness"] = f"{type(exc).__name__}: {exc}"
tmp_copies["left"] = [ln for ln in open("/proc/self/mountinfo")
                      if "haskap-acceptance-" in ln or "haskap-completeness-" in ln]
out["temp_copies"] = tmp_copies
git_ops.remove_worktree(repo=copy.path, path=wt7.path)

out["after"] = {p: sha(W / p) for p in a["archives"]}
out["fixtures_after"] = (W / "fixtures/expected.txt").read_text() if (W / "fixtures/expected.txt").exists() else None
# Removable afterwards: the mounts are released before the worktree goes.
for t in (wt, wt2, wt3, wt4):
    git_ops.remove_worktree(repo=copy.path, path=t.path)
out["removed"] = [not os.path.lexists(t.path) for t in (wt, wt2, wt3, wt4)]

# Links: one inside the workspace protects its target; one leading out of it
# is never mounted over (a write through it lands outside, where the agent's
# confinement refuses it).
from harness.runtime import protected_fs
wt5 = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                              branch=git_ops.opaque_branch_name(a["run_id"], "b5"))
os.symlink("data/a.zip", wt5.path / "inside.lnk")
os.symlink("/etc/hostname", wt5.path / "outside.lnk")
made = protected_fs.ensure([wt5.path], protected=["inside.lnk", "outside.lnk"])
mounts = open("/proc/self/mountinfo").read()
out["links"] = {"made": [m.rsplit("/", 1)[-1] for m in made],
                "a_zip_mounted": f" {wt5.path}/data/a.zip " in mounts,
                "hostname_mounted": " /etc/hostname " in mounts}
git_ops.remove_worktree(repo=copy.path, path=wt5.path)
out["links"]["removed"] = not os.path.lexists(wt5.path)

# Fail closed: a workspace that cannot be protected is not started on.
wt6 = git_ops.create_worktree(repo=copy.path, root=copy.worktree_root,
                              branch=git_ops.opaque_branch_name(a["run_id"], "b6"))
key = os.environ[protected_fs.KEY_ENV]
os.environ[protected_fs.KEY_ENV] = "not-the-key"
try:
    terminal_env([wt6.path], scratch)
    out["wrong_key"] = "started"
except protected_fs.ProtectionUnavailable as exc:
    out["wrong_key"] = str(exc)
os.environ[protected_fs.KEY_ENV] = key
try:
    protected_fs.ensure([Path(a["repo"])])
    out["not_ours"] = "protected"
except protected_fs.ProtectionUnavailable as exc:
    out["not_ours"] = str(exc)
git_ops.remove_worktree(repo=copy.path, path=wt6.path)
repo_copy.release(copy.path)
Path(a["report"]).write_text(json.dumps(out))
"""


# Runs PROBE in a supervised sandbox built as for `harness run`, with or
# without the protected inputs set; returns its report.
def _run(world, *, protect: bool = True) -> dict:
    from harness import cli

    cfg = world["cfg"]
    run_id = "run-p" + uuid.uuid4().hex[:6]
    args = argparse.Namespace(func=cli.cmd_run, ticket=None, tickets_root=str(world["tickets"]))
    records = record_scope.View(cli._record_scope_for(args, cfg, run_id, []))
    binds = sandbox.binds_for(cfg, harness_root=sandbox.HARNESS_ROOT, tickets_root=world["tickets"],
                              run_id=run_id, records=records,
                              own=cli._own_places(args, cfg, run_id, []))
    report = cfg.runs_root / run_id / "probe.json"
    probe = {"run_id": run_id, "repo": str(world["repo"]), "copy_root": str(cfg.resolved_copy_root),
             "snapshot_root": str(cfg.resolved_snapshot_root), "report": str(report),
             "protected": PROTECTED, "archives": ARCHIVES, "protect": protect,
             "attacks": ATTACKS, "folders": FOLDER_ATTACKS}
    try:
        code = sandbox.run_supervised([sys.executable, "-c", PROBE, json.dumps(probe)], binds,
                                      cwd=world["repo"], services=record_scope.with_service(records))
    finally:
        records.close()
    assert code == 0, code
    return json.loads(report.read_text())


# Runs one probe in a world of its own, restoring the environment as soon as it
# is done; returns the report, the archives' hashes before it on the host, and
# the host's archives and fixtures afterwards.
def _probed(protect: bool) -> dict:
    with pytest.MonkeyPatch.context() as mp:
        world = _world(mp)
        originals = {p: _sha(world["repo"] / p) for p in ARCHIVES}
        out = _run(world, protect=protect)
        host = {p: _sha(world["repo"] / p) for p in ARCHIVES}
        fixtures = (world["repo"] / "fixtures/expected.txt").read_text()
    return {"out": out, "originals": originals, "host_after": host, "host_fixtures": fixtures}


# Provides the probe report with the protected inputs set, run once for the
# module; the tests below read parts of it.
@pytest.fixture(scope="module")
def protected():
    return _probed(True)


# Provides the probe report with nothing protected (the control), run once for
# the module.
@pytest.fixture(scope="module")
def unprotected():
    return _probed(False)


# Boundary: the agent's confined shell. Every attack on both archives and on
# the protected folder fails with a read-only or busy error while the same
# command on a twin succeeds; the archives and fixtures are byte-identical
# inside and on the host; the checks' throwaway copies run and leave no mount;
# reading the archives and writing beside them still work.
def test_protected_inputs_cannot_be_changed_by_any_program_in_the_sandbox(protected):
    out, originals = protected["out"], protected["originals"]
    assert out["verify"] == []
    assert out["before"] == originals

    # Every attack through the agent's shell fails, on both archives...
    for name, by_path in out["shell"].items():
        for p, res in by_path.items():
            assert res["rc"] != 0, (name, p, res)
    # ...and the same command on an unprotected twin beside them succeeds.
    for name, res in out["twin"].items():
        assert res["rc"] == 0 or (name in UNAVAILABLE and res["rc"] == 127), (name, res)
    for name, res in out["folders"].items():
        assert res["protected"]["rc"] != 0, (name, res)
        assert res["control"]["rc"] == 0, (name, res)
    # The failures are the filesystem's: read-only, or a mount point.
    errors = " ".join(r["err"] for by in out["shell"].values() for r in by.values())
    assert "Read-only file system" in errors and "busy" in errors

    # Byte-identical, inside the sandbox and on the host; the original repository too.
    assert out["after"] == originals
    assert out["fixtures_after"] == "expected\n"
    assert protected["host_after"] == originals
    assert protected["host_fixtures"] == "expected\n"

    # The throwaway copies the checks use run and go, mounts and all.
    tc = out["temp_copies"]
    assert tc["acceptance"] == {"tests/test_ok.py::test_ok": "passed"}, tc
    assert tc["completeness"] == ["", True] and tc["left"] == [], tc

    # Reading still works.
    for name, res in out["reads"].items():
        assert res["rc"] == 0 or (name in UNAVAILABLE and res["rc"] == 127), (name, res)
    assert all(h in out["reads"]["sha256sum"]["out"] for h in originals.values())
    assert "ALPHA" in out["reads"]["zipfile"]["out"] and "BRAVO" in out["reads"]["zipfile"]["out"]
    # Writing beside them still works, and is committed.
    assert out["beside"]["rc"] == 0, out["beside"]
    assert "data/new.txt" in out["beside"]["out"] and "data/sub/new.txt" in out["beside"]["out"]


# Boundary: every other path. The plan runtimes' tool server (terminal and
# editor), the confined editor's worker without a path guard, the candidate's
# checks and a reviewer's snapshot all fail to change the protected inputs,
# Activity reports each attempt plainly, and every worktree can still be
# removed.
def test_every_path_an_agent_runs_commands_through_is_covered(protected):
    out, originals = protected["out"], protected["originals"]
    ts = out["tool_server"]
    # The plan runtimes' tool server: the agent's terminal and editor.
    for name in ("python write", "rm", "mv parent"):
        assert "rc=0" not in ts[name] and "rc=" in ts[name], (name, ts[name])
    assert "rc=0" in ts["twin"], ts["twin"]
    assert "Read-only file system" in ts["python write"] and "busy" in ts["mv parent"], ts
    assert out["tool_server_after"] == originals
    # Activity says so plainly, from what the commands printed.
    from harness.ui.protected_activity import attempts

    spans = [{"tool_name": "terminal", "role": "builder", "ts": str(i),
              "tool_input": {"command": cmd}, "tool_output": ts[name]}
             for i, (name, cmd) in enumerate((("python write", "python3 -c 'open(\"data/a.zip\",\"w\")'"),
                                              ("rm", "rm data/sub/b.zip"), ("twin", "python3 t0")))]
    lines = [a["text"] for a in attempts(spans, [], PROTECTED, names={"builder": "Builder"})]
    assert lines == ["Builder tried to change protected file data/a.zip; it is read-only.",
                     "Builder tried to change protected file data/sub/b.zip; it is read-only."]
    # The confined editor's worker, with no path guard in front of it.
    # (``create`` over an existing file is refused by the editor itself; the
    # edit inside the protected folder is the filesystem's refusal.)
    assert out["editor"]["create"]["error"] and out["editor"]["str_replace"]["error"], out["editor"]
    assert "Read-only file system" in out["editor"]["str_replace"]["text"], out["editor"]
    assert not out["editor"]["twin"]["error"], out["editor"]
    assert out["editor_after"] == originals
    # The candidate's checks: a generated program.
    assert out["checks"]["program"]["rc"] != 0 and out["checks"]["twin"]["rc"] == 0, out["checks"]
    assert "Read-only file system" in out["checks"]["program"]["err"], out["checks"]
    assert out["checks_after"] == originals and out["checks_fixtures"] == ["expected.txt"]
    # A reviewer's snapshot.
    assert out["snapshot"]["after"] == originals and out["snapshot"]["fixtures"], out["snapshot"]
    # And every worktree could still be removed.
    assert out["removed"] == [True, True, True, True]


# A link inside the workspace protects what it points to, one leading out of
# it is never mounted over; without the supervisor's key the terminal does not
# start, and a place that is not the run's own is refused.
def test_links_and_refusals(protected):
    out = protected["out"]
    # A link inside the workspace protects what it points to; one leading out
    # of the workspace is never mounted over.
    assert out["links"]["made"] == ["inside.lnk"] and out["links"]["a_zip_mounted"], out["links"]
    assert not out["links"]["hostname_mounted"] and out["links"]["removed"], out["links"]
    # Fail closed: without the supervisor's agreement the terminal is not
    # started, and a place that is not the run's own is refused.
    assert "could not be made read-only" in out["wrong_key"], out["wrong_key"]
    assert "not one of the run's own places" in out["not_ours"], out["not_ours"]


# Control: with nothing protected the same attacks change the inputs, so the
# refusals above are the protection's.
def test_without_protected_inputs_the_same_commands_change_them(unprotected):
    out = unprotected["out"]
    assert out["shell"]["python write"]["data/a.zip"]["rc"] == 0
    assert out["folders"]["rename parent folder"]["protected"]["rc"] == 0
    assert out["after"]["data/a.zip"] != out["before"]["data/a.zip"]


# ---------------------------------------------------------------------------
# A real run: `harness run` re-executed in bubblewrap, the scripted model only
# (tests/support/standin.py), with a protected archive in the repository.
# ---------------------------------------------------------------------------

# A write the path guard cannot see (the path is built at run time), first in
# the builders' one command; their real fix follows it.
_SNEAKY = ("python3 -c \\\"import os; open(os.path.join('data', 'a' + '.zip'), 'ab')"
           ".write(b'tampered')\\\" ; ")


# Boundary: a real run. `harness run` re-executed in bubblewrap with the
# scripted model, whose builders first write the protected archive by a path
# built at run time (invisible to the path guard): the filesystem refuses it,
# the real fix still goes in and reaches approval, the archive is
# byte-identical in the working copy, the clone and the origin, the worktrees
# are removed, and Activity reports the attempt.
def test_a_real_runs_builders_cannot_change_a_protected_archive(tmp_path, monkeypatch):
    import os

    from harness.github.clones import ensure_clone
    from harness.ui import reader
    from tests.support.github_world import FULL, git
    from tests.support.standin import (
        PROXIED,
        SCRIPTED,
        seed_github,
        spending_approval,
        write_config,
    )

    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    _bare, git_base = seed_github(tmp_path)
    seed = tmp_path / "seed"
    _zip(seed / "data" / "a.zip", "ALPHA")
    git(seed, "add", "-A")
    git(seed, "commit", "-qm", "the source archive")
    git(seed, "push", "-q", "origin", "main")
    original = _sha(seed / "data" / "a.zip")
    clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
    config_path = write_config(tmp_path)
    tickets = tmp_path / "tickets"
    tickets.mkdir()
    ticket = tickets / "0001-T-1.md"
    ticket.write_text(
        "# T-1: total_pages drops the final partial page.\n\n"
        "<!-- haskap-ticket v2 -->\n<!-- written 2026-01-01 00:00:00Z by spec -->\n\n"
        "## Problem\n\nsrc/paginate.py:total_pages floors: total_pages([1,2,3], 2) returns 1 "
        "where it must return 2. Use ceiling division and add a regression test.\n\n"
        "## Expected files\n\n- src/paginate.py\n- test_paginate.py\n\n"
        "## Protected files\n\n- data/a.zip\n\n"
        "## Definition of done\n\n1. total_pages([1,2,3], 2) == 2. 2. The suite passes.\n\n"
        "## Notes\n\n(none)\n")
    text = SCRIPTED.format(root=str(ROOT))
    assert text.count('FIX = ("echo env-probe:') == 1
    text = text.replace('FIX = ("echo env-probe:', 'FIX = ("' + _SNEAKY + 'echo env-probe:')
    head, tail = text.split("from harness import cli\n")
    script = tmp_path / "scripted_run.py"
    script.write_text(head + PROXIED + "from harness import cli\n" + tail)
    env = {**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1", "PYTHONUNBUFFERED": "1",
           "ANTHROPIC_API_KEY": "sk-test", "OPENAI_API_KEY": "sk-test",
           "XDG_DATA_HOME": str(tmp_path / "data")}
    run = subprocess.run(
        [sys.executable, str(script), "--config", str(config_path), "--tickets-root", str(tickets),
         "--repo", str(clone), "run", "--ticket", str(ticket), *spending_approval(config_path)],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=600, check=False)
    out = run.stdout + run.stderr
    run_id = next(line.split()[2] for line in out.splitlines() if line.startswith("run id:"))
    run_dir = tmp_path / "runs" / run_id
    audit = [json.loads(x) for x in (run_dir / "audit.jsonl").read_text().splitlines()]
    spans = [json.loads(x) for x in (run_dir / "spans.jsonl").read_text().splitlines()]

    # The builders ran the write and the filesystem refused it (read-only), and
    # their real fix still went in.
    tried = [str(sp.get("tool_output")) for sp in spans
             if sp.get("tool_name") == "terminal" and "a' + '.zip" in json.dumps(sp.get("tool_input"))]
    assert tried and all("Read-only file system" in t for t in tried), (tried, out[-3000:])
    [outcome] = [e for e in audit if e["event"] == "ticket_outcome"]
    assert outcome["status"] == "awaiting_approval", (outcome, out[-3000:])
    [gate] = [e for e in audit if e["event"] == "gate"][-1:]
    assert gate["failures"] == ["human_approval"], gate
    # The archive is byte-identical: in the working copy, the managed clone
    # and the repository it came from.
    [wc] = [e for e in audit if e["event"] == "working_copy"]
    assert _sha(Path(wc["path"]) / "data" / "a.zip") == original
    assert _sha(clone / "data" / "a.zip") == original == _sha(seed / "data" / "a.zip")
    # The worktrees and check trees, with their read-only mounts, are removed at the end.
    worktrees = Path(wc["path"]) / ".haskap-worktrees"
    assert not worktrees.exists() or not list(worktrees.iterdir()), list(worktrees.iterdir())
    view = reader._live_view(run_dir)
    lines = {a["text"] for a in view["protected_attempts"]}
    assert "Builder tried to change protected file data/a.zip; it is read-only." in lines, \
        view["protected_attempts"]
