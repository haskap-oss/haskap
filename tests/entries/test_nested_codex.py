# tests/entries/test_nested_codex.py
# Purpose: Checks the nested pinned Codex a skill pack's scripts start (pack.clients "codex",
#   adapters/_shared/injail/nested_codex.py): only `codex exec`, `codex app-server` on stdio,
#   `codex login status` and --version are taken; a fresh home of its own with a placeholder
#   sign-in and no user config; its model requests on the pack's openai tool route's grant;
#   Haskap's settings (its provider, hook, features) given after a caller's so they win, a
#   caller's `-c` taken only for the model, its effort, the provider's web search or turning
#   something off; the app-server relay refusing what a client must not ask for and adding the
#   hook-trust bypass to each thread; never another nested client; Haskap's web tools when the
#   run holds a search grant; the broker binding it in for a pack that names it, with its
#   placeholder home; and, with the pinned Codex installed, that Codex itself takes all of it:
#   `codex login status` reports the plan, `codex exec` and the app-server reach the stand-in
#   provider with the grant and have their shell commands checked, and in a real jailed run of
#   Trail of Bits Skills on a Codex host second-opinion's `codex exec` runs nested in the jail.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

import pytest

from adapters._shared.injail import nested_codex
from harness.entries import broker, manifest, packs, registry
from harness.paths import harness_root

WRAPPER = harness_root() / "adapters" / "_shared" / "injail" / "nested_codex.py"
ROUTE = json.dumps(["SKILLS_OPENAI_BASE_URL", "SKILLS_OPENAI_API_KEY"])
GRANT = "hx-" + "g" * 32


def _fake_codex(tmp_path: Path) -> Path:
    fake = tmp_path / "bin" / "codex-binary"
    if fake.is_file():
        return fake
    fake.parent.mkdir()
    fake.write_text("#!/usr/bin/python3 -I\nimport json, os, sys\n"
                    "home = os.environ.get('CODEX_HOME', '')\n"
                    "auth = json.load(open(os.path.join(home, 'auth.json'))) if home and "
                    "os.path.isfile(os.path.join(home, 'auth.json')) else None\n"
                    "print(json.dumps({'argv': sys.argv[1:], 'env': dict(os.environ), "
                    "'auth': auth}))\n", encoding="utf-8")
    fake.chmod(0o755)
    return fake


def _settings(base: str = "http://127.0.0.1:18080") -> str:
    from adapters.codex_adapter.runner import nested_settings

    shared = WRAPPER.parent
    return json.dumps(nested_settings(base, "SKILLS_OPENAI_API_KEY",
                                      f"/usr/bin/python3 -I {shared}/pretooluse_hook.py {shared}"))


def _wrap(tmp_path: Path, args: list[str], binary: Path | None = None, stdin: str | None = None,
          **env) -> subprocess.CompletedProcess:
    base = {"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path),
            "HASKAP_NESTED_CODEX": str(binary or _fake_codex(tmp_path)),
            "HASKAP_NESTED_CODEX_ROUTE": ROUTE, "HASKAP_NESTED_CODEX_CONFIG": _settings(),
            "HASKAP_NESTED_CODEX_ACCOUNT": "chatgpt",
            "SKILLS_OPENAI_BASE_URL": "http://127.0.0.1:18080", "SKILLS_OPENAI_API_KEY": GRANT,
            "OPENAI_API_KEY": "must-not-pass", "CODEX_HOME": str(tmp_path / "callers-home"),
            "HTTPS_PROXY": "http://127.0.0.1:18080", "HASKAP_RISK_SOCKET": "/run/x.sock"}
    return subprocess.run(["/usr/bin/python3", "-I", str(WRAPPER), *args], cwd=tmp_path,
                          capture_output=True, text=True, timeout=60, check=False,
                          input=stdin, env={**base, **env})


def _c(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "-c"]


