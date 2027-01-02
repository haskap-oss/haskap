# tests/entries/test_codex_security_adapter.py
# Purpose: Checks the Codex Security entry ("Scan my code for vulnerabilities"): its manifest
#   (own-client, openai-chat model protocol, R3 risk, the scan entry point and its SARIF
#   findings output), its pinned upstream (unchanged, Apache-2.0), its runner's launch plan
#   (the workspace scanned, the model through the proxy, telemetry off, the pinned Node), its
#   npm lockfile, and its integrations on the person's own accounts (GitHub, Linear, and its
#   Sonar import, jailed against a stand-in for SonarQube Cloud and, with HASKAP_NETWORK_ALLOW,
#   against SonarQube Cloud itself), and its Codex Security Cloud publication on the person's
#   ChatGPT plan through Haskap's proxy (harness.runtime.proxy AARDVARK_ROUTE), each upload on
#   their yes: jailed against a stand-in for its Cloud and a stand-in ChatGPT sign-in.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import os
import shlex
import sys

import pytest

from harness.entries import broker, install, registry
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.runtime import winsock_unix
from tests.support.sources import assert_source

# Where the runs here, which are on no project, have what it keeps, in its home.
OWN = "by-project/no-project/state"

# The start of a command whose keys a shell reads from the run's sealed file, after the shell
# (Windows has no exec: the shell there waits for the command and ends with its status).
READS_KEYS = ("-c", '. "$0" && rm -f "$0" && ' + (
    '"$@"; exit $?' if sys.platform == "win32" else 'exec "$@"'))


def _entry():
    e = registry.entries().get("codex-security")
    assert e is not None, "codex-security is not listed in adapters/index.yaml"
    return e


# Lays out in ``inst`` the files its runner looks for in an installation, empty, named as this
# platform's downloads name them. Returns: its Codex.
def _stand_in(inst):
    from adapters.codex_security_adapter import runner

    build = "win32-x64" if sys.platform == "win32" else "linux-x64"
    codex = inst / runner.CODEX.replace("codex-*", f"codex-{build}").replace("/*/", "/x/")
    for f in (inst / runner.NODE, inst / runner.CS_ENTRY, codex):
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"")
    return codex


# Returns: The shell a command that is given the person's account keys starts with: /bin/sh, and
#   on Windows, which has none, Haskap's BusyBox's.
def _keys_shell():
    from adapters._shared import host_agents

    if sys.platform != "win32":
        return ("/bin/sh",)
    if __import__("harness.runtime.toolchains", fromlist=["x"]).busybox() is None:
        pytest.skip("BusyBox is not installed here")
    return (str(host_agents._busybox()), "sh")


# The home Haskap keeps for it, for one jailed run: private, in the test's own folder. On Windows
# in a new folder of the person's local data, removed when the test ends: Codex Security refuses
# a home under a folder another identity may change, as a PC's temporary folder can be.
@pytest.fixture
def entry_home(tmp_path, monkeypatch):
    import shutil
    import uuid
    from pathlib import Path

    from harness.entries import homes

    if sys.platform == "win32":
        base = Path(os.environ["LOCALAPPDATA"]) / f"haskap-test-{uuid.uuid4().hex[:12]}"
        base.mkdir()
        home = base / "home"
        home.mkdir()
    else:
        base = None
        home = tmp_path / "home"
        home.mkdir(mode=0o700)
        tmp_path.chmod(0o700)
    monkeypatch.setattr(homes, "home", lambda _i: home)
    yield home
    if base is not None:
        shutil.rmtree(base, ignore_errors=True)


# Returns: The environment a program started by a test needs: the system's PATH, and on Windows
#   its own folder (SystemRoot), without which Node and git do not start.
def _base_env():
    if sys.platform != "win32":
        return {"PATH": "/usr/bin:/bin"}
    return {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}


# ------------------------------------------------------------------ manifest

def test_its_manifest_is_a_model_using_scanner():
    e = _entry()
    m = e.manifest
    assert m.kind == "own-client" and m.outcome == "Scan my code for vulnerabilities"
    assert m.models.protocol == "openai-chat"
    assert m.models.env.base_url == "OPENAI_BASE_URL"
    assert m.models.env.key == "OPENAI_API_KEY"
    assert m.sandbox.workspace == "ro"
    p = m.entry_points[0]
    assert p.id == "scan"
    # Its SARIF, and every file of its scan's results; its other commands an entry point.
    assert [o.glob for o in p.outputs] == ["findings.sarif.json", "scan/**/*"]
    assert [x.id for x in m.entry_points] == ["scan", "command", "cloud-findings"]
    assert m.sandbox.home
    # On Windows its scan-folder check opens each folder on the way to its scan folder.
    assert m.sandbox.windows_lists_above
    assert p.check is not None
    # It runs commands, with no sandbox but Haskap's: said so, and each checked first.
    assert m.risk.tier == "R3" and "sandbox is off" in " ".join(m.risk.reasons)
    assert m.controls["risky_commands"] == "hooks"
    assert m.compute.gpu == "none"


def test_its_connections_route_through_the_proxy():
    m = _entry().manifest
    conns = m.models.connections
    assert conns["api_key"] == "proxy"
    assert conns["openrouter"] == "proxy"
    assert conns["local"] == "proxy"
    assert conns["claude_sub"] == "rehost"
    assert conns["chatgpt_sub"] == "rehost"


def test_every_connection_is_named():
    m = _entry().manifest
    assert set(m.models.connections) == set(CONNECTIONS)


def test_its_upstream_copy_is_unchanged():
    e = _entry()
    assert_source(e)
    assert e.manifest.upstream.licence == "Apache-2.0"
    assert (e.source_dir / "LICENSE").is_file()


# ------------------------------------------------------------------ lockfile

def test_its_lockfile_pins_packages_with_integrity_hashes():
    import json

    lock = _entry().adapter_dir / "package-lock.json"
    assert lock.is_file()
    data = json.loads(lock.read_text(encoding="utf-8"))
    pkgs = {k: v for k, v in data.get("packages", {}).items() if k}
    assert any("codex-security" in k for k in pkgs)
    assert all(v.get("integrity", "").startswith("sha512-") for v in pkgs.values()
               if v.get("integrity"))


# ------------------------------------------------------------------ runner

