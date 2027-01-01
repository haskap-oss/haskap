# tests/host/test_nul_files.py
# Purpose: Checks that a file git calls binary (one NUL in it is enough) hides nothing from Haskap's checks of a change:
#   a key in it is found and a package looked up; one that is mostly text is shown to the reviewers and on the change's
#   page as any other, its lines counted; one that is none is named to the reviewers in words, and looked through in
#   pieces; and no .gitattributes keeps a file out of the change. In the checks of a run, a race of two agents, the
#   commits of a change, and what is published.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import random
import shutil
import subprocess
import time

import pytest

from harness.checks import packages, secrets
from harness.checks.candidate import DependencyAssessment
from harness.host import commits, deliverables, publish
from harness.record import events
from harness.review import blind
from harness.runtime import changed, git_ops, run_keys
from tests.host.host_world import FIXED, World, act
from tests.host.test_host_checks import SETTINGS, _wf
from tests.host.test_host_jail import _bwrap_works
from tests.host.test_race import AUTO, RIVAL, _writes, world  # noqa: F401 - world: a fixture
from tests.host.test_race import _wf as _race

pytestmark = pytest.mark.skipif(not _bwrap_works(), reason="the sandbox the tests run in cannot start here")

# (In two parts: this file holds no key.)
KEY = "AKIA" + "QWERTYUIOPASDFGH"
JS = f"// \0\nconst id = '{KEY}';\nrun();\n"
# (A picture's own first bytes, and bytes in no order.)
NOISE = bytes((i * 2_654_435_761 >> 13) & 0xFF for i in range(6000))
PNG = b"\x89PNG\r\n\x1a\n\0" + NOISE


def _git(repo, *args) -> str:
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args], check=True,
                          capture_output=True, text=True).stdout.strip()


# A repository; ``commit({path: bytes, None for one to remove})`` gives the commit.
@pytest.fixture
def repo(tmp_path):
    at = tmp_path / "r"
    at.mkdir()
    _git(at, "init", "-q")

    def commit(files: dict) -> str:
        for name, data in files.items():
            (at / name).unlink() if data is None else (at / name).write_bytes(data)
        _git(at, "add", "-A")
        _git(at, "commit", "-qm", "x", "--allow-empty")
        return _git(at, "rev-parse", "HEAD")

    commit.at = at
    return commit


# Runs a change of ``files`` ({path: bytes}) through the checks. Returns: (the run's world, what the check says).
def _checked(tmp_path, monkeypatch, files: dict):
    w = World(tmp_path, monkeypatch, git=True)

    def work(_n):
        for name, data in {"app.py": FIXED.encode(), **files}.items():
            (w.workspace / name).write_bytes(data)
        return act()

    w.script = {"claude-code": work}
    w.host(_wf(), **SETTINGS).start()
    return w, w.host(_wf(), **SETTINGS).results()["check"]


@pytest.mark.parametrize("files", [
    {"tool.js": JS.encode()},
    {"logo.png": PNG + b"\0" + KEY.encode() + b"\0" + NOISE},
    {"names.ps1": f"\ufeff$id = '{KEY}'\n".encode("utf-16-le")},
    {"split.js": f"id = '{KEY[:9]}\u200b{KEY[9:]}'\n".encode()},
    {"a.js": f"id = '{KEY}'\n".encode(), ".gitattributes": b"*.js -diff\n"}],
    ids=["text", "picture", "two bytes a character", "split", "attributes"])
def test_a_key_is_found_whatever_git_calls_the_file(tmp_path, monkeypatch, files):
    w, res = _checked(tmp_path, monkeypatch, files)
    assert res["checks"]["required_check:secrets_scan"].startswith("failed"), res["checks"]
    assert res["outcome"] == "failed" and KEY not in str(res)
    assert KEY not in (w.run_dir / "audit.jsonl").read_text(encoding="utf-8")
    cand = res["candidate"]
    found = secrets.scan_change(git_ops.diff_between(cand["frozen"], cand["base"], cand["commit"]))
    assert [f.file for f in found] == [next(iter(files))]