def test_a_client_is_declared_with_its_route():
    m = registry.get("trail-of-bits-skills").manifest
    (route,) = m.pack.tool_routes
    assert (route.provider, route.base_url_env, route.key_env, route.plan) == (
        "openai", "SKILLS_OPENAI_BASE_URL", "SKILLS_OPENAI_API_KEY", True)
    assert m.pack.clients == ("codex",)
    assert "pinned Codex" in {s.name: s.note for s in m.pack.skills}["second-opinion"]
    data = m.pack.model_dump()
    data["tool_routes"] = ()
    with pytest.raises(ValueError, match="openai tool route"):
        manifest.Pack.model_validate(data)


def test_codex_exec_runs_the_pinned_codex_under_haskaps_controls(tmp_path):
    (tmp_path / "callers-home").mkdir()
    (tmp_path / "callers-home" / "config.toml").write_text('model_provider = "elsewhere"\n', encoding="utf-8")
    r = _wrap(tmp_path, ["exec", "-c", 'model="gpt-5.6-sol"', "-c",
                         'model_reasoning_effort="xhigh"', "--sandbox", "read-only",
                         "--ephemeral", "--output-schema", "schema.json", "-o", "out.json", "-"],
              stdin="review this")
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    argv, env = got["argv"], got["env"]
    assert argv[0] == "exec" and argv[-1] == "-"
    for flag in ("--ignore-user-config", "--ignore-rules", "--dangerously-bypass-hook-trust"):
        assert flag in argv
    assert argv[argv.index("--sandbox") + 1] == "read-only" and "--ephemeral" in argv
    assert argv[argv.index("--output-schema") + 1] == "schema.json"
    c = _c(argv)
    # The caller's model and effort, after Haskap's defaults, before Haskap's controls.
    assert c.index('web_search="disabled"') < c.index('model="gpt-5.6-sol"') \
        < c.index('model_provider="haskap"')
    assert "model_providers.haskap.base_url=\"http://127.0.0.1:18080\"" in c
    assert 'model_providers.haskap.env_key="SKILLS_OPENAI_API_KEY"' in c
    assert "features.hooks=true" in c and "features.multi_agent=false" in c
    assert any(s.startswith("hooks.PreToolUse=") and "pretooluse_hook.py" in s for s in c)
    assert 'shell_environment_policy.set.HASKAP_NESTED_DEPTH="1"' in c
    # A home of its own, made fresh: the caller's CODEX_HOME is never read.
    assert env["CODEX_HOME"] == env["HOME"] and env["CODEX_HOME"].startswith(str(tmp_path))
    assert env["CODEX_HOME"] != str(tmp_path / "callers-home")
    assert got["auth"]["auth_mode"] == "chatgpt"
    assert set(os.listdir(env["CODEX_HOME"])) == {"auth.json"}
    # The route's grant; nothing of the host's own key or way out; never nests again.
    assert env["SKILLS_OPENAI_API_KEY"] == GRANT and "OPENAI_API_KEY" not in env
    assert "HTTPS_PROXY" not in env and env["HASKAP_RISK_SOCKET"] == "/run/x.sock"
    assert env["HASKAP_NESTED_DEPTH"] == "1"


def test_the_placeholder_sign_in_holds_no_secret():
    plan = nested_codex.placeholder_auth("chatgpt")
    assert plan["auth_mode"] == "chatgpt" and plan["tokens"]["refresh_token"] == \
        "haskap-placeholder"
    for jwt in (plan["tokens"]["id_token"], plan["tokens"]["access_token"]):
        assert jwt.endswith(".haskap-placeholder") and jwt.count(".") == 2
    assert nested_codex.placeholder_auth("apikey") == {
        "auth_mode": "apikey", "OPENAI_API_KEY": "haskap-run-grant"}


