# tests/crews/test_crews_steps.py
# Purpose: Checks a crew's steps between Haskaps: the files a step travels with
#   (harness.crews.copies: the copy packed and unpacked safely, a teammate's patch checked
#   before Git applies it); the workflow format's "crew" field; step owners in a plan
#   (harness.crews.planning: who may own which step, the crew note); a whole crew step run by
#   the host's real LangGraph run (harness.host.crew_step, offline as tests/host/host_world.py
#   runs it) and offered over the in-memory network to the owner's Haskap, whose run (a stand-in
#   of a finished run's folder) sends back its change and outputs, applied in the host's
#   working copy, where Haskap's checks pass on it; declining, a refusal of anyone else's
#   result, a change that touches .git, moving a step when its owner runs out of usage, each
#   person's Crew work mode, and the yes a new plan version waits for.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import io
import json
import subprocess
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.crews import chat, copies, planning, store
from harness.crews import node as node_mod
from harness.crews import runs as runs_mod
from harness.host import crew_step
from harness.host import workflow as hw
from tests.crews.conftest import befriend, settled, until

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


# ------------------------------------------------------------------ the files a step takes

def test_a_copy_is_packed_and_unpacked_with_only_its_files(tmp_path):
    src = tmp_path / "src"
    (src / "pkg").mkdir(parents=True)
    (src / "pkg" / "a.py").write_text("x = 1\n")
    (src / "run.sh").write_text("echo hi\n")
    (src / "run.sh").chmod(0o755)
    (src / ".git").mkdir()
    (src / ".git" / "config").write_text("[core]\n")
    (src / "link").symlink_to("/etc/passwd")
    files, size = copies.pack(src, tmp_path / "base.tar")
    assert files == 2 and size > 0
    with tarfile.open(tmp_path / "base.tar") as tar:
        names = sorted(tar.getnames())
    assert names == ["pkg", "pkg/a.py", "run.sh"]
    out = tmp_path / "out"
    assert copies.unpack(tmp_path / "base.tar", out) == 2
    assert (out / "pkg" / "a.py").read_text() == "x = 1\n"
    assert (out / "run.sh").stat().st_mode & 0o111


def _tar(path: Path, members: list[tarfile.TarInfo], data: bytes = b"x") -> Path:
    with tarfile.open(path, "w") as tar:
        for info in members:
            if info.isreg():
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
            else:
                tar.addfile(info)
    return path


@pytest.mark.parametrize("name,kind", [("../escape", tarfile.REGTYPE),
                                       ("/abs/file", tarfile.REGTYPE),
                                       (".git/hooks/pre-commit", tarfile.REGTYPE),
                                       ("a/../../b", tarfile.REGTYPE),
                                       ("link", tarfile.SYMTYPE),
                                       ("dev", tarfile.CHRTYPE)])
def test_a_copy_from_a_teammate_cannot_reach_outside_its_folder(tmp_path, name, kind):
    info = tarfile.TarInfo(name)
    info.type = kind
    if kind == tarfile.SYMTYPE:
        info.linkname = "/etc"
    bad = _tar(tmp_path / "bad.tar", [info])
    with pytest.raises(copies.CopyError):
        copies.unpack(bad, tmp_path / "out")
    assert not (tmp_path / "escape").exists() and not (tmp_path / "b").exists()


def test_a_teammates_patch_is_checked_before_it_is_applied():
    ok = (b"diff --git a/app.py b/app.py\nindex 1..2 100644\n--- a/app.py\n+++ b/app.py\n"
          b"@@ -1 +1 @@\n-a\n+b\n")
    assert copies.patch_problem(ok) == ""
    assert "path" in copies.patch_problem(ok.replace(b"app.py", b".git/config"))
    assert "path" in copies.patch_problem(ok.replace(b"a/app.py", b"a/../x"))
    link = (b"diff --git a/l b/l\nnew file mode 120000\nindex 0..1\n--- /dev/null\n+++ b/l\n"
            b"@@ -0,0 +1 @@\n+/etc/passwd\n")
    assert "link" in copies.patch_problem(link)
    renamed = b"diff --git a/x b/y\nrename from x\nrename to ../../y\n"
    assert copies.patch_problem(renamed)
    # A quoted path with Git's octal escapes ("\056git" is ".git") is refused too.
    assert copies.patch_problem(ok.replace(b"a/app.py b/app.py",
                                           b'"a/\\056git/config" "b/\\056git/config"'))


