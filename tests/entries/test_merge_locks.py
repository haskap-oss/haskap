# tests/entries/test_merge_locks.py
# Purpose: Checks scripts/merge_locks.py, which merges an entry's per-platform hash-locked
#   lockfiles into the one its manifest names: a package pinned the same on every platform is
#   written once as the first platform's lock writes it, one pinned otherwise once per pin with
#   its platforms' marker (an Intel Mac's apart from Apple silicon's); a lock for one platform
#   that already carries a marker is refused.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import pytest
from packaging.markers import Marker

from scripts import merge_locks

X64 = """numpy==2.5.4 \\
    --hash=sha256:{a} \\
    --hash=sha256:{b}
    # via -r requirements.in
torch @ https://download-r2.pytorch.org/whl/cpu/torch-2.9.0%2Bcpu-cp312-cp312-manylinux_2_28_x86_64.whl \\
    --hash=sha256:{c}
    # via -r requirements.in
watchdog==6.0.0 \\
    --hash=sha256:{d}
    # via streamlit
""".format(a="a" * 64, b="b" * 64, c="c" * 64, d="d" * 64)
ARM = """numpy==2.5.4 \\
    --hash=sha256:{b} \\
    --hash=sha256:{a}
    # via something-else
torch @ https://download-r2.pytorch.org/whl/cpu/torch-2.9.0%2Bcpu-cp312-cp312-manylinux_2_28_aarch64.whl \\
    --hash=sha256:{e}
    # via -r requirements.in
watchdog==6.0.0 \\
    --hash=sha256:{d}
    # via streamlit
""".format(a="a" * 64, b="b" * 64, d="d" * 64, e="e" * 64)
MAC = """numpy==2.5.4 \\
    --hash=sha256:{a} \\
    --hash=sha256:{b}
torch==2.9.0 \\
    --hash=sha256:{f}
""".format(a="a" * 64, b="b" * 64, f="f" * 64)


# Returns: The requirement lines of merged lock ``text`` whose marker holds on ``env``.
def _for(text: str, env: dict) -> list[str]:
    out = []
    for line in text.splitlines():
        if line and not line[0].isspace():
            req, _, mark = line[:-2].partition(" ; ")
            if not mark or Marker(mark).evaluate(env):
                out.append(req)
    return out


def test_a_package_pinned_the_same_everywhere_is_written_once_as_the_first_lock_has_it():
    merged = merge_locks.merge({"linux-x64": X64, "linux-arm64": ARM, "darwin-arm64": MAC})
    # The same requirement and hashes (in any order): the first platform's block, unmarked.
    assert merged.startswith(X64.split("torch @")[0])
    # Pinned otherwise: once per pin, with its platforms' marker.
    assert ("watchdog==6.0.0 ; sys_platform == 'linux' \\\n    --hash=sha256:" + "d" * 64
            + "\n    # via streamlit\n") in merged
    x64 = {"sys_platform": "linux", "platform_machine": "x86_64"}
    arm = {"sys_platform": "linux", "platform_machine": "aarch64"}
    mac = {"sys_platform": "darwin", "platform_machine": "arm64"}
    assert _for(merged, x64) == [l.rstrip(" \\") for l in X64.splitlines()
                                 if l and not l[0].isspace()]
    assert [r.split(" @ ")[0].split("==")[0] for r in _for(merged, arm)] == [
        "numpy", "torch", "watchdog"]
    assert _for(merged, mac) == ["numpy==2.5.4", "torch==2.9.0"]


def test_two_platforms_differ_only_where_their_pins_do():
    merged = merge_locks.merge({"linux-x64": X64, "linux-arm64": ARM})
    marked = [l for l in merged.splitlines() if " ; " in l]
    assert [l.split(" ; ")[1] for l in marked] == [
        "platform_machine == 'x86_64' and sys_platform == 'linux' \\",
        "platform_machine == 'aarch64' and sys_platform == 'linux' \\"]