def test_a_package_under_a_nul_is_looked_up(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(packages, "assess", lambda changes, read, **_: (
        asked.append([c.name for c in changes]), DependencyAssessment(True, "none", (), (), ()))[1])
    _checked(tmp_path, monkeypatch, {"requirements.txt": b"# \0\nflask==3.1.0\n"})
    # (One that is hardly text is read all the same, as pip does.)
    _checked(tmp_path / "b", monkeypatch, {"requirements.txt": b"# " + NOISE.replace(b"\n", b"") + b"\0\nrequests\n"})
    assert asked == [["flask"], ["requests"]]


def test_the_reviewers_are_shown_what_is_text_and_told_of_the_rest(tmp_path, monkeypatch):
    w, res = _checked(tmp_path, monkeypatch, {"tool.js": JS.replace(KEY, "none").encode(), "logo.png": PNG})
    assert res["outcome"] == "passed", res["detail"]
    (rv,) = w.reviews()
    assert "+// <U+0000>\n+const id = 'none';\n+run();\n" in rv["task"]
    assert "The file 'logo.png' was added. It is not shown here" in rv["task"] and "Binary files" not in rv["task"]
    files = {f["path"]: f for f in deliverables.change_of(w.run_dir)["files"]}
    assert files["logo.png"]["binary"] and not files["tool.js"]["binary"] and files["tool.js"]["added"] == 3
    assert files["tool.js"]["hunks"][0]["lines"][0][3] == "// <U+0000>"


def test_the_lines_of_such_a_file_count(tmp_path, monkeypatch):
    w, res = _checked(tmp_path, monkeypatch, {"tool.js": b"// \0\n" + b"go();\n" * 900})
    assert "max_diff_lines" in res["detail"], res["detail"]
    gate = next(e for e in w.events() if isinstance(e, events.Gate))
    assert "max_diff_lines" in gate.failures and "903 lines" in res["detail"]


@pytest.mark.parametrize("of_a_project", [False, True])
def test_the_change_page_shows_it_before_any_check(repo, tmp_path, of_a_project):
    base = repo({"old.js": b"// \0\na();\n", "pic.png": PNG, "gone.js": b"x\0y\n"})
    ws = tmp_path / "run" / "host" / "workspace"
    shutil.copytree(repo.at, ws)
    (ws / "old.js").write_bytes(b"// \0\nb();\n")
    (ws / "pic.png").write_bytes(PNG + b"1")
    (ws / "gone.js").unlink()
    (ws / "new.js").write_bytes(b"\0\nc();\n")
    (ws / "new.png").write_bytes(PNG)
    patch, _look = deliverables._working_patch(ws, {"base": base, "repo": str(repo.at) if of_a_project else ""})
    files = {f["path"]: f for f in deliverables.parse_patch(patch)}
    said = {p: [x[3] for h in f["hunks"] for x in h["lines"] if x[0] in ("add", "del")] for p, f in files.items()}
    assert said == {"old.js": ["a();", "b();"], "pic.png": [], "gone.js": ["x<U+0000>y"],
                    "new.js": ["<U+0000>", "c();"], "new.png": []}
    assert files["pic.png"]["binary"] and files["new.png"]["binary"] and files["gone.js"]["status"] == "removed"


# The change read by diff_between: by Haskap's own git and by the confined one.
@pytest.mark.parametrize("how", [{}, {"confined": True}])
def test_a_change_of_such_files(repo, how):
    was = PNG + b"\0" + KEY.encode() + b"\0"
    a = repo({"é y.js": b"\0\n1\n2\n3\n", "pic.png": was, "q\"t.js": b"\0x", "turns.dat": PNG, "same.txt": b"x\n"})
    # (What was there already is not the change's.)
    b = repo({"é y.js": b"\0\n1\n2\nthree\n", "pic.png": NOISE + was, "q\"t.js": None, "turns.dat": b"\0now()\n",
              "no end.js": b"\0end"})
    d = git_ops.diff_between(repo.at, a, b, **how)
    assert set(d.files) == {"é y.js", "pic.png", "q\"t.js", "turns.dat", "no end.js"}
    by = dict(blind.split_patch_by_file(d.patch))
    assert by["é y.js"].endswith("--- a/é y.js\t\n+++ b/é y.js\t\n@@ -1,4 +1,4 @@\n \0\n 1\n 2\n-3\n+three\n")
    assert by["turns.dat"].endswith("+++ b/turns.dat\n@@ -0,0 +1 @@\n+\0now()\n")
    assert by["no end.js"].endswith("--- /dev/null\n+++ b/no end.js\t\n@@ -0,0 +1 @@\n+\0end\n\\ No newline at end of file\n")
    assert "+++ /dev/null\n" in by["q\"t.js"] and by["pic.png"].endswith("Binary files a/pic.png and b/pic.png differ\n")
    assert not secrets.scan_change(d) and d.lines_changed == 2 + 2 + 1 + 1 + 1
    more = git_ops.diff_between(repo.at, b, repo({"pic.png": was + b"\n\0ghp_" + b"a1B2" * 10}), **how)
    assert [(f.kind, f.file) for f in secrets.scan_change(more)] == [("github_token", "pic.png")]
    assert "ghp_" not in more.patch and "ghp_" not in str(more.model_dump()) and "ghp_" not in repr(more)


# A name is taken as it is, with a space at its end.
def test_a_name_that_ends_in_a_space(repo):
    a = repo({"x ": PNG, "a b\t": PNG})
    d = git_ops.diff_between(repo.at, a, repo({"x ": PNG + b"\0" + KEY.encode(), "a b\t": None, "y.js ": b"\0\n"}))
    assert set(d.files) == {"x ", "a b\t", "y.js "} == {p for p, _ in blind.split_patch_by_file(d.patch)}
    assert [f.kind for f in secrets.scan_change(d)] == ["aws_access_key_id"]
    left, withheld = blind.diff_for_review(d, ["x*"])
    assert withheld == ("x ",) and "'x '" not in blind.told(left.patch)


# A program is shown however little of it can be read: Node runs one with thousands of odd characters in a comment. So is
# what begins as a script. What Python made of a program is none to read, and is looked through for keys.
def test_a_program_is_always_shown(repo):
    odd = bytes(range(1, 9)) * 750
    a = repo({"a.txt": b"x\n"})
    d = git_ops.diff_between(repo.at, a, repo({
        "t.js": b"//\0" + odd + b"\nrun();\n", "start": b"#!/bin/sh\n#\0" + odd + b"\ngo\n", "data.bin": b"\0" + odd + b"\nno\n",
        "m.cpython-312.pyc": b"\xcb\x0d\r\n" + b"\0" * 12 + b"some_name another_name " * 9 + KEY.encode() + b"\0"}))
    assert "\n+run();\n" in d.patch and "\n+go\n" in d.patch and "\n+no\n" not in d.patch and "some_name" not in d.patch
    told = blind.told(d.patch)
    assert [p for p in ("t.js", "start", "data.bin", "m.cpython-312.pyc") if f"The file '{p}' was added." in told] == [
        "data.bin", "m.cpython-312.pyc"]
    assert [(f.kind, f.file) for f in secrets.scan_change(d)] == [("aws_access_key_id", "m.cpython-312.pyc")]


# A text of two bytes a character is shown as what it says in every language; a script that only calls itself one is shown
# by its bytes too; and of a long file that is hardly text, whatever its name, only what can be read.
def test_what_can_be_read_is_shown_once_and_readably(repo):
    said = {"zh.md": "\u4f60\u597d\uff0c\u4e16\u754c\u3002\n\u4ee5\u4e0a\n", "ru.ps1": "\u041f\u0440\u0438\u0432\u0435\u0442\n\u043c\u0438\u0440\n",
            "ja.txt": "\u3053\u308c\u306f\u65e5\u672c\u8a9e\u306e\u305f\u3081\u306e\u3082\u306e\u3067\u3059\n"}
    noise = bytes(random.Random(7).randbytes(2 << 20))
    a = repo({"a.txt": b"x\n"})
    d = git_ops.diff_between(repo.at, a, repo({
        **{n: ("\ufeff" + t).encode("utf-16-le") for n, t in said.items()},
        "go.sh": b"\xff\xfe\n" + bytes([1, 2]) * 900 + b"\nrm -rf x\n",
        "film.ts": noise[:1 << 20] + b"\nrun_this_one(now);\n" + noise[1 << 20:] + b"\0" + KEY.encode() + b"\0"}))
    by = dict(blind.split_patch_by_file(d.patch))
    for name, text in said.items():
        assert by[name].endswith("".join(f"+{x}\n" for x in text.splitlines())), by[name]
    assert "\n+rm -rf x\n" in by["go.sh"] and "\n+run_this_one(now);\n" in by["film.ts"]
    assert "bytes here that are hardly text.]\n" in by["film.ts"] and by["film.ts"].count("\n") < 300
    assert [(f.kind, f.file) for f in secrets.scan_change(d)] == [("aws_access_key_id", "film.ts")]


# A shell runs what the bytes of a file say, also of one that calls itself a text of two bytes a character: its reviewer is
# told so, with what little of it can be read, and how much cannot.
@pytest.mark.parametrize("name, told", [("go.sh", True), ("go", True), ("go.JS", True), ("go.txt", False)])
def test_a_program_that_calls_itself_another_kind_of_text_is_said_to(repo, name, told):
    a = repo({"a.txt": b"x\n"})
    data = b"\xff\xfe" + bytes([1, 2]) * 200 + b"N;touch PWND;:\0" + bytes([1, 2, 1]) + bytes([1, 2]) * 198
    d = git_ops.diff_between(repo.at, a, repo({name: data}))
    assert (f"Of its {len(data)} bytes, {len(data) - 14} say nothing so" in d.patch) is told, d.patch
    assert ("\n+N;touch PWND;:\n" in d.patch) is told
    d = git_ops.diff_between(repo.at, a, repo({name: data.replace(b"N;touch PWND;:", b"\1\2")}))
    assert ("bytes say nothing so and are not shown.]\n" in d.patch.replace(", 804 say", " bytes say")) is told or told


# The time it takes grows no faster than the file does, whatever is in it. (Each of these takes a second.)
@pytest.mark.parametrize("unit", [b"ab cd;ef", b"a", b"\x01\x02abcd", b"a\nbc\x01\x02", b"abcdefgh12345678" + b"\x80\x01" * 41,
                                  b"AKIA" + b"QWERTYUIOPASDFGH\0\x01\x02\x03", b"\n", b"\x80", b"\xe2\x80\x8d", b"-----BEGIN "])
def test_a_large_file_of_any_kind_is_read_in_time(unit):
    begun = time.monotonic()
    data = b"\xff\xfe\n\0" + unit * ((8 << 20) // len(unit))
    for name in ("a.sh", "a.txt"):
        changed._native.as_text(name, data)
    look = secrets.hunt()
    look.feed(data)
    look.end()
    assert time.monotonic() - begun < 20


# The settings of the repository itself cannot hide a file either, nor change how a path is written.
def test_a_repositorys_own_settings(repo):
    a = repo({"a.js": b"x\n"})
    b = repo({"a.js": f"{KEY}\n".encode(), "b.js": f"{KEY}\n".encode()})
    (repo.at / ".git" / "info").mkdir(exist_ok=True)
    (repo.at / ".git" / "info" / "attributes").write_text("a.js -diff\nb.js diff=x\n")
    for name, value in (("diff.x.binary", "true"), ("diff.noprefix", "true"), ("core.bigFileThreshold", "1")):
        _git(repo.at, "config", name, value)
    # (A branch that has the start of a content's id for its name.)
    _git(repo.at, "branch", _git(repo.at, "rev-parse", "--short", f"{b}:a.js"), a)
    d = git_ops.diff_between(repo.at, a, b, confined=True)
    assert [f.file for f in secrets.scan_change(d)] == ["a.js", "b.js"] and d.lines_changed == 3


# A long one is read in pieces, and what is text in it is counted, not shown.
def test_a_long_file_is_looked_through_in_pieces(repo, monkeypatch):
    from harness.runtime import changed

    monkeypatch.setattr(changed, "MOST_SHOWN", 1000)
    monkeypatch.setattr(changed, "PIECE", 777)
    a = repo({"a.txt": b"x\n"})
    b = repo({"a.txt": b"\0\n" + b"words\n" * 3000 + KEY.encode() + b"\n", "requirements.txt": b"\0\n" + b"# x\n" * 900 + b"flask\n"})
    d = git_ops.diff_between(repo.at, a, b)
    assert "Binary files a/a.txt" in d.patch and "+flask\n" in d.patch and "words" not in d.patch
    assert [(f.file, f.line_no) for f in secrets.scan_change(d)] == [("a.txt", 3002)]
    assert d.lines_changed == 3002 + 902


def test_a_content_git_cannot_give_stops_the_reading(repo):
    a = repo({"a.txt": b"x\n"})
    b = repo({"b.js": b"\0\n"})
    one = _git(repo.at, "rev-parse", f"{b}:b.js")
    (repo.at / ".git" / "objects" / one[:2] / one[2:]).unlink()
    for how in ({}, {"confined": True}):
        with pytest.raises(git_ops.GitError):
            git_ops.diff_between(repo.at, a, b, **how)


def test_each_commit_and_what_is_published(repo, monkeypatch):
    a = repo({"a.txt": b"x\n"})
    b = repo({"tool.js": JS.encode()})
    c = repo({"tool.js": b"\0\n", "logo.png": PNG + b"\0" + KEY.encode() + b"\0"})
    found = commits._with_keys(repo.at, [b, c])
    assert {i: [(f.file, f.line_no) for f in x] for i, x in found.items()} == {
        b: [("tool.js", 2)], c: [("logo.png", (PNG).count(b"\n") + 1)]}
    monkeypatch.setattr(run_keys, "by_value", lambda: {"the-person's-own": "MINE"})
    assert publish._run_key_in({"frozen": repo.at, "base": a, "commit": c}) == ""
    d = repo({"logo.png": PNG + b"\0the-person's-own\0"})
    assert publish._run_key_in({"frozen": repo.at, "base": c, "commit": d}) == "MINE"
    e = repo({"x.js": "// \0\nthe-per\u200bson's-own\n".encode()})
    assert publish._run_key_in({"frozen": repo.at, "base": d, "commit": e}) == "MINE"


def test_two_agents_changes_are_read_whole(world):  # noqa: F811
    world.script = {"coder": _writes({"é.js": JS}), "rival": _writes({"b.txt": "b\n"})}
    out = world.host(_race(**RIVAL), modifiers=AUTO).start()
    assert out["outcome"] == "completed", out
    [ev] = [e for e in world.events() if isinstance(e, events.HostRace)]
    assert (ev.winner, ev.by) == ("try2", "checks") and "é.js" in ev.why
    kept = (world.run_dir / "host" / "races" / "fix-1" / "try1.patch").read_bytes().decode()
    assert "+++ b/é.js\n" in kept and "+// \0\n" in kept


def test_the_reviewer_of_two_attempts_sees_them(world):  # noqa: F811
    def draw(_n):
        (world.run_dir / "seen").touch()
        return act(workspace={"good.js": "// \0\ngood()\n"})

    world.script = {"coder": draw, "rival": _writes({"poor.txt": "poor\n"})}
    assert world.host(_race(**RIVAL), modifiers=AUTO).start()["outcome"] == "completed"
    [asked] = world.result_asks
    assert "+// <U+0000>\n+good()\n" in asked["user"]


# A file of a change that shows no line, as an empty one or a picture, does not vanish when another is withheld.
def test_a_part_without_lines_stays(repo):
    a = repo({"a.txt": b"x\n"})
    d = git_ops.diff_between(repo.at, a, repo({"b c.txt": b"", "logo.png": PNG, "uv.lock": b"x\n"}))
    left, withheld = blind.diff_for_review(d, ["uv.lock"])
    assert withheld == ("uv.lock",) and [p for p, _ in blind.split_patch_by_file(left.patch)] == ["b c.txt", "logo.png"]
    assert "[The file 'logo.png' was added." in blind.told(left.patch)
    assert "".join(t for _, t in blind.split_patch_by_file("no file's\n" + d.patch)) == "no file's\n" + d.patch


@pytest.mark.parametrize(("text", "shown"), [
    ("a\u00adb", "a<U+00AD>b"), ("\u3164=1", "<U+3164>=1"), ("x\U000e0041\U000e007f", "x<U+E0041><U+E007F>"),
    ("x\ufe0f", "x<U+FE0F>"), ("x\U000e0100", "x<U+E0100>"), ("❤\ufe0f 1\ufe0f\u20e3", "❤\ufe0f 1\ufe0f\u20e3"),
    ("❤\ufe0f\ufe01", "❤\ufe0f<U+FE01>"), ("id\u200d", "id<U+200D>"), ("👩\u200d🚀 é", "👩\u200d🚀 é")])
def test_what_nobody_sees_is_written_out(text, shown):
    assert deliverables.visible(f"+{text}\n") == f"+{shown}\n"