# A working copy that is no repository of its own (a copied project folder) under one that is
# (haskap-data inside a checkout): the change still lands in it, not skipped by Git.
@pytest.mark.parametrize("own_repo", [False, True])
def test_a_teammates_change_applies_to_a_working_copy_inside_another_repository(tmp_path,
                                                                                own_repo):
    subprocess.run([*GIT, "init", "-q", str(tmp_path)], check=True)
    ws = tmp_path / "haskap-data" / "host-runs" / "r" / "workspace"
    ws.mkdir(parents=True)
    (ws / "app.py").write_text("a\n")
    if own_repo:
        subprocess.run([*GIT, "init", "-q", str(ws)], check=True)
    folder = tmp_path / "haskap-data" / "host-runs" / "r" / "host" / "crew" / "fix-1"
    (folder / "result").mkdir(parents=True)
    patch = folder / "result" / copies.RESULT_PATCH
    patch.write_bytes(b"diff --git a/app.py b/app.py\n--- a/app.py\n+++ b/app.py\n"
                      b"@@ -1 +1 @@\n-a\n+b\n"
                      b"diff --git a/new.txt b/new.txt\nnew file mode 100644\n--- /dev/null\n"
                      b"+++ b/new.txt\n@@ -0,0 +1 @@\n+made\n")
    proc = crew_step._apply(ws, folder, patch)
    assert proc.returncode == 0, proc.stderr
    assert (ws / "app.py").read_text() == "b\n" and (ws / "new.txt").read_text() == "made\n"
    assert (ws / ".git").exists() is own_repo


def test_a_result_carries_its_patch_and_outputs(tmp_path):
    out = tmp_path / "notes.md"
    out.write_text("# Notes\n")
    copies.pack_result(tmp_path / "r.tar", {"status": "completed"}, b"PATCH",
                       [{"name": "notes", "kind": "document", "path": str(out)},
                        {"name": "gone", "kind": "document", "path": str(tmp_path / "no")}])
    meta, outputs, patch = copies.unpack_result(tmp_path / "r.tar", tmp_path / "got")
    assert meta["status"] == "completed" and patch
    assert outputs == [{"name": "notes", "kind": "document", "file": "outputs/0-notes.md"}]
    assert (tmp_path / "got" / "change.patch").read_bytes() == b"PATCH"


# ------------------------------------------------------------------ the workflow format

def _crew_node(**kw):
    return {"id": "s1", "type": "entry", "entry": "coder", "entry_point": "solve",
            "crew": {"crew": "crew-" + "a" * 16, "owner": "b" * 64, "name": "Sam"}, **kw}


def _wf(nodes, edges=None):
    return {"format": hw.FORMAT, "name": "t", "start": nodes[0]["id"], "nodes": nodes,
            "edges": edges if edges is not None else [{"from": nodes[0]["id"], "to": "end"}]}


def test_the_workflow_format_names_a_crew_steps_owner():
    wf = hw.parse(_wf([_crew_node()]))
    assert wf.nodes[0].crew.owner == "b" * 64 and wf.nodes[0].crew.name == "Sam"
    for bad in ({"machine": "local"}, {"check": {"of": []}}):
        with pytest.raises(hw.HostWorkflowError, match="crew|check"):
            hw.parse(_wf([_crew_node(**bad)]))
    with pytest.raises(hw.HostWorkflowError):
        hw.parse(_wf([_crew_node(crew={"crew": "crew-x", "owner": "b" * 64})]))


# ------------------------------------------------------------------ a crew

def _crew(haskaps, monkeypatch, *, rules=None):
    ray, sam, ana = haskaps("Ray"), haskaps("Sam"), haskaps("Ana")
    befriend(ray, sam)
    befriend(ray, ana)
    cid = ray.conversation()
    crew_id = ray.node.start_crew(cid, "Hack-26")["id"]
    if rules:
        ray.node.set_rules(crew_id, rules)
    ray.node.bring(crew_id, sam.id)
    ray.node.bring(crew_id, ana.id)
    until(lambda: sam.crew(crew_id) and ana.crew(crew_id))
    settled(ray, [sam, ana], crew_id)
    # (planning reads the UI server's Node: Ray's here.)
    monkeypatch.setattr(node_mod, "_CURRENT", ray.node)
    for h, can in ((sam, ["coder", "researcher"]), (ana, ["coder"])):
        ray.node.peers[h.id] = {"name": h.name, "can": can, "connections": ["codex"],
                                "at": time.time()}
    return ray, sam, ana, cid, crew_id


