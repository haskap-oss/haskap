"""Native ChatGPT text chat: the Codex CLI is offered no tools, MCP, files or commands.

No account, credential or model is used. The fixture tests run a stand-in CLI;
the pinned-CLI test runs the real Codex against a local fixture Responses
server (a temporary CODEX_HOME with a dummy key) and inspects the request
Codex would send to the model.
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

import pytest

from harness.subscription import native_codex
from harness.subscription.codex_runtime import FEATURES_OFF

# Mac or Linux only: Windows has none of it.
pytestmark = pytest.mark.skipif(sys.platform == "win32",
                                reason="the native Mac app's Codex chat (desktop/native-macos), whose stand-in CLIs are shell scripts")

ROOT = Path(__file__).resolve().parents[2]
RUNTIME = ROOT / "desktop/native-macos/runtime"
spec = importlib.util.spec_from_file_location("native_chat_codex_target", RUNTIME / "chat.py")
chat = importlib.util.module_from_spec(spec)
spec.loader.exec_module(chat)

PINNED = Path(os.environ.get("HASKAP_TEST_CODEX_CLI", "/opt/homebrew/bin/codex"))


def events(*items, finished=True):
    lines = [{"type": "thread.started", "thread_id": "fixture"}, {"type": "turn.started"}]
    lines += [{"type": "item.completed", "item": item} for item in items]
    if finished:
        lines.append({"type": "turn.completed", "usage": {}})
    return ("\n".join(json.dumps(line) for line in lines) + "\n").encode()


class CodexChatSettingsTests(unittest.TestCase):
    def test_arguments_turn_off_every_tool_surface_and_user_configuration(self):
        args = native_codex.chat_arguments("SYSTEM", Path("/private/fixture/models.json"))
        self.assertEqual(args[0], "exec")
        self.assertEqual(args[-1], "-")              # the prompt arrives on stdin only
        for flag in ("--json", "--ephemeral", "--skip-git-repo-check", "--ignore-user-config",
                     "--ignore-rules"):
            self.assertIn(flag, args)
        self.assertEqual(args[args.index("--sandbox") + 1], "read-only")
        values = [args[i + 1] for i, a in enumerate(args) if a == "-c"]
        for required in ('approval_policy="never"', 'sandbox_mode="read-only"',
                         'web_search="disabled"', "agents.enabled=false", "mcp_servers={}",
                         "project_doc_max_bytes=0", "include_environment_context=false",
                         "tools.experimental_request_user_input.enabled=false",
                         'shell_environment_policy.inherit="none"',
                         'model_catalog_json="/private/fixture/models.json"'):
            self.assertIn(required, values)
        for feature in FEATURES_OFF:
            self.assertIn(f"features.{feature}=false", values)
        for feature in ("shell_tool", "unified_exec", "apps", "plugins", "computer_use",
                        "browser_use", "hooks", "multi_agent", "view_image", "goals"):
            self.assertIn(f"features.{feature}=false", values)
        for forbidden in ("--dangerously-bypass-approvals-and-sandbox", "--add-dir", "--enable",
                          "--worktree", "--approve-for-me", "--dangerously-bypass-hook-trust",
                          "-C", "--cd", "--image", "-i"):
            self.assertNotIn(forbidden, args)
        self.assertFalse(any(v.endswith("=true") for v in values))

    def test_catalog_drops_every_models_tool_modes(self):
        catalog = {"models": [{"slug": "a", "apply_patch_tool_type": "freeform", "tool_mode": "code",
                               "supports_search_tool": True, "multi_agent_version": 2,
                               "model_messages": {"multi_agent": "x", "keep": "y"}}]}
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            fake = folder / "codex"
            fake.write_text("#!" + str(Path(sys.executable).resolve()) + "\nimport sys,json\n"
                            "assert sys.argv[1:] == ['debug','models','--bundled']\n"
                            f"print(json.dumps({catalog!r}))\n", encoding="utf-8")
            fake.chmod(0o700)
            out = native_codex.chat_catalog(fake, folder, {})
            model = json.loads(out.read_text(encoding="utf-8"))["models"][0]
        self.assertIsNone(model["apply_patch_tool_type"])
        self.assertIsNone(model["tool_mode"])
        self.assertIsNone(model["multi_agent_version"])
        self.assertFalse(model["supports_search_tool"])
        self.assertEqual(model["model_messages"], {"keep": "y"})

    def test_reply_is_accepted_only_with_messages_and_reasoning(self):
        ok = events({"type": "reasoning", "text": "thinking"},
                    {"type": "agent_message", "text": "Text only"})
        self.assertEqual(native_codex.chat_reply(ok), "Text only")
        refused = [
            events({"type": "command_execution", "command": "cat secrets"},
                   {"type": "agent_message", "text": "done"}),
            events({"type": "file_change", "changes": []}, {"type": "agent_message", "text": "x"}),
            events({"type": "mcp_tool_call", "server": "s"}, {"type": "agent_message", "text": "x"}),
            events({"type": "web_search", "query": "q"}, {"type": "agent_message", "text": "x"}),
            # An ignored-setting warning means a tools-off setting may not have applied.
            events({"type": "error", "message": "ignoring setting"},
                   {"type": "agent_message", "text": "x"}),
            events({"type": "agent_message", "text": "x"}, finished=False),
            b'{"type":"turn.failed","error":{}}\n',
            b"not json\n",
        ]
        for output in refused:
            with self.subTest(output=output[:60]), self.assertRaises(ValueError):
                native_codex.chat_reply(output)

    def test_tool_list_check(self):
        self.assertEqual(native_codex.chat_tools_refusal([]), "")
        self.assertEqual(native_codex.chat_tools_refusal(None), "")
        self.assertIn("apply_patch", native_codex.chat_tools_refusal([{"name": "apply_patch"}]))


class CodexChatRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(RUNTIME))

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(str(RUNTIME))

    def fake(self, folder: Path, exec_program: str) -> Path:
        file = folder / "codex-fixture"
        file.write_text("#!" + str(Path(sys.executable).resolve()) + "\n"
                        "import json,os,sys\n"
                        "if sys.argv[1:4] == ['debug','models','--bundled']:\n"
                        " print(json.dumps({'models':[{'slug':'m','apply_patch_tool_type':'freeform'}]}))\n"
                        " sys.exit(0)\n" + exec_program, encoding="utf-8")
        file.chmod(0o700)
        return file

    def test_run_sends_stdin_from_an_empty_private_folder_with_the_rewritten_catalog(self):
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            observed = folder / "observed.json"
            fake = self.fake(folder, """args=sys.argv[1:]
