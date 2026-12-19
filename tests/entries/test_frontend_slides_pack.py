# tests/entries/test_frontend_slides_pack.py
# Purpose: Checks Frontend Slides' PowerPoint conversion: its own hash-locked Python with
#   python-pptx is first on its host's PATH, its brief says so, and in its host's real jail
#   (offline) its own scripts/extract-pptx.py reads a PowerPoint file as its Phase 4 does.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from harness.entries import broker, install, packs, registry
from harness.runtime import winsock_unix

ID = "frontend-slides"
SCRIPT = "plugins/frontend-slides/skills/frontend-slides/scripts/extract-pptx.py"


def _entry() -> registry.Entry:
    e = registry.get(ID)
    assert e is not None
    return e


def test_its_conversion_runs_on_its_own_hash_locked_python(tmp_path):
    e = _entry()
    m = e.manifest
    assert (m.install.method, m.install.python, m.pack.python) == ("pip-venv", "3.12", "venv")
    lock = (e.adapter_dir / m.install.lockfile).read_text(encoding="utf-8")
    assert "\npython-pptx==" in lock and "--hash=sha256:" in lock
    assert m.sandbox.preview
    text = packs.brief(e, tmp_path / "out")
    assert "extract-pptx.py" in text and "python-pptx" in text


def _ready() -> bool:
    from tests.entries.test_run_entry import _bwrap_works

    return install.installed(_entry()) is not None and _bwrap_works()


# Returns: The POSIX shell a host runs a command line with: the jail's /bin/sh; on Windows the
#   pinned BusyBox's sh (harness.runtime.toolchains.busybox), copied into ``into`` (a folder
#   the jail may use: a host is given no other on Windows).
def _shell(into: Path) -> list[str]:
    if sys.platform != "win32":
        return ["/bin/sh", "-c"]
    import shutil

    from harness.runtime import toolchains

    busybox = toolchains.busybox()
    if busybox is None:
        pytest.skip("BusyBox, the shell of commands on Windows, is not installed")
    return [str(shutil.copy2(busybox, into / busybox.name)), "sh", "-c"]


@pytest.mark.skipif(not _ready(), reason="Frontend Slides is not installed, or no sandbox")
def test_jailed_its_extract_script_reads_a_deck(tmp_path):
    from harness.runtime.run_env import subprocess_env

    run, ptmp = tmp_path / "run", tmp_path / "ptmp"
    ws = run / "ws"
    ws.mkdir(parents=True)
    ptmp.mkdir()
    script = _entry().source_dir / SCRIPT
    make = ("from pptx import Presentation; p = Presentation(); "
            "s = p.slides.add_slide(p.slide_layouts[1]); s.shapes.title.text = 'Haskap'; "
            "p.save('in.pptx')")
    cmd_line = f"python -c \"{make}\" && python {script.as_posix()} in.pptx out && echo made"
    shell = _shell(run)
    relay = winsock_unix.unix_bind(str(ptmp / "relay.sock"))
    b = broker.Broker(ptmp / "b.sock", private_tmp=ptmp, writable=[run])
    req = {"entry": "claude-code", "pack": ID, "proxy_socket": "/tmp/relay.sock",
           "plan": {"argv": [*shell, cmd_line],
                    "env": {"HOME": str(ws), "TMPDIR": str(ws)},
                    "chdir": str(ws), "ro": [], "rw": [str(run)]}}
    cmd, env, tok = b.command(req)
    try:
        proc = subprocess.run(cmd, env={**subprocess_env(env, harness_tools=False), **tok},
                              capture_output=True, text=True, timeout=300, check=False)
    finally:
        relay.close()
    assert proc.returncode == 0 and "made" in proc.stdout, (proc.stdout, proc.stderr[-2000:])
    found = list(Path(ws / "out").rglob("*.json"))
    assert found and "Haskap" in json.dumps([f.read_text(encoding="utf-8") for f in found])