@pytest.mark.parametrize("args, why", [
    (["exec", "--profile", "p", "x"], "not one Haskap's nested Codex takes"),
    (["exec", "--oss", "x"], "not one Haskap's nested Codex takes"),
    (["exec", "--trust", "x"], "not one Haskap's nested Codex takes"),
    (["exec", "-c", "mcp_servers.x.command=\"sh\"", "x"], "one of Haskap's controls"),
    (["exec", "-c", "features.hooks=false", "x"], "one of Haskap's controls"),
    (["exec", "-c", "hooks.PreToolUse=[]", "x"], "one of Haskap's controls"),
    (["exec", "-c", 'model_provider="openai"', "x"], "one of Haskap's controls"),
    (["exec", "-c", "features.multi_agent_v2=true", "x"], "not a setting Haskap's nested"),
    (["-c", "shell_environment_policy.inherit=\"none\"", "exec", "x"], "Haskap's controls"),
    (["exec", "--sandbox", "nowhere", "x"], "not one of Codex's sandboxes"),
    (["exec", "resume", "--last"], "codex exec resume is not offered"),
    (["exec", "review"], "codex exec review is not offered"),
    (["login"], "signing in is the run's"),
    (["logout"], "is not offered here"),
    (["mcp", "list"], "is not offered here"),
    ([], "(interactive) is not offered here"),
    (["app-server", "--listen", "ws://127.0.0.1:1"], "on stdio only"),
    (["--remote", "x", "exec", "y"], "not one Haskap's nested Codex takes"),
])
def test_it_refuses_what_would_change_its_controls(tmp_path, args, why):
    r = _wrap(tmp_path, args)
    assert r.returncode == 2 and why in r.stderr and not r.stdout


def test_turning_something_off_and_the_providers_search_are_taken():
    for ok in ("features.apps=false", 'web_search="live"', 'tools.web_search="cached"',
               "skills.include_instructions=false", "model_verbosity=\"low\"",
               "features.multi_agent=false", "agents.enabled=false"):
        assert nested_codex.setting_refusal(ok) == "", ok
    for no in ("skills.bundled.enabled=true", "features.multi_agent=true",
               "agents.max_depth=3", 'notify=["sh"]'):
        assert nested_codex.setting_refusal(no), no


def test_it_needs_a_grant_and_never_nests(tmp_path):
    r = _wrap(tmp_path, ["exec", "x"], SKILLS_OPENAI_API_KEY="")
    assert r.returncode == 2 and "no grant for OpenAI's models" in r.stderr
    r = _wrap(tmp_path, ["exec", "x"], HASKAP_NESTED_DEPTH="1")
    assert r.returncode == 2 and "may not start another" in r.stderr
    r = _wrap(tmp_path, ["exec", "x"], HASKAP_NESTED_CODEX=str(tmp_path / "none"))
    assert r.returncode == 127 and "not given to this run" in r.stderr
    assert os.access(WRAPPER, os.X_OK)


def test_haskaps_web_tools_are_given_with_a_search_grant(tmp_path):
    r = _wrap(tmp_path, ["exec", "x"], HASKAP_SEARCH_TOKEN="hx-" + "s" * 32,
              HASKAP_FETCH_URL="http://127.0.0.1:18080/haskap/fetch",
              HASKAP_SEARCH_URL="http://127.0.0.1:18080/haskap/search")
    c = _c(json.loads(r.stdout)["argv"])
    assert any(s.startswith("mcp_servers.haskap-web.args=") and "haskap_web_mcp.py" in s
               for s in c)
    assert 'mcp_servers.haskap-web.enabled_tools=["fetch", "search"]' in c
    assert json.loads(r.stdout)["env"].get("HASKAP_SEARCH_TOKEN") is None
    plain = _c(json.loads(_wrap(tmp_path, ["exec", "x"]).stdout)["argv"])
    assert not any("haskap-web" in s for s in plain)


