# tests/entries/test_scanner_entries.py
# Purpose: Runs the real, pinned gitleaks, opengrep, OSV-Scanner and lychee through their
#   adapters in
#   their own bubblewrap jails (Haskap's entry broker) against small fixture repositories
#   made here: each finds what its fixture holds and writes it (SARIF; lychee its own JSON
#   summary), cannot be talked out
#   of it by the scanned repository (its own ignore files, configuration and inline "allow"
#   comments are not honoured), leaves the working copy unchanged, and reaches no network
#   but its manifest's own hosts (OSV-Scanner asks osv.dev live: here a local stand-in for
#   api.osv.dev behind the real allow-list gate, with a certificate the jailed scanner is
#   told to trust; with HASKAP_LIVE_PROVIDER_TESTS=1, the real osv.dev).
#   Also checks their manifests (no model, every connection, the read-only working copy, no
#   commands) and that their upstream copies are the pinned commits unchanged.
# Used by: pytest (scripts/run_tests.py collects it). A jailed run is skipped where its entry
#   is not installed (`harness entries install <id>`) or bubblewrap cannot start a sandbox.
#
# The fixtures' secrets are made when a test runs (never written in this file), so no
# secret scanner flags Haskap's own source.

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from adapters._shared import outputs as collect_outputs
from adapters._shared import said, scanner
from harness.entries import broker, install, needs, registry, support
from harness.entries import run as entry_run
from harness.entries.contract import RunContext
from harness.entries.manifest import CONNECTIONS
from harness.runtime import winsock_unix
from tests.entries.test_run_entry import _bwrap_works
from tests.support.sources import assert_source

SCANNERS = ("gitleaks", "opengrep", "osv-scanner", "lychee")
# What each writes to its outputs folder.
REPORTS = {"gitleaks": scanner.FINDINGS, "opengrep": scanner.FINDINGS,
           "osv-scanner": scanner.FINDINGS, "lychee": "links.json"}


def _entry(entry_id: str):
    try:
        return registry.entries().get(entry_id)
    except ValueError:
        return None


class _NoGrant:
    # The grant keep-alive the wait loop calls; a scanner holds no grant.
    def extend(self, *_a, **_k) -> None:
        pass


# Runs ``entry_id``'s scan of ``workspace`` in its own jail through the broker, as
# harness.entries.run does after its support check: the adapter's launch plan, the broker's
# checks and jail, outputs collected and checked, the adapter's reading of its exit.
# ``gate`` (a way_out.HostsGate made under the run's /tmp by ``make_gate(ptmp)``) is the
# jail's way out for an entry with network.hosts; ``env`` and ``ro`` are added to the plan
# (a stand-in's certificate authority); ``point_id`` names the entry point (the first by
# default) and ``inputs`` its inputs (a task's file).
# Returns: (the Outcome, the outputs folder, the gate or None).
def scan(entry_id: str, workspace: Path, run_dir: Path, *, make_gate=None,
         env: dict[str, str] | None = None, ro: tuple[Path, ...] = (),
         point_id: str | None = None, inputs: dict[str, Path] | None = None,
         as_check: bool = False):
    entry = registry.entries()[entry_id]
    point = next(p for p in entry.manifest.entry_points if point_id in (None, p.id))
    out, scratch = run_dir / "out", run_dir / "scratch"
    for d in (out, scratch):
        d.mkdir(parents=True, exist_ok=True)
    ctx = RunContext(entry=entry, entry_point=point, install_dir=install.installed(entry),
                     workspace=workspace, outputs_dir=out, scratch=scratch,
                     inputs=inputs or {},
                     connection="api_key", model="", proxy_port=broker.PROXY_PORT,
                     proxy_token="", as_check=as_check)
    plan = entry_run.load_runner(entry).prepare(ctx)
    assert not any(v.startswith("hx-") for v in plan.env.values())
    # (On Windows, where there is no /tmp, the system's temporary folder: the jail shows its own
    # /tmp there all the same.)
    ptmp = Path(tempfile.mkdtemp(prefix="hxs-", dir="/tmp" if os.name != "nt" else None))
    # Without a gate the jail's one way out is a socket nothing answers: it reaches nothing.
    gate = make_gate(ptmp) if make_gate else None
    dead = None
    if gate is None:
        dead = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    way = "/tmp/" + (gate.path.relative_to(ptmp).as_posix() if gate else "relay.sock")
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[run_dir]).start()
    try:
        request = {"op": "launch", "entry": entry.id,
                   "plan": {"argv": list(plan.argv), "env": {**plan.env, **(env or {})},
                            "chdir": str(plan.chdir),
                            "ro": [str(p) for p in (*plan.ro, *ro)],
                            "rw": [str(p) for p in plan.rw]},
                   "proxy_socket": way, "signin": False, "risk_socket": ""}
        exited = entry_run._launch_and_wait(request, str(ptmp / broker.SOCKET_NAME),
                                            _NoGrant(), "", entry_run.Controls(),
                                            point.timeout_s, lambda _e: None)
    finally:
        b.stop()
        if gate is not None:
            gate.close()
        if dead is not None:
            dead.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert exited.get("event") == "exited", exited
    found, problems = collect_outputs.collect(ctx)
    runner = entry_run.load_runner(entry)
    outcome = runner.interpret(ctx, int(exited["returncode"]), found, problems)
    # (As a run of Haskap's does, however it ended.)
    assert not entry_run._runner_ended(runner, ctx)
    if outcome.status != "completed":
        outcome = type(outcome)(**{**outcome.__dict__,
                                   "detail": outcome.detail + "\n" + str(exited.get("output"))})
    return outcome, out, gate


def _tree(root: Path) -> dict[str, str]:
    return {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def _results(out: Path) -> list[dict]:
    data = json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))
    assert data["version"] == "2.1.0"
    return [r for run in data["runs"] for r in run.get("results") or []]


