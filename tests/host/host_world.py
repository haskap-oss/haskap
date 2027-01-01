# tests/host/host_world.py
# Purpose: A small offline world for the LangGraph host's tests: a stand-in catalog (two
#   entries and a host agent), a stand-in for harness.entries.run.run_entry that does what
#   a test scripts (writes outputs and changes, emits the adapter events, ends completed or
#   failed, writes a reviewer's verdict file, answers a reviewing turn of Haskap's
#   candidate checks with the review the test gives), a real budget ledger behind a stand-in
#   proxy, and a run folder with a working copy (with git=True: a clone of a real Git
#   repository holding a tiny Python project and its tests). Everything around run_entry is
#   real: the host's graph and checkpoint, harness.entries.step.run_in's budget admission
#   and adapter events, the candidate checks (git, the sandboxed tests, the gate), the
#   journal and the audit log.
#   Besides, a folder that is swapped for a link while something goes over it (swapping).
# Used by: tests/host/test_host_graph.py, tests/host/test_host_cli.py,
#   tests/host/test_host_checks.py, tests/host/test_result_checks.py.

from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

from harness.entries import broker, registry
from harness.entries import run as entry_run
from harness.entries import step as entry_step
from harness.entries.contract import Outcome, OutputFile
from harness.host import graph
from harness.host import workflow as hw
from harness.record import events
from harness.record.audit import AuditLog
from harness.record.budget import Ledger

MODEL = "anthropic/claude-haiku-5-5"
# A reviewer of another family than MODEL's.
REVIEWER = "openai/gpt-6-luna"
# The tiny project a git world's repository holds: greet() is wrong, and its test (failing
# on the base) says what it should return.
APP = "def greet():\n    return 'hello'\n"
FIXED = "def greet():\n    return 'hello, world'\n"
TEST = ("from app import greet\n\n\ndef test_greet():\n"
        "    assert greet() == 'hello, world'\n")
TEST_ID = "tests/test_app.py::test_greet"
TEST_COMMAND = "python -m pytest -q -p no:cacheprovider"


# Makes a Git repository at path holding files ({relative path: text}), committed.
# Returns: path.
def git_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True)
    for rel, text in files.items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_bytes(text.encode())     # as given (not CRLF on Windows)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-C", str(path)]
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "base"], check=True)
    return path


# While it lasts, folder ``at`` is again and again taken away and a link to ``to`` put in its place, as an agent that
#   works in the folder above could.
@contextlib.contextmanager
def swapping(at: Path, to: Path):
    real, link, done = to.with_name(".real"), to.with_name(".link"), threading.Event()
    os.symlink(to, link)
    # (On Linux both change places in one step, so that one of them is always there.)
    change = getattr(ctypes.CDLL(None), "renameat2", None) if sys.platform == "linux" else None

    def swap() -> None:
        while not done.is_set():
            if change is not None:
                for _ in range(2):
                    change(-100, os.fsencode(at), -100, os.fsencode(link), 2)
                continue
            os.rename(at, real)
            os.rename(link, at)
            os.rename(at, link)
            os.rename(real, at)

    thread = threading.Thread(target=swap, daemon=True)
    thread.start()
    try:
        yield
    finally:
        done.set()
        thread.join()
        link.unlink()


def _point(pid: str, *outs: tuple[str, str, bool, str], findings: str = ""):
    return SimpleNamespace(id=pid, inputs=(), outputs=[SimpleNamespace(name=n, kind=k, required=r,
                                                                       glob=g)
                                                       for n, k, r, g in outs],
                           check=SimpleNamespace(findings=findings) if findings else None)


def _entry(eid: str, kind: str, *points):
    m = SimpleNamespace(id=eid, name=eid.title(), kind=kind, summary=f"{eid} does work",
                        entry_points=list(points), usage=(),
                        network=SimpleNamespace(target="none"), pack=None,
                        models=SimpleNamespace(connections={"api_key": "proxy",
                                                            "claude_sub": "native"}))
    return SimpleNamespace(id=eid, manifest=m)


