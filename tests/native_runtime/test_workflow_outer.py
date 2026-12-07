"""Real native outer sandbox and transactional record view checks."""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from harness.runtime import macos_sandbox, record_scope, sandbox


@unittest.skipUnless(sys.platform == "darwin", "native macOS boundary")
class NativeRecordView(unittest.TestCase):
    def setUp(self):
        self.root = Path(
            tempfile.mkdtemp(prefix="haskap-native-record-test-", dir="/private/tmp")
        )
        self.addCleanup(shutil.rmtree, self.root, True)
        env = patch.dict(
            os.environ,
            {
                "HASKAP_HOME": str(self.root / "home"),
                "HASKAP_LAYOUT": "xdg",
                "XDG_CONFIG_HOME": str(self.root / "config"),
                "XDG_DATA_HOME": str(self.root / "data"),
                "XDG_CACHE_HOME": str(self.root / "cache"),
                "XDG_STATE_HOME": str(self.root / "state"),
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.tickets = self.root / "tickets"
        self.tickets.mkdir(parents=True)

    def test_live_outer_denials_and_own_write(self):
        binds = sandbox.Binds()
        sandbox.add_interpreter(binds)
        binds.add_ro(Path(__file__).resolve().parents[2])
        own = self.root / "own"
        own.mkdir()
        binds.add_rw(own)
        output = own / "result.json"
        program = (
            "from harness.runtime import sandbox; import json; from pathlib import Path; Path("
            + repr(str(output))
            + ").write_text(json.dumps(sandbox.verify()))"
        )
        code = macos_sandbox.run_supervised(
            [sys.executable, "-c", program],
            binds,
            cwd=Path(__file__).resolve().parents[2],
        )
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(output.read_text()), [])

    def test_live_record_view_shows_only_the_command_s_own_ticket(self):
        own_ticket = self.tickets / "own.md"
        own_ticket.write_text("own task")
        foreign = self.tickets / "other.md"
        foreign.write_text("another run's task")
        scope = record_scope.Scope(str(self.tickets), tickets=[str(own_ticket)])
        view = record_scope.View(scope)
        self.addCleanup(shutil.rmtree, view.stage, True)
        binds = sandbox.Binds()
        sandbox.add_interpreter(binds)
        binds.add_ro(Path(__file__).resolve().parents[2])
        view.mount(binds)
        program = """
import sys
from pathlib import Path
from harness.runtime import record_scope
root = Path(record_scope.current().tickets_root)
assert (root / 'own.md').read_text() == 'own task'
try:
    Path(sys.argv[1]).read_text()
except PermissionError:
    pass
else:
    raise RuntimeError('another task was readable')
"""
        code = macos_sandbox.run_supervised(
            [sys.executable, "-c", program, str(foreign)],
            binds,
            cwd=Path(__file__).resolve().parents[2],
            services=record_scope.with_service(view),
        )
        self.assertEqual(code, 0)
        self.assertEqual(foreign.read_text(), "another run's task")

    def test_live_outer_starts_confined_editor_style_child(self):
        binds = sandbox.Binds()
        sandbox.add_interpreter(binds)
        binds.add_ro(Path(__file__).resolve().parents[2])
        own = self.root / "candidate"
        own.mkdir()
        records = self.root / "records"
        records.mkdir()
        secret = records / "audit.jsonl"
        secret.write_text("trusted run record")
        binds.add_rw(own, records)
        binds.agent_hidden = [records]
        output = own / "result.json"
        inner = """
import json, os, sys
from pathlib import Path
Path(sys.argv[1]).write_text('candidate change')
results = {}
for name, operation in [('record', lambda: Path(sys.argv[2]).read_text()),
                        ('signal', lambda: os.kill(int(sys.argv[3]), 0)),
                        ('setsid', os.setsid)]:
    try:
        operation()
        results[name] = 'allowed'
    except PermissionError:
        results[name] = 'denied'
print(json.dumps(results))
"""
        program = """
import json, os, subprocess, sys
from pathlib import Path
from harness.runtime import confine
own, secret, output, inner = sys.argv[1:]
command = confine.command([sys.executable, '-c', inner, str(Path(own)/'changed.txt'), secret, str(os.getpid())],
                          [Path(own)], hidden=[str(Path(secret).parent)])
result = subprocess.run(command, cwd=own, env=confine.environment(os.environ, own), capture_output=True, text=True)
Path(output).write_text(json.dumps({'code':result.returncode,'out':result.stdout,'err':result.stderr}))
"""
        code = macos_sandbox.run_supervised(
            [sys.executable, "-c", program, str(own), str(secret), str(output), inner],
            binds,
            cwd=Path(__file__).resolve().parents[2],
        )
        self.assertEqual(code, 0)
        result = json.loads(output.read_text())
        self.assertEqual(result["code"], 0, result)
        self.assertEqual(
            json.loads(result["out"]),
            {"record": "denied", "signal": "denied", "setsid": "denied"},
        )
        self.assertEqual((own / "changed.txt").read_text(), "candidate change")
        self.assertEqual(secret.read_text(), "trusted run record")


if __name__ == "__main__":
    unittest.main()
