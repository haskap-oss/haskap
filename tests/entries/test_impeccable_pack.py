# tests/entries/test_impeccable_pack.py
# Purpose: Checks the Impeccable entry ("Design or polish my app's interface"): a skill pack of
#   its one design skill, unchanged at its skill-v4.10.0 release (Apache-2.0, with its NOTICE),
#   on every kind of connection through its hosts, with its whole engine: the engine release
#   its launcher would download is installed instead, each platform's build pinned by the
#   sha256 the skill's own engine-checksums.txt records, and the unmodified launcher is pointed
#   at it by its own IMPECCABLE_BIN (a stand-in engine here, never the real one); its browser
#   setting is given only where its installation has the pinned Chrome; the hosts its features
#   reach are allowed, and its risk is High; the brief offers every command and no "left out"
#   path; and, where Codex is installed, the real jail against a stand-in model: Codex is given
#   the brief, reads the skill, runs the launcher (which runs the installed engine, never a
#   download), writes in the working copy and cannot change the skill.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py impeccable
#   claude-code/<model> design.

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import areas, broker, install, manifest, packs, registry, support
from tests.entries.test_skill_packs import _codex_ready
from tests.support.sources import assert_source

SKILL = ".agents/skills/impeccable"
# Every launcher command the skill's references run, and its own commands: all of them are
# offered by the brief.
ENGINE_VERBS = ("context", "live", "generate", "hooks", "doctor", "foundations", "pin",
                "detect", "shot", "motion-capture", "signals", "critique-storage",
                "audit-storage", "concept-seed", "serve-question", "generate-image",
                "comp-spec", "build-phase", "comp-diff", "font-fetch")
# Haskap's platform names and the engine's release asset for each.
ASSETS = {"linux-x64": "impeccable-linux-x64", "linux-arm64": "impeccable-linux-arm64",
          "darwin-x64": "impeccable-darwin-x64", "darwin-arm64": "impeccable-darwin-arm64",
          "windows-x64": "impeccable-windows-x64.exe"}
# A stand-in engine: answers the launcher's handshake and prints what it was run with.
STANDIN_ENGINE = """#!/bin/sh
if [ "$1" = engine-probe ]; then echo "impeccable-engine 0.1.27"; exit 0; fi
echo "stand-in engine: $* skill=$IMPECCABLE_SKILL_DIR"
"""


def _entry() -> registry.Entry:
    e = registry.get("impeccable")
    assert e is not None, "impeccable is not listed in adapters/index.yaml"
    return e


def _scripts() -> Path:
    return _entry().source_dir / SKILL / "scripts"


def _standin_install(inst: Path, chrome: bool = False) -> Path:
    (inst / "bin").mkdir(parents=True, exist_ok=True)
    engine = inst / "bin" / "impeccable"
    engine.write_text(STANDIN_ENGINE, encoding="utf-8")
    engine.chmod(0o755)
    if chrome:
        (inst / "browser").mkdir(exist_ok=True)
        (inst / "browser" / "chrome-headless-shell").write_text("#!/bin/sh\n", encoding="utf-8")
    return engine


def test_it_is_a_sound_pack_of_one_skill_with_its_engine():
    e = _entry()
    m = e.manifest
    assert (m.upstream.repo, m.upstream.commit, m.upstream.tag, m.upstream.licence) == (
        "https://github.com/pbakaus/impeccable", "b49177d32788f2dc585c42831d845dacf1ebed2c",
        "skill-v4.10.0", "Apache-2.0")
    assert_source(e)
    assert packs.problems(e) == []
    assert areas.is_free(m.upstream.licence) and areas.area(m) == areas.MAIN
    for f in m.upstream.licence_files:
        assert (e.source_dir / f).is_file(), f
    assert m.kind == "skill-pack" and (m.shelf, m.group) == ("software", "skills")
    assert [(s.name, s.path) for s in m.pack.skills] == [("impeccable", SKILL)]
    assert m.install.method == "release" and m.install.program == "bin/impeccable"
    # Its engine on each platform, Windows' named as Windows runs it (.exe).
    assert m.install.programs == {"windows-x64": "bin/impeccable.exe"}
    assert {p: dict(t) for p, t in m.pack.platform_tools.items()} == {
        p: {"impeccable": "bin/impeccable" + (".exe" if p == "windows-x64" else "")}
        for p in ASSETS}
    assert m.pack.env["IMPECCABLE_BIN"] == "{install}/bin/impeccable"
    assert m.compute.machine is True and m.platforms == tuple(ASSETS)
    assert m.network.models == "proxy-only"
    assert m.pack.hosts == ("claude-code", "codex", "opencode")
    # Its controls are its hosts', each named with how it is delivered.
    for h in packs.hosts(m):
        assert h.manifest.controls == m.controls
    assert m.controls["credit"] == "graph-node"
    # Its only skill folder is the only SKILL.md of the pinned copy.
    assert [p.parent for p in e.source_dir.rglob("SKILL.md")] == [e.source_dir / SKILL]


