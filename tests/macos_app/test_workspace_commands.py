"""Exercise scripts emitted by the compiled Mac host without launching UI or a VM."""
import json
import os
import shutil
import subprocess
import unittest
import unittest.mock
from pathlib import Path


@unittest.skipUnless(os.environ.get("HASKAP_MAC_TEST_EXECUTABLE") and shutil.which("node"),
                     "requires a built Mac executable and Node; no application/runtime is started")
class WorkspaceCommandTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = str(Path(os.environ["HASKAP_MAC_TEST_EXECUTABLE"]).resolve())

    def script(self, command):
        return subprocess.check_output([self.binary, "--workspace-script", command], text=True)

    def evaluate(self, command, selector, scenario):
        check = r"""
const vm = require('node:vm');
const [script, selector, scenario] = JSON.parse(process.argv[1]);
let clicks = 0;
const app = {inert:scenario==='inert', hasAttribute:()=>scenario==='inert-attribute'};
const control = {disabled:scenario==='disabled', getAttribute:()=>scenario==='aria-disabled'?'true':null,
  closest:()=>scenario==='inert-parent'?{}:null, click:()=>clicks++};
const document = {querySelector: query => query==='.app'?(scenario==='missing-app'?null:app):
  query==='.modal'?(scenario==='modal'?{}:null):query===selector?(scenario==='missing-control'?null:control):null};
const result = vm.runInNewContext(script, {document});
process.stdout.write(JSON.stringify({result, clicks}));
"""
        return json.loads(subprocess.check_output(["node", "-e", check,
            json.dumps([self.script(command), selector, scenario])], text=True))

    def test_each_command_uses_the_existing_control(self):
        for command, selector in [("new", "#newchat"), ("settings", "#nav-settings"), ("home", "#brand-home")]:
            with self.subTest(command=command):
                self.assertEqual(self.evaluate(command, selector, "ready"), {"result": True, "clicks": 1})

    def test_unavailable_workspace_cannot_invoke_controls(self):
        for scenario in ["inert", "inert-attribute", "modal", "disabled", "aria-disabled", "inert-parent", "missing-app", "missing-control"]:
            with self.subTest(scenario=scenario):
                self.assertEqual(self.evaluate("new", "#newchat", scenario), {"result": False, "clicks": 0})

    def test_unknown_command_is_rejected(self):
        result = subprocess.run([self.binary, "--workspace-script", "shell"], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stdout, "")


@unittest.skipUnless(os.environ.get("HASKAP_MAC_TEST_EXECUTABLE"),
                     "requires a built Mac executable; no application/runtime is started")
class ClaudeSignInScriptTests(unittest.TestCase):
    def script(self, directory):
        binary = str(Path(os.environ["HASKAP_MAC_TEST_EXECUTABLE"]).resolve())
        return subprocess.check_output([binary, "--signin-script", directory], text=True)

    def test_script_is_the_fixed_lima_command_the_page_shows(self):
        from harness.subscription import claude_signin

        text = self.script("/private/var/folders/x/haskap-signin")
        with unittest.mock.patch.dict(os.environ, {"HASKAP_DESKTOP_CONTAINER": "1",
                                                   "HASKAP_DESKTOP_ENGINE": "lima"}):
            shown = claude_signin.terminal_command()
        self.assertIn(shown, text.splitlines())
        self.assertIn("rm -rf -- '/private/var/folders/x/haskap-signin'", text)
        self.assertNotIn("osascript", text)

    def test_directory_is_quoted_not_interpreted(self):
        text = self.script("/tmp/a'; touch /tmp/pwn; '")
        subprocess.run(["bash", "-n", "/dev/stdin"], input=text, text=True, check=True)
        self.assertIn("rm -rf -- '/tmp/a'\\''; touch /tmp/pwn; '\\'''", text)

    def test_source_has_no_page_supplied_text_path(self):
        source = (Path(__file__).resolve().parents[2] / "desktop/macos/HaskapApp.swift").read_text()
        body = source.split("@objc func claudeSignIn()")[1].split("@objc func copyInstall")[0]
        self.assertNotIn("evaluateJavaScript", body)
        self.assertNotIn("web.url", body)


class ScriptNavigationPolicyTests(unittest.TestCase):
    """Source-level pins: outside sites never load in the web view; script-started ones need a confirmation."""
    def body(self):
        source = (Path(__file__).resolve().parents[2] / "desktop/macos/HaskapApp.swift").read_text()
        return source.split("decidePolicyFor action: WKNavigationAction")[1].split("func webView(_ webView: WKWebView, createWebViewWith")[0]

    def test_script_navigation_asks_before_opening_and_is_always_cancelled(self):
        body = self.body()
        self.assertIn("isScriptExternalNavigation(url, mainFrame: action.targetFrame?.isMainFrame ?? false", body)
        self.assertIn("askToOpenExternally(url)", body)
        self.assertTrue(body.rstrip().endswith("decisionHandler(.cancel)\n    }") or "decisionHandler(.cancel)" in body.split("askToOpenExternally")[1])
        # the non-click branch must not call NSWorkspace directly
        self.assertNotIn("NSWorkspace", body.split("else if action.navigationType != .linkActivated")[1].split("\n")[0])

    @unittest.skipUnless(os.environ.get("HASKAP_MAC_TEST_EXECUTABLE"), "requires a built Mac executable")
    def test_compiled_self_test_covers_the_policy(self):
        out = subprocess.check_output([str(Path(os.environ["HASKAP_MAC_TEST_EXECUTABLE"]).resolve()), "--self-test"], text=True)
        self.assertIn("checks passed", out)
