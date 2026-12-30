# tests/entries/test_spec_kit_github.py
# Purpose: spec-kit's "github" workflow step (a label on an issue or a pull request) against a stand-in
#   of GitHub: read with the token the person connected, the label put on only on their yes, nothing
#   but the step's own two requests ever sent (adapters/spec_kit_adapter/sender.py); and in the real
#   jail with the pinned specify, whose workflow finds the person's token nowhere.
# Used by: pytest (scripts/run_tests.py collects it). The jailed run is skipped where spec-kit, openssl
#   or a sandbox is missing.

from __future__ import annotations

import json
import subprocess
import sys
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace

import pytest

from adapters.spec_kit_adapter import sender
from adapters.spec_kit_adapter.shim import haskap_github_step
from harness.entries import accounts, registry, senders
from tests.entries import test_spec_kit_adapter as sk
from tests.support import agent_runs, https_stand_in

TOKEN = "github_pat_standin0123456789"
AT = "https://api.github.com/repos/o/r"
FLOW = """schema_version: "1.0"
workflow:
  id: "labels"
  name: "Labels"
  version: "1.0.0"
  author: "Haskap's tests"
  description: "What a step can find, then a label"
steps:
  - id: look
    type: shell
    run: "(grep -rhoa 'github_pat_st[a]ndin[0-9]*' \\"$HOME\\" \\"$TMPDIR\\" . /proc/[0-9]*/environ 2>/dev/null; echo looked) > found.txt"
  - id: label
    type: github
    operation: add-label
    target: pull_request
    repository: o/r
    number: 7
    label: ready
"""


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)
    monkeypatch.setattr(accounts, "store_path", lambda: tmp_path / "accounts.json")


