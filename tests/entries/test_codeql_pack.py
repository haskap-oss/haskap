# tests/entries/test_codeql_pack.py
# Purpose: Checks the CodeQL entry: GitHub's CodeQL bundle given to a host agent, in the non-free
#   area (its CLI under GitHub's CodeQL Terms, its source record in nonfree_upstream/codeql,
#   labelled "non-free" where its licence is shown, and asked about before a plan uses it); its
#   bundle pinned for every computer by sha256; and, where it is installed, the real jail
#   (offline; on Linux and on Windows) building a CodeQL database of a tiny Python project and
#   running a security query suite that finds its command injection, written as SARIF.
# Used by: pytest (scripts/run_tests.py collects it). The jailed check runs where the entry is
#   installed (`harness entries install codeql`) and a sandbox can start.

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import areas, install, manifest, packs, registry
from harness.haskap_agents import planner
from harness.runtime import winsock_unix
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("codeql")
    assert e is not None, "codeql is not listed in adapters/index.yaml"
    return e


def test_it_is_non_free_kept_apart_labelled_and_asked_about():
    e = _entry()
    m = e.manifest
    assert m.upstream.licence == "LicenseRef-GitHub-CodeQL-Terms"
    assert areas.area(m) == areas.NON_FREE
    assert areas.licence_line(m) == "GitHub CodeQL Terms · non-free"
    assert e.source_dir.parent.name == "nonfree_upstream"
    assert_source(e)
    assert "GitHub CodeQL Terms and Conditions" in (e.source_dir / "LICENSE.md").read_text(encoding="utf-8")
    # Haskap asks before a plan uses it whether the work is within its terms.
    q, why = planner.licence_question("codeql")
    assert why == "" and q["entry"] == "codeql" and "open-source code" in q["question"]
    assert "GitHub Advanced Security" in areas.terms(m.upstream.licence)[0]
    # The pack that names it (Trail of Bits Skills, main) does not carry it.
    tob = registry.get("trail-of-bits-skills").manifest
    assert areas.area(tob) == areas.MAIN
    assert not any("codeql" in d.url for ds in tob.install.extra.values() for d in ds)


def test_its_bundle_is_pinned_for_every_computer():
    m = _entry().manifest
    # Every computer GitHub builds a bundle for: Windows on x64 alone (codeql/codeql.exe).
    assert set(m.install.release) == {*manifest.DEFAULT_PLATFORMS, "windows-x64"}
    for d in m.install.release.values():
        assert "/codeql-bundle-v2.27.5/codeql-bundle-" in d.url and len(d.sha256) == 64
    assert m.install.program == "codeql/codeql"
    assert m.install.programs == {"windows-x64": "codeql/codeql.exe"}
    assert m.pack.tools == {}
    for plat in m.install.release:
        assert m.pack.platform_tools[plat] == {
            "codeql": m.install.programs.get(plat, m.install.program)}


def _installed_ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    e = registry.get("codeql")
    return e is not None and install.installed(e) is not None and _bwrap_works()


def _jail_ready() -> bool:
    e = registry.get("codeql")
    return (e is not None and shutil.which("bwrap") is not None
            and install.platform_key() == "linux-x64" and install.installed(e) is not None)


APP = ("import subprocess\nfrom flask import Flask, request\n\napp = Flask(__name__)\n\n\n"
       "@app.route('/run')\ndef run():\n    return subprocess.check_output(request.args['cmd'], "
       "shell=True)\n")


# On Windows the CLI its host would be given (codeql.exe) starts confined with no network
# (harness.runtime.confine: an AppContainer) and lists its languages.
@pytest.mark.skipif(not _installed_ready() or sys.platform != "win32",
                    reason="codeql is not installed, no sandbox, or not Windows (elsewhere its "
                           "host's jail runs it, below)")
def test_its_pinned_cli_starts_confined_offline_on_windows(tmp_path):
    from harness.runtime import confine

    root, found = packs.tools(_entry())
    codeql = str(dict(found)["codeql"])
    ws = tmp_path / "ws"
    ws.mkdir()
    said = ""
    for args in (["version", "--format=terse"], ["resolve", "languages", "--format=json"]):
        r = subprocess.run(confine.command([codeql, *args], [ws], readable=[root]), cwd=ws,
                           capture_output=True, text=True, timeout=1200, check=False,
                           stdin=subprocess.DEVNULL)
        assert r.returncode == 0, (args, r.stdout[-3000:], r.stderr[-3000:])
        said += r.stdout
    assert said.startswith("2.27.5")
    languages = json.loads(said[said.index("{"):])
    assert {"python", "javascript", "java"} <= set(languages), sorted(languages)