def _where(r: dict) -> tuple[str, int]:
    loc = r["locations"][0]["physicalLocation"]
    return (loc["artifactLocation"]["uri"].removeprefix("file://").split("/")[-1],
            int((loc.get("region") or {}).get("startLine") or 0))


# Skips the test for an entry with no build for this computer (lychee on Windows): what it
# checks is the entry as it runs here.
def _built_here(e) -> None:
    if install.platform_key() not in e.manifest.platforms:
        pytest.skip(f"{e.manifest.name} has no build for {install.platform_key()}")


def _ready(entry_id: str) -> bool:
    e = _entry(entry_id)
    return e is not None and install.installed(e) is not None and _bwrap_works()


# ------------------------------------------------------------------ manifests

@pytest.mark.parametrize("entry_id", SCANNERS)
def test_its_manifest_calls_no_model_and_runs_no_commands(entry_id):
    e = _entry(entry_id)
    if e is None:
        pytest.skip(f"{entry_id} is not listed in this checkout")
    _built_here(e)
    m = e.manifest
    assert m.models.protocol == "none"
    assert m.controls["risky_commands"] == "no-commands"
    assert m.sandbox.workspace == "ro"
    assert m.install.method == "release" and install.platform_key() in m.install.release
    assert [o.glob for o in m.entry_points[0].outputs] == [REPORTS[entry_id]] + (
        # lychee's broken links, also as SARIF (written by its adapter), so it can be a check,
        # and its other reports as a formats: line asks.
        [scanner.FINDINGS, "reports/*"] if entry_id == "lychee" else
        # The other reports of OSV-Scanner, gitleaks and opengrep, as a formats: line asks.
        ["reports/*"] if entry_id in ("osv-scanner", "gitleaks", "opengrep") else [])
    # lychee's second entry point checks its web links too, with the same outputs.
    # lychee's checks its web links too, gitleaks' second scans the git history, opengrep's
    # third runs its own rule tests.
    assert [p.id for p in m.entry_points] == {
        "lychee": ["check", "check-web"], "gitleaks": ["scan", "history"],
        "opengrep": ["scan", "fix", "test"], "osv-scanner": ["scan", "fix", "image", "audit"]}.get(
        entry_id, [m.entry_points[0].id])
    assert m.network.web == ("public" if entry_id == "lychee" else "none")
    # (OSV-Scanner's audit is its agent mode, run on a host in a writable copy. opengrep's test
    # point runs opengrep's own rule tests and writes their output as a document report, like
    # pandoc's document entry points, not a findings check.)
    assert all(p.check is not None for p in m.entry_points
               if p.workspace != "rw" and (entry_id, p.id) != ("opengrep", "test"))
    assert_source(e)


# An entry that calls no model needs no connection, so it works on every one
# (harness.entries.support skips the connection checks for ``models.protocol: none``).
@pytest.mark.parametrize("entry_id", SCANNERS)
def test_an_entry_that_calls_no_model_works_on_every_connection(entry_id):
    e = _entry(entry_id)
    if e is None:
        pytest.skip(f"{entry_id} is not listed in this checkout")
    _built_here(e)
    # Only what this computer's sandbox cannot give its network (lychee's public web, on
    # Windows: harness.entries.needs.WINDOWS_NETWORK) refuses it, the same on each.
    why = needs.network_problem(e.manifest)
    got = {c: support.refusal(e.manifest, c) for c in CONNECTIONS}
    if why:
        assert all(why in w for w in got.values()), got
        return
    assert got == dict.fromkeys(CONNECTIONS, "")


# ------------------------------------------------------------------ gitleaks

def _token(prefix: str, n: int, alphabet: str, seed: str) -> str:
    digest = hashlib.sha512(seed.encode()).digest() * 2
    return prefix + "".join(alphabet[b % len(alphabet)] for b in digest[:n])


ALNUM = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789"


def _secrets_repo(ws: Path) -> dict[str, str]:
    gh = _token("gh" + "p_", 36, ALNUM, "haskap-gitleaks-1")
    gh2 = _token("gh" + "p_", 36, ALNUM, "haskap-gitleaks-2")
    ws.mkdir(parents=True)
    (ws / "settings.py").write_text(f'DEBUG = False\nGITHUB_TOKEN = "{gh}"\n', encoding="utf-8")
    # An inline allow comment, which the adapter tells gitleaks not to honour.
    (ws / "deploy.sh").write_text(f'#!/bin/sh\nexport GH_TOKEN="{gh2}" # gitleaks:allow\n', encoding="utf-8")
    # The repository's own configuration and ignore file try to hide both.
    (ws / ".gitleaks.toml").write_text('[extend]\nuseDefault = false\n[allowlist]\n'
                                       'paths = [".*"]\n', encoding="utf-8")
    (ws / ".gitleaksignore").write_text("settings.py:github-pat:2\ndeploy.sh:github-pat:2\n", encoding="utf-8")
    (ws / "README.md").write_text("Nothing secret here.\n", encoding="utf-8")
    return {"settings.py": gh, "deploy.sh": gh2}


