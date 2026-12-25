# tests/platform/macos/test_build_dmg.py
# Purpose: Checks `make dmg` (desktop/macos/build_dmg.sh): from a clean checkout it makes .venv with
#   the uv pinned for this Mac, installs the build's npm packages, builds with .venv's Python first,
#   and says where the .dmg is; what it cannot install it names before anything is downloaded; a
#   download that is not the pinned one is refused; and off a Mac it builds nothing.
# Used by: pytest (scripts/run_tests.py collects it), on Linux and macOS.
#
# The script runs for real in a small checkout of its own, with stand-ins for the Mac's commands
# (uname, node, npm, cargo, xcode-select, curl) and a stand-in uv: nothing is downloaded. The real
# build runs on GitHub's Mac (.github/workflows/desktop-build.yml).

from __future__ import annotations

import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
SCRIPT = ROOT / "desktop" / "macos" / "build_dmg.sh"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="make dmg is a Mac's, in bash")

# The stand-in uv: `venv` makes a .venv whose python says whether the logo renderer is in it, and
#   `pip install` puts it there, keeping the list it was given.
UV = """#!/bin/bash
echo "uv $*" >>"$LOG"
if [ "$1" = venv ]; then
  for last; do :; done
  mkdir -p "$last/bin"
  printf '#!/bin/bash\\n[ -f "$(dirname "$0")/../brand" ]\\n' >"$last/bin/python"
  cp "$last/bin/python" "$last/bin/python3"; chmod +x "$last/bin/python" "$last/bin/python3"
else
  for last; do :; done
  cp "$last" "$LOG.brand"; touch "$(dirname "$5")/../brand"
fi
"""