# On Windows, the jail its host gives it, offline: CodeQL builds a Python database of the working
# copy and its security suite finds the command injection, written as SARIF. CodeQL's Java
# resolves each path's real name by listing every folder above it, so its runs list those
# folders, empty (manifest sandbox.windows_lists_above), and its Python extractor runs on
# Haskap's own Python, which every host's jail reads, started as `python` (its pack's Windows
# settings: Windows' Python has no `py` launcher here).
@pytest.mark.skipif(not _installed_ready() or sys.platform != "win32",
                    reason="codeql is not installed, no sandbox, or not Windows")
def test_on_windows_its_jail_builds_a_database_and_finds_the_injection(tmp_path):
    import os

    from harness.runtime import jail, windows_jail

    assert _entry().manifest.sandbox.windows_lists_above
    assert _entry().manifest.pack.env_on("windows-x64") == {
        "CODEQL_EXTRACTOR_PYTHON_OPTION_PYTHON_EXECUTABLE_NAME": "python"}
    assert _entry().manifest.pack.env_on("linux-x64") == {}
    root, found = packs.tools(_entry())
    codeql = str(dict(found)["codeql"])
    run = tmp_path / "run"
    ws = run / "ws"
    ws.mkdir(parents=True)
    (ws / "app.py").write_text(APP, encoding="utf-8")
    python = Path(getattr(sys, "_base_executable", None) or sys.executable)
    layout = jail.JailSpec(chdir=ws, mounts=(jail.rw(run), jail.ro(root), jail.ro(python.parent),
                                             jail.ro(Path(sys.base_prefix))))
    steps = [[codeql, "version", "--format=terse"],
             [codeql, "database", "create", str(run / "db"), "--language=python",
              "--source-root=.", "-q"],
             [codeql, "database", "analyze", str(run / "db"),
              "codeql/python-queries:codeql-suites/python-security-extended.qls",
              "--format=sarif-latest", f"--output={run / 'out.sarif'}", "-q", "--threads=2"]]
    drive = run / "drive.py"
    drive.write_text("import subprocess, sys\nfor step in " + repr(steps) + ":\n"
                     "    if subprocess.call(step):\n        sys.exit(1)\n", encoding="utf-8")
    made = windows_jail.build(layout, [str(python), "-I", str(drive)], python=str(python))
    made.lists_above()
    r, w = os.pipe()
    try:
        env = {**_entry().manifest.pack.env_on("windows-x64"), "PATH": str(python.parent)}
        os.write(w, json.dumps(made.rewrite_env(env)).encode())
        os.close(w)
        proc = windows_jail.popen(made, r, env={}, stdin=subprocess.DEVNULL,
                                  stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        out = proc.communicate(timeout=1800)[0].decode("utf-8", "replace")
    finally:
        os.close(r)
        made.close()
    assert proc.returncode == 0, out[-4000:]
    assert out.startswith("2.27.5"), out[-2000:]
    sarif = json.loads((run / "out.sarif").read_text(encoding="utf-8"))
    rules = {r["ruleId"] for r in sarif["runs"][0]["results"]}
    assert "py/command-line-injection" in rules, rules


# The real jail, offline: CodeQL builds a Python database of the working copy and its security
# suite finds the command injection, written as SARIF.
@pytest.mark.skipif(not _jail_ready(), reason="codeql or bubblewrap is not installed")
@pytest.mark.skipif(sys.platform == "win32", reason=(
    "Windows gives no jail the public-web way out yet (the broker refuses it: sending every "
    "connection through Haskap's checks there needs an administrator)"))
def test_the_jail_builds_a_database_and_finds_the_injection(tmp_path):
    from harness.entries import broker
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    (run / "home").mkdir()
    ptmp.mkdir()
    (ws / "app.py").write_text(APP, encoding="utf-8")
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    script = ("set -e; codeql version --format=terse; "
              "codeql database create ../db --language=python --source-root=. -q; "
              "codeql database analyze ../db "
              "codeql/python-queries:codeql-suites/python-security-extended.qls "
              "--format=sarif-latest --output=../out.sarif -q --threads=2")
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": "codeql", "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/sh", "-c", script],
                    "env": {"HOME": str(run / "home"), "TMPDIR": str(run / "home")},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=1200, check=False)
    finally:
        relay.close()
    assert proc.returncode == 0, (proc.stdout[-3000:], proc.stderr[-3000:])
    assert "2.27.5" in proc.stdout
    sarif = json.loads((run / "out.sarif").read_text(encoding="utf-8"))
    rules = {r["ruleId"] for r in sarif["runs"][0]["results"]}
    assert "py/command-line-injection" in rules, rules
    assert Path(run / "db").is_dir()
