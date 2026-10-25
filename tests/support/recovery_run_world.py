# tests/support/recovery_run_world.py
# Purpose: A complete run on the GLM Coding Plan and the Kimi Platform, through the command a run uses, for recovering a paused run.
# Used by: tests/execution/test_paused_recovery_run.py, tests/execution/test_resume_reconnect_run.py,
#   tests/execution/test_resume_settled_agents_run.py, tests/journeys/test_prelive_runtime_interrupts.py,
#   tests/providers/test_limit_retry_world.py, tests/subscriptions/test_kimi_recovery_repeat.py.
# `harness run --ticket ... --workflow-json ...` in the real sandbox, with the real pinned Claude
# Code as the GLM Coding Plan against tests/support/zai_coding_world.py, the Kimi Platform API
# against tests/support/kimi_standin.py, and the research and reviewers on OpenAI and Anthropic
# APIs against tests/support/model_recorder.py. Only the providers are stand-ins; the pipeline, the
# sandbox, the broker, the egress proxy, the ledger and the UI server that resumes a run are the
# product's own.
# Z.ai and Moonshot are made to behave as they do when a key is revoked: each stand-in accepts one
# key at a time and the test changes it, so the key a run holds is refused from the next request on,
# with the provider's own refusal (Z.ai's business code 1000, the Kimi Platform's 401
# invalid_authentication_error). The person then saves the new key through the real provider-keys
# endpoint. Nothing here reaches a provider.

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from harness.runtime import sandbox
from tests.support.claude_fixture import toolchains_root

ROOT = Path(__file__).resolve().parents[2]
CAN, WHY = sandbox.available()

# The keys: what the person saved first (the provider no longer accepts it), and the
# one it issued instead. The plan's (Z.ai) and the API's (the Kimi Platform) are
# separate credentials.
PLAN_OLD = "0123456789abcdef0123456789abcdef.PlanKeyBeforeRevocation"
PLAN_NEW = "fedcba9876543210fedcba9876543210.PlanKeyIssuedAfterwards"
API_OLD = "sk-kimi-platform-key-before-revocation-0001"
API_NEW = "sk-kimi-platform-key-issued-afterwards-0002"
# The API connection a builder falls back to (and the one a chain of its own names).
API_ROUTE = "kimi"
API = {"route": API_ROUTE, "model": "kimi/kimi-k3"}
API_CONNECTION = "Kimi Platform API"
API_KEY_ENV = "KIMI_API_KEY"

WRAPPER = '''\
"""`harness` with the model providers replaced by local stand-ins (tests only)."""
import os, sys
sys.path.insert(0, {root!r})
from harness.runtime import proxy as proxy_mod
from tests.support import speedups
speedups.install()
url = os.environ["HASKAP_TEST_PROVIDER"]
proxy_mod.UPSTREAM.update({{"anthropic": url, "openai": url + "/v1",
                           "kimi": os.environ["HASKAP_TEST_KIMI"]}})
from harness import cli
raise SystemExit(cli.main(sys.argv[1:]))
'''


# What the stand-in GLM Coding Plan answers a builder: the fix (one terminal command, which the
# run's tool server executes), then its report. With `revoke_after_tool` Z.ai revokes the key right
# after the tool call: every later request carrying it is refused, whatever the run does.
# State: the world (set after construction) and the number of tool calls answered.
class PlanAnswers:
    # Keeps the world and the revocation switch.
    def __init__(self, world, *, revoke_after_tool: bool):
        self.world, self.revoke = world, revoke_after_tool
        self.tool_calls = 0

    # The answer for request `n`: a minimal structured answer for a non-builder schema, the fix, then
    # the report.
    def __call__(self, body: dict, n: int):
        from tests.support.claude_standin import acted, answer_schema, minimal
        from tests.support.model_recorder import FIX

        schema = answer_schema(body)
        if "implemented" not in set(schema.get("properties") or {}):
            return {"structured": minimal(schema)}
        if not acted(body):
            self.tool_calls += 1
            if self.revoke:
                self.world.key = PLAN_NEW
            return {"tool": "mcp__haskap__terminal", "input": {"command": FIX}}
        return {"structured": minimal(schema, value={
            "implemented": True, "what_changed": "ceiling division",
            "test_added": "test_a_partial_last_page_counts"})}