def test_a_lock_for_one_platform_with_a_marker_is_refused():
    with pytest.raises(ValueError, match="has a marker"):
        merge_locks.merge({"linux-x64": X64.replace("watchdog==6.0.0 \\",
                                                    "watchdog==6.0.0 ; sys_platform == 'linux' \\")})


def test_an_intel_macs_lock_is_merged_with_its_own_marker():
    intel = MAC.replace("torch==2.9.0", "torch==2.2.2")
    merged = merge_locks.merge({"linux-x64": X64, "linux-arm64": ARM, "darwin-arm64": MAC,
                                "darwin-x64": intel})
    silicon = {"sys_platform": "darwin", "platform_machine": "arm64"}
    x86_mac = {"sys_platform": "darwin", "platform_machine": "x86_64"}
    assert _for(merged, silicon) == ["numpy==2.5.4", "torch==2.9.0"]
    assert _for(merged, x86_mac) == ["numpy==2.5.4", "torch==2.2.2"]
    # Each Mac's own pin, and nothing of a Linux lock on either.
    assert "torch==2.2.2 ; platform_machine == 'x86_64' and sys_platform == 'darwin'" in merged
    assert "torch==2.9.0 ; platform_machine == 'arm64' and sys_platform == 'darwin'" in merged


WIN = """colorama==0.4.6 \\
    --hash=sha256:{g}
numpy==2.5.4 \\
    --hash=sha256:{a} \\
    --hash=sha256:{b}
torch @ https://download-r2.pytorch.org/whl/cpu/torch-2.9.0%2Bcpu-cp312-cp312-win_amd64.whl \\
    --hash=sha256:{h}
""".format(a="a" * 64, b="b" * 64, g="0" * 64, h="1" * 64)


# --onto: Windows' lock added to a lock already merged leaves every other platform's packages
# exactly as they were, and gives Windows its own.
def test_windows_lock_added_onto_a_merged_lock_changes_nothing_elsewhere():
    merged = merge_locks.merge({"linux-x64": X64, "linux-arm64": ARM})
    added = merge_locks.onto(merged, "windows-x64", WIN)
    x64 = {"sys_platform": "linux", "platform_machine": "x86_64"}
    arm = {"sys_platform": "linux", "platform_machine": "aarch64"}
    win = {"sys_platform": "win32", "platform_machine": "AMD64"}
    for env in (x64, arm):
        assert _for(added, env) == _for(merged, env)
    assert _for(added, win) == [
        "colorama==0.4.6", "numpy==2.5.4",
        ("torch @ https://download-r2.pytorch.org/whl/cpu/torch-2.9.0%2Bcpu-cp312-cp312-"
        "win_amd64.whl")]
    # numpy, pinned the same, stays one unmarked block; watchdog, Linux's alone, is kept off
    # Windows.
    assert added.count("numpy==2.5.4") == 1 and "numpy==2.5.4 \\" in added
    assert "watchdog==6.0.0 ; sys_platform != 'win32' \\" in added
    # Sorted by name as uv sorts it.
    heads = [line.split(" ")[0].split("==")[0] for line in added.splitlines()
             if line and not line[0].isspace()]
    assert heads == sorted(heads)


def test_onto_refuses_a_lock_already_pinned_for_windows_and_other_platforms():
    merged = merge_locks.onto(X64, "windows-x64", WIN)
    with pytest.raises(ValueError, match="already pinned for Windows"):
        merge_locks.onto(merged, "windows-x64", WIN)
    with pytest.raises(ValueError):
        merge_locks.onto(X64, "linux-arm64", ARM)


def test_onto_from_the_command_line_writes_the_lock(tmp_path):
    lock, win = tmp_path / "requirements.lock", tmp_path / "win.lock"
    lock.write_text(X64, encoding="utf-8")
    win.write_text(WIN, encoding="utf-8")
    assert merge_locks.main(["--onto", str(lock), "-o", str(lock), f"windows-x64={win}"]) == 0
    assert lock.read_text(encoding="utf-8") == merge_locks.onto(X64, "windows-x64", WIN)