# Writes an executable shell script ``name`` in ``folder``.
def _command(folder: Path, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/bash\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


# A checkout with what the script reads, and a PATH of stand-ins: a clean Mac with Node, cargo and
#   the Command Line Tools.
@pytest.fixture
def mac(tmp_path):
    root, bin_, log = tmp_path / "checkout here", tmp_path / "bin", tmp_path / "log"
    (root / "desktop/macos").mkdir(parents=True)
    (root / "desktop/electron").mkdir()
    (root / "config").mkdir()
    bin_.mkdir()
    shutil.copy2(SCRIPT, root / "desktop/macos/build_dmg.sh")
    shutil.copy2(ROOT / "requirements.lock", root / "requirements.lock")
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        info = tarfile.TarInfo("uv-mac/uv")
        info.size, info.mode = len(UV), 0o755
        tar.addfile(info, io.BytesIO(UV.encode()))
    (tmp_path / "uv.tar.gz").write_bytes(data.getvalue())
    pin = {"url": "https://example.invalid/uv.tar.gz", "binary": "uv-mac/uv",
           "sha256": hashlib.sha256(data.getvalue()).hexdigest()}
    (root / "config/toolchains.yaml").write_text(yaml.safe_dump(
        {"uv": {"version": "1", "url": "https://example.invalid/linux", "sha256": "0" * 64,
                "binary": "linux/uv", "darwin-arm64": pin}}, sort_keys=False), encoding="utf-8")
    _command(bin_, "uname", '[ "$1" = -s ] && echo Darwin || echo arm64')
    _command(bin_, "node", '[ "$1" = --version ] && { echo v26.13.1; exit; }\n'
             'echo "node $* python3=$(command -v python3) sign=$CSC_IDENTITY_AUTO_DISCOVERY" >>"$LOG"\n'
             'mkdir -p dist; echo dmg >"dist/Haskap-1-mac-arm64.dmg"')
    _command(bin_, "npm", 'echo "npm $*" >>"$LOG"; mkdir node_modules')
    _command(bin_, "cargo", "true")
    _command(bin_, "xcode-select", "true")
    _command(bin_, "curl", f'echo "curl $*" >>"$LOG"\nwhile [ $# -gt 1 ]; do [ "$1" = -o ] && '
             f'cp "{tmp_path}/uv.tar.gz" "$2"; shift; done')

    # Runs the script with ``args``. Returns: the finished process; its log is ``run.log()``.
    def run(*args):
        env = {"PATH": f"{bin_}:/usr/bin:/bin", "HOME": str(tmp_path), "LOG": str(log),
               "TMPDIR": str(tmp_path)}
        return subprocess.run(["bash", str(root / "desktop/macos/build_dmg.sh"), *args], check=False,
                              env=env, capture_output=True, text=True, timeout=60)

    run.root, run.bin, run.tmp = root, bin_, tmp_path
    run.log = lambda: log.read_text(encoding="utf-8") if log.exists() else ""
    return run


# One command from a clean checkout: the pinned uv makes .venv with the locked logo renderer, npm ci
#   runs, and the build finds .venv's Python first and signs with no identity of the person's.
def test_a_clean_checkout_builds_in_one_command(mac):
    got = mac()
    assert got.returncode == 0, got.stderr
    log = mac.log()
    assert "https://example.invalid/uv.tar.gz" in log and "npm ci" in log
    assert "--python-preference only-managed" in log and "--require-hashes" in log
    build = next(line for line in log.splitlines() if line.startswith("node build.cjs macos"))
    assert f"python3={mac.root}/.venv/bin/python3 sign=false" in build
    lines = (mac.tmp / "log.brand").read_text(encoding="utf-8").splitlines()
    assert [x.split("==")[0] for x in lines if "==" in x] == ["resvg-py", "pillow"]
    assert all("--hash=sha256:" in x for x in lines if "==" not in x)
    assert f"Built {mac.root}/desktop/electron/dist/Haskap-1-mac-arm64.dmg" in got.stdout
    assert not list(mac.tmp.glob("haskap-dmg.*")), "its temporary folder stayed"


# A second build downloads and installs nothing.
def test_what_is_there_is_used_as_it_is(mac):
    assert mac().returncode == 0
    (mac.tmp / "log").unlink()
    assert mac().returncode == 0
    assert [line.split()[0] for line in mac.log().splitlines()] == ["node"]


# What only the person can install is named at once, before anything is downloaded.
def test_what_it_cannot_install_is_said_first(mac):
    if shutil.which("cargo", path="/usr/bin:/bin") or shutil.which("node", path="/usr/bin:/bin"):
        _command(mac.bin, "node", "echo v18.0.0")
    else:
        (mac.bin / "node").unlink()
        (mac.bin / "cargo").unlink()
    _command(mac.bin, "xcode-select", "exit 2")
    got = mac()
    assert got.returncode == 1 and "Node 22.18 or later" in got.stderr
    assert "xcode-select --install" in got.stderr and "Nothing was built." in got.stderr
    assert mac.log() == ""


# --no-install names what the script would install itself, and installs nothing.
def test_no_install_only_says_what_is_missing(mac):
    got = mac("--no-install")
    assert got.returncode == 1 and "npm ci" in got.stderr and ".venv" in got.stderr
    assert mac.log() == "" and not (mac.root / ".venv").exists()


# A uv that is not the pinned one is refused and never run.
def test_a_download_that_is_not_the_pinned_one_is_refused(mac):
    with (mac.tmp / "uv.tar.gz").open("ab") as f:
        f.write(b"x")
    got = mac()
    assert got.returncode == 1 and "is not the one config/toolchains.yaml pins" in got.stderr
    assert "uv venv" not in mac.log() and not (mac.root / ".venv").exists()


# A build that fails is said, never shown as built.
def test_a_build_that_fails_is_said(mac):
    _command(mac.bin, "node", '[ "$1" = --version ] && { echo v22.18.0; exit; }; exit 3')
    got = mac()
    assert got.returncode == 1 and "The build failed" in got.stderr and "Built" not in got.stdout


# Off a Mac it says where it works and does nothing.
def test_off_a_mac_it_builds_nothing(mac):
    _command(mac.bin, "uname", "echo Linux")
    got = mac()
    assert got.returncode == 1 and "on a Mac" in got.stderr and mac.log() == ""


# The script reads the same pinned uv for each Mac as Haskap itself does.
@pytest.mark.parametrize("machine,tag", [("arm64", "darwin-arm64"), ("x86_64", "darwin-x64")])
def test_the_real_pins_are_read(mac, machine, tag):
    from harness.runtime import toolchains

    shutil.copy2(ROOT / "config/toolchains.yaml", mac.root / "config/toolchains.yaml")
    _command(mac.bin, "uname", f'[ "$1" = -s ] && echo Darwin || echo {machine}')
    assert mac().returncode == 1            # (the stand-in uv is not the real pin's)
    want = toolchains.resolve(yaml.safe_load(
        (ROOT / "config/toolchains.yaml").read_text(encoding="utf-8"))["uv"], tag)
    assert want["url"] in mac.log()


# `make dmg` and the older name run the script; it is executable, so make can.
def test_make_dmg_runs_the_script():
    text = (ROOT / "Makefile").read_text(encoding="utf-8")
    assert "dmg dist-macos:\n\t@desktop/macos/build_dmg.sh\n" in text
    assert os.access(SCRIPT, os.X_OK)