# Returns the Kimi Platform stand-in's script for a builder: the same fix, then its report.
def api_answers(srv):
    from tests.support.model_recorder import FIX

    # The fix for a request with no tool result yet (counted in srv.tool_calls), else the finish.
    def script(body: dict):
        acted = any(m.get("role") == "tool" for m in body.get("messages") or [])
        if not acted:
            srv.tool_calls += 1
            return {"tool_call": ("terminal", {"command": FIX})}
        return {"tool_call": ("finish", {"message": "done", "implemented": True,
                                         "what_changed": "ceiling division",
                                         "test_added": "test_a_partial_last_page_counts"})}

    return script


# Starts the Kimi Platform stand-in (tests/support/kimi_standin.py), which also keeps each chat
# request as it arrived (`posts`: its key, body and the monotonic time it arrived, `at`, before it
# is answered) and the keys it refused (`wrong_keys`); `key` is the one key it accepts now.
# Returns: the running server.
def start_api():
    from tests.support import kimi_standin

    # kimi_standin's handler that records each chat request before answering it.
    class Handler(kimi_standin._Handler):
        # Records a chat request's key, body and arrival time (and a wrong key), then answers as usual.
        def do_POST(self):
            srv = self.server
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == "/v1/chat/completions":
                key = self._auth()
                try:
                    body = json.loads(raw or b"{}")
                except ValueError:
                    body = None
                with srv.posts_lock:
                    srv.posts.append({"path": self.path, "key": key, "body": body,
                                      "at": time.monotonic()})
                    if key != srv.platform_key:
                        srv.wrong_keys.append(key)
            held, self.rfile = self.rfile, io.BytesIO(raw)
            try:
                return super().do_POST()
            finally:
                self.rfile = held

    # KimiStandin whose accepted Platform key is the `key` property.
    class ApiStandin(kimi_standin.KimiStandin):
        # The Platform key accepted now.
        @property
        def key(self) -> str:
            return self.platform_key

        # Sets the Platform key accepted from now on (a revocation).
        @key.setter
        def key(self, value: str) -> None:
            self.platform_key = value

    srv = ApiStandin()
    srv.RequestHandlerClass = Handler
    srv.posts, srv.wrong_keys, srv.posts_lock = [], [], threading.Lock()
    srv.release = threading.Event()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# Everything one complete run needs, in the test's own directories: the plan and API stand-ins, the