def test_the_app_server_relay_checks_each_request():
    start = {"jsonrpc": "2.0", "id": 2, "method": "thread/start",
             "params": {"ephemeral": True, "config": {"features.apps": False,
                                                      "web_search": "live"}}}
    assert nested_codex.checked(start) is None
    assert start["params"]["config"]["bypass_hook_trust"] is True
    bare = {"id": 3, "method": "thread/start", "params": {}}
    assert nested_codex.checked(bare) is None and bare["params"]["config"] == {
        "bypass_hook_trust": True}
    for method in ("account/login/start", "config/value/write", "command/exec",
                   "plugin/install", "thread/shellCommand", "mcpServer/tool/call",
                   "modelProvider/config/write", "fs/writeFile"):
        got = nested_codex.checked({"id": 9, "method": method, "params": {}})
        assert got["id"] == 9 and "not offered" in got["error"]["message"], method
    for params, why in (({"config": {"hooks.PreToolUse": []}}, "Haskap's controls"),
                        ({"config": {"bypass_hook_trust": False}}, "Haskap's controls"),
                        ({"modelProvider": "openai"}, "another model provider"),
                        ({"config": {"mcp_servers.x.command": "sh"}}, "Haskap's controls")):
        got = nested_codex.checked({"id": 4, "method": "thread/start", "params": params})
        assert why in got["error"]["message"], params
    got = nested_codex.checked({"id": 5, "method": "turn/start",
                                "params": {"environments": [{"environmentId": "remote"}]}})
    assert "another environment" in got["error"]["message"]
    # An answer to the server's own request passes; a refused notification is dropped.
    assert nested_codex.checked({"id": 7, "result": {"decision": "decline"}}) is None
    assert nested_codex.checked({"method": "config/changed"}) == {}


def test_the_app_server_relay_passes_whole_lines(tmp_path):
    fake = tmp_path / "bin" / "app"
    fake.parent.mkdir()
    fake.write_text("#!/usr/bin/python3 -I\nimport json, sys\n"
                    "for line in sys.stdin:\n"
                    "    m = json.loads(line)\n"
                    "    print(json.dumps({'id': m.get('id'), 'result': {'saw': m, "
                    "'argv': sys.argv[1:]}}), flush=True)\n", encoding="utf-8")
    fake.chmod(0o755)
    lines = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
             {"jsonrpc": "2.0", "id": 2, "method": "account/login/start", "params": {}},
             {"jsonrpc": "2.0", "id": 3, "method": "thread/start", "params": {}}]
    r = _wrap(tmp_path, ["app-server"], binary=fake,
              stdin="".join(json.dumps(m) + "\n" for m in lines))
    assert r.returncode == 0, r.stderr
    got = {m["id"]: m for m in map(json.loads, r.stdout.splitlines())}
    assert got[1]["result"]["saw"]["method"] == "initialize"
    assert "-c" in got[1]["result"]["argv"] and got[1]["result"]["argv"][-1] == "app-server"
    assert "not offered" in got[2]["error"]["message"]
    assert got[3]["result"]["saw"]["params"]["config"] == {"bypass_hook_trust": True}


def test_the_broker_binds_the_pinned_codex_for_a_pack_that_names_it(tmp_path, monkeypatch):
    from harness.runtime import toolchains

    home = tmp_path / "codex"
    home.mkdir()
    binary = home / "codex"
    binary.write_text("x", encoding="utf-8")
    monkeypatch.setattr(toolchains, "codex", lambda: {"home": home, "binary": binary,
                                                      "version": "0.171.0"})
    pack = registry.get("trail-of-bits-skills")
    where = tmp_path / "placeholder"
    mounts, env = broker._client_mounts(pack, env={"HASKAP_NESTED_CODEX_ACCOUNT": "chatgpt"},
                                        home=where)
    assert ("--ro-bind", str(home.resolve()), str(home.resolve())) in mounts
    assert ("--symlink", str(WRAPPER.resolve()), f"{packs.TOOLS_INSIDE}/codex") in mounts
    assert ("--ro-bind", str(where.resolve()), packs.NESTED_CODEX_HOME) in mounts
    assert json.loads((where / "auth.json").read_text(encoding="utf-8"))["auth_mode"] == "chatgpt"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert oct((where / "auth.json").stat().st_mode & 0o777) == "0o600"
    assert env["HASKAP_NESTED_CODEX"] == str(binary.resolve())
    assert json.loads(env["HASKAP_NESTED_CODEX_ROUTE"]) == ["SKILLS_OPENAI_BASE_URL",
                                                            "SKILLS_OPENAI_API_KEY"]
    assert env["CODEX_HOME"] == packs.NESTED_CODEX_HOME
    settings = json.loads(env["HASKAP_NESTED_CODEX_CONFIG"])
    assert 'model_providers.haskap.base_url="http://127.0.0.1:18080"' in settings["after"]
    # A Codex host keeps its own CODEX_HOME (its shells are given the placeholder by its
    # adapter), and on a key the placeholder is an API key's.
    _m, env = broker._client_mounts(pack, env={"CODEX_HOME": "/own"}, home=tmp_path / "p2")
    assert "CODEX_HOME" not in env and env["HASKAP_NESTED_CODEX_ACCOUNT"] == "apikey"
    assert broker._client_mounts(registry.get("scientific-writer")) == ([], {})
    monkeypatch.setattr(toolchains, "codex", lambda: None)
    with pytest.raises(broker.Refused, match="not installed"):
        broker._client_mounts(pack, home=tmp_path / "p3")


