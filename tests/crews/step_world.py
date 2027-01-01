# tests/crews/step_world.py
# Purpose: A crew whose steps run between Haskaps, for the Crews tests: Ray hosts, Sam's Haskap
#   can run Coder and Researcher, Ana's Coder (crew_with_steps); a host run of one crew step
#   ("Fix greet", owned by someone) on the host's real LangGraph run, offline as
#   tests/host/host_world.py runs it (Step); and a member's run of an offered step, a stand-in
#   of a finished run's folder (member_runs, finished_run).
# Used by: tests/crews/test_crews_steps.py, test_crews_installs.py, test_crews_no_install.py,
#   test_crews_hardening.py.

from __future__ import annotations

import json
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from harness.crews import chat, copies
from harness.crews import node as node_mod
from harness.crews import runs as runs_mod
from harness.host import crew_step
from harness.host import workflow as hw
from tests.crews.conftest import befriend, settled, until

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid"]


def workflow(nodes, edges=None):
    return {"format": hw.FORMAT, "name": "t", "start": nodes[0]["id"], "nodes": nodes,
            "edges": edges if edges is not None else [{"from": nodes[0]["id"], "to": "end"}]}


def crew_with_steps(haskaps, monkeypatch, *, rules=None):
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


def finished_run(runs, root: Path, off: dict, change: dict, *, outcome="completed",
                  budget=False) -> str:
    work = runs._offer_dir(off["step"]) / "work"
    if off["shared"]:
        copies.unpack(runs._offer_dir(off["step"]) / "base.tar", work)
        runs_mod._git_base(work)
        for rel, text in change.items():
            (work / rel).parent.mkdir(parents=True, exist_ok=True)
            (work / rel).write_text(text, encoding="utf-8")
        subprocess.run([*GIT, "-C", str(work), "add", "-A"], check=True)
        subprocess.run([*GIT, "-C", str(work), "commit", "-qm", "step"], check=True)
    commit = subprocess.run(["git", "-C", str(work), "rev-parse", "HEAD"], check=True,
                            capture_output=True, text=True).stdout.strip() if off["shared"] else ""
    run_id = "host-20261203-120000-" + off["step"][:6]
    run_dir = root / run_id
    (run_dir / "host").mkdir(parents=True)
    (run_dir / "host" / "workflow.json").write_text("{}", encoding="utf-8")
    # (The member's run's model: another family than the host run's, as a teammate's own
    # connection often is; the host's reviewers are then of a family other than this one.)
    from tests.host.host_world import REVIEWER

    (run_dir / "host" / "run.json").write_text(json.dumps({"model": REVIEWER}), encoding="utf-8")
    status = ({"status": "paused", "reason": "budget", "detail": "the allowance is used up"}
              if budget else {"status": "ended", "outcome": outcome, "detail": "done there"})
    (run_dir / "host" / "status.json").write_text(json.dumps(status), encoding="utf-8")
    if commit:
        (run_dir / "host" / "applied.json").write_text(json.dumps({"ok": True,
                                                                   "commit": commit}), encoding="utf-8")
    notes = run_dir / "host" / "nodes" / "run-1" / "outputs" / "notes.md"
    notes.parent.mkdir(parents=True)
    notes.write_text("# What I did\nFixed greet.\n", encoding="utf-8")
    (run_dir / "host" / "loop").mkdir()
    with open(run_dir / "host" / "loop" / "journal.jsonl", "w", encoding="utf-8") as f:
        f.write(json.dumps({"event": "started", "op_id": "o1", "node": "run"}) + "\n")
        f.write(json.dumps({"event": "finished", "op_id": "o1", "result": {"outputs": [
            {"name": "notes", "kind": "document",
             "path": notes.relative_to(run_dir).as_posix()}]}}) + "\n")
    return run_id


class Step:
    # A host run of one crew step owned by ``owner`` (an offline World: tests/host), started
    # in a thread; the host's Haskap (``ray``) finds it through its conversation's runs. Its entry
    # and entry point are ``does``, and it is asked ``task``.
    def __init__(self, tmp_path, monkeypatch, ray, cid, crew_id, owner, *, check=True,
                 does=("coder", "solve"), task="Make greet say hello, world."):
        from tests.host.host_world import REVIEWER, TEST_COMMAND, TEST_ID, World

        monkeypatch.setattr(crew_step, "POLL_SECONDS", 0.05)
        self.world = World(tmp_path / "host", monkeypatch, git=True)
        node = {"id": "fix", "type": "entry", "entry": does[0], "entry_point": does[1],
                "label": "Fix greet", "task": task,
                "crew": {"crew": crew_id, "owner": owner.id, "name": owner.name}}
        nodes = [node, {"id": "stuck", "type": "end", "outcome": "external_blocker"}]
        edges = [{"from": "fix", "to": "check" if check else "end", "when": ["completed"]},
                 {"from": "fix", "to": "stuck"}]
        if check:
            nodes.append({"id": "check", "type": "check", "of": ["fix"], "kinds": ["files"]})
            edges += [{"from": "check", "to": "end", "when": ["passed"]},
                      {"from": "check", "to": "stuck"}]
        self.data = workflow(nodes, edges)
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
        return json.loads((self.folder / crew_step.REQUEST).read_text(encoding="utf-8"))["step"]

    def done(self, *nodes, seconds=60.0) -> dict:
        def go():
            for n in nodes:
                n.deliver()
            return not self.thread.is_alive()
        until(go, seconds)
        return self.status


def member_runs(h, tmp_path, monkeypatch, change, **kw):
    root = tmp_path / f"{h.name}-runs"
    root.mkdir()
    h.node.state = SimpleNamespace(host_runs_root=str(root))
    started = []

    def start(off, doc):
        started.append(off)
        return finished_run(h.node.runs, root, off, change, **kw)
    monkeypatch.setattr(h.node.runs, "_start", start)
    return started


# Returns: The state the owner's Haskap last said of ``run``'s step ("" before any).
def step_state(run) -> str:
    try:
        return json.loads((run.folder / "status.json").read_text(encoding="utf-8"))["state"]
    except (OSError, ValueError):
        return ""