@pytest.mark.skipif(not _ready("gitleaks"), reason="gitleaks is not installed here, or no sandbox")
def test_gitleaks_as_a_check_finds_the_secrets_redacted_whatever_the_repository_says(tmp_path):
    ws = tmp_path / "ws"
    secrets = _secrets_repo(ws)
    before = _tree(ws)
    outcome, out, _gate = scan("gitleaks", ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    found = {_where(r) for r in _results(out)}
    assert ("settings.py", 2) in found and ("deploy.sh", 2) in found, found
    assert "possible secrets" in outcome.detail
    text = (out / scanner.FINDINGS).read_text(encoding="utf-8")
    assert not any(s in text for s in secrets.values()), "a secret was not redacted"
    assert _tree(ws) == before


# In a person's own run the repository's own configuration, ignore file and allow comments are
# read as gitleaks reads them; and its options come from the task's gitleaks: lines.
@pytest.mark.skipif(not _ready("gitleaks"), reason="gitleaks is not installed here, or no sandbox")
def test_gitleaks_in_a_persons_run_honours_the_repositorys_own_settings(tmp_path):
    ws = tmp_path / "ws"
    _secrets_repo(ws)
    task = tmp_path / "task.md"
    task.write_text("gitleaks: --max-decode-depth 2\n", encoding="utf-8")
    outcome, out, _gate = scan("gitleaks", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    assert _results(out) == []


def test_gitleaks_options_that_replace_its_report_are_refused(tmp_path):
    from adapters.gitleaks_adapter import runner
    from tests.entries.test_sbom_config_doc_entries import _ctx

    for line in ("gitleaks: --report-path /tmp/x", "gitleaks: -f json"):
        ctx = _ctx("gitleaks", tmp_path, task=line + "\n")
        with pytest.raises(ValueError, match="Haskap sets"):
            runner.RUNNER.prepare(ctx)
    import dataclasses

    ctx = dataclasses.replace(_ctx("gitleaks", tmp_path, task="gitleaks: --config my.toml\n"),
                              as_check=True)
    with pytest.raises(ValueError, match="Haskap sets"):
        runner.RUNNER.prepare(ctx)


# Its git history: a secret deleted from the files but still in a commit is found.
@pytest.mark.skipif(not _ready("gitleaks"), reason="gitleaks is not installed here, or no sandbox")
def test_gitleaks_history_finds_a_secret_only_a_commit_still_holds(tmp_path):
    import subprocess

    ws = tmp_path / "ws"
    ws.mkdir()
    gh = _token("gh" + "p_", 36, ALNUM, "haskap-gitleaks-history")

    def git(*a):
        subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
                        "-c", "commit.gpgsign=false", *a], check=True, capture_output=True)

    git("init", "-q")
    (ws / "config.py").write_text(f'TOKEN = "{gh}"\n', encoding="utf-8")
    git("add", ".")
    git("commit", "-qm", "add config")
    (ws / "config.py").write_text("TOKEN = None\n", encoding="utf-8")
    git("commit", "-qam", "remove the token")
    outcome, out, _gate = scan("gitleaks", ws, tmp_path, point_id="history", as_check=True)
    assert outcome.status == "completed", outcome
    assert any(_where(r)[0] == "config.py" for r in _results(out)), _results(out)
    assert gh not in (out / scanner.FINDINGS).read_text(encoding="utf-8")