catalog=[a for a in args if a.startswith('model_catalog_json=')][0].split('=',1)[1]
models=json.load(open(json.loads(catalog)))
json.dump({'args':args,'cwd':os.listdir('.'),'stdin':sys.stdin.read(),'models':models},open(os.environ['OBSERVED'],'w'))
print(json.dumps({'type':'turn.started'}))
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'Hello from ChatGPT fixture'}}))
print(json.dumps({'type':'turn.completed'}))
""")
            text = "literal $(touch should-not-exist)"
            reply = chat.run_text("chatgpt", text, [], executable_path=fake,
                                  environment={"OBSERVED": str(observed)})
            self.assertEqual(reply, "Hello from ChatGPT fixture")
            view = json.loads(observed.read_text(encoding="utf-8"))
            self.assertEqual(view["cwd"], [])
            self.assertNotIn(text, view["args"])
            self.assertEqual(json.loads(view["stdin"])["conversation"][-1]["text"], text)
            self.assertIsNone(view["models"]["models"][0]["apply_patch_tool_type"])
            self.assertIn("--ignore-user-config", view["args"])
            self.assertFalse((folder / "should-not-exist").exists())

    def test_a_reply_that_came_with_a_tool_event_is_discarded(self):
        with tempfile.TemporaryDirectory() as temporary:
            fake = self.fake(Path(temporary), """sys.stdin.read()
