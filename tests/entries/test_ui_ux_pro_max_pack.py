# tests/entries/test_ui_ux_pro_max_pack.py
# Purpose: Checks the UI/UX Pro Max entry ("Make my app look professional"): a skill pack (all
#   7 of its skills, unchanged at its v2.15.0 release, MIT) with its own pinned Node and a
#   hash-locked Python, its brief naming its search tool where this sandbox has it; its search
#   tool, Python's standard library only, answering from its own data with no network; where
#   it is installed, its Node and Python in the jail running its design-system token script;
#   and, where Codex is installed, the real jail against a stand-in model: Codex runs the
#   skill's search tool from the read-only source and edits the working copy.
# Used by: pytest (scripts/run_tests.py collects it). Live: scripts/live_entry.py
#   ui-ux-pro-max claude-code/<model> polish.

from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from harness.entries import broker, packs, registry
from tests.support import pack_jail
from tests.support.sources import assert_source


def _entry() -> registry.Entry:
    e = registry.get("ui-ux-pro-max")
    assert e is not None, "ui-ux-pro-max is not listed in adapters/index.yaml"
    return e


def _search() -> Path:
    return _entry().source_dir / ".claude/skills/ui-ux-pro-max/scripts/search.py"


def test_it_is_a_sound_pack_of_all_its_skills():
    e = _entry()
    m = e.manifest
    assert m.upstream.commit == "a38d04c3d5c298c851dbe5e6ee1965ee3de42cb5"
    assert m.upstream.licence == "MIT"
    assert_source(e)
    found = {p.parent.name for p in (e.source_dir / ".claude/skills").glob("*/SKILL.md")}
    assert packs.problems(e) == [] and {s.name for s in m.pack.skills} == found
    assert len(found) == 7 and m.compute.machine is True
    # Its own Node on every platform (the release Haskap pins), and its Python by hash.
    assert (m.install.method, m.pack.python) == ("pip-venv", "venv")
    assert set(m.install.extra) == {"linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64",
                                    "windows-x64"}
    assert all(d.url.startswith("https://nodejs.org/dist/v24.21.0/")
               for ds in m.install.extra.values() for d in ds)
    # On Windows node.exe, and npm's own npm-cli.js and npx-cli.js (a host runs each through a
    # program of its name; its PowerShell scripts are left out).
    assert not m.pack.tools and "windows-x64" in m.platforms
    assert all(set(m.pack.platform_tools[p]) == {"node", "npm", "npx"} for p in m.platforms)
    assert m.pack.platform_tools["windows-x64"]["npm"] == "node/node_modules/npm/bin/npm-cli.js"
    (win,) = m.install.extra["windows-x64"]
    assert "*/*.ps1" in win.skip
    # shadcn's CLI from the registry (its risk), and Gemini's pictures through the proxy.
    assert m.network.hosts == ("registry.npmjs.org", "ui.shadcn.com")
    assert m.pack.intercept == ("generativelanguage.googleapis.com",)
    assert [r.provider for r in m.pack.tool_routes] == ["gemini"] and m.risk.tier == "R2"
    text = packs.brief(e, Path("/out"))
    assert _search().as_posix() in text.replace("\\", "/") and "npm registry" in text


def test_its_search_tool_answers_from_its_own_data_offline(tmp_path):
    # Python's standard library only (-S: no site packages), no network needed; run as its
    # skill runs it (the script's folder on its path).
    proc = subprocess.run([sys.executable, "-S", "-B", str(_search()), "fintech dashboard",
                           "--domain", "color"], capture_output=True, text=True, timeout=60,
                          cwd=tmp_path, env={"PATH": "/usr/bin:/bin"}, check=False)
    assert proc.returncode == 0, proc.stderr[-1000:]
    assert "#" in proc.stdout and len(proc.stdout) > 200
    assert not list(_entry().source_dir.rglob("__pycache__"))