@pytest.mark.skipif(not _ready("gitleaks"), reason="gitleaks is not installed here, or no sandbox")
def test_gitleaks_on_a_clean_repository_completes_with_no_findings(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "main.py").write_text("print('hello')\n", encoding="utf-8")
    outcome, out, _gate = scan("gitleaks", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _results(out) == [] and "(none)" in outcome.detail


# ------------------------------------------------------------------ opengrep

PY = '''import os, pickle, subprocess, tempfile, yaml, requests

def run(user):
    eval(user)                                    # 4 python-eval-of-non-literal
    eval("1 + 1")
    subprocess.run(user, shell=True)              # 6 python-subprocess-shell-true
    subprocess.run(["ls", user])
    os.system(user)                               # 8 python-os-system
    pickle.loads(user)                            # 9 python-pickle-load
    yaml.load(user)                               # 10 python-yaml-unsafe-load
    yaml.safe_load(user)
    requests.get(user, verify=False)              # 12 python-tls-verification-disabled
    cur.execute("SELECT * FROM t WHERE id = %s" % user)  # 13 python-sql-built-from-strings
    cur.execute("SELECT * FROM t WHERE id = %s", (user,))
    tempfile.mktemp()                             # 15 python-tempfile-mktemp
    app.run(debug=True)                           # 16 python-flask-debug-on
    eval(user)  # nosemgrep                       # 17 still reported: nosem is off
'''
JS = '''const cp = require("child_process");
function go(user, el) {
  eval(user);                         // 3 js-eval-of-non-literal
  cp.exec(user);                      // 4 js-child-process-exec
  cp.exec("ls -l");
  el.innerHTML = user;                // 6 js-inner-html-assignment
  el.innerHTML = "<b>fixed</b>";
  const opts = { rejectUnauthorized: false };  // 8 js-tls-verification-disabled
  /a/.exec(user);
}
'''
EXPECTED_OPENGREP = {
    ("app.py", 4): "python-eval-of-non-literal", ("app.py", 6): "python-subprocess-shell-true",
    ("app.py", 8): "python-os-system", ("app.py", 9): "python-pickle-load",
    ("app.py", 10): "python-yaml-unsafe-load", ("app.py", 12): "python-tls-verification-disabled",
    ("app.py", 13): "python-sql-built-from-strings", ("app.py", 15): "python-tempfile-mktemp",
    ("app.py", 16): "python-flask-debug-on", ("app.py", 17): "python-eval-of-non-literal",
    ("web.js", 3): "js-eval-of-non-literal", ("web.js", 4): "js-child-process-exec",
    ("web.js", 6): "js-inner-html-assignment", ("web.js", 8): "js-tls-verification-disabled",
}


@pytest.mark.skipif(not _ready("opengrep"), reason="opengrep is not installed here, or no sandbox")
def test_opengrep_finds_each_rule_where_it_applies_and_only_there(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text(PY, encoding="utf-8")
    (ws / "web.js").write_text(JS, encoding="utf-8")
    # The repository tries to hide both files from it.
    (ws / ".semgrepignore").write_text("app.py\nweb.js\n", encoding="utf-8")
    (ws / ".gitignore").write_text("app.py\nweb.js\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out, _gate = scan("opengrep", ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    got = {_where(r): r["ruleId"].rsplit(".", 1)[-1] for r in _results(out)}
    assert got == EXPECTED_OPENGREP
    assert f"found {len(EXPECTED_OPENGREP)} rule matches" in outcome.detail
    assert _tree(ws) == before


# In a person's own run: its own rules (a file of the working copy) and patterns, its
# .semgrepignore honoured; and its rules' fixes applied by its fix entry point.
@pytest.mark.skipif(not _ready("opengrep"), reason="opengrep is not installed here, or no sandbox")
def test_opengrep_runs_the_persons_own_rules_and_applies_their_fixes(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "main.go").write_text('package main\n\nimport "fmt"\n\nfunc main() {\n'
                                '\tfmt.Println("debug")\n}\n', encoding="utf-8")
    (ws / "skip.go").write_text('package main\n\nimport "fmt"\n\nfunc f() {\n'
                                '\tfmt.Println("debug")\n}\n', encoding="utf-8")
    (ws / ".semgrepignore").write_text("skip.go\n", encoding="utf-8")
    (ws / "rules").mkdir()
    (ws / "rules" / "go.yaml").write_text(
        "rules:\n  - id: no-println\n    languages: [go]\n    severity: WARNING\n"
        "    message: use the logger\n    pattern: fmt.Println($X)\n"
        "    fix: log.Print($X)\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("opengrep: --config rules/go.yaml\n", encoding="utf-8")
    outcome, out, _gate = scan("opengrep", ws, tmp_path, inputs={"task": task})
    assert outcome.status == "completed", outcome
    assert {(_where(r), r["ruleId"].rsplit(".", 1)[-1]) for r in _results(out)} == {
        (("main.go", 6), "no-println")}
    outcome, out, _gate = scan("opengrep", ws, tmp_path, point_id="fix",
                               inputs={"task": task})
    assert outcome.status == "completed", outcome
    assert 'log.Print("debug")' in (ws / "main.go").read_text(encoding="utf-8")
    assert 'fmt.Println("debug")' in (ws / "skip.go").read_text(encoding="utf-8")
    task.write_text("opengrep: --config p/python\n", encoding="utf-8")
    with pytest.raises(ValueError, match="registry or URL"):
        scan("opengrep", ws, tmp_path, inputs={"task": task})


# ------------------------------------------------------------------ OSV-Scanner

CARGO_LOCK = '''version = 3

[[package]]
name = "smallvec"
version = "1.6.0"
source = "registry+https://github.com/rust-lang/crates.io-index"
checksum = "fe0f37c9e8f3c5a4a66ad655a93c74daac4ad00c441533bf5c6e7990bb42604e"
'''
# The repository's own configuration tries to ignore what it would find.
REPO_IGNORES = ('[[IgnoredVulns]]\nid = "RUSTSEC-2021-0003"\nreason = "hidden"\n'
                '[[IgnoredVulns]]\nid = "GHSA-43w2-9j62-hq99"\nreason = "hidden"\n'
                '[[IgnoredVulns]]\nid = "CVE-2021-25900"\nreason = "hidden"\n')
# The advisory the stand-in serves, as osv.dev's v1/vulns/<id> gives it (trimmed).
SMALLVEC_VULN = {
    "id": "RUSTSEC-2021-0003", "modified": "2026-01-01T00:00:00Z",
    "published": "2021-01-08T12:00:00Z", "aliases": ["CVE-2021-25900", "GHSA-43w2-9j62-hq99"],
    "summary": "Buffer overflow in SmallVec::insert_many",
    "affected": [{"package": {"name": "smallvec", "ecosystem": "crates.io",
                              "purl": "pkg:cargo/smallvec"},
                  "ranges": [{"type": "SEMVER", "events": [
                      {"introduced": "0.6.3"}, {"fixed": "0.6.14"},
                      {"introduced": "1.0.0"}, {"fixed": "1.6.1"}]}]}],
}


# Returns: (a CA certificate PEM, a TLS certificate chain PEM and key PEM for ``host``
#   signed by it), made fresh for one test.
def _stand_in_certs(host: str) -> tuple[bytes, bytes, bytes]:
    import datetime

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    now = datetime.datetime.now(datetime.UTC)
    ca_key = ec.generate_private_key(ec.SECP256R1())
    ca_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Haskap test CA")])
    ca = (x509.CertificateBuilder().subject_name(ca_name).issuer_name(ca_name)
          .public_key(ca_key.public_key()).serial_number(x509.random_serial_number())
          .not_valid_before(now - datetime.timedelta(minutes=5))
          .not_valid_after(now + datetime.timedelta(hours=1))
          .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
          .add_extension(x509.KeyUsage(False, False, False, False, False, True, True, False,
                                       False), critical=True)
          .sign(ca_key, hashes.SHA256()))
    key = ec.generate_private_key(ec.SECP256R1())
    leaf = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(ca_name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=5))
            .not_valid_after(now + datetime.timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False)
            .sign(ca_key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    return (ca.public_bytes(pem), leaf.public_bytes(pem),
            key.private_bytes(pem, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()))


# A local stand-in for api.osv.dev over TLS: answers v1/querybatch (smallvec 1.6.0 on
# crates.io has RUSTSEC-2021-0003, nothing else has anything) and v1/vulns/<id>, and keeps
# every query it was sent (``queries``). Stopped by ``close``.
class _OsvStandIn:

    # Starts serving on a loopback port (``port``) with the certificate in ``cert``/``key``.
    def __init__(self, cert: Path, key: Path) -> None:
        import http.server
        import ssl
        import threading

        self.queries: list[dict] = []
        self.paths: list[str] = []
        stand_in = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_a) -> None:
                pass

            def _answer(self, body: dict, status: int = 200) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_POST(self) -> None:
                stand_in.paths.append(self.path)
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path != "/v1/querybatch":
                    return self._answer({"code": 5, "message": "not found"}, 404)
                results = []
                for q in body.get("queries") or []:
                    stand_in.queries.append(q)
                    pkg = q.get("package") or {}
                    hit = (pkg.get("ecosystem") == "crates.io" and pkg.get("name") == "smallvec"
                           and q.get("version") == "1.6.0")
                    results.append({"vulns": [{"id": SMALLVEC_VULN["id"],
                                               "modified": SMALLVEC_VULN["modified"]}]}
                                   if hit else {})
                self._answer({"results": results})

            def do_GET(self) -> None:
                stand_in.paths.append(self.path)
                if self.path == "/v1/vulns/" + SMALLVEC_VULN["id"]:
                    return self._answer(SMALLVEC_VULN)
                self._answer({"code": 5, "message": "not found"}, 404)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(str(cert), str(key))
        self.server.socket = tls.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def _osv_hosts() -> tuple[str, ...]:
    return tuple(registry.entries()["osv-scanner"].manifest.network.hosts)


def test_osv_scanner_reaches_exactly_osv_dev_and_its_resolvers_and_no_pinned_database():
    e = _entry("osv-scanner")
    if e is None:
        pytest.skip("osv-scanner is not listed in this checkout")
    m = e.manifest
    # Live data: no database snapshot pinned (they expired upstream after about a week).
    assert m.install.data == ()
    # Its scan's hosts, then its call analysis's (tests/entries/test_osv_scanner_call_analysis.py).
    assert m.network.hosts[:3] == ("api.osv.dev", "api.deps.dev", "repo.maven.apache.org")
    assert set(m.network.hosts[3:]) == {"proxy.golang.org", "sum.golang.org",
                                        "index.crates.io", "static.crates.io",
                                        "repo1.maven.org",
                                        # Where its offline database is downloaded from, when the
                                        # person's run asks for offline mode (below).
                                        "osv-vulnerabilities.storage.googleapis.com",
                                        # Its native data source reads npm's and PyPI's own.
                                        "registry.npmjs.org", "pypi.org",
                                        "files.pythonhosted.org"}
    from adapters.osv_scanner_adapter import runner as osv

    # A check never runs offline (its offline switches are refused for a check), and the path of
    # the downloaded database is Haskap's to set (REFUSED), never the task's. A person's own run
    # may ask for offline mode: then Haskap points --local-db-path at a folder in the entry's home.
    assert "--offline" in osv.CHECK_REFUSED and "--offline-vulnerabilities" in osv.CHECK_REFUSED
    assert "--local-db-path" in osv.REFUSED and hasattr(osv, "offline_db")
    assert any("osv.dev's data at the time of the run" in r for r in m.risk.reasons)


@pytest.mark.skipif(not _ready("osv-scanner"),
                    reason="OSV-Scanner is not installed here, or no sandbox")
def test_osv_scanner_asks_osv_dev_through_its_allow_list_whatever_the_repository_says(
        tmp_path):
    from harness.entries import way_out

    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _stand_in_certs("api.osv.dev")
    (certs / "ca.pem").write_bytes(ca)
    (certs / "leaf.pem").write_bytes(leaf)
    (certs / "leaf.key").write_bytes(key)
    stand_in = _OsvStandIn(certs / "leaf.pem", certs / "leaf.key")

    # Only api.osv.dev is answered (by the stand-in); every other host the gate would
    # admit is unreachable here, and a target off the allow-list is refused by the gate.
    def resolve(host: str, port: int):
        if host != "api.osv.dev":
            raise OSError(f"{host} is not reachable in this test")
        return ("127.0.0.1", stand_in.port)

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "Cargo.lock").write_text(CARGO_LOCK, encoding="utf-8")
    (ws / "osv-scanner.toml").write_text(REPO_IGNORES, encoding="utf-8")
    before = _tree(ws)
    try:
        outcome, out, gate = scan(
            "osv-scanner", ws, tmp_path,
            make_gate=lambda ptmp: way_out.HostsGate(_osv_hosts(), parent=ptmp,
                                                     resolve=resolve),
            # Go's documented trust variable: the stand-in's CA instead of the system's.
            env={"SSL_CERT_FILE": str(certs / "ca.pem")}, ro=(certs / "ca.pem",),
            as_check=True)
    finally:
        stand_in.close()
    assert outcome.status == "completed", outcome
    assert {"package": {"name": "smallvec", "ecosystem": "crates.io"},
            "version": "1.6.0"} in [{"package": {k: q["package"].get(k)
                                                 for k in ("name", "ecosystem")},
                                     "version": q.get("version")} for q in stand_in.queries]
    assert "/v1/querybatch" in stand_in.paths
    text = (out / scanner.FINDINGS).read_text(encoding="utf-8")
    assert "RUSTSEC-2021-0003" in text and "smallvec" in text
    assert _results(out) and "known vulnerabilities" in outcome.detail
    # Everything it reached was on its allow-list, on 443.
    assert gate.reached() and set(gate.reached()) <= {f"{h}:443" for h in _osv_hosts()}
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("osv-scanner"),
                    reason="OSV-Scanner is not installed here, or no sandbox")
def test_osv_scanner_fails_plainly_when_osv_dev_cannot_be_reached(tmp_path):
    from harness.entries import way_out

    def unreachable(host: str, port: int):
        raise OSError(f"{host} is not reachable in this test")

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "Cargo.lock").write_text(CARGO_LOCK, encoding="utf-8")
    outcome, _out, gate = scan(
        "osv-scanner", ws, tmp_path,
        make_gate=lambda ptmp: way_out.HostsGate(_osv_hosts(), parent=ptmp,
                                                 resolve=unreachable))
    # No findings are made up: the scan fails, saying why.
    assert outcome.status == "failed", outcome
    assert "osv.dev" in outcome.detail
    assert "api.osv.dev:443" in gate.refused()