# The stand-in catalog: a coding entry, a research entry, a host agent and a scanner.
CATALOG = {
    "coder": _entry("coder", "own-client",
                    _point("solve", ("change", "files", True, ""),
                           ("notes", "document", False, "notes.md"))),
    "researcher": _entry("researcher", "own-client",
                         _point("report", ("report", "report", True, "report.md"))),
    "claude-code": _entry("claude-code", "host-agent",
                          _point("change", ("change", "files", True, ""))),
    # A scanner whose entry point can act as a check (its findings, SARIF).
    "scanner": _entry("scanner", "own-client",
                      _point("scan", ("findings", "scan-findings", True, "findings.sarif.json"),
                             findings="findings")),
}


# One scripted run of an entry: what it ends as, the files it writes in its outputs folder
# and its working copy, and a verdict file it writes for a reviewing turn; its agent's last words
# (said), what it told Haskap of not doing the work (cannot), what its host agent's own record of
# events holds (stream: {file name: [events]}), the failure its last request ended on (failure) and what
# the person is told beside how it ended (told, sayings).
def act(status: str = "completed", outputs: dict | None = None,
        workspace: dict | None = None, verdict: str = "", note: str = "",
        refused: str = "", said: str = "", cannot: dict | None = None,
        stream: dict | None = None, failure=None, told: tuple = ()) -> dict:
    return {"status": status, "outputs": outputs or {}, "workspace": workspace or {},
            "verdict": verdict, "note": note, "refused": refused, "said": said, "cannot": cannot,
            "stream": stream or {}, "failure": failure, "told": told}


# Answers the questions run ``run_dir`` asks the person, one after another, with ``answers``: the label
#   of a choice (with a note after "::"), or words of one's own. Returns: the questions asked, as they
#   come (each also with "shown", as the run page gives it).
def answering(run_dir: Path, *answers: str) -> list[dict]:
    from harness.entries import ask_person
    from harness.ui import host_runs

    asked: list[dict] = []

    def work() -> None:
        for a in answers:
            while not (got := ask_person.pending(run_dir)):
                time.sleep(0.02)
            q = got[0]
            asked.append({**q, "shown": host_runs.asking_of(run_dir)[0]})
            label, _, note = a.partition("::")
            k = next((k for k, c in enumerate(q["choices"]) if c["label"] == label), None)
            ask_person.answer(run_dir, q["id"], note if k is not None else a, k)
            while any(p["id"] == q["id"] for p in ask_person.pending(run_dir)):
                time.sleep(0.02)
    threading.Thread(target=work, daemon=True).start()
    return asked


# Returns: A passing, evidence-backed verdict on the packet ``user`` (what a result's
#   reviewer is shown): it quotes the first line of output 1's text, or names output 1's
#   facts.
def passing_review(user: str) -> str:
    quote = ""
    if "Its text:\n<<<\n" in user:
        body = user.split("Its text:\n<<<\n", 1)[1]
        quote = next((ln.strip() for ln in body.splitlines() if ln.strip()), "")
    return json.dumps({"verdict": "pass", "reasoning": "it does what the task asks",
                       "checked": ["the result against the task"], "findings": [],
                       "evidence": [{"output": "output 1", "quote": quote,
                                     "observed": "what the task asks for"}]})