# Its Node (with npm) and Python, in the jail as any pack run's: design-system's own token
# script turns its starter tokens into CSS, and design's generation packages load; on Windows
# through PowerShell, the shell its hosts run commands in there.
def test_its_node_and_python_run_its_scripts_in_the_jail(tmp_path):
    from harness.entries import install

    e = _entry()
    if install.installed(e) is None or not pack_jail.jail_works():
        pytest.skip("UI/UX Pro Max is not installed here, or no sandbox")
    ds = (e.source_dir / ".claude/skills/design-system").as_posix()
    tokens = (f"node {ds}/scripts/generate-tokens.cjs "
              f"--config {ds}/templates/design-tokens-starter.json -o tokens.css")
    py = "python3 -c 'import google.genai, PIL; print(\"py-ok \\u2713\")'"
    proc, ws = pack_jail.run(
        tmp_path, "ui-ux-pro-max",
        f"node --version; npm --version; {tokens}; echo rc=$?; {py}",
        windows=f"node --version; npm --version; {tokens}; echo rc=$LASTEXITCODE; "
                'python3 -c "import google.genai, PIL; print(\'py-ok \\u2713\')"',
        host="codex", timeout=1800)
    out = proc.stdout
    # (Its Python writes UTF-8, as in a Linux jail: on Windows in UTF-8 mode.)
    assert "v24.21.0" in out and "rc=0" in out and "py-ok \u2713" in out, (
        out, proc.stderr[-2000:])
    assert "--" in (ws / "tokens.css").read_text(encoding="utf-8")


def _ready() -> bool:
    from harness.runtime import toolchains
    from tests.entries.test_run_entry import _bwrap_works

    return toolchains.codex() is not None and _bwrap_works()


@pytest.mark.skipif(not _ready(), reason="Codex or bubblewrap is missing")
def test_codex_runs_its_search_tool_in_the_jail(tmp_path):
    import shutil

    from harness.entries import run as entry_run
    from harness.runtime import proxy
    from tests.entries.test_codex_pack_mcp import Checker
    from tests.support.standin_responses import Responses, call, text

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "index.html").write_text("<button>Pay</button>\n", encoding="utf-8")
    cmd = (f"python3 {_search()} 'fintech checkout' --domain color > palette.txt; "
           "printf '<button class=\"primary\">Pay</button>\\n' > index.html; echo ok")
    if sys.platform == "win32":
        # Codex's shell there is Windows PowerShell.
        cmd = (f"python3 '{_search().as_posix()}' 'fintech checkout' --domain color "
               "| Set-Content -Encoding utf8 palette.txt; "
               "Set-Content -Encoding ascii index.html '<button class=\"primary\">Pay</button>'; "
               "echo ok")
    steps = [call("exec_command", {"cmd": cmd}), text("Done: a fintech palette applied.")]
    stand = Responses(lambda body, n: steps[min(n, len(steps) - 1)])
    task = tmp_path / "task.md"
    task.write_text("Make the checkout button look professional.\n", encoding="utf-8")
    ptmp = Path(tempfile.mkdtemp(prefix="hxu-", dir="/tmp"))
    b = broker.Broker(ptmp / broker.SOCKET_NAME, private_tmp=ptmp, writable=[tmp_path]).start()
    Checker.asked = []
    try:
        outcome = entry_run.run_entry(
            "ui-ux-pro-max", "polish", proxy_state=proxy.ProxyState({}, generations={}),
            proxy_port=stand.port, provider="openai", workspace=ws,
            outputs_dir=tmp_path / "out", scratch=tmp_path / "scratch",
            inputs={"task": task}, connection="api_key", model="openai/gpt-5.4",
            checker=Checker(), broker_path=str(ptmp / broker.SOCKET_NAME), tmp=ptmp)
    finally:
        b.stop()
        stand.close()
        shutil.rmtree(ptmp, ignore_errors=True)
    assert outcome.status == "completed", outcome
    assert "#" in (ws / "palette.txt").read_text(encoding="utf-8-sig")
    assert 'class="primary"' in (ws / "index.html").read_text(encoding="utf-8")
    assert any("search.py" in c for c in Checker.asked)
    assert_source(_entry())