def test_its_runner_builds_a_plan_with_the_proxy_and_no_telemetry(tmp_path):
    from adapters.codex_security_adapter import runner

    e = _entry()
    task = tmp_path / "target.md"
    task.write_text("Scan the working copy for vulnerabilities\n", encoding="utf-8")
    inst = tmp_path / "inst"
    codex = _stand_in(inst)
    (tmp_path / "ws").mkdir()
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                     install_dir=inst, workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"target": task}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-grant-token")
    plan = runner.RUNNER.prepare(ctx)
    argv_str = " ".join(str(a) for a in plan.argv)
    assert "codex-security.mjs" in argv_str
    assert "scan" in plan.argv
    assert str(tmp_path / "ws") in plan.argv
    assert "--fail-on-severity" in plan.argv and "medium" in plan.argv
    assert "--auth" in plan.argv and "api-key" in plan.argv
    assert plan.env["OPENAI_BASE_URL"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert plan.env["OPENAI_API_KEY"] == "hx-grant-token"
    # The run's model and no other; its Codex under Haskap's controls.
    assert plan.argv[plan.argv.index("--model") + 1] == "gpt-5.5"
    assert plan.env["HASKAP_CS_CODEX"] == str(codex)
    assert plan.env["CODEX_CLI_PATH"] == str(runner.codex_cli(ctx))
    settings = plan.env["HASKAP_CS_SETTINGS"]
    assert "hooks.PreToolUse" in settings and "pretooluse_hook.py" in settings
    assert "shell_environment_policy.exclude" in settings
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (tmp_path / "s").stat().st_mode & 0o077 == 0
    assert plan.env["DO_NOT_TRACK"] == "1"
    assert "CODEX_SECURITY_STATE_DIR" in plan.env
    assert plan.env["PATH"].startswith(str((inst / runner.NODE).parent) + os.pathsep)
    assert not any(v.startswith("hx-") for k, v in plan.env.items()
                   if k != "OPENAI_API_KEY")


# ------------------------------------------------------------------ a whole scan on Windows

# What a model of the scan writes, as its security-scan skill says: the scan's two canonical
# files, one finding in src/app.py, with the target its scan was given. (PowerShell, the shell
# of its Codex on Windows.)
DRAFT = r"""
$f = @{ findings = @(@{ ruleId = 'sql-injection.query-builder';
  identity = @{ anchor = 'search-query' }; title = 'SQL injection in search';
  summary = 'A name from the request becomes part of the SQL text.';
  severity = @{ level = 'high'; rationale = 'The text is the attacker''s.' };
  confidence = @{ level = 'high'; rationale = 'The one caller passes it as it is.' };
  taxonomy = @{ category = 'sql-injection'; cwe = @('CWE-89') };
  locations = @(@{ path = 'src/app.py'; startLine = 3; endLine = 3; role = 'root_control' });
  provenance = @{ source = 'local_plugin' };
  remediation = 'Pass the name as a parameter.' }) }
$m = @{ scan = @{ target = @{ kind = $env:CODEX_SECURITY_TARGET_KIND };
  scope = @{ summary = 'The whole repository.' };
  reviewState = @{ surfaces = @(@{ id = 's1'; label = 'Search'; disposition = 'reported';
      receiptRefs = @() }); explicitExclusions = @(); deferred = @() } } }
$d = $env:CODEX_SECURITY_SCAN_DIR
[IO.File]::WriteAllText("$d\findings.json", ($f | ConvertTo-Json -Depth 20))
[IO.File]::WriteAllText("$d\scan-manifest.json", ($m | ConvertTo-Json -Depth 20))
"""


# What answers its check of its private folders in the Windows jail (shim/
# haskap_private_folder.py) leaves out the jail's own entry alone: any other identity is printed
# for Codex Security to refuse, and a folder it cannot read and has no record of ends it.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists")
def test_its_private_folder_check_still_sees_every_other_identity(entry_home, monkeypatch,
                                                                  capsys):
    import subprocess

    from adapters.codex_security_adapter.shim import haskap_private_folder as helper

    jail, other = "S-1-15-2-1-2-3-4-5-6-7", "S-1-15-2-7-6-5-4-3-2-1"
    home = entry_home / "private"
    assert helper.make(str(home)) == 0
    assert helper.descriptor(str(home)).count("(A;") == 3  # the person, SYSTEM, Administrators
    (home / "held").write_text("x", encoding="utf-8")
    record = entry_home / "folders.json"
    helper.record(str(home), record)
    for sid in (jail, other):
        subprocess.run(["icacls", str(home), "/grant", f"*{sid}:(OI)(CI)M"], check=True,
                       capture_output=True)
    monkeypatch.setattr(helper, "_token_sid", lambda what: jail if what == 31 else "S-1-5-18")
    assert helper.read(str(home), str(record)) == 0
    said = capsys.readouterr().out
    assert jail not in said and said.count(other) == 2  # on the folder, and on what it holds
    assert said.splitlines()[-1] == f"{helper.COMPLETE}{len(helper.above(str(home))) + 2}"
    # A denying entry is never left out, nor another container whose name begins the same.
    assert helper.without(f"D:(D;;FA;;;{jail})(A;;FA;;;{jail}9)", jail) == \
        f"D:(D;;FA;;;{jail})(A;;FA;;;{jail}9)"
    # A folder above that the jail may not read is the record's; with none, it ends.
    real = helper.descriptor

    def descriptor(path):
        if path == str(home.parent):
            raise PermissionError(5, "denied")
        return real(path)

    monkeypatch.setattr(helper, "descriptor", descriptor)
    assert helper.read(str(home), str(record)) == 0
    record.write_text("{}", encoding="utf-8")
    with pytest.raises(PermissionError):
        helper.read(str(home), str(record))
    # A link in it is refused, as Codex Security's own script refuses it.
    import _winapi

    monkeypatch.setattr(helper, "descriptor", real)
    _winapi.CreateJunction(str(entry_home), str(home / "link"))
    assert helper.read(str(home), str(record)) == 1


# What runs Codex Security's own check of a private folder, unmodified, on each folder named
# after it, and prints what it said of each: "private", or why it refused it.
CHECK_FOLDERS = r"""
import { pathToFileURL } from 'node:url';
const { requirePrivateDirectory } = await import(pathToFileURL(process.argv[2]).href);
const said = {};
for (const folder of process.argv.slice(3)) {
  try { await requirePrivateDirectory({}, folder, 'test folder'); said[folder] = 'private'; }
  catch (e) { said[folder] = e.message; }
}
console.log(JSON.stringify(said));
"""


# Codex Security's own check, unmodified, in a real Windows jail with Haskap's two programs
# answering for it: a folder that is the person's alone passes though the jail is in its access
# list; one that lets in everyone, or another sandbox, or holds a file or is in a folder that
# does, is refused; and so is every folder when Haskap recorded nothing of the folders above.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists and its sandbox")
def test_codex_security_still_refuses_a_folder_others_may_open(tmp_path, entry_home):
    import json
    import subprocess
    from pathlib import Path

    from adapters.codex_security_adapter import runner
    from adapters.codex_security_adapter.shim import haskap_private_folder as helper
    from harness.entries import install
    from harness.platform.windows import windows_sandbox
    from harness.runtime import jail
    from tests.entries.test_scanner_entries import _ready

    if not _ready("codex-security"):
        pytest.skip("Codex Security is not installed here, or no sandbox")
    inst = install.installed(_entry())
    runtime = inst / Path(runner.CS_ENTRY).parents[1] / "dist" / "runtime.js"
    everyone, sandbox = "*S-1-1-0", "*S-1-15-2-7-6-5-4-3-2-1"
    folders, recorded = {}, {}
    for name in ("alone", "everyone", "sandbox", "file", "above"):
        folders[name] = home = entry_home / name / "home"
        home.mkdir(parents=True)
        windows_sandbox.make_owner_only(str(home))
        (home / "held").write_text("x", encoding="utf-8")
    for at, who in ((folders["everyone"], everyone + ":(OI)(CI)R"),
                    (folders["sandbox"], sandbox + ":(OI)(CI)R"),
                    (folders["file"] / "held", everyone + ":R"),
                    (folders["above"].parent, everyone + ":M")):
        subprocess.run(["icacls", str(at), "/grant", who], check=True, capture_output=True)
    given = tmp_path / "given"
    given.mkdir()
    for home in folders.values():
        helper.record(str(home), given / "one.json")
        recorded.update(json.loads((given / "one.json").read_text(encoding="utf-8")))
    (given / "all.json").write_text(json.dumps(recorded), encoding="utf-8")
    (given / "none.json").write_text("{}", encoding="utf-8")
    (given / "check.mjs").write_text(CHECK_FOLDERS, encoding="utf-8")

    def said(record, *names):
        homes = [folders[n] for n in names]
        layout = jail.JailSpec(chdir=given, mounts=(
            jail.ro(inst), jail.ro(given), jail.ro(runner.FOLDERS.parent),
            *(jail.rw(h) for h in homes), ("--unshare-net",)))
        argv = jail.argv(layout, [str(inst / runner.NODE), "--require", str(runner.FOLDERS),
                                  str(given / "check.mjs"), str(runtime), *map(str, homes)],
                         missing=RuntimeError("no sandbox"))
        env = {k: os.environ[k] for k in ("SystemRoot", "LOCALAPPDATA") if k in os.environ}
        p = subprocess.run(argv, capture_output=True, text=True, encoding="utf-8", timeout=180,
                           env={**env, "PYTHON": sys.executable,
                                "HASKAP_CS_FOLDERS": str(given / record)},
                           cwd=given, check=False)
        assert p.returncode == 0, p.stderr[-2000:]
        got = json.loads(p.stdout.strip().splitlines()[-1])
        return {n: got[str(folders[n])] for n in names}

    got = said("all.json", *folders)
    assert got.pop("alone") == "private", got
    for name, why in got.items():
        assert why.startswith("Unable to create a private Windows test folder"), (name, why)
    assert "ancestor" in got["above"], got
    assert said("none.json", "alone")["alone"] != "private"


# Of every program its Node starts and every native module it loads, the three calls of that one
# check alone are answered by Haskap's program: its other calls (a name looked up, an access list
# changed) and anything else go as they are.
@pytest.mark.skipif(sys.platform != "win32", reason="Windows' access lists")
def test_only_the_three_calls_of_its_folder_check_are_answered(tmp_path):
    import json
    import subprocess
    from pathlib import Path

    from adapters.codex_security_adapter import runner
    from harness.runtime import toolchains

    node = toolchains.node()
    if node is None:
        pytest.skip("the pinned Node is not installed")
    (tmp_path / "t.cjs").write_text(r"""
const cp = require('child_process');
let last;
cp.ChildProcess.prototype.spawn = function (o) { last = [o.file, ...o.args.slice(1)]; };
process.dlopen = (module, name) => { module.exports = name === 'helper'
  ? { createPrivateWindowsDirectory: () => 'its own', other: () => 'other' } : { plain: 1 }; };
require(process.argv[2]);
const F = 'C:\\some\\folder', S = 'C:\\Windows\\System32\\';
const start = (file, args, env) => {
  new cp.ChildProcess().spawn({ file: S + file, args: [file, ...args],
    envPairs: Object.entries(env).map(([k, v]) => `${k}=${v}`) });
  return last[0] === S + file ? 'as it is' : last.slice(3);
};
const its = { CODEX_SECURITY_CREDENTIAL_ACL_PATH: F };
const list = ['-Command', 'a script\n"CODEX_SECURITY_ACL_COMPLETE:$script:descriptorCount"'];
const helper = {}, plain = {};
process.dlopen(helper, 'helper');
process.dlopen(plain, 'plain');
const make = () => helper.exports.createPrivateWindowsDirectory(Buffer.from(process.argv[3], 'utf16le'));
console.log(JSON.stringify({
  read: start('powershell.exe', list, its),
  protect: start('icacls.exe', [F, '/inheritance:d'], its),
  made: [make(), make()], other: helper.exports.other(), plain: plain.exports,
  rest: [
    start('powershell.exe', list, {}),
    start('powershell.exe', ['-Command', 'ConvertFrom-SddlString'],
      { ...its, CODEX_SECURITY_CREDENTIAL_PRINCIPAL: 'LA' }),
    start('icacls.exe', [F, '/inheritance:d'], {}),
    start('icacls.exe', ['C:\\another', '/inheritance:d'], its),
    start('icacls.exe', [F, '/inheritance:r', '/grant:r', '*S-1-5-18:(OI)(CI)F'], its),
    start('icacls.exe', [F, '/setowner', '*S-1-5-18'], its),
    start('icacls.exe', [F, '/remove:g', '*S-1-1-0'], its),
    start('icacls.exe', [F + '\\*', '/reset', '/t', '/q'], its),
    start('whoami.exe', ['/user', '/fo', 'csv', '/nh'], its),
    start('cmd.exe', ['/c', 'dir'], its)],
}));
""", encoding="utf-8")
    record, made = tmp_path / "folders.json", tmp_path / "made"
    p = subprocess.run([str(Path(node["bin"]) / "node.exe"), str(tmp_path / "t.cjs"),
                        str(runner.FOLDERS), str(made)], capture_output=True, text=True,
                       encoding="utf-8", timeout=120, check=False,
                       env={**os.environ, "PYTHON": sys.executable,
                            "HASKAP_CS_FOLDERS": str(record)})
    assert p.returncode == 0, p.stderr[-2000:]
    got = json.loads(p.stdout.strip().splitlines()[-1])
    folder = "C:\\some\\folder"
    assert got["read"] == ["read", folder, str(record)]
    assert got["protect"] == ["protect", folder]
    assert got["made"] == [0, 183] and made.is_dir()  # (183: it is there already)
    assert got["other"] == "other" and got["plain"] == {"plain": 1}
    assert got["rest"] == ["as it is"] * 10


# Its scan, whole, in its Windows jail through the broker against a stand-in model: its pinned
# Node, Codex and helpers run there; its check of its private folders passes; its model's command
# is checked by Haskap first and one Haskap refuses never runs; and its own finaliser seals the
# scan, whose findings come out as SARIF, with its report and history kept.
@pytest.mark.skipif(sys.platform != "win32", reason="its model's commands are PowerShell's")
def test_its_scan_runs_jailed_on_windows(tmp_path, entry_home):
    import json
    import shutil
    import subprocess
    import tempfile
    from pathlib import Path

    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.entries.test_scanner_entries import _ready
    from tests.support.standin_responses import Responses, call, text, waiting

    if not _ready("codex-security"):
        pytest.skip("Codex Security is not installed here, or no sandbox")
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("import sqlite3\n\ndb.execute('SELECT ' + name)\n",
                                       encoding="utf-8")
    for cmd in (["init", "-q", "-b", "main"], ["add", "."],
                ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm",
                 "init"]):
        subprocess.run(["git", "-C", str(ws), *cmd], check=True)

    class Checker:
        async def check(self, action, **kw):
            ok = "blocked.txt" not in action.command
            return risk_checker.Decision(ok, "fine" if ok else "this file is off limits")

    stand = Responses(waiting([
        # (Its scan's Codex works in the scan's folder; the repository is where it says.)
        call("exec_command", {"cmd": "Get-Content \"$env:CODEX_SECURITY_REPOSITORY\\src\\app.py\""}),
        call("exec_command", {"cmd": "New-Item \"$env:CODEX_SECURITY_SCAN_DIR\\blocked.txt\""}),
        call("exec_command", {"cmd": DRAFT}), text("The scan is complete.")]))
    task = tmp_path / "target.md"
    task.write_text("Scan the working copy for vulnerabilities.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "codex-security", "scan", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch", inputs={"target": task},
            connection="api_key", model="openai/gpt-5.5", checker=Checker(),
            broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    said = [str(i.get("output")) for r in stand.responses() for i in (r["body"] or {}).get("input") or []
            if isinstance(i, dict) and str(i.get("type")).endswith("call_output")]
    assert any("SELECT" in x for x in said), said
    assert any("Haskap's safety check did not allow" in x for x in said), said
    assert not list((tmp_path / "out").rglob("blocked.txt"))
    sarif = json.loads((tmp_path / "out" / "findings.sarif.json").read_text(encoding="utf-8"))
    (found,) = [x for run in sarif["runs"] for x in run["results"]]
    assert found["ruleId"] == "sql-injection.query-builder"
    where = found["locations"][0]["physicalLocation"]
    assert where["artifactLocation"]["uri"].endswith("src/app.py")
    assert where["region"]["startLine"] == 3
    kept = json.loads((tmp_path / "out" / "scan" / "scan-manifest.json").read_text("utf-8"))
    assert kept["scan"]["status"] == "completed" and kept["scan"]["sealedAt"]
    assert "SQL injection in search" in (tmp_path / "out" / "scan" / "report.md").read_text("utf-8")
    assert (entry_home / OWN / "workbench.sqlite3").is_file()


# ------------------------------------------------------------------ its Codex (shim/codex)

# Starts shim/codex with ``argv`` in front of a stand-in Codex that prints what it was given: on
# Windows the program its runner makes of it (runner.codex_cli), as Codex Security starts it,
# and the stand-in a program too.
def _shim(tmp_path, *argv):
    import json
    import os
    import subprocess

    fake = tmp_path / "codex-real"
    fake.write_text("#!/usr/bin/python3\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n", encoding="utf-8")
    fake.chmod(0o755)
    shim = _codex_cli(tmp_path)
    if sys.platform == "win32":
        from harness.platform.windows import windows_launcher

        fake = windows_launcher.write_command(tmp_path / "codex-real.exe",
                                              [sys.executable, str(fake)], sys.executable)
    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    out = subprocess.run([str(shim), *argv], capture_output=True, text=True, timeout=60, check=False, env={
        **env, "HASKAP_CS_CODEX": str(fake),
        "HASKAP_CS_SETTINGS": json.dumps(["features.hooks=true", "a=1"])})
    return out.returncode, (json.loads(out.stdout) if out.stdout.strip() else None), str(fake)


# Returns: The Codex Codex Security is given (CODEX_CLI_PATH), as its runner makes it for a run
#   whose scratch is in ``tmp_path``.
def _codex_cli(tmp_path):
    from types import SimpleNamespace

    from adapters.codex_security_adapter import runner

    return runner.codex_cli(SimpleNamespace(scratch=tmp_path / "scratch"))


def test_its_codex_runs_without_a_sandbox_of_its_own_and_haskaps_settings_win(tmp_path):
    code, given, _ = _shim(tmp_path, "exec", "--experimental-json", "--config",
                           'default_permissions="scan"', "--config", 'model="gpt-5.5"',
                           "--sandbox", "read-only", "--config", "permissions.x={}",
                           "--config", "features.hooks=false")
    assert code == 0
    assert given == ["exec", "--experimental-json", "--config", 'model="gpt-5.5"', "--config",
                     "features.hooks=false", "--dangerously-bypass-approvals-and-sandbox",
                     "--dangerously-bypass-hook-trust", "-c", "features.hooks=true", "-c", "a=1"]


def test_only_codexs_own_test_command_is_run_outside_its_sandbox(tmp_path):
    shim = str(_codex_cli(tmp_path))
    assert _shim(tmp_path, "sandbox", "--", shim, "--version")[:2] == (0, ["--version"])
    for inner in (["/bin/sh", "-c", "id"], [shim, "exec"], ["/bin/ls", "--version"]):
        assert _shim(tmp_path, "sandbox", "--", *inner)[:2] == (2, None)
    # Anything else is its own Codex's, unchanged.
    assert _shim(tmp_path, "plugin", "list")[1] == ["plugin", "list"]


def test_its_codex_does_not_start_without_haskaps_settings(tmp_path):
    import os
    import subprocess

    env = {k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ}
    out = subprocess.run([str(_codex_cli(tmp_path)), "exec"], capture_output=True, text=True,
                         timeout=60, check=False, env=env)
    assert out.returncode == 127 and "not given" in out.stderr


# Checks that on Windows, where Codex Security starts CODEX_CLI_PATH only as an .exe, its Codex
# is a program of the run's own scratch, and elsewhere shim/codex itself.
def test_its_codex_is_an_exe_on_windows(tmp_path):
    got = _codex_cli(tmp_path)
    if sys.platform == "win32":
        assert got == tmp_path / "scratch" / "codex-cli" / "codex.exe"
        assert got.read_bytes()[:2] == b"MZ"
    else:
        assert got == _entry().adapter_dir / "shim" / "codex"


def test_its_scan_options_and_other_commands_come_from_the_task(tmp_path, monkeypatch):
    import dataclasses

    from adapters.codex_security_adapter import runner
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    e = _entry()
    inst = tmp_path / "inst"
    _stand_in(inst)
    (tmp_path / "ws").mkdir()
    task = tmp_path / "target.md"
    task.write_text("Scan it.\ncodex-security: --path src --mode deep --validate\n", encoding="utf-8")
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0], install_dir=inst,
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "s", inputs={"target": task}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-grant")
    plan = runner.RUNNER.prepare(ctx)
    argv = list(plan.argv)
    assert argv[argv.index("--path") + 1] == "src" and "--validate" in argv
    assert argv[argv.index("--mode") + 1] == "deep"
    # Its scan history in its home, kept across runs.
    assert plan.env["CODEX_SECURITY_STATE_DIR"] == str(tmp_path / "home" / OWN)
    task.write_text("Scan it.\ncodex-security: --output-dir /elsewhere\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Haskap sets"):
        runner.RUNNER.prepare(ctx)
    command = dataclasses.replace(ctx, entry_point=e.manifest.entry_points[1],
                                  inputs={"task": task})
    task.write_text("command: export --scan latest --format csv\n", encoding="utf-8")
    argv = list(runner.RUNNER.prepare(command).argv)
    assert argv[-5:] == ["export", "--scan", "latest", "--format", "csv"]
    for line in ("command: auth login", "command: mcp add", "Do it."):
        task.write_text(line + "\n", encoding="utf-8")
        with pytest.raises(ValueError):
            runner.RUNNER.prepare(command)