def test_a_codex_host_gives_its_shells_the_placeholder_home():
    from adapters.codex_adapter import runner

    class Ctx:
        pack = "trail-of-bits-skills"

    assert runner._nested_codex_home(Ctx) == [
        f'shell_environment_policy.set.CODEX_HOME="{packs.NESTED_CODEX_HOME}"']
    Ctx.pack = "anthropic-skills"
    assert runner._nested_codex_home(Ctx) == []


# ---- with the pinned Codex itself

def _pinned():
    from harness.runtime import toolchains

    return toolchains.codex()


needs_codex = pytest.mark.skipif(_pinned() is None, reason="the pinned Codex is not installed")


@needs_codex
@pytest.mark.parametrize("account, said", [("chatgpt", "Logged in using ChatGPT"),
                                           ("apikey", "API key configured")])
def test_codex_login_status_reports_how_the_run_reaches_openai(tmp_path, account, said):
    r = _wrap(tmp_path, ["login", "status"], binary=Path(_pinned()["binary"]),
              HASKAP_NESTED_CODEX_ACCOUNT=account)
    assert r.returncode == 0 and said in r.stderr, r.stderr


class _Checker:
    def __init__(self):
        self.asked: list[str] = []

    async def check(self, action, **kw):
        from harness.runtime import risk_checker

        self.asked.append(action.command)
        ok = "blocked.txt" not in action.command
        return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")


def _risk(tmp_path: Path):
    from harness.entries.risk_service import RiskService

    checker = _Checker()
    sock = Path(tempfile.mkdtemp(prefix="hxr-", dir="/tmp")) / "risk.sock"
    return RiskService(sock, checker, agent="trail-of-bits-skills").start(), checker, sock


@needs_codex
def test_codex_exec_reaches_the_provider_on_the_grant_with_its_commands_checked(tmp_path):
    from tests.support.standin_responses import Responses, call, text

    steps = [call("exec_command", {"cmd": "echo nested-ok > done.txt"}),
             call("exec_command", {"cmd": "cat blocked.txt"}), text('{"findings": []}')]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    service, checker, sock = _risk(tmp_path)
    try:
        r = _wrap(tmp_path, ["exec", "-c", 'model="gpt-5.6-sol"', "--ephemeral",
                             "--sandbox", "workspace-write",
                             "-o", str(tmp_path / "out.json"), "-"],
                  binary=Path(_pinned()["binary"]), stdin="review the change",
                  HASKAP_NESTED_CODEX_CONFIG=_settings(f"http://127.0.0.1:{stand.port}"),
                  HASKAP_RISK_SOCKET=str(sock))
    finally:
        stand.close()
        service.close()
        shutil.rmtree(sock.parent, ignore_errors=True)
    assert r.returncode == 0, r.stderr[-3000:]
    posts = [q for q in stand.requests if q["path"].endswith("/responses")]
    assert posts and all(q["body"]["model"] == "gpt-5.6-sol" for q in posts)
    assert {q["auth_sha256"] for q in posts} == {
        hashlib.sha256(f"Bearer {GRANT}".encode()).hexdigest()}
    assert (tmp_path / "done.txt").read_text(encoding="utf-8").strip() == "nested-ok"
    assert any("echo nested-ok" in c for c in checker.asked)
    assert any("blocked.txt" in c for c in checker.asked)
    assert json.loads((tmp_path / "out.json").read_text(encoding="utf-8")) == {"findings": []}
    # Its tools: no sub-agents of its own.
    names = {t.get("name") for q in posts for t in q["body"].get("tools") or []}
    assert not names & {"spawn_agent", "wait_agent", "send_input"}