# model recorder, the saved keys, the stand-in GitHub clone, the config, the ticket and the wrapper
# script that starts the command with the providers replaced.
class RunWorld:
    # Builds the world.
    # Inputs: plan_revoked_mid_turn makes Z.ai revoke the plan's key right after the builder's tool
    #   call; api_accepts is "old" (the saved key works) or "new" (it was revoked before the run began).
    # Side effects: sets and removes environment variables for the test (monkeypatch); saves keys.
    def __init__(self, tmp_path: Path, monkeypatch, *, plan_revoked_mid_turn: bool,
                 api_accepts: str):
        from harness.config import load_config
        from harness.decide import ticket_doc
        from harness.github.clones import ensure_clone
        from harness.models import Ticket
        from harness.runtime import provider_keys
        from tests.support.github_world import FULL
        from tests.support.model_recorder import TICKET, Recorder, Script
        from tests.support.standin import seed_github, write_config
        from tests.support.zai_coding_world import ZaiCodingWorld

        self.tmp = tmp_path
        for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "KIMI_API_KEY", "ZAI_API_KEY",
                     "ZAI_CODING_API_KEY", "HASKAP_PROVIDER_ENDPOINTS"):
            monkeypatch.delenv(name, raising=False)
        monkeypatch.setenv("HASKAP_TOOLCHAINS", str(toolchains_root()))
        for name in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_STATE_HOME"):
            monkeypatch.setenv(name, str(tmp_path / name.lower()))
        monkeypatch.setenv("HASKAP_CLAUDE_CODE_HOME", str(tmp_path / "claude-code"))
        monkeypatch.setenv("HASKAP_GLM_CODING_HOME", str(tmp_path / "glm-coding"))
        monkeypatch.setenv("HASKAP_LOCAL_ONLY", "1")
        monkeypatch.setenv("OPENHANDS_SUPPRESS_BANNER", "1")
        monkeypatch.setenv("PYTHONUNBUFFERED", "1")
        monkeypatch.setenv("HASKAP_PLAN_MAX_REQUESTS", "30")
        monkeypatch.setenv("HASKAP_PLAN_RETRIES", "0")

        # The stand-ins. The plan's accepts one key (the old one until it is revoked); the
        # API's accepts `api_accepts` ("old": the saved key works, "new": it was revoked
        # before the run began).
        self.plan_answers = PlanAnswers(None, revoke_after_tool=plan_revoked_mid_turn)
        self.plan = ZaiCodingWorld(tmp_path / "zai-world", key=PLAN_OLD, answer=self.plan_answers)
        self.plan_answers.world = self.plan
        self.api = start_api()
        self.api.key = API_OLD if api_accepts == "old" else API_NEW
        self.api.tool_calls = 0
        self.api.script = api_answers(self.api)
        self.recorder = Recorder(Script("pass"))
        for k, v in self.plan.env().items():
            monkeypatch.setenv(k, v)
        monkeypatch.setenv("HASKAP_TEST_PROVIDER", self.recorder.url)
        monkeypatch.setenv("HASKAP_TEST_KIMI", self.api.base + "/v1")

        # The connections the person has: every key saved the way the page saves it.
        provider_keys.save("glm-coding", PLAN_OLD)
        provider_keys.save(API_ROUTE, API_OLD)
        provider_keys.save("openai", "sk-recorder-openai-000000000000")
        provider_keys.save("anthropic", "sk-recorder-anthropic-0000000000")

        _bare, git_base = seed_github(tmp_path)
        self.clone = ensure_clone(FULL, "main", token=None, git_base=git_base)
        self.work = tmp_path / "work"
        self.work.mkdir()
        self.config_path = write_config(self.work, modes=True)
        (self.work / "tickets").mkdir()
        self.ticket = self.work / "tickets" / "0001-T-1.md"
        self.ticket.write_text(ticket_doc.render(Ticket(**TICKET), source="the test; no model call"))
        self.cfg = load_config(self.config_path, mode="trial", repo_path=self.clone)
        self.script = self.work / "recorded_harness.py"
        self.script.write_text(WRAPPER.format(root=str(ROOT)))
        self.runs = self.work / "runs"

    # ------------------------------------------------------------ the first run

    # The team as the product freezes it, resolved against this world's own configuration: Builder A
    # on the GLM Coding Plan with the Kimi Platform as its saved backup, the rest of the team on OpenAI
    # and Anthropic (a candidate GLM or Kimi writes is reviewed by another family), and the allowance
    # approved for the API.
    # Returns: the canonical definition.
    # Errors: AssertionError when the parameters do not check.
    def definition(self, allowance: float = 3.0) -> dict:
        import contextlib

        from harness.workflow import v4
        from tests.support.demo_scenarios import CLAUDE, GLM_PLAN, OPENAI

        # From the directory the run is started in: the settings a definition binds are
        # read from the configuration there, as the command reads them.
        with contextlib.chdir(self.work):
            params = v4.build_parameters(self.cfg, builders=1)
            for slot, a in params["agents"].items():
                a["chain"] = [CLAUDE if slot == "design-reviewer" else OPENAI]
            params["agents"]["builder-a"]["chain"] = [GLM_PLAN, API]
            # Documentation builds the change with the builder, on its chain: the
            # reviewers (OpenAI, Anthropic) stay independent of both.
            params["agents"]["documentation"]["chain"] = [GLM_PLAN, API]
            params["allowance_approved"] = True
            params["run_usd"] = allowance
            params["max_rounds"] = 2
            problems = v4.check_parameters(params, self.cfg, self.config_path)
            assert not problems, [(p.path, p.message) for p in problems]
            return v4.canonical(params, self.cfg, self.config_path)

    # The wrapper's command line up to the subcommand.
    def base(self) -> list[str]:
        return [sys.executable, str(self.script), "--config", str(self.config_path),
                "--mode", "trial", "--tickets-root", str(self.work / "tickets"),
                "--repo", str(self.clone)]

    # Runs `harness run` on the ticket with `definition` (default: definition()).
    # Returns: (output, exit code, run directory).
    def run(self, definition: dict | None = None) -> tuple[str, int, Path]:
        argv = [*self.base(), "run", "--ticket", str(self.ticket), "--workflow-json",
                json.dumps(definition or self.definition())]
        return self.exec(argv)

    # Runs `argv` from the work directory and finds the run it made.
    # Returns: (output, exit code, run directory).
    # Errors: AssertionError when the output names no run.
    def exec(self, argv: list[str], timeout: int = 900) -> tuple[str, int, Path]:
        done = subprocess.run(argv, cwd=self.work, env=os.environ.copy(), capture_output=True,
                              text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
        out = done.stdout + done.stderr
        ids = [line.split()[2] for line in out.splitlines() if line.startswith("run id:")]
        assert ids, out[-3000:]
        return out, done.returncode, self.runs / ids[0]

    # Runs `argv` as exec does, for a command that may refuse before it makes a run.
    # Returns: (output, exit code).
    def exec_any(self, argv: list[str], timeout: int = 900) -> tuple[str, int]:
        done = subprocess.run(argv, cwd=self.work, env=os.environ.copy(), capture_output=True,
                              text=True, timeout=timeout, check=False, stdin=subprocess.DEVNULL)
        return done.stdout + done.stderr, done.returncode

    # ------------------------------------------------------------ the server

    # Starts the real UI server over this world's runs, whose run and resume children are this world's
    # wrapper (the command, with the providers replaced), signed in as the owner.
    # Returns: a `ui` dict for tests.support.github_world (base, state, session, config).
    def server(self, monkeypatch) -> dict:
        from harness.config import load_config
        from harness.ui import server
        from tests.support import signin

        cfg = load_config(self.config_path)
        httpd = server.serve(config=cfg, config_path=self.config_path,
                             tickets_root=self.work / "tickets", port=0)
        state = httpd.RequestHandlerClass.state
        state.target_override = self.clone
        script = self.script

        # The argv with `-m harness.cli` replaced by the wrapper for run and resume.
        def scripted(argv):
            argv = list(argv)
            if argv[1:3] == ["-m", "harness.cli"] and {"run", "resume"} & set(argv):
                argv[1:3] = [str(script)]
            return argv

        real_argv, real_spawn = state.cli_argv, state.spawn
        self.children_log = self.work / "children.log"

        # Starts a child with its output kept in children.log, from the work directory.
        def spawn(argv, **kw):
            # What a child prints is kept, so a refusal before it records anything is readable.
            log = open(self.children_log, "ab")  # noqa: SIM115 - held by the child
            final = scripted(argv)
            # From the work directory, which the run's sandbox binds, so the wrapper it
            # runs again inside the sandbox is there to be found.
            return real_spawn(final, **{**kw, "stdout": log, "stderr": log,
                                        "cwd": str(self.work)})

        state.cli_argv = lambda *a, **kw: scripted(real_argv(*a, **kw))
        state.spawn = spawn
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        signin.configure(base)
        signin.enroll()
        self.httpd, self.state = httpd, state
        return {"base": base, "state": state, "session": signin.mint(), "config": cfg}

    # Stops the UI server, waits for (or kills) its children, and stops the recorder and both stand-ins.
    def close(self) -> None:
        for name in ("httpd",):
            srv = getattr(self, name, None)
            if srv is not None:
                srv.shutdown()
                srv.server_close()
        for child in list(getattr(getattr(self, "state", None), "started", {}).values()):
            try:
                child.process.wait(timeout=60)
            except Exception:  # noqa: BLE001 - kill what will not end
                child.process.kill()
        self.recorder.close()
        self.plan.close()
        self.api.release.set()
        self.api.shutdown()
        self.api.server_close()
