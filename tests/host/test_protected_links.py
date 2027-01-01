# tests/host/test_protected_links.py
# Purpose: Checks that what a protected link leads to in the project is protected with it (harness.host.protected_links):
#   by other links, by a folder, there or not; never what is outside the project nor a folder the link is in; and a
#   whole run whose agent changes the target of one: Haskap's checks refuse it and name the file.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import subprocess

import pytest

from harness.cli import main
from harness.host.protected_links import links_of, targets_of, with_targets
from tests.host.host_world import APP, FIXED, MODEL, TEST, World, act, git_repo
from tests.host.test_host_cli import WORKFLOW


# Makes the files and links ({path: where it leads}) in ``folder``. Returns: all their paths.
def _made(folder, files: list[str], links: dict[str, str]) -> list[str]:
    for rel in [*files, *links]:
        (folder / rel).parent.mkdir(parents=True, exist_ok=True)
    for rel in files:
        (folder / rel).write_text("x\n", encoding="utf-8")
    for rel, to in links.items():
        (folder / rel).symlink_to(to)
    return [*files, *links]


@pytest.mark.parametrize("links, leads", [
    ({"conf.yml": "shared/conf.yml"}, ["shared/conf.yml"]), ({"a/b/conf.yml": "../../shared/./conf.yml"}, ["shared/conf.yml"]),
    # (Through another link, and through one in the place of a folder.)
    ({"conf.yml": "next.yml", "next.yml": "shared/conf.yml"}, ["next.yml", "shared/conf.yml"]),
    ({"conf.yml": "now/conf.yml", "now": "shared"}, ["now", "shared/conf.yml"]),
    ({"conf.yml": "later/x.yml"}, ["later/x.yml"]), ({"conf": "shared"}, ["shared"]),
    ({"conf.yml": "/etc/hostname"}, []), ({"conf.yml": "../other/conf.yml"}, []), ({"a/all": ".."}, []), ({"a/up": "../a"}, []),
    ({"one": "two", "two": "one"}, ["two"]),
])
def test_where_a_link_leads(tmp_path, links, leads):
    _made(tmp_path, ["shared/conf.yml"], links)
    assert targets_of(tmp_path, next(iter(links))) == leads


def test_only_protected_links_count_and_those_they_lead_to(tmp_path):
    files = _made(tmp_path, ["shared/conf.yml", "b.txt", "deep/c.txt"],
                  {"conf": "shared", "shared/more": "../deep", "free": "b.txt"})
    links = links_of(tmp_path, files, ["conf"])
    assert links == {"conf": ["shared"], "shared/more": ["deep"]}
    assert with_targets(["conf", "x"], links) == ["conf", "x", "shared", "deep"]
    assert with_targets(["x"], links) == ["x"] and with_targets([], {}) == []


# A whole run by the real host: the protected file is a link, and its agent changes the file it leads to.
@pytest.mark.parametrize("entry, passes", [("current.py", False), ("other.py", True)])
def test_a_run_that_changes_what_a_protected_link_leads_to_is_refused(tmp_path, monkeypatch, capsys, entry, passes):
    w = World(tmp_path / "world", monkeypatch)
    w.script = {"claude-code": lambda n: act(workspace={"app.py": FIXED})}
    repo = git_repo(tmp_path / "repo", {"app.py": APP, "other.py": "x = 1\n", "tests/test_app.py": TEST})
    os.symlink("app.py", repo / "current.py")
    git = ["git", "-C", str(repo), "-c", "user.name=T", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "add", "-A"], check=True)
    subprocess.run([*git, "commit", "-qm", "link"], check=True)
    wf, root = tmp_path / "wf.json", tmp_path / "host-runs"
    wf.write_text(json.dumps(WORKFLOW), encoding="utf-8")
    main(["host", "run", str(wf), "--repo", str(repo), "--model", MODEL, "--runs-root", str(root),
          "--run-id", "host-cli", "--max-usd", "2", "--protected", entry])
    capsys.readouterr()
    host = root / "host-cli" / "host"
    settings = json.loads((host / "run.json").read_text(encoding="utf-8"))
    assert settings["protected"] == [entry] and settings["protected_links"] == ({} if passes else {"current.py": ["app.py"]})
    [kept] = (host / "candidates").glob("*/checks.json")
    [said] = [f for f in json.loads(kept.read_text(encoding="utf-8"))["findings"] if f["check"] == "protected_files"]
    assert said["passed"] is passes, said
    assert passes or "app.py is protected by the task" in said["detail"], said
