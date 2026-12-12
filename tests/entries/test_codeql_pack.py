# tests/entries/test_codeql_pack.py
# Purpose: Checks the CodeQL entry: GitHub's CodeQL bundle given to a host agent, in the non-free
#   area (its CLI under GitHub's CodeQL Terms, its source record in nonfree_upstream/codeql,
#   labelled "non-free" where its licence is shown, and asked about before a plan uses it); its
#   bundle pinned for every computer by sha256; and, where it is installed, the real jail
#   (offline) building a CodeQL database of a tiny Python project and running a security query
#   suite that finds its command injection, written as SARIF.
# Used by: pytest (scripts/run_tests.py collects it). The jailed check runs where the entry is
#   installed (`harness entries install codeql`) and a sandbox can start.

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.entries import areas, install, manifest, registry
from harness.haskap_agents import planner
from harness.runtime import winsock_unix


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
    assert e.source_dir.parent.name == "nonfree_upstream" and e.source_refusal() == ""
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
    assert set(m.install.release) == set(manifest.DEFAULT_PLATFORMS)
    for d in m.install.release.values():
        assert "/codeql-bundle-v2.27.5/codeql-bundle-" in d.url and len(d.sha256) == 64
    assert m.pack.tools == {"codeql": "codeql/codeql"} and m.install.program == "codeql/codeql"


def _jail_ready() -> bool:
    e = registry.get("codeql")
    return (e is not None and shutil.which("bwrap") is not None
            and install.platform_key() == "linux-x64" and install.installed(e) is not None)


APP = ("import subprocess\nfrom flask import Flask, request\n\napp = Flask(__name__)\n\n\n"
       "@app.route('/run')\ndef run():\n    return subprocess.check_output(request.args['cmd'], "
       "shell=True)\n")


# The real jail, offline: CodeQL builds a Python database of the working copy and its security
# suite finds the command injection, written as SARIF.
@pytest.mark.skipif(not _jail_ready(), reason="codeql or bubblewrap is not installed")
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
