# tests/security/test_checkout_data_hidden_under_another_root.py
# Purpose: Checks that the checkout's own data folder is never shown inside a
#   sandbox, whatever root the process uses.
# Used by: pytest (scripts/run_tests.py collects it).
#
# Tests and the demo run from the checkout with another root (HASKAP_LAYOUT=xdg
# or HASKAP_HOME); the checkout is bound read-only into their sandboxes, so
# <checkout>/haskap-data (provider keys, the GitHub token, the person's files,
# runs) must be hidden as well as the current root.

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness import paths
from harness.runtime import sandbox


# Boundary: the checkout's data folder under another root. With this process's
# root elsewhere, hide_haskap_places must hide <checkout>/haskap-data's files
# from a sandbox that binds the checkout read-only, while the rest of the
# checkout stays readable.
def test_the_checkouts_data_folder_is_hidden_when_another_root_is_in_use(tmp_path, monkeypatch):
    checkout = tmp_path / "checkout"
    default = checkout / paths.ROOT_DIR_NAME
    (default / "config").mkdir(parents=True)
    secret = default / "config" / "provider-keys.json"
    secret.write_text("{}")
    (checkout / "harness").mkdir()
    monkeypatch.setattr(paths, "checkout_root", lambda: checkout)
    assert paths.default_home() == default
    # This process's own root is elsewhere (as in the tests and the demo).
    assert Path(paths.haskap_home()).resolve() != default.resolve()
    b = sandbox.Binds()
    b.add_ro(checkout)
    sandbox.hide_haskap_places(b)
    assert not sandbox.shown_inside(b, secret), "the checkout's data folder is readable inside"
    assert sandbox.shown_inside(b, checkout / "harness"), "the rest of the checkout stays readable"


# What a <checkout>/haskap-data holds that an agent must not see.
PRIVATE = ("config/provider-keys.json", "runs/run-0000aaaa1111", "state/kimi-code")

# In a copy of the checkout, its own Haskap with another root, nothing
# patched: whether the copy's data folder is shown inside its sandbox.
PROBE = """
import json, sys
from pathlib import Path
from harness import paths
from harness.runtime import sandbox
checkout, default = paths.checkout_root(), paths.default_home()
b = sandbox.Binds()
b.add_ro(checkout)
sandbox.hide_haskap_places(b)
print(json.dumps({"checkout": str(checkout), "default": str(default),
                  "home": str(paths.haskap_home()),
                  "shown": {n: sandbox.shown_inside(b, default / n) for n in sys.argv[1:]},
                  "harness": sandbox.shown_inside(b, checkout / "harness")}))
"""


# Provides a copy of this checkout (tests/support/checkout_clone.py) whose data
# folder holds made-up stand-ins for keys, runs and sign-ins (the real
# checkout's folder is empty to this test process, tests/support/readguard.py);
# module scope.
@pytest.fixture(scope="module")
def copy(tmp_path_factory):
    from tests.support import checkout_clone

    clone = checkout_clone.copy_tree(tmp_path_factory.mktemp("copy") / "haskap")
    data = clone / paths.ROOT_DIR_NAME
    (data / "config").mkdir(parents=True)
    (data / "config" / "provider-keys.json").write_text('{"openai": "sk-made-up"}')
    (data / "runs" / "run-0000aaaa1111").mkdir(parents=True)
    (data / "state" / "kimi-code").mkdir(parents=True)
    return clone


# Boundary: the same, unpatched, in the copy's own Haskap run with an XDG root
# and then with HASKAP_HOME elsewhere: its own checkout and data folder are
# resolved as it resolves them, and none of the private entries is shown
# inside, while its harness code is.
def test_a_checkouts_data_folder_is_hidden_from_its_haskap_under_another_root(copy, tmp_path):
    import subprocess
    import sys

    from tests.support import checkout_clone

    for root in ({"HASKAP_LAYOUT": "xdg", "XDG_DATA_HOME": str(tmp_path / "xdg" / "data"),
                  "XDG_CONFIG_HOME": str(tmp_path / "xdg" / "config"),
                  "XDG_STATE_HOME": str(tmp_path / "xdg" / "state"),
                  "XDG_CACHE_HOME": str(tmp_path / "xdg" / "cache")},
                 {"HASKAP_HOME": str(tmp_path / "elsewhere")}):
        env = {**checkout_clone.env(copy, dict(os.environ)), **root}
        out = subprocess.run([sys.executable, "-c", PROBE, *PRIVATE], cwd=tmp_path, env=env,
                             capture_output=True, text=True, timeout=120, check=False)
        assert out.returncode == 0, out.stderr[-2000:]
        seen = json.loads(out.stdout.splitlines()[-1])
        assert Path(seen["checkout"]) == copy, seen                 # the copy's own code ran
        assert Path(seen["default"]) == copy / paths.ROOT_DIR_NAME, seen
        assert Path(seen["home"]).resolve() != (copy / paths.ROOT_DIR_NAME).resolve(), seen
        assert seen["shown"] == dict.fromkeys(PRIVATE, False), (root, seen)
        assert seen["harness"], "the rest of the checkout stays readable"


# The copy is made in a checkout without .git too (the desktop app's backend image is
# built from a source-only context): every source file and symlink, none of the data
# folder, the environment or caches.
def test_a_checkout_without_git_is_copied_without_its_data_or_environment(tmp_path, monkeypatch):
    from tests.support import checkout_clone

    src = tmp_path / "src"
    for rel in ("setup.sh", "pyproject.toml", "harness/a.py", ".github/workflows/x.yml",
                "haskap-data/config/provider-keys.json", ".venv/bin/python",
                "harness/__pycache__/a.cpython-312.pyc"):
        (src / rel).parent.mkdir(parents=True, exist_ok=True)
        (src / rel).write_text(rel)
    (src / "link").symlink_to("harness")
    monkeypatch.setattr(checkout_clone, "ROOT", src)
    dest = checkout_clone.copy_tree(tmp_path / "copy")
    got = sorted(str(p.relative_to(dest)) for p in dest.rglob("*")
                 if p.is_file() or p.is_symlink())
    assert got == [".github/workflows/x.yml", "harness/a.py", "link", "pyproject.toml",
                   "setup.sh"], got
    assert os.readlink(dest / "link") == "harness"