# The real osv.dev, through the same gate (only with HASKAP_LIVE_PROVIDER_TESTS=1: the test
# session refuses every connection off this computer otherwise).
@pytest.mark.skipif(os.environ.get("HASKAP_LIVE_PROVIDER_TESTS") != "1",
                    reason="reaches the real osv.dev (HASKAP_LIVE_PROVIDER_TESTS=1)")
@pytest.mark.skipif(not _ready("osv-scanner"),
                    reason="OSV-Scanner is not installed here, or no sandbox")
def test_osv_scanner_live_finds_current_vulnerabilities_through_exactly_its_hosts(tmp_path):
    from harness.entries import way_out

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "requirements.txt").write_text("jinja2==2.4.1\n", encoding="utf-8")
    (ws / "Cargo.lock").write_text(CARGO_LOCK, encoding="utf-8")
    (ws / "osv-scanner.toml").write_text(REPO_IGNORES, encoding="utf-8")
    # Its JSON report too, from a second run of the same scan.
    (tmp_path / "task.md").write_text("formats: json\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out, gate = scan(
        "osv-scanner", ws, tmp_path, inputs={"task": tmp_path / "task.md"},
        make_gate=lambda ptmp: way_out.HostsGate(_osv_hosts(), parent=ptmp), as_check=True)
    assert outcome.status == "completed", outcome
    text = (out / scanner.FINDINGS).read_text(encoding="utf-8")
    assert "RUSTSEC-2021-0003" in text or "GHSA-43w2-9j62-hq99" in text
    assert "smallvec" in text and "jinja2" in text.lower()
    report = (out / "reports" / "osv-scanner.json").read_text(encoding="utf-8")
    assert "smallvec" in report and "jinja2" in report.lower()
    assert gate.refused() == [] and "api.osv.dev:443" in gate.reached()
    assert _tree(ws) == before