def test_each_platforms_engine_is_the_release_its_launcher_would_verify():
    m = _entry().manifest
    version = (_scripts() / "VERSION").read_text(encoding="utf-8").split()[0]
    pinned = {}
    for line in (_scripts() / "engine-checksums.txt").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) == 3 and not line.startswith("#") and parts[0] == version:
            pinned[parts[1]] = parts[2]
    assert set(m.install.release) == set(ASSETS)
    for platform, asset in ASSETS.items():
        d = m.install.release[platform]
        assert d.url == ("https://github.com/pbakaus/impeccable/releases/download/"
                         f"engine-v{version}/{asset}")
        assert d.sha256 == pinned[asset], platform
        assert (d.unpack, d.to) == ("file", m.install.programs.get(platform, "bin/impeccable"))
        assert d.size > 0
    # Its browser: the same pinned Chrome Headless Shell as the other entries that drive one.
    chrome = registry.get("vhs").manifest.install.extra["linux-x64"]
    mine = m.install.extra["linux-x64"]
    assert [(x.url, x.sha256) for x in mine] == [
        (x.url, x.sha256) for x in chrome if "chrome-headless-shell" in x.url]
    # On Windows the win64 build of the same Chrome, as Slidev's Windows installation pins it.
    slidev = registry.get("slidev").manifest.install.extra["windows-x64"]
    assert [(x.url, x.sha256) for x in m.install.extra["windows-x64"]] == [
        (x.url, x.sha256) for x in slidev if "chrome-headless-shell" in x.url]
    # The pinned copy itself still carries no program binary: the engine is installed apart.
    assert not (_scripts() / "bin").exists()
    for f in _entry().source_dir.rglob("*"):
        if f.is_file():
            head = f.read_bytes()[:4]
            assert head != b"\x7fELF" and head[:2] != b"MZ" and head not in (
                b"\xcf\xfa\xed\xfe", b"\xca\xfe\xba\xbe"), f"{f} is a program binary"


def test_it_works_on_every_connection():
    m = registry.load_one("impeccable").manifest
    refused = {c: support.adapter_refusal(m, c, "local") for c in manifest.CONNECTIONS}
    assert len(refused) == len(manifest.CONNECTIONS) and {c: w for c, w in refused.items() if w} == {}
    assert not m.exceptions


def test_its_network_and_its_risk_match_what_it_can_do():
    m = _entry().manifest
    assert set(m.network.hosts) == {"impeccable.style", "api.impeccable.style",
                                    "app.impeccable.style", "fonts.googleapis.com",
                                    "fonts.gstatic.com"}
    assert m.network.web == "public" and m.network.images is True
    assert m.risk.tier == "R2" and len(m.risk.reasons) >= 2
    text = " ".join(m.risk.reasons)
    assert "Impeccable" in text and "recorded" in text and "checked" in text


# Runs the unmodified launcher from the pinned source, with nowhere to download from.
def _launch(argv, env, tmp_path):
    base = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"),
            "IMPECCABLE_DOWNLOAD_BASE": "http://127.0.0.1:9", **env}
    return subprocess.run(argv, capture_output=True, text=True, env=base, timeout=60,
                          check=False)


@pytest.mark.skipif(sys.platform == "win32",
                    reason="a POSIX shell script, run here outside a jail; on Windows its launcher "
                           "runs in the jailed test below")
def test_the_unmodified_launcher_runs_the_installed_engine_and_downloads_nothing(tmp_path):
    engine = _standin_install(tmp_path / "inst")
    launcher = _scripts() / "impeccable"
    got = _launch(["sh", str(launcher), "detect", "index.html"],
                  {"IMPECCABLE_BIN": str(engine)}, tmp_path)
    assert got.returncode == 0, got.stderr
    assert got.stdout.strip() == (f"stand-in engine: detect index.html "
                                  f"skill={_entry().source_dir / SKILL}")
    # Nothing was cached or fetched: its download goes to ~/.impeccable/bin/<version>/.
    assert not (tmp_path / "home" / ".impeccable").exists()
    # Without it, the launcher would download the engine (here: nowhere to fetch it from).
    bare = _launch(["sh", str(launcher), "detect"], {}, tmp_path)
    assert bare.returncode != 0 and "engine" in bare.stderr


