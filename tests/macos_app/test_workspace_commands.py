"""Exercise scripts emitted by the compiled Mac host without launching UI or a VM."""
import json
import os
import shutil
import subprocess
import unittest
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
