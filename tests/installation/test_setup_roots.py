# tests/installation/test_setup_roots.py
# Purpose: Checks that ./setup.sh and Haskap resolve the same data root and
#   toolchains folder under every environment.
# Used by: pytest (scripts/run_tests.py collects it).
#
# ./setup.sh installs the pinned uv before Haskap's Python exists, so it works out
# the data root in bash (its haskap-roots block). That block must agree with
# harness.paths.data_dir() and harness.runtime.toolchains.install_root(), or a
# fresh installation puts uv where Haskap never looks. Each case runs the block and
# a Python child under the same environment and compares the paths. Nothing is
# created.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

# setup.sh's block, run by bash; setup.ps1 works out no root itself (Haskap's Python does), and
# Windows' bash is WSL's.
pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="setup.sh's roots, in bash; "
                                "setup.ps1 leaves them to Haskap's Python")

ROOT = Path(__file__).resolve().parents[2]


# Returns the text of setup.sh between its ">>> haskap-roots" and "<<< haskap-roots"
# markers.
def _block() -> str:
    text = (ROOT / "setup.sh").read_text(encoding="utf-8")
    start = text.index("# >>> haskap-roots")
    end = text.index("# <<< haskap-roots")
    return text[start:end]


# Builds a child environment with HOME set to `home`, every HASKAP_, legacy-prefix
# (legacy_names.LEGACY_ENV_PREFIX) and XDG_ variable removed, and `extra` added.
def _env(home: Path, extra: dict[str, str]) -> dict[str, str]:
    keep = {k: v for k, v in os.environ.items()
            if not k.startswith(("HASKAP_", "HEXERA_", "XDG_"))}
    return {**keep, "HOME": str(home), "OPENHANDS_SUPPRESS_BANNER": "1", **extra}


# Runs the setup.sh roots block under `env` and returns its (DATA_ROOT, TOOLCHAINS).
# Errors: subprocess.CalledProcessError when the block fails.
def _bash(env: dict[str, str]) -> tuple[Path, Path]:
    script = f'ROOT={str(ROOT)!r}\nset -eu\n{_block()}\nprintf "%s\\n%s\\n" "$DATA_ROOT" "$TOOLCHAINS"\n'
    out = subprocess.run(["bash", "-c", script], env=env, cwd=ROOT, capture_output=True,
                         text=True, check=True, timeout=30)
    data, tools = out.stdout.splitlines()
    return Path(data), Path(tools)


# Runs a Python child under `env` from HOME and returns its
# (paths.data_dir(), toolchains.install_root()), named under paths.reference_only: the
# child is under test mode (its ancestors are), which refuses the default root otherwise.
# Errors: subprocess.CalledProcessError when the child fails.
def _python(env: dict[str, str]) -> tuple[Path, Path]:
    code = ("from harness import paths\nfrom harness.runtime import toolchains\n"
            "with paths.reference_only():\n"
            "    print(paths.data_dir()); print(toolchains.install_root())")
    # From another directory: the answer never depends on the working directory.
    out = subprocess.run([sys.executable, "-c", code], env=env, cwd=env["HOME"], capture_output=True,
                         text=True, check=True, timeout=60)
    data, tools = out.stdout.splitlines()[-2:]
    return Path(data), Path(tools)


CASES = {
    "default": {},
    "xdg layout": {"HASKAP_LAYOUT": "xdg", "XDG_DATA_HOME": "{tmp}/xdg-data"},
    "xdg layout, spelled loosely": {"HASKAP_LAYOUT": " XDG ", "XDG_DATA_HOME": "{tmp}/xdg-data"},
    "xdg layout without XDG_DATA_HOME": {"HASKAP_LAYOUT": "xdg"},
    "xdg layout wins over HASKAP_HOME": {"HASKAP_LAYOUT": "xdg", "HASKAP_HOME": "{tmp}/h"},
    "XDG_DATA_HOME alone is no override": {"XDG_DATA_HOME": "{tmp}/xdg-data"},
    "HASKAP_HOME absolute": {"HASKAP_HOME": "{tmp}/h"},
    "HASKAP_HOME relative to the checkout": {"HASKAP_HOME": "elsewhere/../data-here"},
    "HASKAP_HOME under ~": {"HASKAP_HOME": "~/haskap-home"},
    "HASKAP_DATA_HOME": {"HASKAP_DATA_HOME": "{tmp}/data"},
    "HASKAP_DATA_HOME under the xdg layout": {"HASKAP_LAYOUT": "xdg", "HASKAP_DATA_HOME": "{tmp}/data"},
    "HASKAP_DATA_HOME beside HASKAP_HOME": {"HASKAP_HOME": "{tmp}/h", "HASKAP_DATA_HOME": "{tmp}/data"},
    "HASKAP_DATA_HOME under ~": {"HASKAP_DATA_HOME": "~/d"},
    "HASKAP_DATA_HOME relative to the checkout": {"HASKAP_DATA_HOME": "kept/../data"},
    "HASKAP_DATA_HOME with ..": {"HASKAP_DATA_HOME": "{tmp}/a/../data"},
    "HASKAP_TOOLCHAINS": {"HASKAP_TOOLCHAINS": "{tmp}/tools"},
    "the earlier names are not read": {"HEXERA_DATA_HOME": "{tmp}/old-data",
                                       "HEXERA_TOOLCHAINS": "{tmp}/old-tools"},
    "blank values count as unset": {"HASKAP_HOME": "  ", "HASKAP_DATA_HOME": " ", "HASKAP_TOOLCHAINS": ""},
}


# Checks, for each CASES environment, that bash and Python give the same absolute
# paths, that the default is <checkout>/haskap-data, and that no resolved path under
# tmp_path was created.
@pytest.mark.parametrize("case", CASES)
def test_setup_sh_and_haskap_resolve_the_same_data_root_and_toolchains(case, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    extra = {k: v.replace("{tmp}", str(tmp_path)) for k, v in CASES[case].items()}
    env = _env(home, extra)
    bash, python = _bash(env), _python(env)
    assert bash == python, (case, bash, python)
    # Every case resolves somewhere definite, never relative to the working directory.
    assert all(p.is_absolute() for p in bash), bash
    if not extra:
        assert bash == (ROOT / "haskap-data", ROOT / "haskap-data" / "toolchains")
    # Nothing was made by working it out.
    assert not any(p.exists() for p in bash if tmp_path in p.parents)