def test_the_crew_note_says_who_can_run_what(haskaps, monkeypatch):
    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    del ray.node.peers[ana.id]
    note = planning.note(ray.conv(cid))
    assert "Hack-26" in note and "Ray (you, host, lead): this Haskap" in note
    assert "Sam: entries installed: coder, researcher; connections: codex." in note
    assert "Ana: their Haskap has not said what it can run yet" in note
    assert "Changing the plan: People it affects" in note
    # Not a crew, or a member's mirror: no note.
    assert planning.note(ray.conv(ray.conversation())) == ""
    assert planning.note(sam.conv(sam.crew(crew_id)["conversation"])) == ""


def test_step_owners_are_checked_against_the_crew(haskaps, monkeypatch):
    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    doc = ray.conv(cid)
    raw = [{"entry": "coder", "does": "a", "owner": "sam"},
           {"entry": "researcher", "does": "b", "owner": "Ana"},
           {"entry": "coder", "does": "c", "owner": "Eve"},
           {"entry": "coder", "does": "d", "owner": "Ray"},
           {"entry": "coder", "does": "e", "owner": "Sam", "machine": "local"},
           {"entry": "coder", "does": "f", "owner": "Sam", "model": "codex/gpt"},
           {"entry": "scanner", "does": "g", "owner": "Sam"},
           {"entry": "coder", "does": "h"}]
    steps = [{"n": n, "entry": s["entry"], "does": s["does"]} for n, s in enumerate(raw, 1)]
    steps[6]["check"] = {"fail_at": "warning"}
    problems = planning.owners(doc, raw, steps)
    assert steps[0]["owner"] == {"id": sam.id, "name": "Sam", "crew": crew_id}
    assert "owner" not in steps[3] and "owner" not in steps[7]
    # Ana's Haskap does not have researcher, nor Ray's: by the crew's rule (nobody installs)
    # it goes to Sam, whose Haskap has it, saying it was asked for Ana.
    assert steps[1]["owner"] == {"id": sam.id, "name": "Sam", "crew": crew_id}
    assert steps[1]["asked_for"] == {"id": ana.id, "name": "Ana", "entry_name": "researcher",
                                     "on": {"id": sam.id, "name": "Sam"}}
    said = " | ".join(problems)
    assert "step 3: 'Eve' is not in the crew" in said
    assert "step 5: a step on a machine" in said and "step 6:" in said
    assert "step 7: a check runs on this Haskap" in said
    assert len(problems) == 4
    # Outside a crew, an owner is refused.
    other = ray.conv(ray.conversation())
    assert planning.owners(other, raw[:1], steps[:1])[0].startswith("only a crew's")
    # A crew whose rule asks them to install it: still Ana's, marked as needing it installed
    # there (her Haskap asks her; the step waits for her as the crew's rule says).
    ray.node.set_rules(crew_id, {"missing_entry": "install"})
    again = [{"n": 2, "entry": "researcher", "does": "b"}]
    assert planning.owners(ray.conv(cid), [{}, raw[1]], again) == []
    assert again[0]["owner"] == {"id": ana.id, "name": "Ana", "crew": crew_id,
                                 "needs_install": True}


def test_a_plan_step_with_an_owner_becomes_a_crew_node():
    from harness.haskap_agents import planner

    owner = {"id": "b" * 64, "name": "Sam", "crew": "crew-" + "a" * 16}
    wf = planner.plan_to_workflow(
        {"title": "t", "goal": "g", "kill_criteria": ["k"]},
        [{"n": 1, "entry": "coder", "entry_point": "solve", "does": "fix", "owner": owner},
         {"n": 2, "entry": "coder", "entry_point": "solve", "does": "more"}])
    nodes = {n["id"]: n for n in wf["nodes"]}
    first, second = (nodes[planner._nid({"n": k, "entry": "coder"})] for k in (1, 2))
    assert first["crew"] == {"crew": owner["crew"], "owner": owner["id"], "name": "Sam"}
    assert "crew" not in second
    hw.parse(wf)


# ------------------------------------------------------------------ a whole step