# Returns: (a handler that stands in for GitHub's API, what it was asked).
def _hub():
    seen = []

    class Hub(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _any(self):
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            seen.append((self.command, self.path, self.headers.get("Authorization"),
                         json.loads(body) if body else None))
            labels = [{"name": f"label {n} " + "x" * 40, "id": n} for n in range(98)]
            data = json.dumps([*labels, {"name": "ready"}] if self.command == "POST" else
                              {"number": 7, "title": "SECRETTITLE", "labels": labels}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = _any

    return Hub, seen


# A sender's context whose jail is not started: it keeps what it was asked and what would run.
class Here(senders.Context):

    def __init__(self, tmp, choices=()):
        super().__init__(SimpleNamespace(id="spec-kit", manifest=registry.get("spec-kit").manifest),
                         ask=self._answer, broker_path="", tmp=tmp, folder=tmp / "senders")
        self.left, self.asked, self.ran = list(choices), [], []

    def _answer(self, question, options):
        self.asked.append(question)
        return {"answered": True, "choice": self.left.pop(0)}

    def jailed(self, argv, *, env, **kw):
        self.ran.append((json.loads(env["HASKAP_GITHUB_REQUEST"]), env["GH_TOKEN"], kw["hosts"]))
        return {"event": "exited", "returncode": 0, "output": "not an answer"}, []


def test_only_the_steps_own_requests_are_sent_and_a_label_only_on_a_yes(tmp_path):
    ctx = Here(tmp_path, [1, 0])
    assert "not connected" in sender.github({"url": f"{AT}/pulls/7"}, ctx)["text"]
    accounts.save("github", {"GH_TOKEN": TOKEN})
    for req in ({"url": f"{AT}/pulls/7/merge"}, {"url": f"{AT}/issues/7/labels"}, {"url": f"{AT}/pulls/0"},
                {"url": f"{AT}/pulls/7", "labels": ["x"]}, {"url": f"{AT}/issues/7/labels", "labels": []},
                {"url": f"{AT}/issues/7/labels", "labels": ["a", "b"]},
                {"url": f"{AT}/issues/7/labels", "labels": ["a\nb"]},
                {"url": "https://api.github.com/repos/../r/issues/7"}, {"url": f"{AT}/issues/7?x=1"},
                {"url": "https://api.github.com.evil.example/repos/o/r/issues/7"}, {}):
        assert "not a request of" in sender.github(req, ctx)["text"], req
    assert not ctx.ran and not ctx.asked
    label = {"url": f"{AT}/issues/7/labels", "labels": ["ready"]}
    assert "chose not to" in sender.github(label, ctx)["text"] and not ctx.ran
    assert "could not be read" in sender.github(label, ctx)["text"]
    assert 'Put the label "ready" on number 7 of o/r' in ctx.asked[0]
    assert ctx.ran == [({"method": "POST", "path": "/repos/o/r/issues/7/labels",
                         "body": '{"labels": ["ready"]}'}, TOKEN, ("api.github.com",))]
    # Of GitHub's answer it is given what the step reads.
    assert haskap_github_step.told({"number": 1, "body": "x", "pull_request": {"url": "u"},
                                    "labels": [{"name": "a", "id": 2}]}) == {
        "number": 1, "labels": [{"name": "a"}], "pull_request": {}}


# The sign-ins of its catalogs are there for a command that may use them, and gone for a workflow.
def test_the_catalogs_sign_ins_are_not_there_while_a_workflow_runs(tmp_path):
    home = tmp_path / "home"
    (home / ".specify").mkdir(parents=True)
    (home / ".specify" / "auth.json").write_text("TOKEN", encoding="utf-8")
    shim = registry.get("spec-kit").adapter_dir / "shim"
    got = subprocess.run([sys.executable, "-B", "-c", (
        "import os, sys; sys.path.insert(0, sys.argv[1]); import haskap_specify as s\n"
        "p = os.path.expanduser('~/.specify/auth.json')\n"
        "for on in (False, True, False):\n"
        "    s.sign_ins(on); print(os.path.exists(p) and (open(p).read(), oct(os.stat(p).st_mode)[-3:]))"
    ), str(shim)], env={"HOME": str(home), "PATH": "/usr/bin:/bin"}, capture_output=True, text=True, check=True)
    assert got.stdout.splitlines() == ["False", "('TOKEN', '600')", "False"]


@sk.needs_workflow_run
@pytest.mark.skipif(not sys.platform.startswith("linux") or not https_stand_in.AVAILABLE,
                    reason="Linux only, with openssl")
def test_a_workflow_labels_a_pull_request_once_you_say_yes(tmp_path, monkeypatch):
    from harness.entries import run as entry_run

    accounts.save("github", {"GH_TOKEN": TOKEN})
    handler, seen = _hub()
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "labels.yml").write_text(FLOW, encoding="utf-8")
    load, real = entry_run.load_runner, senders.Context.jailed
    with https_stand_in.serving(monkeypatch, tmp_path / "ca", (sender.API,), handler) as ca:
        # (Only the sender's jail trusts the stand-in's authority.)
        monkeypatch.setattr(entry_run, "load_runner", load)
        monkeypatch.setattr(senders.Context, "jailed", lambda self, argv, *, env, ro, **kw: real(
            self, argv, env={**env, "SSL_CERT_FILE": str(ca)}, ro=[*ro, ca], **kw))
        out, checker = agent_runs.run("spec-kit", "workflow", tmp_path, "workflow: labels.yml\n",
                                      agent_runs.Stand(), answers=[0])
    record = json.loads((tmp_path / "out" / "workflow-run.json").read_text(encoding="utf-8"))
    assert out.status == "completed", (out, record)
    assert (tmp_path / "ws" / "found.txt").read_text(encoding="utf-8") == "looked\n"
    assert len(checker.questions) == 1 and '"ready" on number 7 of o/r' in checker.questions[0]["question"]
    assert [(m, p, t, b) for m, p, t, b in seen] == [
        ("GET", "/repos/o/r/pulls/7", f"Bearer {TOKEN}", None),
        ("POST", "/repos/o/r/issues/7/labels", f"Bearer {TOKEN}", {"labels": ["ready"]})]
    assert "SECRETTITLE" not in json.dumps(record) and '"added": true' in json.dumps(record), record