# ------------------------------------------------------------------ its integrations

# Its integrations: a command: line that uses one is given the person's own account for it
# and that service's host alone; its scans and other commands get neither; a Cloud upload
# needs the person's ChatGPT plan (a dry run of a scan's does not).
def test_its_integrations_use_the_persons_accounts_and_their_hosts_only(tmp_path,
                                                                        monkeypatch):
    import dataclasses

    from adapters.codex_security_adapter import runner
    from harness.entries import accounts, homes

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    saved = {"GH_TOKEN": "ghp-person", "CODEX_SECURITY_LINEAR_API_KEY": "lin-person",
             "SONARQUBE_CLI_TOKEN": "squ-person", "SONARQUBE_CLI_ORG": "person-org"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    e = _entry()
    assert set(e.manifest.accounts) == {"github", "linear", "sonar", "github-enterprise"}
    assert e.manifest.network.input_hosts
    inst = tmp_path / "inst"
    _stand_in(inst)
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[1], install_dir=inst,
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "s", inputs={"task": task}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-grant")

    def plan(line):
        task.write_text(line + "\n", encoding="utf-8")
        return runner.RUNNER.prepare(ctx)

    # Each key in a private file its shell reads and removes, never the jail's environment
    # (which Haskap strips of keys).
    sealed = tmp_path / "s" / runner.SEALED

    def keys():
        return sealed.read_text(encoding="utf-8") if sealed.is_file() else ""

    p = plan("command: import github example/project --format json")
    assert p.hosts == ("api.github.com",) and "GH_TOKEN" not in p.env
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert sealed.stat().st_mode & 0o077 == 0
    assert keys() == "export GH_TOKEN=ghp-person\n"
    shell = _keys_shell()
    assert p.argv[:len(shell) + 3] == (*shell, *READS_KEYS, str(sealed))
    assert "--auth" not in p.argv and "import" in p.argv
    assert str(inst / "gh" / "bin") in p.env["PATH"].split(os.pathsep)
    assert "CODEX_SECURITY_ENABLE_EXTERNAL_IMPORTS" not in p.env
    p = plan("command: import github-advisories example/project --format json")
    assert p.env["CODEX_SECURITY_ENABLE_EXTERNAL_IMPORTS"] == "1"
    p = plan("command: publish scan --scan latest --to linear --linear-team TEAM")
    assert p.hosts == ("api.linear.app",) and "CODEX_SECURITY_LINEAR_API_KEY" not in p.env
    assert keys() == "export CODEX_SECURITY_LINEAR_API_KEY=lin-person\n"
    sealed.unlink()
    p = plan("command: publish scan --scan latest --to linear --linear-team TEAM --dry-run")
    assert p.hosts == () and keys() == "" and p.argv[0] != shell[0]
    # A command that runs its model is given the run's model and auth.
    assert "--auth" in plan("command: validate findings.json").argv
    # Its own Codex never sees either secret in a command it runs.
    import json

    assert any('"GH_TOKEN", "GH_ENTERPRISE_TOKEN", "CODEX_SECURITY_LINEAR_API_KEY"' in x
               for x in json.loads(p.env["HASKAP_CS_SETTINGS"]))
    assert plan("command: publish scan --to cloud --dry-run --json").hosts == ()
    # Its Cloud upload needs the person's ChatGPT plan (here not connected).
    monkeypatch.setattr(__import__("harness.subscription.store", fromlist=["x"]),
                        "subscriptions_path", lambda: tmp_path / "subs")
    for line in ("command: publish scan --to cloud", "command: publish scan --to=cloud --yes"):
        with pytest.raises(ValueError, match="ChatGPT plan"):
            plan(line)
    with pytest.raises(ValueError, match="Haskap sets"):
        plan("command: publish scan --to linear --linear-api-key k")
    p = plan("command: export --scan latest --format csv")
    assert p.hosts == () and keys() == ""
    scan = dataclasses.replace(ctx, entry_point=e.manifest.entry_points[0],
                               inputs={"target": task})
    task.write_text("Scan it.\n", encoding="utf-8")
    p = runner.RUNNER.prepare(scan)
    assert p.hosts == () and keys() == ""
    saved.clear()
    with pytest.raises(ValueError, match="GitHub account"):
        plan("command: import github example/project")
    with pytest.raises(ValueError, match="Linear account"):
        plan("command: publish scan --scan latest --to linear --linear-team TEAM")


# Its GitHub collector in its jail signs in through the pinned gh with the person's token
# (`gh auth token`): offline here, it gets as far as GitHub's API, which it cannot reach.
def test_its_github_import_signs_in_through_its_gh_in_its_jail(tmp_path, monkeypatch, entry_home):
    from adapters.codex_security_adapter import runner
    from harness.entries import accounts, install
    from tests.entries.test_scanner_entries import _ready, scan

    if not _ready("codex-security") or not (install.installed(_entry())
                                            / runner.GH).is_file():
        pytest.skip("Codex Security (with its gh) is not installed here, or no sandbox")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"GH_TOKEN": "ghp-not-a-real-token"})
    task = tmp_path / "task.md"
    task.write_text("command: import github example/project --format json\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, _out, _gate = scan("codex-security", ws, tmp_path, point_id="command",
                                inputs={"task": task})
    assert outcome.status == "failed"
    # Not "GitHub CLI is required" or "GitHub sign-in is required": gh gave it the token.
    assert "GitHub CLI is required" not in outcome.detail, outcome.detail
    assert "sign-in is required" not in outcome.detail, outcome.detail


# Its GitHub collectors on the person's GitHub Enterprise Server (the github-enterprise
# account): picked by a "github: enterprise" line, or as their only GitHub; gh and its Octokit
# pointed at that server by GH_HOST (upstream's githubImportHost), signed in by
# GH_ENTERPRISE_TOKEN (gh's own variable for a server's host) from the private file; its
# server's own host alone, on 443; a <name>.ghe.com host through api.<host> on GH_TOKEN.
def test_its_github_import_reaches_the_persons_github_enterprise_server(tmp_path,
                                                                         monkeypatch):
    from adapters.codex_security_adapter import runner
    from harness.entries import accounts, homes

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    saved = {"GH_HOST": "GHE.Example.Internal", "GH_ENTERPRISE_TOKEN": "ghe-person"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    e = _entry()
    inst = tmp_path / "inst"
    _stand_in(inst)
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[1], install_dir=inst,
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "s", inputs={"task": task}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-grant")
    sealed = tmp_path / "s" / runner.SEALED

    def plan(text):
        task.write_text(text, encoding="utf-8")
        return runner.RUNNER.prepare(ctx)

    # Their only GitHub: its server, with no line needed.
    p = plan("command: import github team/app --format json\n")
    assert p.hosts == ("ghe.example.internal",)
    assert p.env["GH_HOST"] == "ghe.example.internal" and "GH_ENTERPRISE_TOKEN" not in p.env
    assert sealed.read_text(encoding="utf-8") == "export GH_ENTERPRISE_TOKEN=ghe-person\n"
    assert str(inst / "gh" / "bin") in p.env["PATH"].split(os.pathsep)
    # Both connected: github.com unless the task's line picks the server.
    saved["GH_TOKEN"] = "ghp-person"
    p = plan("command: import github team/app\n")
    assert p.hosts == ("api.github.com",) and p.env["GH_HOST"] == "github.com"
    p = plan("github: enterprise\ncommand: import github-advisories team/app\n")
    assert p.hosts == ("ghe.example.internal",)
    assert sealed.read_text(encoding="utf-8") == "export GH_ENTERPRISE_TOKEN=ghe-person\n"
    # A server given as its URL is read as its host; GitHub Enterprise Cloud with data
    # residency through its api.<host>, on GH_TOKEN (as gh reads it for such a host).
    saved["GH_HOST"] = "https://ghe.example.internal/"
    assert plan("github: ghe\ncommand: import github team/app\n").hosts == (
        "ghe.example.internal",)
    saved["GH_HOST"] = "octo.ghe.com"
    p = plan("github: enterprise\ncommand: import github team/app\n")
    assert p.hosts == ("api.octo.ghe.com",) and p.env["GH_HOST"] == "octo.ghe.com"
    assert sealed.read_text(encoding="utf-8") == "export GH_TOKEN=ghe-person\n"
    for host, why in (("ghe.example.internal:8443", "port 443"), ("github.com", "host"),
                      ("not a host", "host")):
        saved["GH_HOST"] = host
        with pytest.raises(ValueError, match=why):
            plan("github: enterprise\ncommand: import github team/app\n")
    with pytest.raises(ValueError, match="enterprise"):
        plan("github: gitlab\ncommand: import github team/app\n")
    del saved["GH_ENTERPRISE_TOKEN"]
    with pytest.raises(ValueError, match="GitHub Enterprise account"):
        plan("github: enterprise\ncommand: import github team/app\n")


# The same in its jail: the pinned gh gives its collector the server's token for that host
# (`gh auth token --hostname <host>`), which then asks the server's own API through its way
# out (offline here, the host is not reached: no "sign-in is required").
def test_its_github_enterprise_import_signs_in_through_its_gh_in_its_jail(
        tmp_path, monkeypatch, entry_home):
    from adapters.codex_security_adapter import runner
    from harness.entries import accounts, install, way_out
    from tests.entries.test_scanner_entries import _ready, scan

    if not _ready("codex-security") or not (install.installed(_entry())
                                            / runner.GH).is_file():
        pytest.skip("Codex Security (with its gh) is not installed here, or no sandbox")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "GH_HOST": "ghe.example.invalid", "GH_ENTERPRISE_TOKEN": "ghe-not-a-real-token"})
    task = tmp_path / "task.md"
    task.write_text("github: enterprise\ncommand: import github team/app --format json\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, _out, gate = scan(
        "codex-security", ws, tmp_path, point_id="command", inputs={"task": task},
        make_gate=lambda ptmp: way_out.HostsGate(("ghe.example.invalid",), parent=ptmp))
    assert outcome.status == "failed"
    assert "GitHub CLI is required" not in outcome.detail, outcome.detail
    assert "sign-in is required" not in outcome.detail, outcome.detail
    # Its Octokit asked for the server (https://ghe.example.invalid/api/v3) through the way
    # out, which tried that host on 443 alone.
    tried = [s["target"] for s in gate.seen]
    assert tried and set(tried) == {"ghe.example.invalid:443"}, (tried, outcome.detail)


