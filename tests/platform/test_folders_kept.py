# tests/platform/test_folders_kept.py
# Purpose: Haskap's folders, kept while nothing they follow from changes, are always the ones worked out
#   anew: whatever the environment and the links, and when another thread changes the environment.
# Used by: pytest.

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# (Folders are kept outside tests only, so each case is a process of its own that takes itself for none; it
# names only folders of the test's own.)
BEGIN = """
import os, random, sys, threading, time
from pathlib import Path
from harness import paths
T = Path(sys.argv[1])
paths.test_mode = paths.ad_hoc = lambda: False
ASKED = ("haskap_home", "config_dir", "state_dir", "data_dir", "cache_dir")
"""


# Returns: What the program ``code`` prints, run in a process of its own whose home is under ``tmp``.
def _run(tmp: Path, code: str) -> str:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HASKAP_", "XDG_", "PYTEST"))}
    env |= {"HOME": str(tmp), "HASKAP_HOME": str(tmp / "first"), "PYTHONPATH": str(ROOT)}
    done = subprocess.run([sys.executable, "-c", BEGIN + code, str(tmp)], env=env, check=False,
                          capture_output=True, text=True, timeout=100)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


# Any change of the environment, or of a link in a folder's path, is seen by the very next question.
def test_kept_folders_are_those_worked_out_anew(tmp_path):
    assert _run(tmp_path, """
random.seed(7)
paths._native()[1].get("home")
places = [str(T / n) for n in ("a", "b", "link/c", "a/../d")] + ["~/e", " ", "", "rel", str(T / "\\udce9")]
(T / "a").mkdir(); (T / "b").mkdir(); link = T / "link"; link.symlink_to(T / "a")
kept = 0
for _ in range(20000):
    does, name = random.random(), random.choice(paths._FOLLOWS)
    if does < .15:
        os.environ[name] = random.choice(["xdg", "XDG "] if name == "HASKAP_LAYOUT" else
                                         places[:4] if name == "HOME" else places)
    elif does < .25:
        os.environ.pop(name, None)
    elif does < .28:
        link.unlink(); link.symlink_to(T / random.choice("ab"))
    elif does < .30:
        sys.argv[0] = random.choice(["-m", "x"])
    os.environ.setdefault("HOME", str(T))
    asked = random.choice(ASKED)
    want = getattr(paths, "_" + asked)()
    kept += paths._native()[1].get(asked.split("_")[-1 if asked == "haskap_home" else 0]) is not None
    got = getattr(paths, asked)()
    assert got == want, (asked, got, want)
print("kept" if kept > 2000 else kept)
""") == "kept"


# A folder worked out while another thread changes the environment is not kept: the next question gets the
# folder of the environment as it is.
def test_a_change_in_the_middle_is_not_kept(tmp_path):
    assert _run(tmp_path, """
root, at = paths._root, iter("xy")
def changed(path):
    for name in at:
        change = threading.Thread(target=os.environ.__setitem__, args=("HASKAP_HOME", str(T / name)))
        change.start(); change.join()
    return root(path)
os.environ["HASKAP_HOME"] = str(T / "z")
paths._root = changed
paths.state_dir()
paths._root = root
print(paths.state_dir() == T / "y" / "state")
# And there and back again in the middle of it.
def away(path):
    os.environ["HASKAP_HOME"] = str(T / "w")
    path = paths._haskap_home() / "cache"
    os.environ["HASKAP_HOME"] = str(T / "y")
    return path
real, paths._cache_dir = paths._cache_dir, lambda: away(None)
paths.cache_dir()
paths._cache_dir = real
print(paths.cache_dir() == T / "y" / "cache")
""").split() == ["True", "True"]


# With many threads asking while one changes the environment, what is kept in the end is right.
def test_threads_that_ask_while_one_changes(tmp_path):
    assert _run(tmp_path, """
sys.setswitchinterval(1e-6)
wrong = 0
for _ in range(150):
    over = threading.Event()
    def change():
        for i in range(10**9):
            if over.is_set():
                return
            os.environ["HASKAP_HOME"] = str(T / f"f{i % 7}")
            time.sleep(0)
    def ask():
        while not over.is_set():
            paths.config_dir()
    all_ = [threading.Thread(target=f) for f in (change, ask, ask)]
    [t.start() for t in all_]; time.sleep(.01); over.set(); [t.join() for t in all_]
    wrong += paths.config_dir() != Path(os.environ["HASKAP_HOME"], "config")
print(wrong)
""") == "0"