@needs_codex
def test_codex_app_server_runs_a_turn_through_the_relay(tmp_path):
    from tests.support.standin_responses import Responses, call, text

    steps = [call("exec_command", {"cmd": "echo via-app > app.txt"}), text("reviewed")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    service, checker, sock = _risk(tmp_path)
    env = {"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path),
           "HASKAP_NESTED_CODEX": str(_pinned()["binary"]), "HASKAP_NESTED_CODEX_ROUTE": ROUTE,
           "HASKAP_NESTED_CODEX_CONFIG": _settings(f"http://127.0.0.1:{stand.port}"),
           "HASKAP_NESTED_CODEX_ACCOUNT": "chatgpt", "SKILLS_OPENAI_API_KEY": GRANT,
           "HASKAP_RISK_SOCKET": str(sock)}
    proc = subprocess.Popen(["/usr/bin/python3", "-I", str(WRAPPER), "app-server"], cwd=tmp_path,
                            env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    got: list[dict] = []
    done = threading.Event()

    def read():
        for line in proc.stdout:
            msg = json.loads(line)
            got.append(msg)
            if msg.get("method") == "turn/completed":
                done.set()

    threading.Thread(target=read, daemon=True).start()

    def send(msg):
        proc.stdin.write(json.dumps(msg) + "\n")
        proc.stdin.flush()

    def answer(i, timeout=60.0):
        import time

        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for m in got:
                if m.get("id") == i and ("result" in m or "error" in m):
                    return m
            time.sleep(0.05)
        raise AssertionError(f"no answer to {i}: {got[-5:]}")

    try:
        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "test", "version": "1"}}})
        assert "result" in answer(1)
        send({"jsonrpc": "2.0", "method": "initialized"})
        send({"jsonrpc": "2.0", "id": 2, "method": "account/login/start",
              "params": {"type": "apiKey", "apiKey": "x"}})
        assert "not offered" in answer(2)["error"]["message"]
        send({"jsonrpc": "2.0", "id": 3, "method": "thread/start",
              "params": {"cwd": str(tmp_path), "ephemeral": True, "approvalPolicy": "never",
                         "sandbox": "danger-full-access"}})
        thread = answer(3)["result"]["thread"]["id"]
        send({"jsonrpc": "2.0", "id": 4, "method": "turn/start",
              "params": {"threadId": thread, "input": [{"type": "text", "text": "review"}]}})
        assert "result" in answer(4)
        assert done.wait(90), got[-5:]
    finally:
        proc.stdin.close()
        try:
            proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
        stand.close()
        service.close()
        shutil.rmtree(sock.parent, ignore_errors=True)
    assert (tmp_path / "app.txt").read_text(encoding="utf-8").strip() == "via-app"
    assert any("echo via-app" in c for c in checker.asked)
    posts = [q for q in stand.requests if q["path"].endswith("/responses")]
    assert {q["auth_sha256"] for q in posts} == {
        hashlib.sha256(f"Bearer {GRANT}".encode()).hexdigest()}


def _jail_ready() -> bool:
    from harness.entries import install
    from tests.entries.test_run_entry import _bwrap_works

    return (_pinned() is not None and _bwrap_works()
            and install.installed(registry.get("trail-of-bits-skills")) is not None)


@pytest.mark.skipif(not _jail_ready(),
                    reason="the pinned Codex, Trail of Bits Skills or bubblewrap is missing")