# A stand-in of the member's run: what a finished run of the step leaves in its folder (its
# status, the branch its approved change went on, its journal with the outputs it made), with
# ``change`` made in the step's copy of the work.
def _finished_run(runs, root: Path, off: dict, change: dict, *, outcome="completed",
                  budget=False) -> str:
    work = runs._offer_dir(off["step"]) / "work"
    if off["shared"]:
        copies.unpack(runs._offer_dir(off["step"]) / "base.tar", work)
        runs_mod._git_base(work)
        for rel, text in change.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text)
        subprocess.run([*GIT, "-C", str(work), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(work), "commit", "-qm", "step"], check=True)
    commit = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], check=True,
                            capture_output=True, text=True).stdout.strip() if off["shared"] else ""
    run_id = "host-20261203-120000-" + off["step"][:6]
    run_dir = root / run_id
    (run_dir / "host").mkdir(parents=True)
    (run_dir / "host" / "workflow.json").write_text("{}")
    # (The member's run's model: another family than the host run's, as a teammate's own
    # connection often is; the host's reviewers are then of a family other than this one.)
    from tests.host.host_world import REVIEWER

    (run_dir / "host" / "run.json").write_text(json.dumps({"model": REVIEWER}))
    status = ({"status": "paused", "reason": "budget", "detail": "the allowance is used up"}
              if budget else {"status": "ended", "outcome": outcome, "detail": "done there"})
    (run_dir / "host" / "status.json").write_text(json.dumps(status))
    if commit:
        (run_dir / "host" / "applied.json").write_text(json.dumps({"ok": True,
                                                                   "commit": commit}))
    notes = run_dir / "host" / "nodes" / "run-1" / "outputs" / "notes.md"
    notes.parent.mkdir(parents=True)
    notes.write_text("# What I did\nFixed greet.\n")
    (run_dir / "host" / "loop").mkdir()
    with open(run_dir / "host" / "loop" / "journal.jsonl", "w") as f:
        f.write(json.dumps({"event": "started", "op_id": "o1", "node": "run"}) + "\n")
        f.write(json.dumps({"event": "finished", "op_id": "o1", "result": {"outputs": [
            {"name": "notes", "kind": "document",
             "path": notes.relative_to(run_dir).as_posix()}]}}) + "\n")
    return run_id


class _Step:
    # A host run of one crew step owned by ``owner`` (an offline World: tests/host), started
    # in a thread; the host's Haskap (``ray``) finds it through its conversation's runs.
    def __init__(self, tmp_path, monkeypatch, ray, cid, crew_id, owner, *, check=True):
        from tests.host.host_world import REVIEWER, TEST_COMMAND, TEST_ID, World

        monkeypatch.setattr(crew_step, "POLL_SECONDS", 0.05)
        self.world = World(tmp_path / "host", monkeypatch, git=True)
        node = {"id": "fix", "type": "entry", "entry": "coder", "entry_point": "solve",
                "label": "Fix greet", "task": "Make greet say hello, world.",
                "crew": {"crew": crew_id, "owner": owner.id, "name": owner.name}}
        nodes = [node, {"id": "stuck", "type": "end", "outcome": "external_blocker"}]
        edges = [{"from": "fix", "to": "check" if check else "end", "when": ["completed"]},
                 {"from": "fix", "to": "stuck"}]
        if check:
            nodes.append({"id": "check", "type": "check", "of": ["fix"], "kinds": ["files"]})
            edges += [{"from": "check", "to": "end", "when": ["passed"]},
                      {"from": "check", "to": "stuck"}]
        self.data = _wf(nodes, edges)
        self.status: dict = {}
        chat.edit(ray.conversations, cid, lambda c: c.setdefault("runs", []).append(
            {"run_id": self.world.run_id, "folder": str(self.world.run_dir),
             "task_version": 1}))
        monkeypatch.setattr(runs_mod.Runs, "_run_alive", staticmethod(lambda d: True))
        host = self.world.host(self.data, tests=TEST_COMMAND, reviewers=(REVIEWER,),
                               fail_to_pass=(TEST_ID,))
        self.thread = threading.Thread(target=lambda: self.status.update(host.start()),
                                       daemon=True)
        self.thread.start()
        self.folder = crew_step.folder_of(self.world.run_dir / "host", "fix", 1)
        until(lambda: (self.folder / crew_step.REQUEST).is_file())

    @property
    def step(self) -> str:
        return json.loads((self.folder / crew_step.REQUEST).read_text())["step"]

    def done(self, *nodes, seconds=60.0) -> dict:
        def go():
            for n in nodes:
                n.deliver()
            return not self.thread.is_alive()
        until(go, seconds)
        return self.status


