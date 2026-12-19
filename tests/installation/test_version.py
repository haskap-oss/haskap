# tests/installation/test_version.py
# Purpose: Checks that the product version is written once, as `[project] version`
#   in pyproject.toml (PEP 440), and shown in its display form everywhere.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The CLI, the UI, ./setup.sh and the client identity sent to providers show the
# display form (0.1.0a1 is shown as 0.1.0-alpha.1), and no other product file
# writes the version again.

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import harness
from harness.providers import wire
from harness.subscription import codex_runtime
from tests.support import owner_auth_world
from tests.support.product import VERSION, VERSION_LABEL

ROOT = Path(__file__).resolve().parents[2]
auth = owner_auth_world.auth


# Checks that harness.__version__ is pyproject's version, is PEP 440, and that its
# display label matches.
def test_the_version_is_pyproject_s_and_a_pep_440_one():
    assert harness.__version__ == VERSION
    assert re.fullmatch(r"\d+\.\d+\.\d+((a|b|rc)\d+)?", VERSION), VERSION
    assert harness.VERSION_LABEL == VERSION_LABEL


# Checks display_version for alpha, beta, rc, plain and post releases.
@pytest.mark.parametrize(("pep440", "shown"), [
    ("0.1.0a1", "0.1.0-alpha.1"), ("1.2.3b4", "1.2.3-beta.4"), ("2.0.0rc1", "2.0.0-rc.1"),
    ("1.0.0", "1.0.0"), ("1.0.0.post1", "1.0.0.post1")])
def test_the_display_form(pep440, shown):
    assert harness.display_version(pep440) == shown


# Checks that `harness.cli --version`, the provider User-Agent and the Codex client
# version all show the display label.
def test_the_cli_and_the_client_identity_show_it():
    out = subprocess.run([sys.executable, "-m", "harness.cli", "--version"], cwd=ROOT,
                         capture_output=True, text=True, timeout=60, check=True,
                         env={**os.environ, "OPENHANDS_SUPPRESS_BANNER": "1"})
    assert out.stdout.strip() == f"Haskap {VERSION_LABEL}"
    assert wire.user_agent() == f"Haskap/{VERSION_LABEL}"
    assert codex_runtime._haskap_version() == VERSION_LABEL


# Checks that `--version` prints only the version line, with an empty stderr, even
# without OPENHANDS_SUPPRESS_BANNER set (no OpenHands SDK banner).
def test_harness_version_prints_the_version_alone():
    env = {k: v for k, v in os.environ.items() if k != "OPENHANDS_SUPPRESS_BANNER"}
    out = subprocess.run([sys.executable, "-m", "harness.cli", "--version"], cwd=ROOT,
                         capture_output=True, text=True, timeout=60, check=True, env=env)
    assert out.stdout == f"Haskap {VERSION_LABEL}\n"
    assert out.stderr == ""


# Checks that /api/meta reports the display label to an enrolled owner session.
def test_the_ui_reports_it(auth):
    st, meta = auth.get("/api/meta", auth.enroll())
    assert st == 200 and meta["version"] == VERSION_LABEL


# Checks that setup.sh prints its version line first and exits 1 at the missing
# system packages without creating HOME.
# The PATH holds the usual commands but not curl or sudo, so setup stops before it
# downloads or installs anything.
def test_setup_sh_shows_it_before_it_changes_anything(tmp_path):
    root = tmp_path / "checkout"
    (root / "config").mkdir(parents=True)
    for name in ("setup.sh", "pyproject.toml", "config/toolchains.yaml"):
        shutil.copy(ROOT / name, root / name)
    # The usual commands but curl and sudo: setup stops at the system
    # packages, before it downloads or installs anything.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("bash", "uname", "id", "dirname", "cat", "cut", "sort", "head", "awk", "sed",
                 "python3", "printf", "env", "tr", "apt-get", "rm"):
        if shutil.which(name):
            (bin_dir / name).symlink_to(shutil.which(name))
    out = subprocess.run(["bash", str(root / "setup.sh")], cwd=tmp_path, stdin=subprocess.DEVNULL,
                         env={"PATH": str(bin_dir), "HOME": str(tmp_path / "home")},
                         capture_output=True, text=True, timeout=60, check=False)
    assert out.stdout.startswith(f"Haskap {VERSION_LABEL} setup in {root}"), out.stdout
    assert out.returncode == 1 and not (tmp_path / "home").exists()


# Checks that no Python file under harness/, setup.sh or the Makefile contains the
# version or its label as a quoted literal.
def test_no_other_file_writes_the_version_again():
    literal = re.compile(rf"""["']({re.escape(VERSION)}|{re.escape(VERSION_LABEL)})["']""")
    found = []
    for path in [*sorted((ROOT / "harness").rglob("*.py")), ROOT / "setup.sh", ROOT / "Makefile"]:
        for n, line in enumerate(path.read_text(errors="replace", encoding="utf-8").splitlines(), 1):
            if literal.search(line):
                found.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
    assert found == []