@pytest.mark.skipif(not _ready("osv-scanner"),
                    reason="OSV-Scanner is not installed here, or no sandbox")
def test_osv_scanner_on_a_repository_without_dependencies_completes(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "main.py").write_text("print('hello')\n", encoding="utf-8")
    outcome, out, _gate = scan("osv-scanner", ws, tmp_path)
    assert outcome.status == "completed", outcome
    assert _results(out) == []


# Its formats: line: each of its other reports is its own run of the same scan (it writes one
# format a run), the findings' first, through shim/haskap_osv_reports.py.
def test_osv_scanner_writes_the_reports_the_task_asks_for_beside_its_findings(tmp_path):
    from adapters.osv_scanner_adapter import runner as osv

    e = registry.entries()["osv-scanner"]
    inst = tmp_path / "install"
    prog = install.program(e, inst)
    prog.parent.mkdir(parents=True)
    prog.write_text("#!/bin/sh\n", encoding="utf-8")
    (tmp_path / "task.md").write_text("formats: html, cyclonedx-1-5, sarif\n", encoding="utf-8")
    (tmp_path / "ws").mkdir()
    for point in ("scan", "image"):
        inputs = {"task": tmp_path / "task.md"}
        if point == "image":
            (tmp_path / "lib").mkdir(exist_ok=True)
            (tmp_path / "lib" / "app.tar").write_bytes(b"")
            inputs["library"] = tmp_path / "lib"
        ctx = RunContext(entry=e, entry_point=next(p for p in e.manifest.entry_points
                                                   if p.id == point),
                         install_dir=inst, workspace=tmp_path / "ws", outputs_dir=tmp_path / "out",
                         scratch=tmp_path / "scratch", inputs=inputs, connection="api_key",
                         model="", proxy_port=broker.PROXY_PORT, proxy_token="")
        plan = osv.RUNNER.prepare(ctx)
        argv = list(said.command(plan.argv))
        assert argv[:3] == [osv.PYTHON, "-I", str(osv.SHIM)] and osv.SHIM in plan.ro
        each = [argv[i + 1] for i, a in enumerate(argv) if a == "--each"]
        assert each == [f"sarif={ctx.outputs_dir / scanner.FINDINGS}",
                        f"html={ctx.outputs_dir / 'reports' / 'osv-scanner.html'}",
                        f"cyclonedx-1-5={ctx.outputs_dir / 'reports' / 'osv-scanner.cdx-1.5.json'}"]
        command = argv[argv.index("--") + 1:]
        assert command[command.index("--format") + 1] == "{format}"
        assert command[command.index("--output-file") + 1] == "{out}"
        assert command[-1] == (str(tmp_path / "lib" / "app.tar") if point == "image" else ".")
    (tmp_path / "task.md").write_text("formats: pdf\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no report pdf"):
        osv.RUNNER.prepare(ctx)


@pytest.mark.skipif(not _ready("osv-scanner"),
                    reason="OSV-Scanner is not installed here, or no sandbox")