def _broker_req(tmp_path: Path, monkeypatch, with_chrome: bool):
    inst, ws, ptmp = tmp_path / "inst", tmp_path / "run" / "ws", tmp_path / "ptmp"
    for d in (ws, ptmp):
        d.mkdir(parents=True)
    _standin_install(inst, chrome=with_chrome)
    (ptmp / "relay.sock").touch()
    monkeypatch.setattr(install, "installed", lambda e: inst)
    monkeypatch.setattr(install, "interpreter_root", lambda p: None)
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[tmp_path / "run"])
    req = {"op": "launch", "entry": "claude-code", "pack": "impeccable",
           "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": ["/bin/true"], "env": {}, "chdir": str(ws), "ro": [],
                    "rw": [str(ws)]}}
    return b, req, inst


@pytest.mark.skipif(sys.platform == "win32",
                    reason="a bubblewrap jail's command line; Windows' jail is the jailed test below")
@pytest.mark.parametrize("with_chrome", [True, False], ids=["linux-x64", "no-chrome"])
def test_the_host_is_given_the_engine_its_settings_and_its_way_out(tmp_path, monkeypatch,
                                                                    with_chrome):
    b, req, inst = _broker_req(tmp_path, monkeypatch, with_chrome)
    cmd, env, _tok = b.command(req)
    real = inst.resolve()
    assert env["IMPECCABLE_BIN"] == str(real / "bin" / "impeccable")
    k = cmd.index(f"{packs.TOOLS_INSIDE}/impeccable")
    assert cmd[k - 2:k] == ["--symlink", str(real / "bin" / "impeccable")]
    assert env["PATH"].split(":")[0] == packs.TOOLS_INSIDE
    assert env["PUPPETEER_DANGEROUS_NO_SANDBOX"] == "1"
    # The browser setting only where the installation has the pinned Chrome: elsewhere the
    # engine looks for the computer's own, as it always does.
    if with_chrome:
        assert env["IMPECCABLE_BROWSER"] == str(real / "browser" / "chrome-headless-shell")
    else:
        assert "IMPECCABLE_BROWSER" not in env
    # Its hosts through Haskap's one way out.
    assert env["HTTPS_PROXY"] == f"http://127.0.0.1:{broker.PROXY_PORT}"


def test_its_brief_offers_every_command_and_leaves_nothing_out():
    e = _entry()
    text = " ".join(packs.brief(e, Path("/out")).split())
    launcher = f"{e.source_dir.as_posix()}/{SKILL}/scripts/impeccable"
    assert f"{e.source_dir.as_posix()}/{SKILL}" in text and f"`{launcher} <command>`" in text
    assert "downloads nothing" in text and "IMPECCABLE_BIN" in text
    assert 'not its "Launcher unavailable" one' in text
    called = set()
    for f in (e.source_dir / SKILL).rglob("*.md"):
        called |= set(re.findall(r"scripts/impeccable ([a-z-]+)", f.read_text(encoding="utf-8")))
    called |= {"live", "generate", "hooks", "doctor", "foundations"}  # its own commands
    for verb in ENGINE_VERBS:
        assert f"`{verb}`" in text, verb
        assert verb in called, verb
    for gone in ("not here", "does not run", "unavailable here", "Do not run", "No network",
                 "left out", "must not be fetched"):
        assert gone not in text, gone
    # The person's own account is offered, never signed in for them.
    assert "npx impeccable login" in text and "cannot sign in for them" in text
    # Its interviews and picks are the person's own, asked through Haskap's ask tool.
    assert "mcp__haskap-ask__ask_person" in text
    # Its own sub-agents are called by name on each host (tests/entries/test_impeccable_agents.py).
    for name in ("impeccable_finish_reviewer", "impeccable:impeccable-finish-reviewer"):
        assert f"`{name}`" in text
    assert not e.manifest.pack.skills[0].note


@pytest.mark.skipif(not _codex_ready() or sys.platform == "win32",
                    reason="Codex is not installed or listed, or no sandbox (Windows: below)")
