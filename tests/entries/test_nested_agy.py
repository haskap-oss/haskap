# tests/entries/test_nested_agy.py
# Purpose: Checks the `agy` a skill pack's scripts start (pack.clients antigravity:
#   adapters/_shared/injail/nested_agy.py, given by the broker): only a headless prompt's arguments
#   are taken; its prompt is answered through Haskap's real proxy by a turn of the person's own
#   Antigravity plan (a scripted session here, no Google account), whose tools read the project
#   alone, never a file outside it, by a link either; without the sign-in it says so; and a pack
#   names it only with an antigravity tool route, which is always a plan's.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from adapters._shared.injail import nested_agy
from harness.entries import broker, manifest, registry, rehost
from harness.providers import accounts
from harness.runtime import dispatch_gate, proxy
from harness.subscription import antigravity_signin
from tests.entries.test_rehost import FakeSession

WRAPPER = Path(nested_agy.__file__)
ROUTE = {"provider": "antigravity", "base_url_env": "A_BASE", "key_env": "A_KEY"}


# The one line second-opinion's skill writes, and what is refused.
def test_only_a_headless_prompts_arguments_are_taken():
    options, words, why = nested_agy.args_of(
        ["--model", "m", "--output-format", "text", "--disable-slash-commands", "-p=look here"])
    assert (options["--model"], options["-p"], words, why) == ("m", "look here", [], "")
    for bad in (["--dangerously-skip-permissions"], ["--sandbox"], ["-p"],
                ["--output-format", "yaml"]):
        assert nested_agy.args_of(bad)[2], bad


# Runs the wrapper in ``cwd`` with ``env`` added.
def _run(cwd, env, *argv):
    return subprocess.run([sys.executable, str(WRAPPER), *argv], cwd=cwd, capture_output=True,
                          text=True, check=False, stdin=subprocess.DEVNULL, timeout=60,
                          env={"PATH": os.environ["PATH"],
                               "HASKAP_NESTED_AGY_ROUTE": json.dumps(["A_BASE", "A_KEY"]),
                               "HASKAP_NESTED_AGY_VERSION": "1.2.3",
                               "HASKAP_NESTED_AGY_MODELS": '["model-one"]', **env})


# Without the sign-in it fails as the skill expects of an `agy` that is not signed in.
def test_without_the_sign_in_it_says_so(tmp_path):
    got = _run(tmp_path, {}, "-p", "x")
    assert got.returncode == 1 and "Settings, Models, Antigravity" in got.stderr
    assert _run(tmp_path, {}, "--version").stdout.strip() == "Antigravity CLI 1.2.3"
    nested = _run(tmp_path, {"HASKAP_NESTED_DEPTH": "1"}, "-p", "x")
    assert nested.returncode == 2 and "may not start another" in nested.stderr


# A whole review through the real proxy: the plan's turn reads the project with the wrapper's
# tools and gives the answer, and a file outside the project is not read.
@pytest.mark.skipif(sys.platform == "win32", reason="makes a symbolic link")
def test_its_prompt_is_answered_by_the_persons_plan_and_reads_the_project_alone(
        tmp_path, monkeypatch):
    project = tmp_path / "project"
    (project / "src").mkdir(parents=True)
    (project / "src" / "a.py").write_text("one\ntwo = eval(x)\n")
    (tmp_path / "private.txt").write_text("the person's own words")
    (project / "link.txt").symlink_to(tmp_path / "private.txt")
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="subscription"))
    made: list[FakeSession] = []

    # The grant's conversation, its session a scripted one.
    def conversation(self, grant, req):
        convs = self.rehosted.setdefault(grant.grant_id, {})
        if req.key not in convs:
            def opener(**kw):
                s = FakeSession([
                    ("call", "list_files", {"pattern": "*.py"}),
                    ("call", "read_file", {"path": "src/a.py", "from_line": 2}),
                    ("call", "search", {"expression": "own words|eval"}),
                    ("call", "read_file", {"path": "../private.txt"}),
                    ("call", "read_file", {"path": str(tmp_path / "private.txt")}),
                    ("call", "read_file", {"path": "link.txt"}),
                    ("text", "eval on line 2")], kw["tools_socket"])
                made.append(s)
                return s, {}
            convs[req.key] = rehost.Conversation(grant.rehost, req.model, open_session=opener)
        return convs[req.key]

    monkeypatch.setattr(proxy.ProxyState, "conversation", conversation)
    with proxy.Proxy({}, generations={}) as p:
        token, gid = p.state.mint(role="entry:pack", entry_id="pack", ttl=60,
                                  adapter="antigravity", rehost="antigravity_sub")
        env = {"A_BASE": p.base_url, "A_KEY": token}
        got = _run(project, env, "--model", "model-one", "--output-format", "text",
                   "--disable-slash-commands", "-p=Review src/a.py")
        assert got.returncode == 0, got.stderr
        assert got.stdout == "eval on line 2\n"
        assert p.state.calls[-1].billing == "subscription"
        p.state.revoke(grant_id=gid)
        # The run is over: its grant answers nothing more.
        late = _run(project, env, "-p", "again")
        assert late.returncode == 1 and late.stdout == ""
    (s,) = made
    said = [r["content"][0]["text"] for r in s.results]
    assert said[0] == "src/a.py"
    assert said[1].startswith("2\ttwo = eval(x)")
    assert said[2] == "src/a.py:2: two = eval(x)"
    assert all("not in the project" in t for t in said[3:]), said[3:]
    assert "own words" not in json.dumps(said)


# A pack names it only with its route, which is always the person's plan; the broker gives the
# command, told the route's variables and the account's models, and no sign-in.
def test_a_pack_names_it_with_its_route_and_the_broker_gives_the_command(monkeypatch):
    base = {"hosts": ["claude-code"], "skills": [{"name": "a", "path": "a"}],
            "clients": ["antigravity"]}
    with pytest.raises(ValueError, match="antigravity tool route"):
        manifest.Pack(**base)
    with pytest.raises(ValueError, match="plan"):
        manifest.Pack(**base, tool_routes=[ROUTE])
    p = manifest.Pack(**base, tool_routes=[{**ROUTE, "plan": True}])
    monkeypatch.setattr(antigravity_signin, "account", lambda: {"models": ["model-one"]})
    mounts, env = broker._agy_client_mounts(
        SimpleNamespace(manifest=SimpleNamespace(name="Pack", pack=p)))
    assert mounts[-1][0] == "--symlink" and mounts[-1][2].endswith("/agy")
    assert mounts[-1][1].endswith("nested_agy.py")
    assert json.loads(env["HASKAP_NESTED_AGY_ROUTE"]) == ["A_BASE", "A_KEY"]
    assert json.loads(env["HASKAP_NESTED_AGY_MODELS"]) == ["model-one"]


# The pack that ships such a skill names it, and a run gets the grant only while the person's
# Antigravity can be used.
def test_second_opinion_is_offered_antigravity_while_it_is_signed_in(monkeypatch):
    from harness.entries import run

    pack = registry.get("trail-of-bits-skills").manifest.pack
    assert "antigravity" in pack.clients
    for route, ready in ((None, False), (SimpleNamespace(usable=False), False),
                         (SimpleNamespace(usable=True), True)):
        monkeypatch.setattr(accounts, "routes",
                            lambda route=route: {"antigravity": route} if route else {})
        assert run._antigravity_ready() is ready