def _member_runs(h, tmp_path, monkeypatch, change, **kw):
    root = tmp_path / f"{h.name}-runs"
    root.mkdir()
    h.node.state = SimpleNamespace(host_runs_root=str(root))
    started = []

    def start(off, doc):
        started.append(off)
        return _finished_run(h.node.runs, root, off, change, **kw)
    monkeypatch.setattr(h.node.runs, "_start", start)
    return started


def test_a_crew_step_runs_on_its_owners_haskap_and_its_change_comes_back(
        haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import APP, FIXED

    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch)
    started = _member_runs(sam, tmp_path, monkeypatch, {"app.py": FIXED})
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam)
    req = json.loads((run.folder / crew_step.REQUEST).read_text())
    assert req["owner"] == sam.id and req["shared"] is True and req["base_files"] == 2
    assert "Make greet say hello, world." in req["task"]
    # Ray's Haskap offers it to Sam's, with the copy; Sam's Crew work mode is Ask: it waits.
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    off = sam.node.runs.offers(crew_id)[0]
    assert off["state"] == "asked" and off["label"] == "Fix greet" and off["entry"] == "coder"
    view = sam.node.crew_view(crew_id)
    assert view["offers"][0]["open"] and view["work_mode"] == "ask"
    assert json.loads((run.folder / "sent.json").read_text())["to"] == sam.id
    # Delivering again offers nothing twice.
    ray.node.deliver()
    assert len(sam.node.runs.offers(crew_id)) == 1
    sam.node.runs.accept(off["step"])
    assert started and started[0]["task"].startswith("Make greet say hello, world.")
    status = run.done(ray.node, sam.node)
    # Applied in the host's working copy, where Haskap's checks (the tests) passed on it.
    steps = [e for e in run.world.events() if type(e).__name__ == "HostStep"]
    assert status["status"] == "ended" and status["outcome"] == "completed", (status, steps)
    assert (run.world.workspace / "app.py").read_text() == FIXED != APP
    assert status["trail"] == ["fix", "check"]
    got = json.loads((run.folder / "result" / "result.json").read_text())
    assert got["by"] == sam.id and got["by_name"] == "Sam" and got["status"] == "completed"
    finished = [json.loads(x) for x in (run.world.run_dir / "host" / "loop" / "journal.jsonl")
                .read_text().splitlines() if '"finished"' in x]
    fix = next(x["result"] for x in finished if x["result"].get("crew"))
    assert fix["crew"] == {"owner": sam.id, "name": "Sam"} and fix["shared"] is True
    notes = run.world.run_dir / fix["outputs"][0]["path"]
    assert notes.read_text().startswith("# What I did") and fix["outputs"][0]["kind"] == "document"
    assert sam.node.runs.offers(crew_id)[0]["state"] == "sent"
    lines = [m["text"] for m in ray.conv(cid)["messages"] if m.get("crew_notice")]
    assert "The step “Fix greet” went to Sam's Haskap." in lines
    assert "Sam accepted the step “Fix greet”." in lines
    assert "Sam's Haskap finished the step “Fix greet”." in lines
    # (Nothing of the copy is left behind on Sam's Haskap but the work itself.)
    assert not (sam.node.runs._offer_dir(off["step"]) / "base.tar").exists()