# The same through its way out to api.github.com (its plan's host): GitHub itself answers,
# refusing a token that is not real (a real one lists the repository's alerts).
@pytest.mark.skipif("api.github.com" not in __import__("os").environ.get(
    "HASKAP_NETWORK_ALLOW", "").split(","), reason="reaches api.github.com (HASKAP_NETWORK_ALLOW)")
def test_its_github_import_reaches_github_through_its_way_out(tmp_path, monkeypatch, entry_home):
    from adapters.codex_security_adapter import runner
    from harness.entries import accounts, install, way_out
    from tests.entries.test_scanner_entries import _ready, scan

    if not _ready("codex-security") or not (install.installed(_entry())
                                            / runner.GH).is_file():
        pytest.skip("Codex Security (with its gh) is not installed here, or no sandbox")
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"GH_TOKEN": "ghp-not-a-real-token"})
    task = tmp_path / "task.md"
    task.write_text("command: import github octocat/Hello-World --format json\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, _out, gate = scan("codex-security", ws, tmp_path, point_id="command",
                               inputs={"task": task},
                               make_gate=lambda ptmp: way_out.HostsGate(("api.github.com",),
                                                                        parent=ptmp))
    assert outcome.status == "failed"
    assert "api.github.com:443" in gate.reached(), (gate.reached(), outcome.detail)
    assert "GitHub authentication failed" in outcome.detail, outcome.detail


# Its Sonar import: a live collection is given the person's SonarQube Cloud token (in the
# private file its shell reads and removes), organization and region by the SonarQube CLI's
# own variables, that region's two hosts alone, the pinned CLI as a private copy it may run
# found on PATH, and its external-imports opt-in; a saved capture's replay is given none of
# them; a region its collector does not accept, or no account, is refused.
def test_its_sonar_import_uses_the_persons_sonarqube_cloud_account(tmp_path, monkeypatch):
    import json

    from adapters.codex_security_adapter import runner
    from harness.entries import accounts, homes

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    saved = {"SONARQUBE_CLI_TOKEN": "squ-person", "SONARQUBE_CLI_ORG": "person-org"}
    monkeypatch.setattr(accounts, "env_for", lambda _m: dict(saved))
    e = _entry()
    assert "sonar" in accounts.ACCOUNTS and [f.env for f in accounts.ACCOUNTS["sonar"].fields] \
        == ["SONARQUBE_CLI_TOKEN", "SONARQUBE_CLI_ORG", "SONARQUBE_CLI_SERVER"]
    # Its pinned SonarQube CLI, one download for each platform SonarSource publishes.
    published = {"linux-x64": "sonar", "linux-arm64": "sonar", "darwin-arm64": "sonar",
                 "windows-x64": "sonar.exe"}
    for plat, name in published.items():
        (d,) = [d for d in e.manifest.install.extra[plat] if d.to == f"sonar/{name}"]
        assert d.url.startswith("https://binaries.sonarsource.com/Distribution/sonarqube-cli/")
    # SonarSource publishes none for an Intel Mac or Windows on Arm: said plainly, by platform.
    real = install.platform_key()
    for plat, where in (("darwin-x64", "an Intel Mac"), ("windows-arm64", "Windows on Arm")):
        monkeypatch.setattr(install, "platform_key", lambda plat=plat: plat)
        assert f"not available on {where}" in runner.sonar_cli_missing(e.manifest)
        assert "Apple silicon" in runner.sonar_cli_missing(e.manifest)
    for plat in published:
        monkeypatch.setattr(install, "platform_key", lambda plat=plat: plat)
        assert runner.sonar_cli_missing(e.manifest) == ""
    monkeypatch.setattr(install, "platform_key", lambda: real)
    inst = tmp_path / "inst"
    _stand_in(inst)
    (inst / "sonar").mkdir()
    (inst / runner.SONAR).write_bytes(b"sonar-cli-bytes")
    (inst / runner.SONAR).chmod(0o444)
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[1], install_dir=inst,
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "s", inputs={"task": task}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-grant")
    sealed = tmp_path / "s" / runner.SEALED

    def plan(line):
        sealed.unlink(missing_ok=True)
        task.write_text(line + "\n", encoding="utf-8")
        return runner.RUNNER.prepare(ctx)

    p = plan("command: import sonar --sonar-project person-org_app --dry-run --format json")
    assert p.hosts == ("sonarcloud.io", "api.sonarcloud.io")
    assert sealed.read_text(encoding="utf-8") == "export SONARQUBE_CLI_TOKEN=squ-person\n"
    assert "SONARQUBE_CLI_TOKEN" not in p.env
    shell = _keys_shell()
    assert p.argv[:len(shell)] == shell
    assert p.env["SONARQUBE_CLI_ORG"] == "person-org"
    assert p.env["SONARQUBE_CLI_SERVER"] == "https://sonarcloud.io"
    assert p.env["CODEX_SECURITY_ENABLE_EXTERNAL_IMPORTS"] == "1"
    assert p.env["HTTPS_PROXY"] == f"http://127.0.0.1:{broker.PROXY_PORT}"
    assert p.env["DO_NOT_TRACK"] == "1"
    # Its private copy, the download's bytes, which only its owner may run.
    copy = tmp_path / "s" / runner.SONAR_COPY / ("sonar" + runner.EXE)
    assert str(copy.parent) in p.env["PATH"].split(os.pathsep)
    assert copy.read_bytes() == b"sonar-cli-bytes"
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert copy.stat().st_mode & 0o777 == 0o500
    assert any('"SONARQUBE_CLI_TOKEN"' in x for x in json.loads(p.env["HASKAP_CS_SETTINGS"]))
    # Its US region's own hosts.
    saved["SONARQUBE_CLI_SERVER"] = "https://sonarqube.us/"
    p = plan("command: import sonar --sonar-project person-org_app --sonar-issue AX1 --yes")
    assert p.hosts == ("sonarqube.us", "api.sonarqube.us")
    assert p.env["SONARQUBE_CLI_SERVER"] == "https://sonarqube.us"
    # A saved capture's replay reaches no Sonar server and is given no account.
    for line in ("command: import sonar /captures/a.json --yes",
                 "command: import sonar --format json --yes -- capture.json"):
        p = plan(line)
        assert p.hosts == () and not sealed.exists() and "SONARQUBE_CLI_ORG" not in p.env
        assert str(tmp_path / "s" / runner.SONAR_COPY) not in p.env["PATH"].split(os.pathsep)
        assert p.env["CODEX_SECURITY_ENABLE_EXTERNAL_IMPORTS"] == "1"
    # Its collector accepts SonarQube Cloud's EU and US regions only.
    for server in ("https://sonarqube.au", "https://sonar.example.org"):
        saved["SONARQUBE_CLI_SERVER"] = server
        with pytest.raises(ValueError, match="SonarQube Cloud only"):
            plan("command: import sonar --sonar-project person-org_app --dry-run")
    saved.clear()
    with pytest.raises(ValueError, match="SonarQube Cloud account"):
        plan("command: import sonar --sonar-project person-org_app --dry-run")
    assert plan("command: import sonar saved.json --yes").hosts == ()
    # The run's copy and its accounts' file are removed when it ends.
    from harness.entries import run as entry_run

    saved.update(SONARQUBE_CLI_TOKEN="squ-person", SONARQUBE_CLI_ORG="person-org")
    plan("command: import sonar --dry-run")
    runner.RUNNER.interpret(ctx, 0, [], [])
    entry_run._runner_ended(runner.RUNNER, ctx)
    assert not (tmp_path / "s" / runner.SONAR_COPY).exists() and not sealed.exists()


# ------------------------------------------------------------------ its Sonar import, jailed

ORG, PROJECT, REPO = "person-org", "person-org_app", "https://github.com/example/project"


# Returns: (a CA certificate PEM, a certificate PEM and key PEM for every one of ``hosts``
#   signed by it), made fresh.
def _certs(hosts: tuple[str, ...]) -> tuple[bytes, bytes, bytes]:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    now = datetime.datetime.now(datetime.UTC)
    ca_key, key = ec.generate_private_key(ec.SECP256R1()), ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Haskap test CA (Sonar)")])
    ski = x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key())
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - datetime.timedelta(minutes=5))
          .not_valid_after(now + datetime.timedelta(hours=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False,
                                       False), critical=True)
          .add_extension(ski, critical=False)
          .sign(ca_key, hashes.SHA256()))
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, hosts[0])]))
            .issuer_name(ca_name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(h) for h in hosts]),
                           critical=False)
            .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
                           critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(ski),
                           critical=False)
            .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    return (ca.public_bytes(pem), leaf.public_bytes(pem),
            key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()))


# A stand-in for SonarQube Cloud (its web API and its API host), answering the person's
# token alone with one organization, one project bound to REPO, and one open security issue.
class _SonarCloud:
    def __init__(self, cert, key, token: str) -> None:
        import http.server
        import json
        import ssl
        import threading
        from urllib.parse import parse_qs, urlsplit

        self.asked: list[tuple[str, str, str]] = []
        cloud = self
        issue = {"key": "AX-1", "project": PROJECT, "component": PROJECT + ":src/app.py",
                 "type": "VULNERABILITY", "rule": "pythonsecurity:S3649",
                 "message": "Change this code to not construct SQL queries from user data.",
                 "impacts": [{"softwareQuality": "SECURITY", "severity": "HIGH"}],
                 "issueStatus": "OPEN", "status": "OPEN", "line": 3,
                 "textRange": {"startLine": 3, "endLine": 3, "startOffset": 0,
                               "endOffset": 10},
                 "flows": [], "tags": ["cwe"]}

        def answer(path: str, q: dict) -> object:
            one = {k: v[0] for k, v in q.items()}
            if path == "/api/authentication/validate":
                return {"valid": True}
            if path == "/api/users/current":
                return {"id": "u-1", "uuid": "u-1", "login": "person", "isLoggedIn": True}
            if path == "/api/organizations/search":
                return {"organizations": [{"key": ORG, "name": "Person", "uuidV4": "o-1"}],
                        "paging": {"pageIndex": 1, "pageSize": 500, "total": 1}}
            if path == "/api/navigation/component":
                return {"key": PROJECT, "organization": ORG, "id": "p-1",
                        "alm": {"key": "github", "url": REPO}}
            if path == "/api/components/show":
                return {"component": {"key": PROJECT, "organization": ORG, "qualifier": "TRK"}}
            if path == "/api/project_branches/list":
                return {"branches": [{"name": "main", "isMain": True}]}
            if path == "/api/project_analyses/search":
                return {"analyses": [{"key": "an-1", "relativePathFromScmRoot": ""}]}
            if path == "/dop-translation/project-bindings":
                return {"bindings": [{"projectId": "p-1"}]}
            if path == "/api/components/search_projects":
                return {"components": [{"id": "p-1", "key": PROJECT, "organization": ORG}]}
            if path == "/api/issues/search":
                if one.get("componentKeys") != PROJECT or one.get("organization") != ORG:
                    return None
                return {"issues": [issue],
                        "components": [{"key": PROJECT + ":src/app.py", "path": "src/app.py"}],
                        "rules": [{"key": "pythonsecurity:S3649", "name": "SQL injection"}],
                        "paging": {"pageIndex": int(one.get("p", "1")), "pageSize": 500,
                                   "total": 1}}
            return None

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def do_GET(self) -> None:
                u = urlsplit(self.path)
                auth = self.headers.get("Authorization") or ""
                cloud.asked.append((self.headers.get("Host") or "", u.path, auth))
                body = answer(u.path, parse_qs(u.query)) if auth == f"Bearer {token}" \
                    else None
                data = json.dumps(body).encode() if body is not None else b"{}"
                self.send_response(200 if body is not None else
                                   401 if auth != f"Bearer {token}" else 404)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(cert), str(key))
        self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# Its Sonar import, jailed, on the person's SonarQube Cloud account against a stand-in for