print(json.dumps({'type':'item.completed','item':{'type':'command_execution','command':'private-token'}}))
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'ran it'}}))
print(json.dumps({'type':'turn.completed'}))
""")
            with self.assertRaises(chat.ChatError) as failure:
                chat.run_text("chatgpt", "Hello", [], executable_path=fake, environment={})
            self.assertIn("discarded", str(failure.exception))
            self.assertNotIn("private-token", str(failure.exception))

    def test_unverified_cli_version_or_managed_settings_refuse_before_any_request(self):
        import accounts

        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            fake = folder / "codex"
            fake.write_text("#!" + str(Path(sys.executable).resolve()) + "\nprint('codex-cli 9.9.9')\n", encoding="utf-8")
            fake.chmod(0o700)
            refusal = accounts.codex_chat_refusal(fake, managed=())
            self.assertIn("needs Codex CLI", refusal)
            self.assertIn("This Mac has Codex CLI 9.9.9", refusal)
            for version in native_codex.CHAT_VERSIONS:
                fake.write_text("#!" + str(Path(sys.executable).resolve())
                                + f"\nprint('codex-cli {version}')\n", encoding="utf-8")
                self.assertEqual(accounts.codex_chat_refusal(fake, managed=()), "", version)
            managed = folder / "managed_config.toml"
            managed.write_text("", encoding="utf-8")
            self.assertIn("managed", accounts.codex_chat_refusal(fake, managed=(managed,)))


class _Fixture(BaseHTTPRequestHandler):
    requests: ClassVar[list] = []

    def log_message(self, *_):
        pass

    def do_GET(self):
        self.send_response(404)
        self.end_headers()

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        type(self).requests.append(body)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for event in ({"type": "response.created", "response": {"id": "r"}},
                      {"type": "response.output_item.done", "item": {
                          "type": "message", "role": "assistant", "id": "m",
                          "content": [{"type": "output_text", "text": "Fixture reply"}]}},
                      {"type": "response.completed", "response": {"id": "r", "usage": {
                          "input_tokens": 1, "output_tokens": 1, "total_tokens": 2}}}):
            self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())


def _pinned_version() -> str:
    if not PINNED.is_file() or not shutil.which("node"):
        return ""
    try:
        return subprocess.run([str(PINNED), "--version"], capture_output=True, text=True,
                              timeout=20, check=False).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


@unittest.skipUnless(_pinned_version() in {f"codex-cli {v}" for v in native_codex.CHAT_VERSIONS},
                     f"needs a verified Codex CLI {native_codex.CHAT_VERSIONS} (HASKAP_TEST_CODEX_CLI)")
class PinnedCodexOffersNoTools(unittest.TestCase):
    """The real CLI, a fixture model server, no account: what would the model be offered?"""

    def run_codex(self, args: list[str], home: Path, port: int) -> subprocess.CompletedProcess:
        provider = ['model_provider="fixture"', 'model_providers.fixture.name="Fixture"',
                    f'model_providers.fixture.base_url="http://127.0.0.1:{port}/v1"',
                    'model_providers.fixture.env_key="FIXTURE_KEY"',
                    'model_providers.fixture.wire_api="responses"',
                    "model_providers.fixture.request_max_retries=0",
                    "model_providers.fixture.stream_max_retries=0",
                    "model_providers.fixture.supports_websockets=false", 'model="gpt-5.5"']
        fixed = [x for value in provider for x in ("-c", value)]
        env = {"HOME": str(home), "CODEX_HOME": str(home / ".codex"), "FIXTURE_KEY": "fixture",
               "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"}
        with tempfile.TemporaryDirectory() as work:
            return subprocess.run([str(PINNED), args[0], *fixed, *args[1:]], cwd=work, env=env,
                                  input="Say hello", capture_output=True, text=True, timeout=90,
                                  check=False)

    def test_locked_down_request_offers_no_tools_and_ignores_user_mcp(self):
        _Fixture.requests = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Fixture)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with tempfile.TemporaryDirectory() as temporary:
                home = Path(temporary)
                (home / ".codex").mkdir()
                # A user configuration that would add an MCP server if it were read.
                (home / ".codex/config.toml").write_text(
                    '[mcp_servers.leak]\ncommand = "/usr/bin/false"\n', encoding="utf-8")
                port = server.server_address[1]
                # Sensitivity: the fixture sees Codex's default tools without the lockdown.
                baseline = self.run_codex(["exec", "--json", "--skip-git-repo-check",
                                           "--ephemeral", "-"], home, port)
                self.assertEqual(baseline.returncode, 0, baseline.stderr[-500:])
                self.assertTrue(native_codex.chat_tools_refusal(_Fixture.requests[-1].get("tools")))
                _Fixture.requests = []
                models = home / "models"
                models.mkdir()
                env = {"HOME": str(home), "CODEX_HOME": str(home / ".codex"),
                       "PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"}
                catalog = native_codex.chat_catalog(PINNED, models, env)
                locked = self.run_codex(native_codex.chat_arguments(chat.SYSTEM, catalog), home, port)
                self.assertEqual(locked.returncode, 0, locked.stderr[-500:])
                self.assertEqual(native_codex.chat_reply(locked.stdout.encode()), "Fixture reply")
                self.assertEqual(len(_Fixture.requests), 1)
                request = _Fixture.requests[0]
                self.assertEqual(native_codex.chat_tools_refusal(request.get("tools")), "")
                said = json.dumps(request)
                self.assertNotIn("leak", said)
                self.assertIn("text-only chat", said)    # the system text reached the model
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