def test_checks_pass_mode_starts_a_step_for_you_and_a_decline_ends_it(
        haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED

    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    started = _member_runs(sam, tmp_path, monkeypatch, {"app.py": FIXED})
    sam.node.runs.set_mode(crew_id, "auto_checks")
    with pytest.raises(store.CrewsError, match="at most"):
        sam.node.runs.set_mode(crew_id, "full_auto")      # the crew's most: Checks pass
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    status = run.done(ray.node, sam.node)
    assert started and status["outcome"] == "completed"
    assert sam.node.runs.offers(crew_id)[0]["auto"] is True
    # Ana declines hers: the run's step fails, saying who.
    run2 = _Step(tmp_path / "2", monkeypatch, ray, cid, crew_id, ana, check=False)
    until(lambda: (ray.node.deliver(), ana.node.runs.offers(crew_id))[-1])
    ana.node.runs.decline(ana.node.runs.offers(crew_id)[0]["step"], "busy today")
    status = run2.done(ray.node, ana.node)
    assert status["outcome"] == "external_blocker" and status["trail"] == ["fix", "stuck"]
    got = json.loads((run2.folder / "result" / "result.json").read_text())
    assert got["status"] == "failed" and "Ana declined it: busy today" in got["detail"]


def test_only_the_owner_answers_for_a_step_and_a_change_to_git_is_refused(
        haskaps, monkeypatch, tmp_path):
    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    step = run.step
    # Ana is in the crew but the step is Sam's.
    out = ana.node.send(ray.id, {"t": "step.result", "crew": crew_id, "step": step,
                                 "status": "failed", "detail": "x"})
    assert out["ok"] is False and "not yours" in out["error"]
    # An offer from anyone but the crew's host is refused: Sam's Haskap does not even take
    # Ana's connection (she is not one of Sam's people, nor the crew's host).
    from harness.crews import transport

    with pytest.raises(transport.Unreachable):
        ana.node.send(sam.id, {"t": "step.offer", "crew": crew_id, "step": "1" * 16,
                               "node": "x", "entry": "coder"})
    befriend(ana, sam)
    out = ana.node.send(sam.id, {"t": "step.offer", "crew": crew_id, "step": "1" * 16,
                                 "node": "x", "entry": "coder"})
    assert out["ok"] is False and "only the crew's host" in out["error"]
    # Sam's result touches .git: nothing is applied, and the step fails saying so.
    patch = (b"diff --git a/.git/hooks/post-checkout b/.git/hooks/post-checkout\nnew file mode "
             b"100755\nindex 0000000..1111111\n--- /dev/null\n+++ b/.git/hooks/post-checkout\n"
             b"@@ -0,0 +1 @@\n+echo pwned\n")
    tar = tmp_path / "evil.tar"
    copies.pack_result(tar, {"status": "completed"}, patch, [])
    out = sam.node.send(ray.id, {"t": "step.result", "crew": crew_id, "step": step,
                                 "status": "completed", "detail": "", "model": ""}, tar)
    assert out["ok"] is True
    status = run.done(ray.node)
    assert status["outcome"] == "external_blocker"
    got = json.loads((run.folder / "result" / "result.json").read_text())
    assert got["status"] == "completed"           # (what came back; the run refused it)
    finished = (run.world.run_dir / "host" / "loop" / "journal.jsonl").read_text()
    assert "change was not taken" in finished and ".git/hooks" in finished
    assert not (run.world.workspace / ".git" / "hooks" / "post-checkout").exists()


def test_a_step_moves_to_a_teammate_when_its_owner_runs_out_of_usage(
        haskaps, monkeypatch, tmp_path):
    from tests.host.host_world import FIXED

    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    _member_runs(sam, tmp_path, monkeypatch, {"app.py": FIXED}, budget=True)
    _member_runs(ana, tmp_path, monkeypatch, {"app.py": FIXED})
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    sam.node.runs.accept(sam.node.runs.offers(crew_id)[0]["step"])
    # Sam's run pauses out of usage: Ray's Haskap moves the step to Ana's.
    until(lambda: (sam.node.deliver(), ray.node.deliver(), ana.node.runs.offers(crew_id))[-1])
    assert sam.node.runs.offers(crew_id)[0]["state"] == "cancelled"
    sent = json.loads((run.folder / "sent.json").read_text())
    assert sent["to"] == ana.id and sent["moved_from"] == sam.id and sent["tried"] == [sam.id]
    ana.node.runs.accept(ana.node.runs.offers(crew_id)[0]["step"])
    status = run.done(ray.node, ana.node, sam.node)
    assert status["outcome"] == "completed", status
    assert json.loads((run.folder / "result" / "result.json").read_text())["by"] == ana.id
    lines = [m["text"] for m in ray.conv(cid)["messages"] if m.get("crew_notice")]
    assert ("Sam ran out of usage on the step “Fix greet”: it moves to Ana's Haskap."
            in lines)


def test_with_moving_off_a_step_waits_for_its_owner(haskaps, monkeypatch, tmp_path):
    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch, rules={"move_steps": "off"})
    _member_runs(sam, tmp_path, monkeypatch, {"app.py": "x"}, budget=True)
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    sam.node.runs.accept(sam.node.runs.offers(crew_id)[0]["step"])

    def said():
        sam.node.deliver()
        return any("moving steps is off" in m["text"] for m in ray.conv(cid)["messages"])
    until(said)
    assert not ana.node.runs.offers(crew_id)
    assert json.loads((run.folder / "sent.json").read_text())["to"] == sam.id
    (run.folder / "result").mkdir()
    (run.folder / "result" / "result.json").write_text(json.dumps({"status": "failed"}))
    run.done()


