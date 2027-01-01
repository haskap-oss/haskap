"""Folders an agent has put in one another for ever: Haskap goes over them in little memory and goes on."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="Windows holds no path this long")

LOOKS = """
import resource, sys
from pathlib import Path
from harness.platform import native
resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))
at = Path(sys.argv[1])
kept = native.part("kept_copies")
watch = native.part("file_watch").FileWatch([("w", at)])
found = {"snapshot": [str(p) for p in kept.snapshot(at, 20000)], "names": [str(p) for p in kept.names(at, "")]}
(at / "top.md").write_text("more", encoding="utf-8")
found["watch"] = [c["path"] for c in watch.scan()]
for what, names in found.items():
    print(what, "top.md" in names or "w/top.md" in names, len(names), max(map(len, names)))
"""


@pytest.fixture
def deep(tmp_path):
    """A folder with a file and 3000 folders in one another, each with a file and a second folder beside the next."""
    top = tmp_path / "deep"
    top.mkdir()
    (top / "top.md").write_text("x", encoding="utf-8")
    at = os.open(top, os.O_RDONLY)
    for _ in range(3000):
        os.close(os.open("a.md", os.O_CREAT | os.O_WRONLY, dir_fd=at))
        os.mkdir("s" * 250, dir_fd=at)
        os.mkdir("d" * 250, dir_fd=at)
        below = os.open("d" * 250, os.O_RDONLY, dir_fd=at)
        os.close(at)
        at = below
    os.close(at)
    yield top
    subprocess.run(["rm", "-rf", str(top)], check=True)


def test_folders_in_one_another_for_ever_do_not_take_all_memory(deep):
    got = subprocess.run([sys.executable, "-c", LOOKS, str(deep)], check=False, capture_output=True, text=True,
                         cwd=Path(__file__).resolve().parents[2], timeout=300)
    assert got.returncode == 0, got.stderr[-2000:]
    for line in got.stdout.splitlines():
        what, top, _files, longest = line.split()
        assert top == "True", what
        assert int(longest) < 4200, (what, longest)
    assert len(got.stdout.splitlines()) == 3
