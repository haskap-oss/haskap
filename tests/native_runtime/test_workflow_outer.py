"""Real native outer sandbox and transactional record view checks."""

from __future__ import annotations

import importlib.util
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
        (self.tickets / "sessions").mkdir(parents=True)

    def test_native_view_only_stages_own_records_and_canonicalizes_paths(self):
        own = self.tickets / "own.md"
        foreign = self.tickets / "foreign.md"
        own.write_text("ours")
        foreign.write_text("other task")
        (self.tickets / "sessions" / "alpha.jsonl").write_text(
            json.dumps({"ticket_path": str(own)}) + "\n"
        )
        (self.tickets / "sessions" / "bravo.jsonl").write_text("foreign transcript")
        scope = record_scope.Scope(
            str(self.tickets),
            sessions=["alpha"],
            writable_sessions=["alpha"],
            tickets=[str(own)],
        )
        view = record_scope.View(scope)
        self.addCleanup(shutil.rmtree, view.stage, True)
        binds = sandbox.Binds()
        view.mount(binds)
        self.assertEqual(binds.views, [])
        self.assertFalse((view.stage / "foreign.md").exists())
        self.assertFalse((view.stage / "sessions" / "bravo.jsonl").exists())
        self.assertEqual((view.stage / "own.md").read_text(), "ours")
        staged = (view.stage / "sessions" / "alpha.jsonl").read_text()
        self.assertEqual(json.loads(staged)["ticket_path"], str(view.stage / "own.md"))
        self.assertEqual(
            json.loads(view._rewrite_record(staged, view.stage, self.tickets))[
                "ticket_path"
            ],
            str(own),
        )
        self.assertTrue(view.child_scope().allows("ticket", str(view.stage / "own.md")))
        argv = [
            sys.executable,
            "-m",
            "harness.cli",
            "--tickets-root",
            str(self.tickets),
            "spec-turn",
        ]
        self.assertEqual(macos_sandbox._record_argv(argv, binds)[4], str(view.stage))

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

    def test_live_record_service_promotes_only_staged_session(self):
        from harness.decide import spec_session

        own_ticket = self.tickets / "own.md"
        own_ticket.write_text("own task")
        foreign = self.tickets / "sessions" / "bravo.jsonl"
        foreign.write_text("other conversation")
        session = spec_session.Session(
            session_id="alpha",
            objective="own conversation",
            ticket_path=str(own_ticket),
        )
        spec_session.save(session, self.tickets)
        scope = record_scope.Scope(
            str(self.tickets),
            sessions=["alpha"],
            writable_sessions=["alpha"],
            tickets=[str(own_ticket)],
        )
        view = record_scope.View(scope)
        self.addCleanup(shutil.rmtree, view.stage, True)
        binds = sandbox.Binds()
        sandbox.add_interpreter(binds)
        binds.add_ro(Path(__file__).resolve().parents[2])
        view.mount(binds)
        program = """
import json, sys
from pathlib import Path
from harness.decide import spec_session
from harness.runtime import record_scope
root = Path(record_scope.current().tickets_root)
s = spec_session.load(root, 'alpha')
s.objective = 'native promoted'
spec_session.save(s, root)
try:
    Path(sys.argv[1]).read_text()
except PermissionError:
    pass
else:
    raise RuntimeError('foreign conversation was readable')
"""
        code = macos_sandbox.run_supervised(
            [sys.executable, "-c", program, str(foreign)],
            binds,
            cwd=Path(__file__).resolve().parents[2],
            services=record_scope.with_service(view),
        )
        self.assertEqual(code, 0)
        promoted = spec_session.load(self.tickets, "alpha")
        self.assertEqual(promoted.objective, "native promoted")
        self.assertEqual(promoted.ticket_path, str(own_ticket))
        self.assertEqual(foreign.read_text(), "other conversation")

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

    def test_real_sdk_editor_terminal_protected_input_and_cancellation(self):
        from harness.runtime import macos_seatbelt

        _, problems = macos_seatbelt.probe()
        if problems:
            self.skipTest("native workflow acceptance unavailable: " + "; ".join(problems))
        if importlib.util.find_spec("openhands") is None:
            self.skipTest("run with the project's Python environment (missing: openhands)")
        binds = sandbox.Binds()
        sandbox.add_interpreter(binds)
        binds.add_ro(Path(__file__).resolve().parents[2])
        own, scratch = self.root / "candidate", self.root / "scratch"
        own.mkdir()
        scratch.mkdir()
        (own / "fixed.txt").write_text("protected input")
        binds.add_rw(own, scratch)
        output = own / "proof.json"
        program = r"""
import json,sys,threading,time
from pathlib import Path
from harness.agents.macos_terminal import NativeConfinedTerminalExecutor
from harness.agents.confined_tools import terminal_env,CONFINED_SHELL,ConfinedEditorExecutor
from harness.runtime import protected_fs,macos_process
from openhands.tools.terminal.definition import TerminalAction
from openhands.tools.file_editor.definition import FileEditorAction
own,scratch,output=map(Path,sys.argv[1:])
protected_fs.ensure([own],['fixed.txt'])
editor=ConfinedEditorExecutor(str(own),[str(own)],str(scratch))
try:
    made=editor(FileEditorAction(command='create',path=str(own/'made.txt'),file_text='real edit'))
    blocked=editor(FileEditorAction(command='str_replace',path=str(own/'fixed.txt'),old_str='protected input',new_str='bad'))
    assert not made.is_error and blocked.is_error
finally:editor.close()
terminal=NativeConfinedTerminalExecutor(str(own),shell_path=str(CONFINED_SHELL),env=terminal_env([own],scratch,network='none'))
try:
    answered=terminal(TerminalAction(command='printf native-terminal-ok',timeout=5))
    blocked=terminal(TerminalAction(command='printf bad >fixed.txt',timeout=5))
    assert answered.exit_code==0 and 'native-terminal-ok' in str(answered)
    assert blocked.exit_code!=0
    terminal(TerminalAction(command='echo $$ >shell.pid',timeout=5))
    shell=int((own/'shell.pid').read_text())
    errors=[]
    def wait_for_command():
        try:terminal(TerminalAction(command='sleep 30',timeout=35))
        except Exception as error:errors.append(type(error).__name__)
    worker=threading.Thread(target=wait_for_command)
    worker.start();time.sleep(.3);terminal.interrupt();worker.join(timeout=8)
    assert not worker.is_alive(),'cancelled terminal did not finish'
    deadline=time.monotonic()+5
    while (row:=macos_process.stat(shell)) and row['state']!='Z' and time.monotonic()<deadline:time.sleep(.05)
    assert row is None or row['state']=='Z','cancelled shell survived'
    output.write_text(json.dumps({'editor':True,'terminal':True,'protected':True,'cancelled':True}))
finally:terminal.close()
"""
        code = macos_sandbox.run_supervised(
            [sys.executable, "-c", program, str(own), str(scratch), str(output)],
            binds,
            cwd=Path(__file__).resolve().parents[2],
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(output.read_text()),
            dict.fromkeys(["editor", "terminal", "protected", "cancelled"], True),
        )
        self.assertEqual((own / "fixed.txt").read_text(), "protected input")
        self.assertEqual((own / "made.txt").read_text(), "real edit")


if __name__ == "__main__":
    unittest.main()