# SonarQube Cloud: the pinned SonarQube CLI signs in with their token and organization (no
# `sonar auth login`), its collector reads the project's open security issue, and its preview
# saves the capture in its home; then the capture's replay imports it with no network at all.
# Everything it reached was its region's two hosts, on 443, and nothing else was tried.
def test_its_sonar_import_runs_jailed_and_reaches_only_its_regions_hosts(
        tmp_path, monkeypatch, entry_home):
    import subprocess

    from adapters.codex_security_adapter import runner
    from harness.entries import accounts, install, way_out
    from tests.entries.test_scanner_entries import _ready, scan

    if not _ready("codex-security") or not (install.installed(_entry())
                                            / runner.SONAR).is_file():
        pytest.skip("Codex Security (with its SonarQube CLI) is not installed here, or no "
                    "sandbox")
    hosts = runner.SONAR_REGIONS["https://sonarcloud.io"]
    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _certs(hosts)
    for name, data in (("ca.pem", ca), ("leaf.pem", leaf), ("leaf.key", key)):
        (certs / name).write_bytes(data)
    token = "squ-stand-in-" + __import__("secrets").token_hex(8)
    cloud = _SonarCloud(certs / "leaf.pem", certs / "leaf.key", token)
    # (Its home is private, as Haskap keeps it: it refuses to write under a shared folder.)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"SONARQUBE_CLI_TOKEN": token,
                                                         "SONARQUBE_CLI_ORG": ORG})
    ws = tmp_path / "ws"
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "app.py").write_text("import sqlite3\n\ndb.execute('SELECT ' + name)\n", encoding="utf-8")
    git = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1", **_base_env(),
           "HOME": str(tmp_path)}
    for cmd in (["init", "-q", "-b", "main"], ["remote", "add", "origin", REPO + ".git"],
                ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "commit", "-qm", "init"]):
        subprocess.run(["git", "-C", str(ws), *cmd], check=True, env=git)

    def resolve(host: str, port: int):
        if host not in hosts or port != 443:
            raise OSError(f"{host} is not reachable in this test")
        return ("127.0.0.1", cloud.port)

    def gate(ptmp):
        return way_out.HostsGate(hosts, parent=ptmp, resolve=resolve)

    task = tmp_path / "task.md"
    task.write_text(f"command: import sonar --sonar-project {PROJECT} --dry-run "
                    "--format json\n", encoding="utf-8")
    try:
        outcome, _out, g = scan("codex-security", ws, tmp_path, point_id="command",
                                inputs={"task": task}, make_gate=gate,
                                # The stand-in's authority, by the SonarQube CLI's own variable.
                                env={"SONAR_CA_CERT": str(certs / "ca.pem")}, ro=(certs,))
    finally:
        cloud.close()
    assert outcome.status == "completed", (outcome.detail, cloud.asked)
    # It signed in with the person's token, and read their project's security issues.
    assert cloud.asked and all(a == f"Bearer {token}" for _h, _p, a in cloud.asked)
    paths = {p for _h, p, _a in cloud.asked}
    assert {"/api/issues/search", "/api/project_branches/list"} <= paths, paths
    assert set(g.reached()) <= {f"{h}:443" for h in hosts} and g.reached()
    assert not g.refused(), g.refused()
    # Its preview names the capture it saved in its home, with the issue in it.
    captures = sorted((entry_home / OWN / "imports" / "sonar").glob("*.json"))
    assert len(captures) == 1, captures
    assert "AX-1" in captures[0].read_text(encoding="utf-8")
    db = entry_home / OWN / "workbench.sqlite3"
    assert not db.exists() or b"AX-1" not in db.read_bytes()
    # Its run's copy of the CLI and the token's file are gone.
    assert not (tmp_path / "scratch" / runner.SONAR_COPY).exists()
    assert not (tmp_path / "scratch" / runner.SEALED).exists()

    # The capture's replay, confirmed: imported locally, with no Sonar server reached.
    task.write_text(f"command: import sonar {shlex.quote(str(captures[0]))} --yes "
                    "--format json\n", encoding="utf-8")
    outcome, _out, _g = scan("codex-security", ws, tmp_path, point_id="command",
                             inputs={"task": task})
    assert outcome.status == "completed", outcome.detail
    # Its local workbench now holds the imported issue.
    assert b"AX-1" in db.read_bytes()


# The same through its way out to the real SonarQube Cloud (its region's two hosts): SonarQube
# Cloud itself answers, refusing a token that is not a real one (a person's real token lists
# their project's issues, as against the stand-in above). No personal credential is used.
@pytest.mark.skipif("sonarcloud.io" not in __import__("os").environ.get(
    "HASKAP_NETWORK_ALLOW", "").split(","), reason="reaches sonarcloud.io (HASKAP_NETWORK_ALLOW)")
def test_its_sonar_import_reaches_sonarqube_cloud_through_its_way_out(
        tmp_path, monkeypatch, entry_home):
    import secrets

    from adapters.codex_security_adapter import runner
    from harness.entries import accounts, install, way_out
    from tests.entries.test_scanner_entries import _ready, scan

    if not _ready("codex-security") or not (install.installed(_entry())
                                            / runner.SONAR).is_file():
        pytest.skip("Codex Security (with its SonarQube CLI) is not installed here, or no "
                    "sandbox")
    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {
        "SONARQUBE_CLI_TOKEN": "squ_" + secrets.token_hex(20),
        "SONARQUBE_CLI_ORG": "haskap-test-" + secrets.token_hex(4)})
    hosts = runner.SONAR_REGIONS["https://sonarcloud.io"]
    task = tmp_path / "task.md"
    task.write_text("command: import sonar --sonar-project example_project --dry-run\n", encoding="utf-8")
    ws = tmp_path / "ws"
    ws.mkdir()
    outcome, _out, gate = scan("codex-security", ws, tmp_path, point_id="command",
                               inputs={"task": task},
                               make_gate=lambda ptmp: way_out.HostsGate(hosts, parent=ptmp))
    assert outcome.status == "failed"
    assert "sonarcloud.io:443" in gate.reached(), (gate.reached(), gate.refused())
    assert set(gate.reached()) <= {f"{h}:443" for h in hosts} and not gate.refused()
    # (SonarQube Cloud's own 401, through the CLI's environment sign-in.)
    assert "Sonar authentication check failed" in outcome.detail, outcome.detail
    assert "SonarQube API error: 401" in outcome.detail, outcome.detail


# ------------------------------------------------------------------ its Cloud publication

# A Codex Security findings CSV (its export's columns, cloud-publish.test.ts's own row).
CLOUD_CSV = (
    "occurrence_id,finding_id,title,summary,severity,confidence,status,close_reason,note,"
    "remediation,path,start_line,end_line\n"
    "occ_e79cb19591e696572a1c22be,csf_852f90d6e1177502ff113d4a,"
    '"Unsafe archive extraction, including nested entries",'
    "An attacker-controlled path reaches a filesystem write.,high,high,open,,,"
    "Normalize and validate destinations.,src/extract.py,41,44\n")


# Keeps a stand-in ChatGPT plan sign-in (Haskap's store, as Sign in with ChatGPT keeps one:
# harness.subscription.openai_signin.finish) whose ID token names ``account``.
# Returns: its access token.
def _chatgpt_signin(monkeypatch, folder, account: str) -> str:
    import base64
    import json
    import secrets
    import time

    from harness.subscription import openai_signin, store

    monkeypatch.setattr(store, "subscriptions_path", lambda: folder)

    def part(doc):
        return base64.urlsafe_b64encode(json.dumps(doc).encode()).rstrip(b"=").decode()

    token = "chatgpt-stand-in-" + secrets.token_hex(12)
    claims = {"sub": "user-stand-in", openai_signin.PLAN_CLAIM: {
        "chatgpt_account_id": account, "chatgpt_plan_type": "plus"}}
    store.save(openai_signin.PROVIDER, {
        "provider": "openai", "kind": "chatgpt_plan", "client_id": "oaiapp_stand_in",
        "subject": "user-stand-in", "id_token": f"{part({'alg': 'none'})}.{part(claims)}.x",
        "access_token": token, "refresh_token": "refresh-stand-in",
        "expires_at": time.time() + 3600, "scope": openai_signin.PLAN_SCOPE,
        "stored_at": time.time(), "state": "connected"})
    return token


# A stand-in for Codex Security Cloud's API (chatgpt.com/backend-api/aardvark), which accepts
# a scan's findings (POST /cli/findings) and records every request it was sent.
class _Aardvark:
    def __init__(self) -> None:
        import http.server
        import json
        import threading

        self.seen: list[dict] = []
        cloud = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def _answer(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                cloud.seen.append({"method": self.command, "path": self.path,
                                   "headers": {k.lower(): v for k, v in self.headers.items()},
                                   "body": body})
                if self.command == "POST" and self.path == "/backend-api/aardvark/cli/findings":
                    count = len(json.loads(body)["findings"])
                    status, doc = 201, {"status": "accepted", "finding_count": count,
                                        "finding_ids": [f"cloud-{i}" for i in range(count)]}
                else:
                    status, doc = 404, {"error": {"message": "not here"}}
                data = json.dumps(doc).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = _answer

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# Its Cloud publication, set up: a command that reaches its Cloud gets its Cloud API at
# Haskap's proxy and a sign-in file in its credential home holding only the run's grant and a
# marker of the account, its fetch behind Haskap's gate; a `publish scan` dry run needs none;
# without the person's ChatGPT plan it is refused, saying to connect it.
def test_its_cloud_publication_is_signed_in_by_the_runs_grant_alone(tmp_path, monkeypatch):
    import json
    import os

    from adapters.codex_security_adapter import runner
    from harness.entries import homes

    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr("harness.entries.accounts.env_for", lambda _m: {})
    e = _entry()
    inst = tmp_path / "inst"
    _stand_in(inst)
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[1], install_dir=inst,
                     workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                     scratch=tmp_path / "s", inputs={"task": task}, connection="api_key",
                     model="openai/gpt-5.5", proxy_port=broker.PROXY_PORT,
                     proxy_token="hx-grant")
    auth = tmp_path / "home" / OWN / runner.CRED_HOME / "auth.json"

    def plan(line):
        task.write_text(line + "\n", encoding="utf-8")
        return runner.RUNNER.prepare(ctx)

    monkeypatch.setattr(__import__("harness.subscription.store", fromlist=["x"]),
                        "subscriptions_path", lambda: tmp_path / "subs")
    with pytest.raises(ValueError, match="connect it"):
        plan("command: publish scan --to cloud --csv findings.csv")
    assert not auth.exists()
    # Its dry run of a scan's publication previews offline: no sign-in, no gate.
    p = plan("command: publish scan --to cloud --dry-run --json")
    assert "CODEX_SECURITY_CLOUD_BASE_URL" not in p.env and "--import" not in p.argv
    token = _chatgpt_signin(monkeypatch, tmp_path / "subs", "acct-person-1")
    for line in ("command: publish scan --to cloud --csv findings.csv",
                 ("command: publish findings r.json --to cloud --repository R --provider "
                  "semgrep --source-key K"),
                 "command: import sonar cap.json --to cloud --yes"):
        p = plan(line)
        assert p.env["CODEX_SECURITY_CLOUD_BASE_URL"] == \
            f"http://127.0.0.1:{broker.PROXY_PORT}/aardvark"
        assert p.env["CODEX_SECURITY_CLOUD_WEB_URL"] == runner.CLOUD_WEB
        at = p.argv.index("--import")
        assert p.argv[at + 1] == runner.GATE.as_uri() and runner.GATE.is_file()
        assert at < next(n for n, a in enumerate(p.argv) if a.endswith("codex-security.mjs"))
        doc = json.loads(auth.read_text(encoding="utf-8"))
        assert doc["tokens"]["access_token"] == "hx-grant"
        assert doc["tokens"]["account_id"].startswith(runner.MARKER)
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert auth.stat().st_mode & 0o077 == 0 and auth.parent.stat().st_mode & 0o077 == 0
        # Neither the person's ChatGPT token nor their account id is anywhere in the jail.
        seen = json.dumps([list(p.argv), p.env]) + auth.read_text(encoding="utf-8")
        assert token not in seen and "acct-person-1" not in seen
    # Its terminal question for an import's upload is Haskap's gate's: given --yes.
    assert "--yes" in plan("command: publish findings r.json --to cloud --repository R "
                           "--provider semgrep --source-key K").argv
    assert "--yes" not in plan("command: publish findings r.json --to cloud --repository R "
                               "--provider semgrep --source-key K --dry-run").argv
    # The file is the run's alone: gone when it ends, and at the next run's start should the
    # run that wrote it not have ended (its process gone, its lock with it).
    runner.RUNNER.interpret(ctx, 0, [], [])
    runner.RUNNER.ended(ctx)
    assert not auth.exists()
    plan("command: publish scan --to cloud --csv findings.csv")
    os.close(runner._CLOUD_HELD.pop(ctx.proxy_token))
    plan("command: export --scan latest --format csv")
    assert not auth.exists()