def test_a_paused_owner_is_not_offered_a_step_until_they_go_on(haskaps, monkeypatch, tmp_path):
    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch)
    sam.node.pause(crew_id, "mine", True)
    until(lambda: sam.id in ray.crew(crew_id)["pause"]["people"])
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    ray.node.deliver()
    assert json.loads((run.folder / "status.json").read_text())["state"] == "paused"
    assert not sam.node.runs.offers(crew_id)
    sam.node.pause(crew_id, "mine", False)
    until(lambda: sam.id not in ray.crew(crew_id)["pause"]["people"])
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    (run.folder / "result").mkdir()
    (run.folder / "result" / "result.json").write_text(json.dumps({"status": "failed"}))
    run.done()


def test_a_stopped_run_takes_its_offer_back(haskaps, monkeypatch, tmp_path):
    ray, sam, _ana, cid, crew_id = _crew(haskaps, monkeypatch)
    run = _Step(tmp_path, monkeypatch, ray, cid, crew_id, sam, check=False)
    until(lambda: (ray.node.deliver(), sam.node.runs.offers(crew_id))[-1])
    monkeypatch.setattr(runs_mod.Runs, "_run_alive", staticmethod(lambda d: False))
    # (A round already under way skips this one; the next takes it.)
    until(lambda: (ray.node.deliver(), (run.folder / crew_step.CANCELLED).is_file())[-1])
    until(lambda: sam.node.runs.offers(crew_id)[0]["state"] == "cancelled")
    (run.folder / "result").mkdir()
    (run.folder / "result" / "result.json").write_text(json.dumps({"status": "failed"}))
    run.done()


# ------------------------------------------------------------------ votes

def test_a_new_plan_version_waits_for_the_yes_its_rule_asks(haskaps, monkeypatch):
    from harness.ui import plan_runs

    ray, sam, ana, cid, crew_id = _crew(haskaps, monkeypatch)
    plan = [{"n": 1, "entry": "coder", "does": "fix",
             "owner": {"id": sam.id, "name": "Sam", "crew": crew_id}},
            {"n": 2, "entry": "coder", "does": "test"}]
    chat.edit(ray.conversations, cid, lambda c: c.update(
        task={"title": "Pantry Pal", "version": 1}, plan=plan))
    votes = ray.crew(crew_id)["votes"]
    # People it affects: Sam, whose step it adds (the host counts as a yes when it starts).
    assert votes == {"version": 1, "needed": [sam.id], "yes": []}
    assert plan_runs.crew_yes_blocker(ray.conv(cid), 1).startswith("Waiting for a yes from Sam")
    until(lambda: sam.node.crew_view(crew_id)["vote"]["yours"])
    v = sam.node.runs.vote(crew_id, 1, True)
    assert ray.crew(crew_id)["votes"]["yes"] == [sam.id]
    assert plan_runs.crew_yes_blocker(ray.conv(cid), 1) == ""
    until(lambda: sam.node.crew_view(crew_id)["vote"]["said"])
    assert v["vote"]["version"] == 1
    with pytest.raises(store.CrewsError, match="no longer"):
        ana.node.runs.vote(crew_id, 7, True)
    # Everyone: a new version needs Sam's and Ana's yes again.
    ray.node.set_rules(crew_id, {"plan_change": "everyone"})
    chat.edit(ray.conversations, cid, lambda c: c.update(
        task={"title": "Pantry Pal", "version": 2}, plan=plan[:1]))
    assert ray.crew(crew_id)["votes"]["needed"] == [ray.id, sam.id, ana.id]
    said = plan_runs.crew_yes_blocker(ray.conv(cid), 2)
    assert "Sam and Ana" in said and "Everyone" in said
    ana.node.runs.vote(crew_id, 2, True)
    sam.node.runs.vote(crew_id, 2, True)
    sam.node.runs.vote(crew_id, 2, False)
    assert "Sam" in plan_runs.crew_yes_blocker(ray.conv(cid), 2)
    lines = [m["text"] for m in ray.conv(cid)["messages"] if m.get("crew_notice")]
    assert "Sam took back their yes to plan version 2." in lines