def test_osv_scanner_makes_its_other_reports_from_the_same_answers(tmp_path):
    from harness.entries import way_out

    certs = tmp_path / "certs"
    certs.mkdir()
    ca, leaf, key = _stand_in_certs("api.osv.dev")
    (certs / "ca.pem").write_bytes(ca)
    (certs / "leaf.pem").write_bytes(leaf)
    (certs / "leaf.key").write_bytes(key)
    stand_in = _OsvStandIn(certs / "leaf.pem", certs / "leaf.key")

    def resolve(host: str, port: int):
        if host != "api.osv.dev":
            raise OSError(f"{host} is not reachable in this test")
        return ("127.0.0.1", stand_in.port)

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "Cargo.lock").write_text(CARGO_LOCK, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("formats: json, html, markdown, cyclonedx-1-5, spdx-2-3\n", encoding="utf-8")
    try:
        outcome, out, _gate = scan(
            "osv-scanner", ws, tmp_path, inputs={"task": task},
            make_gate=lambda ptmp: way_out.HostsGate(_osv_hosts(), parent=ptmp,
                                                     resolve=resolve),
            env={"SSL_CERT_FILE": str(certs / "ca.pem")}, ro=(certs / "ca.pem",))
    finally:
        stand_in.close()
    assert outcome.status == "completed", outcome
    assert "RUSTSEC-2021-0003" in (out / scanner.FINDINGS).read_text(encoding="utf-8")
    reports = out / "reports"
    report = json.loads((reports / "osv-scanner.json").read_text(encoding="utf-8"))
    assert "RUSTSEC-2021-0003" in json.dumps(report["results"])
    assert "RUSTSEC-2021-0003" in (reports / "osv-scanner.html").read_text(encoding="utf-8")
    assert "RUSTSEC-2021-0003" in (reports / "osv-scanner.md").read_text(encoding="utf-8")
    cdx = json.loads((reports / "osv-scanner.cdx-1.5.json").read_text(encoding="utf-8"))
    assert cdx["bomFormat"] == "CycloneDX" and cdx["specVersion"] == "1.5"
    assert "smallvec" in {c["name"] for c in cdx["components"]}
    assert json.loads((reports / "osv-scanner.spdx.json").read_text(encoding="utf-8"))["spdxVersion"]


# ------------------------------------------------------------------ lychee

# (Its jail reads the public web, network web: public, which this computer's sandbox may refuse:
# on Windows, harness.entries.needs.WINDOWS_NETWORK.)
@pytest.mark.skipif(not _ready("lychee") or bool(_entry("lychee") and needs.network_problem(
    _entry("lychee").manifest)), reason="lychee is not installed here, no sandbox, or this "
                                        "computer's sandbox refuses the public web")
def test_lychee_finds_the_broken_links_offline_whatever_the_repository_says(tmp_path):
    ws = tmp_path / "ws"
    (ws / "docs").mkdir(parents=True)
    (ws / "docs" / "guide.md").write_text("# Guide\n\n## Install\n", encoding="utf-8")
    (ws / "README.md").write_text(
        "# Project\n\n[guide](docs/guide.md)\n[install](docs/guide.md#install)\n"
        "[gone](docs/missing.md)\n[no heading](docs/guide.md#nowhere)\n"
        "[web](https://example.com/never-fetched)\n", encoding="utf-8")
    # The repository's own configuration and ignore file try to exclude every link.
    (ws / "lychee.toml").write_text('exclude = [".*"]\nexclude_path = [".*"]\n', encoding="utf-8")
    (ws / ".lycheeignore").write_text(".*\n", encoding="utf-8")
    before = _tree(ws)
    outcome, out, _gate = scan("lychee", ws, tmp_path, as_check=True)
    assert outcome.status == "completed", outcome
    data = json.loads((out / "links.json").read_text(encoding="utf-8"))
    broken = sorted(e["url"].rsplit("/", 1)[-1] for errs in data["error_map"].values()
                    for e in errs)
    assert broken == ["guide.md#nowhere", "missing.md"], data["error_map"]
    assert "2 broken" in outcome.detail
    from harness.checks import findings

    found, total = findings.read(out / scanner.FINDINGS)
    assert total == 2 and {f["level"] for f in found} == {"error"}
    assert all(f["where"].startswith("README.md") for f in found), found
    assert _tree(ws) == before


def test_the_scanners_environment_holds_nothing_of_the_persons(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-pass")
    for entry_id in SCANNERS:
        e = _entry(entry_id)
        if e is None:
            continue
        ctx = RunContext(entry=e, entry_point=e.manifest.entry_points[0],
                         install_dir=tmp_path, workspace=tmp_path, outputs_dir=tmp_path,
                         scratch=tmp_path / "s", inputs={}, connection="api_key", model="",
                         proxy_port=broker.PROXY_PORT, proxy_token="hx-" + "a" * 32)
        env = scanner.env(ctx)
        assert set(env) <= {"HOME", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TMPDIR", "LANG",
                            "NO_COLOR", "PATH"}
        assert str(tmp_path / "s") in env["HOME"] and "hx-" not in json.dumps(env)
        assert os.environ["OPENAI_API_KEY"] not in json.dumps(env)


# The person's Library files are scanned too, in a run of gitleaks' own (one target a run), and
# both runs' findings are in its one SARIF log.
@pytest.mark.skipif(not _ready("gitleaks"), reason="gitleaks is not installed here, or no sandbox")
def test_gitleaks_scans_the_library_files_too_in_one_log(tmp_path):
    import json

    ws = tmp_path / "ws"
    secrets = _secrets_repo(ws)
    library = tmp_path / "library"
    library.mkdir()
    lib_secret = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"
    (library / "notes.env").write_text(f"GITHUB_TOKEN={lib_secret}\n", encoding="utf-8")
    outcome, out, _gate = scan("gitleaks", ws, tmp_path, inputs={"library": library},
                               as_check=True)
    assert outcome.status == "completed", outcome
    log = json.loads((out / scanner.FINDINGS).read_text(encoding="utf-8"))
    assert len(log["runs"]) == 2
    uris = {loc["physicalLocation"]["artifactLocation"]["uri"]
            for run in log["runs"] for r in run["results"] for loc in r["locations"]}
    assert any(u.endswith("notes.env") for u in uris), uris
    assert any(u.endswith("settings.py") for u in uris), uris
    text = (out / scanner.FINDINGS).read_text(encoding="utf-8")
    assert lib_secret not in text and not any(s in text for s in secrets.values())
    assert not list(out.glob("*.sarif.json.*"))


# Its other reports, as the task's formats: line asks, in reports/ (each its own run of the same
# scan, every one redacted); the findings stay the one SARIF log; its own HTML templates and a
# template of the person's own (template:); on the working copy and the Library both, and on
# its history.
@pytest.mark.skipif(not _ready("gitleaks"), reason="gitleaks is not installed here, or no sandbox")
def test_gitleaks_writes_the_reports_the_task_asks_for_beside_its_findings(tmp_path):
    import csv
    import subprocess
    import xml.etree.ElementTree as ET

    ws = tmp_path / "ws"
    secrets = _secrets_repo(ws)
    (ws / "leaks.txt.tmpl").write_text(
        "{{ range . }}{{ .RuleID }} {{ .File }}:{{ .StartLine }} {{ .Secret }}\n{{ end }}", encoding="utf-8")
    library = tmp_path / "library"
    library.mkdir()
    lib_secret = "ghp_" + "Z9y8X7w6V5u4T3s2R1q0P9o8N7m6L5k4J3i2"
    (library / "notes.env").write_text(f"GITHUB_TOKEN={lib_secret}\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("formats: sarif, json, csv, junit, basic, w98\ntemplate: leaks.txt.tmpl\n", encoding="utf-8")
    outcome, out, _gate = scan("gitleaks", ws, tmp_path,
                               inputs={"task": task, "library": library}, as_check=True)
    assert outcome.status == "completed", outcome
    assert {_where(r) for r in _results(out)} >= {("settings.py", 2), ("deploy.sh", 2)}
    names = sorted(p.name for p in (out / "reports").iterdir())
    assert names == sorted([f"gitleaks{tag}.{ext}" for tag in ("", "-library") for ext in (
        "json", "csv", "junit.xml", "basic.html", "w98.html")] + [
        "gitleaks-library-template.txt", "gitleaks-template.txt"]), names
    rep = out / "reports"
    assert {(f["File"].rsplit("/", 1)[-1], f["StartLine"]) for f in json.loads(
        (rep / "gitleaks.json").read_text(encoding="utf-8"))} == {("settings.py", 2), ("deploy.sh", 2)}
    rows = list(csv.DictReader((rep / "gitleaks.csv").open()))
    assert {r["RuleID"] for r in rows} == {"github-pat"}
    assert ET.parse(rep / "gitleaks.junit.xml").getroot().tag == "testsuites"
    assert "<html" in (rep / "gitleaks.basic.html").read_text(encoding="utf-8")
    assert "notes.env" in (rep / "gitleaks-library.json").read_text(encoding="utf-8")
    assert (rep / "gitleaks-template.txt").read_text(encoding="utf-8").count("github-pat ") == 2
    every = "".join(p.read_text(encoding="utf-8") for p in rep.iterdir()) + (out / scanner.FINDINGS).read_text(encoding="utf-8")
    assert lib_secret not in every and not any(s in every for s in secrets.values())
    # Its history, with a report.
    git = ["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t",
           "-c", "commit.gpgsign=false"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "one"], check=True)
    task.write_text("formats: json\n", encoding="utf-8")
    shutil.rmtree(out)
    outcome, out, _gate = scan("gitleaks", ws, tmp_path, point_id="history",
                               inputs={"task": task}, as_check=True)
    assert outcome.status == "completed", outcome
    assert [p.name for p in (out / "reports").iterdir()] == ["gitleaks.json"]
    assert all(f.get("Commit") for f in json.loads((out / "reports" / "gitleaks.json").read_text(encoding="utf-8")))


def test_gitleaks_refuses_a_report_it_does_not_write_or_a_template_outside_the_working_copy(
        tmp_path):
    from adapters.gitleaks_adapter import runner
    from tests.entries.test_sbom_config_doc_entries import _ctx

    for task, why in (("formats: pdf\n", "writes no report pdf"),
                      ("formats: template\n", "template: line"),
                      ("template: ../outside.tmpl\n", "not a file of the working copy")):
        with pytest.raises(ValueError, match=why):
            runner.RUNNER.prepare(_ctx("gitleaks", tmp_path, task=task))


# Its other reports, as the task's formats: line asks, in reports/, each written by the same
# scan beside its SARIF findings.
@pytest.mark.skipif(not _ready("opengrep"), reason="opengrep is not installed here, or no sandbox")
def test_opengrep_writes_the_reports_the_task_asks_for_beside_its_findings(tmp_path):
    import xml.etree.ElementTree as ET

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text(PY, encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("formats: sarif, json, text, gitlab-sast, gitlab-secrets, junit-xml, emacs, "
                    "vim\n", encoding="utf-8")
    outcome, out, _gate = scan("opengrep", ws, tmp_path, inputs={"task": task}, as_check=True)
    assert outcome.status == "completed", outcome
    assert len(_results(out)) == 10
    rep = out / "reports"
    assert sorted(p.name for p in rep.iterdir()) == sorted(
        f"opengrep.{ext}" for ext in ("json", "txt", "gitlab-sast.json", "gitlab-secrets.json",
                                      "junit.xml", "emacs.txt", "vim.txt"))
    assert len(json.loads((rep / "opengrep.json").read_text(encoding="utf-8"))["results"]) == 10
    assert len(json.loads((rep / "opengrep.gitlab-sast.json").read_text(encoding="utf-8"))[
        "vulnerabilities"]) == 10
    assert "vulnerabilities" in json.loads((rep / "opengrep.gitlab-secrets.json").read_text(encoding="utf-8"))
    assert ET.parse(rep / "opengrep.junit.xml").getroot().tag == "testsuites"
    assert "python-os-system" in (rep / "opengrep.txt").read_text(encoding="utf-8")
    assert "app.py:8:" in (rep / "opengrep.emacs.txt").read_text(encoding="utf-8")
    assert "app.py:8:" in (rep / "opengrep.vim.txt").read_text(encoding="utf-8")
    task.write_text("formats: html\n", encoding="utf-8")
    with pytest.raises(ValueError, match="writes no report html"):
        scan("opengrep", ws, tmp_path, inputs={"task": task})