def test_second_opinion_runs_the_nested_codex_in_a_jailed_run(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.support.standin_responses import Responses, call, text

    review = ("printf 'review the diff' | codex exec -c 'model=\"gpt-5.6-sol\"' "
              "-c 'model_reasoning_effort=\"xhigh\"' --sandbox danger-full-access --ephemeral "
              "-o review.json - && codex login status 2> status.txt; cat $CODEX_HOME/auth.json "
              "> placeholder.json")

    def script(body, n):
        # The host's model (gpt-5.4) runs the skill's command; the nested Codex's (gpt-5.6-sol)
        # runs a command of its own, then answers.
        nested = [q for q in stand.requests[:-1] if q["path"].endswith("/responses")
                  and (q["body"] or {}).get("model") == "gpt-5.6-sol"]
        if body.get("model") == "gpt-5.6-sol":
            return (call("exec_command", {"cmd": "echo nested > nested.txt"}) if not nested
                    else text('{"findings": [], "overall_correctness": "correct"}'))
        host = [q for q in stand.requests[:-1] if q["path"].endswith("/responses")
                and (q["body"] or {}).get("model") != "gpt-5.6-sol"]
        return call("exec_command", {"cmd": review}) if not host else text("Done.")

    stand = Responses(script)
    ws = tmp_path / "ws"
    ws.mkdir()
    out = tmp_path / "out"
    task = tmp_path / "task.md"
    task.write_text("Get a second opinion from Codex on my change.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxe-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    checker = _Checker()
    try:
        outcome = entry_run.run_entry(
            "trail-of-bits-skills", "review", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws, outputs_dir=out,
            scratch=tmp_path / "scratch", inputs={"task": task}, connection="api_key",
            model="openai/gpt-5.4", checker=checker,
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert json.loads((ws / "review.json").read_text(encoding="utf-8"))["overall_correctness"] == "correct"
    assert (ws / "nested.txt").read_text(encoding="utf-8").strip() == "nested"
    assert "API key configured" in (ws / "status.txt").read_text(encoding="utf-8")
    assert json.loads((ws / "placeholder.json").read_text(encoding="utf-8"))["auth_mode"] == "apikey"
    # Both the skill's command and the nested Codex's own were checked first.
    assert any("codex exec" in c for c in checker.asked)
    assert any("echo nested" in c for c in checker.asked)
    nested = [q for q in stand.requests if q["path"].endswith("/responses")
              and q["body"]["model"] == "gpt-5.6-sol"]
    assert len(nested) == 2


# A caller that starts `codex` with a bare environment (ARS's citation transport: only PATH,
# HOME, CODEX_HOME and the locale) still gets Haskap's settings and the run's grant, taken
# from the process that started it, and nothing else of that process's environment.
def test_a_bare_environment_takes_haskaps_settings_from_the_caller(tmp_path):
    parent = ("import subprocess, sys\n"
              "r = subprocess.run(['/usr/bin/python3', '-I', sys.argv[1], 'login', 'status'],\n"
              "                   env={'PATH': '/usr/bin:/bin', 'HOME': sys.argv[2],\n"
              "                        'CODEX_HOME': sys.argv[2]}, capture_output=True,\n"
              "                   text=True)\n"
              "sys.stdout.write(r.stdout); sys.stderr.write(r.stderr); sys.exit(r.returncode)\n")
    env = {"PATH": "/usr/bin:/bin", "TMPDIR": str(tmp_path),
           "HASKAP_NESTED_CODEX": str(_fake_codex(tmp_path)),
           "HASKAP_NESTED_CODEX_ROUTE": ROUTE, "HASKAP_NESTED_CODEX_CONFIG": _settings(),
           "HASKAP_NESTED_CODEX_ACCOUNT": "chatgpt", "SKILLS_OPENAI_API_KEY": GRANT,
           "SOMETHING_ELSE": "not taken"}
    run = subprocess.run(["/usr/bin/python3", "-I", "-c", parent, str(WRAPPER),
                          str(tmp_path / "callers-home")], capture_output=True, text=True,
                         timeout=60, check=False, env=env)
    assert run.returncode == 0, run.stderr
    got = json.loads(run.stdout)
    assert got["argv"] == ["login", "status"] and got["auth"]["auth_mode"] == "chatgpt"
    assert got["env"]["SKILLS_OPENAI_API_KEY"] == GRANT and "SOMETHING_ELSE" not in got["env"]