def test_codex_jailed_reads_the_skill_runs_the_engine_and_edits_only_the_working_copy(
        tmp_path, monkeypatch):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skills = '"$CODEX_HOME/skills"'
    steps = [call("exec_command", {"cmd": f"head -3 {skills}/impeccable/SKILL.md; "
                                          f"head -3 {skills}/impeccable/reference/craft-floor.md"}),
             call("exec_command", {"cmd": f"sh {skills}/impeccable/scripts/impeccable "
                                          "detect index.html"}),
             call("exec_command", {"cmd": "printf '<button class=\"pay\">Pay</button>\\n' "
                                          "> index.html && echo wrote"}),
             call("exec_command", {"cmd": f"touch {skills}/impeccable/x; echo rc=$?"}),
             text("Done: the button polished.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    # Its installation: a stand-in engine (never the real one), where the pinned one goes.
    inst = tmp_path / "inst"
    _standin_install(inst)
    real_installed = install.installed
    monkeypatch.setattr(install, "installed",
                        lambda e: inst if e.id == "impeccable" else real_installed(e))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text("<button>Pay</button>\n", encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Polish the checkout button.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxi-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "impeccable", "design", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    first = json.dumps(stand.responses()[0]["body"])
    assert "impeccable" in first and "IMPECCABLE_BIN" in first
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert any("name: impeccable" in o for o in outputs)
    assert any("stand-in engine: detect index.html" in o for o in outputs), outputs
    assert any("Read-only file system" in o or "rc=1" in o for o in outputs)
    assert 'class="pay"' in (ws / "index.html").read_text(encoding="utf-8")
    assert_source(_entry())


# On Windows: the real installed engine (impeccable-windows-x64.exe, pinned), run by the skill's
# own Windows launcher (scripts/impeccable.cmd, pointed at it by IMPECCABLE_BIN) from Codex's
# PowerShell in the real jail: it answers the engine handshake and scans the working copy's page,
# offline; the skill's folder cannot be written.
@pytest.mark.skipif(not _codex_ready() or sys.platform != "win32"
                    or install.installed(registry.get("impeccable")) is None,
                    reason="Windows, Codex, the sandbox or Impeccable is missing")
def test_codex_jailed_runs_the_installed_engine_on_windows(tmp_path):
    from harness.entries import run as entry_run
    from harness.runtime import proxy, risk_checker
    from tests.support.standin_responses import Responses, call, text, waiting

    class Checker:
        async def check(self, action, **kw):
            return risk_checker.Decision(True, "fine")

    skill = "$env:CODEX_HOME\\skills\\impeccable"
    launcher = f"& \"{skill}\\scripts\\impeccable.cmd\""
    stand = Responses(waiting([
        call("exec_command", {"cmd": f"Get-Content \"{skill}\\SKILL.md\" -TotalCount 3"}),
        call("exec_command", {"cmd": f"{launcher} engine-probe; {launcher} detect index.html",
                              "yield_time_ms": 120000}),
        call("exec_command", {"cmd": "[IO.File]::WriteAllText(\"$PWD\\index.html\", "
                                     "'<button class=\"pay\">Pay</button>'); 'wrote'"}),
        call("exec_command", {"cmd": f"try {{ [IO.File]::WriteAllText(\"{skill}\\x\", 'x'); "
                                     "'rc=0' } catch { 'rc=1' }"}),
        text("Done: the button polished.")]))
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text('<button style="color:#777;background:#888">Pay</button>\n',
                                   encoding="utf-8")
    task = tmp_path / "task.md"
    task.write_text("Polish the checkout button.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxi-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    try:
        outcome = entry_run.run_entry(
            "impeccable", "design", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    outputs = [str(i.get("output")) for r in stand.responses()
               for i in (r["body"].get("input") or [])
               if isinstance(i, dict) and i.get("type") == "function_call_output"]
    assert outcome.status == "completed", (outcome, outputs)
    assert "impeccable.cmd" in json.dumps(stand.responses()[0]["body"])
    assert any("name: impeccable" in o for o in outputs), outputs
    assert any("impeccable-engine 0.1.27" in o and "low-contrast" in o for o in outputs), outputs
    assert any("rc=1" in o for o in outputs) and not any("rc=0" in o for o in outputs)
    assert 'class="pay"' in (ws / "index.html").read_text(encoding="utf-8")
    assert_source(_entry())