# Starts the proxy's Cloud route on a grant and sends one request through it.
# Returns: (status, answer body, the proxy's record of it).
def _through_route(state, base: str, token: str, method: str, path: str, body: bytes = b"",
                   headers: dict | None = None):
    import urllib.error
    import urllib.request

    req = urllib.request.Request(base + path, data=body if method == "POST" else None,
                                 method=method, headers={"Authorization": f"Bearer {token}",
                                                         "Content-Type": "application/json",
                                                         **(headers or {})})
    before = len(state.calls)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            status, out = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, out = exc.code, exc.read()
    return status, out, state.calls[before:]


# Haskap's proxy's route for its Cloud: on Codex Security's live grant, only the requests its
# CLI makes, each sent with the person's ChatGPT token and account id in place of the grant
# (and any account the client named), and recorded; anything else, another entry's grant, or
# no ChatGPT plan, refused unsent.
def test_the_proxys_cloud_route_sends_only_its_requests_on_the_persons_signin(tmp_path,
                                                                             monkeypatch):
    import json

    from harness.runtime import proxy

    cloud = _Aardvark()
    monkeypatch.setitem(proxy.AARDVARK_UPSTREAM, "aardvark",
                        f"http://127.0.0.1:{cloud.port}/backend-api/aardvark")
    monkeypatch.setattr(__import__("harness.subscription.store", fromlist=["x"]),
                        "subscriptions_path", lambda: tmp_path / "subs")
    p = proxy.Proxy({}, generations={}).start()
    try:
        token, _g = p.state.mint(role="entry:codex-security", entry_id="codex-security",
                                 adapter="openai")
        other_token, _g = p.state.mint(role="entry:promptfoo", entry_id="promptfoo",
                                       adapter="openai")
        doc = json.dumps({"schemaVersion": "1.0", "scan": {"id": "s"},
                          "findings": [{"title": "x"}]}).encode()
        # No ChatGPT plan: refused, saying to connect it.
        status, out, rec = _through_route(p.state, p.base_url, token, "POST",
                                          "/aardvark/cli/findings", doc)
        assert status == 403 and b"connect it" in out and not cloud.seen
        assert rec and rec[0].status == 403 and rec[0].route == "/aardvark/cli/findings"
        person = _chatgpt_signin(monkeypatch, tmp_path / "subs", "acct-person-2")
        status, out, rec = _through_route(p.state, p.base_url, token, "POST",
                                          "/aardvark/cli/findings", doc,
                                          {"ChatGPT-Account-ID": "haskap-chatgpt-x"})
        assert status == 201 and json.loads(out)["finding_count"] == 1
        sent = cloud.seen[-1]
        assert sent["path"] == "/backend-api/aardvark/cli/findings" and sent["body"] == doc
        assert sent["headers"]["authorization"] == f"Bearer {person}"
        assert sent["headers"]["chatgpt-account-id"] == "acct-person-2"
        assert token not in json.dumps(sent["headers"])
        assert rec[0].status == 201 and rec[0].provider == "chatgpt"
        # Its reads, with their queries.
        n = len(cloud.seen)
        for path in ("/aardvark/external/repositories?limit=20&repository=R",
                     ("/aardvark/external/v2/repository_connectors/c1/repositories/r1/"
                      "source_reports?provider=sonar&limit=2"),
                     "/aardvark/finding-imports/context", "/aardvark/finding-imports/jobs/j1"):
            status, _out, rec = _through_route(p.state, p.base_url, token, "GET", path)
            assert status == 404 and rec[0].status == 404     # (the stand-in's own answer)
        assert len(cloud.seen) == n + 4
        assert cloud.seen[n]["path"] == \
            "/backend-api/aardvark/external/repositories?limit=20&repository=R"
        # Anything else is refused unsent: other paths, a write where it reads, a dot
        # segment, a query on a write, another entry's grant, no grant.
        n = len(cloud.seen)
        for method, path, who in (
                ("GET", "/aardvark/conversations", token),
                ("POST", "/aardvark/external/repositories", token),
                ("GET", "/aardvark/finding-imports/jobs/..", token),
                ("GET", "/aardvark/finding-imports/jobs/%2e%2e", token),
                ("GET", "/aardvark/external/repositories/../../me", token),
                ("POST", "/aardvark/cli/findings?x=1", token),
                ("POST", "/aardvark/cli/findings", other_token),
                ("POST", "/aardvark/cli/findings", "hx-unknown")):
            status, _out, rec = _through_route(p.state, p.base_url, who, method, path, doc)
            assert status == 403, (method, path)
            assert rec and rec[0].status == 403
        assert len(cloud.seen) == n
        # A grant that has ended reaches nothing.
        p.state.revoke(entry_id="codex-security")
        status, _out, _rec = _through_route(p.state, p.base_url, token, "POST",
                                            "/aardvark/cli/findings", doc)
        assert status == 403 and len(cloud.seen) == n
    finally:
        p.stop()
        cloud.close()