class World:

    # Sets up the stand-ins with monkeypatch, the run folder (with a working copy holding
    # one file; with git, a clone of the person's repository self.repo holding APP and
    # TEST) and a ledger whose ceiling is ``ceiling`` USD.
    def __init__(self, tmp_path: Path, monkeypatch, *, ceiling: float = 5.0,
                 git: bool = False) -> None:
        from harness.host import cli as host_cli
        from harness.runtime import host_git

        self.root = tmp_path / "runs"
        self.run_id = "host-test"
        self.run_dir = self.root / self.run_id
        self.audit = AuditLog(self.root, self.run_id)
        self.workspace = self.run_dir / graph.HOST_DIR / "workspace"
        self.repo, self.base = None, ""
        if git:
            self.repo = git_repo(tmp_path / "repo", {"app.py": APP, "tests/test_app.py": TEST})
            self.workspace.parent.mkdir(parents=True)
            host_cli.working_copy(self.repo, self.workspace)
            self.base = host_git.out(self.workspace, "rev-parse", "HEAD").strip()
        else:
            self.workspace.mkdir(parents=True)
            (self.workspace / "app.py").write_text("print('hello')\n", encoding="utf-8")
        # What a reviewing turn writes as its verdict ({"verdict", "reasoning", ...}); None
        # writes none.
        self.review: dict | None = {"verdict": "pass", "reasoning": "greet now returns what "
                                    "its test asks, and nothing else changed"}
        # What the next reviewing turns do instead (act()s: one that refuses writes no verdict).
        self.review_acts: list[dict] = []
        self.ledger = Ledger(run_usd_ceiling=ceiling)
        self.failures: dict = {}
        self.proxy = SimpleNamespace(state=SimpleNamespace(ledger=self.ledger, calls=[],
                                                           ended_failure=self.failures.get),
                                     base_url="http://127.0.0.1:4321")
        # entry id -> a function of its call number (0, 1, ...) giving an act().
        self.script: dict[str, Callable[[int], dict]] = {}
        self.calls: list[dict] = []
        # The host agent a skill pack is said to run on.
        self.pack_host = ""
        # A cost charged to the ledger by every entry run (as the proxy would).
        self.cost = 0.0
        # Raised by run_entry for an entry id (a crash), once.
        self.crash: dict[str, BaseException] = {}
        # The review by another model family of a result that is not a code change
        # (harness.checks.review): each request it makes ({"model", "user", "images"}),
        # answered by result_answer(user) (None: a request that fails); no connected plan
        # is read.
        from harness.checks import review as result_review

        self.result_asks: list[dict] = []
        # The call of the step at work in this thread (steps at the same time each have their own).
        self.mine = threading.local()
        self.result_answer: Callable[[str], str | None] = passing_review
        monkeypatch.setattr(result_review, "ask", self._result_ask)
        monkeypatch.setattr(result_review, "connected", list)
        monkeypatch.setattr(registry, "get", lambda eid, base=None: CATALOG.get(eid))
        monkeypatch.setattr(entry_run, "run_entry", self._run_entry)
        monkeypatch.setattr(entry_step, "_risk_checker", lambda run_dir, *_: object())
        monkeypatch.setenv(broker.SOCKET_ENV, "/tmp/haskap-host-test.sock")

    # The stand-in for harness.checks.review.ask: records the request, answers it with
    # result_answer.
    def _result_ask(self, *, model, call_id, user, images, agent, **_kw):
        from harness.checks import review as result_review

        self.result_asks.append({"model": model, "user": user, "images": images,
                                 "call_id": call_id})
        text = self.result_answer(user)
        if text is None:
            raise result_review.ReviewError("the reviewer's request failed: status 502")
        return text, {"connection": model.split("/", 1)[0], "model": model,
                      "answered_model": model.split("/", 1)[1], "grant_id": "g-review",
                      "request_id": f"req-{len(self.result_asks)}"}

    # The stand-in for harness.entries.run.run_entry.
    def _run_entry(self, entry_id, entry_point_id, *, outputs_dir, workspace, inputs,
                   on_event, call_id, model, **_kw) -> Outcome:
        if entry_id in self.crash:
            raise self.crash.pop(entry_id)
        n = sum(1 for c in self.calls if c["entry"] == entry_id and not c["review"])
        task = Path(inputs["task"]).read_text(encoding="utf-8")
        review = "You are an independent reviewer" in task
        self.mine.call = {"entry": entry_id, "entry_point": entry_point_id, "task": task,
                          "call_id": call_id, "model": model, "workspace": Path(workspace),
                          "review": review, "inputs": dict(inputs), "kw": dict(_kw)}
        self.calls.append(self.mine.call)
        grant = f"g-{len(self.calls)}"
        if review:
            from harness.host import checks

            a = self.review_acts.pop(0) if self.review_acts else act()
            if self.review is not None and not a["said"] and not a["cannot"]:
                (Path(workspace) / checks.REVIEW_FILE).write_text(json.dumps(self.review), encoding="utf-8")
        else:
            a = self.script.get(entry_id, lambda _n: act())(n)
        on_event({"event": "adapter_started", "entry_id": entry_id,
                  "entry_point": entry_point_id, "commit": "abc", "connection": "api_key",
                  "model": model, "grant_id": grant,
                  **({"host": self.pack_host} if self.pack_host else {})})
        outs = []
        for name, (kind, rel, text) in a["outputs"].items():
            p = Path(outputs_dir) / rel
            p.write_bytes(text.encode())      # the bytes hashed (text mode writes CRLF on Windows)
            outs.append(OutputFile(name=name, kind=kind, path=p,
                                   sha256=hashlib.sha256(text.encode()).hexdigest()))
        for rel, text in a["workspace"].items():
            (Path(workspace) / rel).parent.mkdir(parents=True, exist_ok=True)
            (Path(workspace) / rel).write_bytes(text.encode())   # as given, as git_repo
        if a["verdict"]:
            (Path(workspace) / hw.VERDICT_FILE).write_text(
                json.dumps({"verdict": a["verdict"], "note": a["note"]}), encoding="utf-8")
        if self.cost:
            self.ledger.charge(stage="build", role="builder", cost_usd=self.cost)
        if a.get("refused"):
            # The proxy refused a request at the allowance while it ran.
            self.ledger.refusals.append(a["refused"])
        for name, rows in a["stream"].items():
            Path(_kw["scratch"], name).write_text("".join(json.dumps(r) + "\n" for r in rows),
                                                 encoding="utf-8")
        if a["failure"] is not None:
            self.failures[call_id] = a["failure"]
        outcome = Outcome(status=a["status"], outputs=tuple(outs), detail=a["note"], said=a["said"],
                          cannot=a["cannot"], told=a["told"])
        on_event({"event": "adapter_finished", "entry_id": entry_id,
                  "entry_point": entry_point_id, "status": outcome.status,
                  "detail": outcome.detail,
                  "outputs": [{"name": o.name, "kind": o.kind, "path": str(o.path),
                               "sha256": o.sha256} for o in outs],
                  "problems": [], "grant_id": grant})
        return outcome

    # Returns: A Host for the workflow data on this world's run folder (a fresh one each
    #   time, as a new process would make).
    #   kw are more HostRun fields (the candidate checks' settings).
    def host(self, data: dict, *, record=None, model: str = MODEL, **kw) -> graph.Host:
        run = graph.HostRun(run_dir=self.run_dir, run_id=self.run_id,
                            workflow=hw.parse(data), route=model.split("/")[0], model=model,
                            record=record or self.audit.record, disk=self.audit.disk, proxy=self.proxy,
                            workspace=self.workspace, repo=self.repo, base=self.base, **kw)
        return graph.Host(run)

    # Gives the run a new allowance (as a resume with --max-usd does: a new ledger carrying
    # what was spent).
    def raise_allowance(self, usd: float) -> None:
        prior = self.ledger.summary()
        self.ledger = Ledger(run_usd_ceiling=usd)
        self.ledger.carry(prior)
        self.proxy.state.ledger = self.ledger

    # Returns: The run's audit events, parsed strictly.
    def events(self) -> list[events.AuditEvent]:
        return [events.parse(r) for r in self.audit.entries()]

    # Returns: The names of the host_step events' nodes, in order.
    def steps(self) -> list[str]:
        return [e.node for e in self.events() if isinstance(e, events.HostStep)]

    # Returns: How many times entry eid was run (reviewing turns not counted).
    def ran(self, eid: str) -> int:
        return sum(1 for c in self.calls if c["entry"] == eid and not c["review"])

    # Returns: The reviewing turns run, in order.
    def reviews(self) -> list[dict]:
        return [c for c in self.calls if c["review"]]