# Its Cloud upload, jailed, on the person's ChatGPT plan sign-in against a stand-in for its
# Cloud: `publish scan --to cloud --csv` with the person answering ``choice`` (0 "Upload it",
# 2 "Don't upload"). Its jail held only the run's grant; the question showed what it would
# upload; on a yes the stand-in got exactly that with the person's ChatGPT token and account
# id, through Haskap's proxy, recorded; on a no nothing at all was sent.
@pytest.mark.parametrize("choice", [0, 2])
def test_its_cloud_upload_runs_jailed_on_the_persons_chatgpt_signin(
        tmp_path, monkeypatch, entry_home, choice):
    import dataclasses
    import json
    import shutil
    import tempfile
    import threading
    from pathlib import Path

    from adapters.codex_security_adapter import runner
    from harness.entries import ask_person
    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_scanner_entries import _ready

    if not _ready("codex-security"):
        pytest.skip("Codex Security is not installed here, or no sandbox")
    cloud = _Aardvark()
    monkeypatch.setitem(proxy.AARDVARK_UPSTREAM, "aardvark",
                        f"http://127.0.0.1:{cloud.port}/backend-api/aardvark")
    person = _chatgpt_signin(monkeypatch, tmp_path / "subs", "acct-person-3")
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "findings.csv").write_text(CLOUD_CSV, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("command: publish scan --to cloud --csv findings.csv --format json\n", encoding="utf-8")
    jailed: dict = {}

    class Watched(type(runner.RUNNER)):
        # What its jail is given: its plan and its Cloud sign-in file, as prepared.
        def prepare(self, ctx):
            plan = super().prepare(ctx)
            auth = runner._state(ctx) / runner.CRED_HOME / "auth.json"
            jailed.update(plan=dataclasses.asdict(plan), auth=auth.read_text(encoding="utf-8"))
            return plan

    asked: list[str] = []
    done = threading.Event()
    scratch = tmp_path / "scratch"

    def answer() -> None:
        while not done.is_set():
            for q in ask_person.pending(scratch):
                if q["question"] not in asked:
                    asked.append(q["question"])
                    ask_person.answer(scratch, q["id"], choice=choice)
            done.wait(0.2)

    threading.Thread(target=answer, daemon=True).start()
    p = proxy.Proxy({}, generations={}).start()
    port = int(p.base_url.rsplit(":", 1)[1])
    ptmp = Path(tempfile.mkdtemp(prefix="hxc-",
                                 dir="/tmp" if os.name != "nt" else None))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()

    class NoChecks:
        async def check(self, action, **kw):
            raise AssertionError("its Cloud publication runs no command to check")

    try:
        outcome = entry_run.run_entry(
            "codex-security", "command", proxy_state=p.state, proxy_port=port,
            provider="openai", workspace=ws, outputs_dir=tmp_path / "out", scratch=scratch,
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.5",
            checker=NoChecks(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            runner=Watched())
    finally:
        done.set()
        b.stop()
        p.stop()
        cloud.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    # Its jail held the run's grant and nothing of the person's sign-in.
    seen = json.dumps(jailed["plan"], default=str) + jailed["auth"]
    assert person not in seen and "acct-person-3" not in seen
    assert json.loads(jailed["auth"])["tokens"]["access_token"].startswith("hx-")
    assert not (entry_home / OWN / runner.CRED_HOME / "auth.json").exists()
    # It asked once, showing the finding it would upload and where.
    assert len(asked) == 1, asked
    assert "Unsafe archive extraction" in asked[0] and "src/extract.py:41" in asked[0]
    assert "[high]" in asked[0] and "chatgpt.com" in asked[0]
    kept = json.loads((tmp_path / "out" / "cloud" / "upload-1.json").read_text(encoding="utf-8"))
    assert kept["findings"][0]["title"].startswith("Unsafe archive extraction")
    record = json.loads((tmp_path / "out" / "cloud" / "uploads.json").read_text(encoding="utf-8"))["uploads"]
    cloud_calls = [c for c in p.state.calls if c.route.startswith("/aardvark/")]
    if choice == 2:
        assert cloud.seen == [] and cloud_calls == []
        assert record[0]["decision"] == "declined"
        assert outcome.status == "completed" and "Nothing was uploaded" in outcome.detail, \
            outcome.detail
        return
    assert outcome.status == "completed", outcome.detail
    assert record[0]["decision"] == "uploaded" and record[0]["status"] == 201
    assert len(cloud.seen) == 1, cloud.seen
    sent = cloud.seen[0]
    assert sent["method"] == "POST" and sent["path"] == "/backend-api/aardvark/cli/findings"
    assert sent["headers"]["authorization"] == f"Bearer {person}"
    assert sent["headers"]["chatgpt-account-id"] == "acct-person-3"
    assert "hx-" not in json.dumps(sent["headers"])
    assert json.loads(sent["body"]) == kept
    assert [c.status for c in cloud_calls] == [201]


# Its gate in front of its fetch, as its imports upload (external-findings-publish.ts,
# private-finding-import.ts): a read goes unasked; an imported batch, a report file (a form)
# and its import job are each shown with what they send, the "Upload it and the rest" answer
# sending the later ones unasked; after a "Don't upload" nothing more is sent.
@pytest.mark.parametrize("choice", [1, 2])
def test_its_cloud_gate_asks_before_each_import_upload(tmp_path, choice):
    import json
    import subprocess
    import threading

    from adapters.codex_security_adapter import runner
    from harness.entries import install

    inst = install.installed(_entry())
    node = inst / runner.NODE if inst is not None else None
    if node is None or not node.is_file():
        pytest.skip("Codex Security's pinned Node is not installed here")
    cloud = _Aardvark()
    asked: list[dict] = []
    sock_path = tmp_path / "ask.sock"
    srv = winsock_unix.unix_listen(str(sock_path), 4)

    def person() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                data = b""
                while b"\n" not in data:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                asked.append(json.loads(data.split(b"\n", 1)[0]))
                conn.sendall(json.dumps({"answered": True, "choice": choice,
                                         "answer": "x"}).encode() + b"\n")

    threading.Thread(target=person, daemon=True).start()
    base = f"http://127.0.0.1:{cloud.port}/backend-api/aardvark"
    script = f"""
const base = {json.dumps(base)};
const out = [];
const h = {{"Content-Type": "application/json"}};
out.push((await fetch(base + "/external/repositories?limit=20&repository=R")).status);
out.push((await fetch(base + "/external/v2/finding_imports", {{method: "POST", headers: h,
  body: JSON.stringify({{request_id: "q1", source: {{provider: "sonar", source_key: "org/x"}},
    repository: {{id: "repo-1", environment_id: "env-1"}},
    items: [{{source_finding_id: "AX-1", evidence: {{title: "SQL injection", severity: "high",
      locations: [{{path: "src/app.py", start_line: 3}}]}}}}]}})}})).status);
const form = new FormData();
form.set("request_id", "q2");
form.set("file", new Blob(['{{"issues": []}}'], {{type: "application/json"}}), "findings.json");
out.push((await fetch(base + "/finding-imports/files", {{method: "POST", body: form}})).status);
out.push((await fetch(base + "/finding-imports/jobs", {{method: "POST", headers: h,
  body: JSON.stringify({{source: {{provider: "wiz", source_key: "t"}},
    input: {{format: "wiz-issues/v1"}}, default_targets: [{{repo_id: "repo-1"}}]}})}})).status);
console.log(JSON.stringify(out));
"""
    (tmp_path / "s.mjs").write_text(script, encoding="utf-8")
    out = tmp_path / "out"
    try:
        proc = subprocess.run(
            [str(node), "--import", runner.GATE.as_uri(), str(tmp_path / "s.mjs")],
            capture_output=True, text=True, timeout=60, check=False,
            env={**_base_env(), "CODEX_SECURITY_CLOUD_BASE_URL": base,
                 "HASKAP_CLOUD_OUT": str(out), "HASKAP_ASK_SOCKET": str(sock_path),
                 "PYTHON": sys.executable})
    finally:
        srv.close()
        cloud.close()
    assert proc.returncode == 0, proc.stderr
    statuses = json.loads(proc.stdout.strip().splitlines()[-1])
    record = json.loads((out / "uploads.json").read_text(encoding="utf-8"))["uploads"]
    assert [u["path"] for u in record] == ["/external/v2/finding_imports",
                                           "/finding-imports/files", "/finding-imports/jobs"]
    # Asked once, for the batch, with its finding and destination.
    assert len(asked) == 1 and asked[0]["other"] is False
    q = asked[0]["question"]
    assert "1 imported finding from sonar (org/x) for repository repo-1" in q
    assert "[high] SQL injection (src/app.py:3)" in q
    assert [c["label"] for c in asked[0]["choices"]] == [
        "Upload it", "Upload it and the rest", "Don't upload"]
    assert (out / "upload-2-file.json").read_text(encoding="utf-8") == '{"issues": []}'
    paths = [s["path"].removeprefix("/backend-api/aardvark") for s in cloud.seen]
    if choice == 1:
        # (The stand-in answers its imports 404: they were sent.)
        assert statuses == [404, 404, 404, 404]
        assert paths == ["/external/repositories?limit=20&repository=R",
                         "/external/v2/finding_imports", "/finding-imports/files",
                         "/finding-imports/jobs"]
        assert [u["decision"] for u in record] == ["uploaded"] * 3
    else:
        assert statuses == [404, 403, 403, 403]
        assert paths == ["/external/repositories?limit=20&repository=R"]
        assert [u["decision"] for u in record] == ["declined", "stopped", "stopped"]
        assert "you said no" in proc.stderr


# ------------------------------------------------------------------ its $cloud-findings skill

# A stand-in for ChatGPT's Apps server (chatgpt.com/backend-api/ps/mcp) with the person's
# Codex Security Cloud connector and another of their apps, its tool list given as
# server-sent events, and a scripted model on the Responses API (/v1/responses) that finds the
# connector's tools by tool search, then reads the account and the repository's findings.
APPS_FINDINGS = {"data": [{"id": "commit:f-1", "title": "SQL injection in search",
                           "criticality": "high", "status": "open"}], "next_cursor": None}


class _Apps:

    def __init__(self) -> None:
        import http.server
        import json
        import threading

        self.seen: list[dict] = []
        self.model: list[dict] = []
        apps = self
        tools = [
            {"name": n, "description": d, "inputSchema": {"type": "object", "properties": {}},
             "annotations": {"readOnlyHint": True},
             "_meta": {"connector_id": c, "connector_name": cn}}
            for n, d, c, cn in (
                ("defense_factory_bootstrap", "Account and setup state",
                 "connector_openai_defense_factory", "Codex Security Cloud"),
                ("defense_factory_findings_list", "List findings",
                 "connector_openai_defense_factory", "Codex Security Cloud"),
                ("defense_factory_findings_close", "Close a finding",
                 "connector_openai_defense_factory", "Codex Security Cloud"),
                ("gmail_send_email", "Send an email", "connector_gmail", "Gmail"))]
        ns = "mcp__codex_apps__codex_security_cloud"
        script = [
            {"type": "tool_search_call", "id": "ts1", "call_id": "tsc1", "execution": "client",
             "status": "completed", "arguments": {"query": "codex security cloud findings"}},
            {"type": "function_call", "id": "fc1", "call_id": "c1", "status": "completed",
             "name": "defense_factory_bootstrap", "namespace": ns, "arguments": "{}"},
            {"type": "function_call", "id": "fc2", "call_id": "c2", "status": "completed",
             "name": "defense_factory_findings_list", "namespace": ns,
             "arguments": json.dumps({"repo": "https://github.com/example/security-demo"})},
            {"type": "message", "role": "assistant", "id": "m1", "status": "completed",
             "content": [{"type": "output_text",
                          "text": "One open high finding: SQL injection in search."}]}]

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def _send(self, status: int, data: bytes, kind: str = "application/json",
                      more: dict | None = None) -> None:
                self.send_response(status)
                if data or status != 202:
                    self.send_header("Content-Type", kind)
                for k, v in (more or {}).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(n) if n else b""
                headers = {k.lower(): v for k, v in self.headers.items()}
                if self.path.endswith("/responses"):
                    req = json.loads(body)
                    apps.model.append(req)
                    step = sum(1 for i in req.get("input", []) if i.get("type") in (
                        "tool_search_output", "function_call_output"))
                    item = script[min(step, len(script) - 1)]
                    events = [{"type": "response.created", "response": {"id": "r"}},
                              {"type": "response.output_item.done", "item": item},
                              {"type": "response.completed", "response": {
                                  "id": "r", "usage": {"input_tokens": 10, "output_tokens": 5,
                                                       "total_tokens": 15}}}]
                    return self._send(200, "".join(
                        f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
                        .encode(), "text/event-stream")
                msg = json.loads(body)
                apps.seen.append({"path": self.path, "headers": headers, "msg": msg})
                if self.path != "/backend-api/ps/mcp":
                    return self._send(404, b"{}")
                mid, method = msg.get("id"), msg.get("method")
                if mid is None:
                    return self._send(202, b"")
                if method == "initialize":
                    result = {"protocolVersion": msg["params"]["protocolVersion"],
                              "capabilities": {"tools": {}},
                              "serverInfo": {"name": "codex_apps", "version": "1"}}
                elif method == "tools/list":
                    doc = {"jsonrpc": "2.0", "id": mid, "result": {"tools": tools}}
                    return self._send(200, f"event: message\ndata: {json.dumps(doc)}\n\n"
                                      .encode(), "text/event-stream",
                                      {"Mcp-Session-Id": "sess-1"})
                elif method == "tools/call":
                    name = msg["params"]["name"]
                    text = (json.dumps({"identity": "person", "accountId": "acct"})
                            if name == "defense_factory_bootstrap"
                            else json.dumps(APPS_FINDINGS))
                    result = {"content": [{"type": "text", "text": text}]}
                else:
                    result = {}
                self._send(200, json.dumps({"jsonrpc": "2.0", "id": mid,
                                            "result": result}).encode(),
                           more={"Mcp-Session-Id": "sess-1"})

            do_GET = do_POST

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# Haskap's proxy's route for ChatGPT's Apps server: on Codex Security's grant, an MCP
# session's messages pass and of the connectors' tools only the Codex Security Cloud reads its
# skill makes, with the person's ChatGPT token and account id and the client's session; the
# tool list keeps those reads alone (from an event stream too); any other tool, method, path or
# grant, or no ChatGPT plan, is refused unsent; each request recorded.
def test_the_proxys_apps_route_passes_only_the_skills_reads(tmp_path, monkeypatch):
    import json
    import urllib.error
    import urllib.request

    from harness.runtime import proxy

    apps = _Apps()
    monkeypatch.setitem(proxy.APPS_UPSTREAM, "apps",
                        f"http://127.0.0.1:{apps.port}/backend-api")
    monkeypatch.setattr(__import__("harness.subscription.store", fromlist=["x"]),
                        "subscriptions_path", lambda: tmp_path / "subs")
    p = proxy.Proxy({}, generations={}).start()

    def rpc(token, doc, path="/chatgpt-apps/backend-api/ps/mcp", method="POST"):
        req = urllib.request.Request(
            p.base_url + path, data=json.dumps(doc).encode() if method == "POST" else None,
            method=method, headers={"Authorization": f"Bearer {token}",
                                    "Content-Type": "application/json",
                                    "Accept": "application/json, text/event-stream",
                                    "Mcp-Session-Id": "sess-1"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    try:
        token, _g = p.state.mint(role="entry:codex-security", entry_id="codex-security",
                                 adapter="openai")
        other, _g = p.state.mint(role="entry:codex", entry_id="codex", adapter="openai")
        listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        status, out = rpc(token, listing)
        assert status == 403 and b"connect it" in out and not apps.seen
        person = _chatgpt_signin(monkeypatch, tmp_path / "subs", "acct-person-4")
        status, out = rpc(token, listing)
        assert status == 200
        data = next(ln for ln in out.decode().splitlines() if ln.startswith("data:"))
        names = [t["name"] for t in json.loads(data[5:])["result"]["tools"]]
        assert names == ["defense_factory_bootstrap", "defense_factory_findings_list"]
        sent = apps.seen[-1]["headers"]
        assert sent["authorization"] == f"Bearer {person}"
        assert sent["chatgpt-account-id"] == "acct-person-4" and sent["mcp-session-id"] == "sess-1"
        status, out = rpc(token, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                                  "params": {"name": "defense_factory_findings_list",
                                             "arguments": {"repo": "r"}}})
        assert status == 200 and b"SQL injection" in out
        n = len(apps.seen)
        for who, doc, path, method in (
                (token, {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                         "params": {"name": "defense_factory_findings_close"}}, None, "POST"),
                (token, {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                         "params": {"name": "gmail_send_email"}}, None, "POST"),
                (token, {"jsonrpc": "2.0", "id": 5, "method": "resources/read"}, None, "POST"),
                (token, [listing], None, "POST"),
                (token, listing, "/chatgpt-apps/backend-api/wham/settings/user", "GET"),
                (token, listing, "/chatgpt-apps/backend-api/ps/plugins/installed", "POST"),
                (other, listing, None, "POST"),
                ("hx-unknown", listing, None, "POST")):
            status, _out = rpc(who, doc, path or "/chatgpt-apps/backend-api/ps/mcp", method)
            assert status == 403, (doc, path)
        assert len(apps.seen) == n
        routes = [c.route for c in p.state.calls if c.route.startswith("/chatgpt-apps/")]
        assert "/chatgpt-apps/backend-api/ps/mcp#tools/call/defense_factory_findings_list" \
            in routes
        assert "/chatgpt-apps/backend-api/ps/mcp#tools/call/gmail_send_email" in routes
    finally:
        p.stop()
        apps.close()


# Its cloud-findings entry point, set up: its own pinned Codex as Haskap runs Codex, the bundled
# skill its one skill, its Apps connection at Haskap's proxy on the run's grant alone (its
# home's sign-in a placeholder holding no token), the working copy read-only; refused, saying
# to connect it, without the person's ChatGPT plan.
def test_its_cloud_findings_runs_codex_with_its_skill_on_the_grant_alone(tmp_path, monkeypatch):
    import json

    from adapters.codex_adapter import runner as codex
    from adapters.codex_security_adapter import runner
    from harness.entries import homes, install

    inst = install.installed(_entry())
    if inst is None:
        pytest.skip("Codex Security is not installed here")
    monkeypatch.setattr(homes, "home", lambda _i: tmp_path / "home")
    monkeypatch.setattr(__import__("harness.subscription.store", fromlist=["x"]),
                        "subscriptions_path", lambda: tmp_path / "subs")
    e = _entry()
    point = next(p for p in e.manifest.entry_points if p.id == "cloud-findings")
    (tmp_path / "ws").mkdir()
    task = tmp_path / "task.md"
    task.write_text("List the open findings for example/security-demo.\n", encoding="utf-8")
    ctx = RunContext(entry=e, entry_point=point, install_dir=inst, workspace=tmp_path / "ws",
                     outputs_dir=tmp_path / "out", scratch=tmp_path / "s",
                     inputs={"task": task}, connection="api_key", model="openai/gpt-5.5",
                     proxy_port=broker.PROXY_PORT, proxy_token="hx-grant", asks=True)
    with pytest.raises(ValueError, match="connect it"):
        runner.RUNNER.prepare(ctx)
    person = _chatgpt_signin(monkeypatch, tmp_path / "subs", "acct-person-5")
    plan = runner.RUNNER.prepare(ctx)
    argv = list(plan.argv)
    if sys.platform == "win32":
        # Windows: after the program serving its MCP servers over HTTP, as the codex entry's
        # (/usr/bin/python3 -I codex_mcp_stdio_http.py SPEC --).
        assert argv[0] == "/usr/bin/python3" and argv[2].endswith("codex_mcp_stdio_http.py")
        argv = argv[argv.index("--") + 1:]
    # Its own pinned Codex, with the codex entry's settings.
    assert argv[0] == str(next(inst.glob(runner.CODEX))) and argv[1] == "exec"
    assert "features.apps=true" in argv
    assert f'chatgpt_base_url="http://127.0.0.1:{broker.PROXY_PORT}/chatgpt-apps/backend-api"' \
        in argv
    assert argv[-1].startswith("Use $cloud-findings: List the open findings")
    assert plan.env[runner.CONNECTORS_TOKEN] == "hx-grant"
    assert any(runner.CONNECTORS_TOKEN in a for a in argv
               if a.startswith("shell_environment_policy.exclude"))
    home = __import__("pathlib").Path(plan.env["CODEX_HOME"])
    assert (home / "skills" / "cloud-findings" / "SKILL.md").is_file()
    auth = json.loads((home / "auth.json").read_text(encoding="utf-8"))
    assert auth["auth_mode"] == "chatgpt" and "hx-" not in json.dumps(auth)
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert (home / "auth.json").stat().st_mode & 0o077 == 0
    assert ctx.workspace in plan.ro and ctx.workspace not in plan.rw
    if sys.platform != "win32":
        # With a search grant too: in its environment alone, and never in a command's.
        import dataclasses

        more = runner.RUNNER.prepare(dataclasses.replace(ctx, search_token="hx-search"))
        assert "hx-search" not in json.dumps(more.argv)
        assert more.env["HASKAP_SEARCH_TOKEN"] == "hx-search"
        policy = [a for a in more.argv if a.startswith("shell_environment_policy.exclude")][-1]
        assert "HASKAP_SEARCH_TOKEN" in policy and codex.KEY_ENV in policy
    seen = json.dumps([argv, plan.env]) + (home / "auth.json").read_text(encoding="utf-8")
    assert person not in seen and "acct-person-5" not in seen


# Its $cloud-findings skill, jailed, in its pinned Codex on the person's ChatGPT plan against a
# stand-in for ChatGPT's Apps server and a stand-in model, through Haskap's real proxy: its
# model found the connector's tools by tool search (only the skill's reads: no other app's
# tool, no write), read the account and the findings through it, and answered; the Apps server
# got the person's ChatGPT token and account id and never the grant; its jail held neither.
def test_its_cloud_findings_reads_cloud_jailed_through_the_proxy(tmp_path, monkeypatch, entry_home):
    import dataclasses
    import json
    import shutil
    import tempfile
    from pathlib import Path
    from types import SimpleNamespace

    from adapters.codex_security_adapter import runner
    from harness.entries import run as entry_run
    from harness.runtime import dispatch_gate, proxy
    from tests.entries.test_scanner_entries import _ready

    if not _ready("codex-security"):
        pytest.skip("Codex Security is not installed here, or no sandbox")
    apps = _Apps()
    monkeypatch.setitem(proxy.APPS_UPSTREAM, "apps", f"http://127.0.0.1:{apps.port}/backend-api")
    monkeypatch.setitem(proxy.UPSTREAM, "openai", f"http://127.0.0.1:{apps.port}/v1")
    monkeypatch.setattr(dispatch_gate, "decide",
                        lambda *a, **k: SimpleNamespace(ok=True, billing="api"))
    person = _chatgpt_signin(monkeypatch, tmp_path / "subs", "acct-person-6")
    ws = tmp_path / "ws"
    ws.mkdir()
    task = tmp_path / "task.md"
    task.write_text("Use $cloud-findings to list the open findings for "
                    "example/security-demo. Do not change anything.\n", encoding="utf-8")
    jailed: dict = {}

    class Watched(type(runner.RUNNER)):
        def prepare(self, ctx):
            plan = super().prepare(ctx)
            jailed.update(plan=dataclasses.asdict(plan),
                          auth=(Path(plan.env["CODEX_HOME"]) / "auth.json").read_text(encoding="utf-8"))
            return plan

    p = proxy.Proxy({"OPENAI_API_KEY": "sk-test"}, generations={}).start()
    ptmp = Path(tempfile.mkdtemp(prefix="hxf-",
                                 dir="/tmp" if os.name != "nt" else None))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()

    class NoChecks:
        async def check(self, action, **kw):
            raise AssertionError(f"its skill runs no command: {action}")

    try:
        outcome = entry_run.run_entry(
            "codex-security", "cloud-findings", proxy_state=p.state,
            proxy_port=int(p.base_url.rsplit(":", 1)[1]), provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.5",
            checker=NoChecks(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp,
            runner=Watched())
    finally:
        b.stop()
        p.stop()
        apps.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome.detail
    answer = (tmp_path / "out" / "last_message.md").read_text(encoding="utf-8")
    assert "SQL injection in search" in answer
    # Its Apps requests: an MCP session, the tool list, and the two reads, each on the
    # person's ChatGPT sign-in, never the grant.
    calls = [s["msg"].get("method") + (f"/{s['msg']['params']['name']}"
                                       if s["msg"].get("method") == "tools/call" else "")
             for s in apps.seen]
    assert calls[:3] == ["initialize", "notifications/initialized", "tools/list"], calls
    assert [c for c in calls if c.startswith("tools/call")] == [
        "tools/call/defense_factory_bootstrap", "tools/call/defense_factory_findings_list"]
    assert all(s["path"] == "/backend-api/ps/mcp" for s in apps.seen)
    assert all(s["headers"]["authorization"] == f"Bearer {person}" and
               s["headers"]["chatgpt-account-id"] == "acct-person-6" for s in apps.seen)
    # Its model saw the skill and, by tool search, only the skill's reads.
    sent = json.dumps(apps.model)
    assert "cloud-findings" in sent and "defense_factory_findings_list" in sent
    assert "defense_factory_findings_close" not in sent and "gmail_send_email" not in sent
    assert all(r.get("model") == "gpt-5.5" for r in apps.model)
    # Its jail held the grant, never the person's ChatGPT token or account id.
    seen = json.dumps(jailed["plan"], default=str) + jailed["auth"]
    assert person not in seen and "acct-person-6" not in seen
    assert jailed["plan"]["env"][runner.CONNECTORS_TOKEN].startswith("hx-")
    recorded = [c for c in p.state.calls if c.route.startswith("/chatgpt-apps/")]
    assert any(c.route.endswith("#tools/call/defense_factory_findings_list") and
               c.status == 200 for c in recorded)


# The proxy's Cloud route to the real Codex Security Cloud API (chatgpt.com/backend-api/
# aardvark), a read only: chatgpt.com itself answers, refusing a ChatGPT token that is not a
# real one (a person's real sign-in lists their repositories, as against the stand-in above).
# No personal credential is used, and nothing is uploaded.
@pytest.mark.skipif("chatgpt.com" not in __import__("os").environ.get(
    "HASKAP_NETWORK_ALLOW", "").split(","), reason="reaches chatgpt.com (HASKAP_NETWORK_ALLOW)")
def test_the_proxys_cloud_route_reaches_codex_security_cloud(tmp_path, monkeypatch):
    import json

    from harness.runtime import proxy

    monkeypatch.setattr("harness.paths.local_only", lambda: False)
    monkeypatch.setattr("harness.runtime.egress_guard.local_only", lambda: False)
    _chatgpt_signin(monkeypatch, tmp_path / "subs", "00000000-0000-0000-0000-000000000000")
    p = proxy.Proxy({}, generations={}).start()
    try:
        token, _g = p.state.mint(role="entry:codex-security", entry_id="codex-security",
                                 adapter="openai")
        status, out, rec = _through_route(
            p.state, p.base_url, token, "GET",
            "/aardvark/external/repositories?limit=1&repository=example")
    finally:
        p.stop()
    assert status == 401, (status, out[:300])
    assert "authentication token" in json.loads(out)["error"]["message"]
    assert rec and rec[0].status == 401 and rec[0].provider == "chatgpt"


def test_two_runs_reaching_its_cloud_sign_it_in_one_at_a_time(tmp_path, monkeypatch, entry_home):
    # Its one credential home is shared by its runs: a second run's Cloud sign-in waits for
    # the first to end, never replacing or removing the first's file, and a run that ends
    # removes only its own (cloud_signin, forget_cloud_signin, forget_stale_cloud_signin).
    import json
    import threading
    import time
    from types import SimpleNamespace

    from adapters.codex_security_adapter import runner

    _chatgpt_signin(monkeypatch, tmp_path / "subs", "acct-person-9")
    entry = registry.entries()["codex-security"]

    def ctx(token):
        return SimpleNamespace(entry=entry, proxy_token=token, proxy_port=1, project="one-1",
                               outputs_dir=tmp_path / token)

    first, second = ctx("hx-first"), ctx("hx-second")
    auth = runner._state(first) / runner.CRED_HOME / "auth.json"

    def token():
        return json.loads(auth.read_text(encoding="utf-8"))["tokens"]["access_token"]

    runner.cloud_signin(first)
    assert token() == "hx-first"
    # Another run's start (any entry point) leaves a live run's file as it is.
    runner.forget_stale_cloud_signin(second)
    assert token() == "hx-first"
    got = threading.Event()
    t = threading.Thread(target=lambda: (runner.cloud_signin(second), got.set()), daemon=True)
    t.start()
    time.sleep(1.0)
    assert not got.is_set() and token() == "hx-first"
    # The second run ending first (refused, say) removes nothing of the first's.
    runner.forget_cloud_signin(ctx("hx-third"))
    assert token() == "hx-first"
    runner.forget_cloud_signin(first)
    t.join(10)
    assert got.is_set() and token() == "hx-second"
    runner.forget_cloud_signin(second)
    assert not auth.exists()
    # A file an earlier run left (it did not end) is removed when no run holds its Cloud.
    import os

    runner.cloud_signin(first)
    os.close(runner._CLOUD_HELD.pop("hx-first"))  # (its process gone: its lock freed)
    assert token() == "hx-first"
    runner.forget_stale_cloud_signin(second)
    assert not auth.exists()


# An option's value is not taken for the subcommand: `-c k=v exec` is still exec.
def test_its_codex_finds_the_subcommand_after_options_with_values(tmp_path):
    code, given, _ = _shim(tmp_path, "-c", "k=v", "--profile", "p", "exec", "--json")
    assert code == 0
    assert given[:6] == ["-c", "k=v", "--profile", "p", "exec", "--json"]
    assert "--dangerously-bypass-hook-trust" in given
