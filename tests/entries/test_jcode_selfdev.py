# tests/entries/test_jcode_selfdev.py
# Purpose: Tests jcode working on jcode (adapters/jcode_adapter/selfdev.py): in a copy of its own
#   source or a checkout of the person's, its crates fetched outside its sandbox, its build used by
#   later runs only on the person's yes, and forgotten again. Rust and jcode's source are small
#   stand-ins: the "build" is a script that starts the pinned jcode.
# Used by: pytest.

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import types
from pathlib import Path

import pytest

from adapters.jcode_adapter import runner, selfdev
from harness.entries import homes, install, registry, setup
from tests.support import jcode_world
from tests.support.jcode_world import ScriptedModel

# The stand-in Cargo: `fetch` leaves a crate, `build` makes a "jcode" that tells its version as the
# real one does and is the pinned one otherwise.
CARGO = """#!/bin/sh
case "$1" in
  fetch) echo crate > "$CARGO_HOME/fetched"; exit 0 ;;
  build) test -f "$CARGO_HOME/fetched" || exit 9
    mkdir -p target/selfdev; hash=$(git rev-parse --short HEAD)
    cat > target/selfdev/jcode <<END
#!/bin/sh
if [ "\\$1" = version ]; then
  echo '{"version": "v1.11.7-dev", "git_hash": "'$hash'"}'; exit 0; fi
exec PINNED "\\$@"
END
    chmod +x target/selfdev/jcode; echo Finished ;;
esac
"""


# Small stand-ins for the source and Rust it would download. Returns: their folder.
@pytest.fixture
def downloads(tmp_path, monkeypatch):
    from harness import paths

    monkeypatch.setattr(paths, "data_dir", lambda: tmp_path / "data")
    root, src = tmp_path / "optional", tmp_path / "optional" / "source"
    src.mkdir(parents=True)
    (src / "Cargo.toml").write_text('[package]\nname = "jcode"\nversion = "1.11.7"\n', "utf-8")
    (src / "README.md").write_text("jcode\n", "utf-8")
    (src / ".gitignore").write_text("/target\n", "utf-8")
    (root / "rust" / "bin").mkdir(parents=True)
    e = registry.get("jcode")
    where = install.installed(e)
    pinned = str(install.program(e, where)) if where else "/bin/false"
    cargo = root / "rust" / "bin" / "cargo"
    cargo.write_text(CARGO.replace("PINNED", pinned), "utf-8")
    cargo.chmod(0o755)
    monkeypatch.setattr(install, "optional_ready", lambda e, name: root)
    return root


def _git(folder: Path) -> None:
    for args in (["init", "-q"], ["add", "-A"], ["commit", "-q", "-m", "x"]):
        subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                       cwd=folder, check=True)


def test_a_run_is_on_jcode_itself_only_in_a_checkout_of_it(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    ctx = types.SimpleNamespace(entry_point=types.SimpleNamespace(id="change"), workspace=ws,
                                asks=True)
    assert selfdev.kind_of(ctx) == ""
    (ws / "Cargo.toml").write_text('[package]\nname = "jcode"\n', "utf-8")
    assert selfdev.kind_of(ctx) == ""       # (No repository: jcode itself asks for one.)
    (ws / ".git").mkdir()
    assert selfdev.kind_of(ctx) == "cli"
    (ws / "Cargo.toml").write_text('[package]\nname = "jcode-desktop"\n', "utf-8")
    (ws / "crates" / "jcode-desktop-ui").mkdir(parents=True)
    assert selfdev.kind_of(ctx) == "desktop"
    ctx.asks = False
    assert selfdev.kind_of(ctx) == ""


def test_what_it_downloads_is_pinned_for_each_computer():
    sets = registry.get("jcode").manifest.install.optional_data
    pin = registry.get("jcode").manifest.upstream.commit
    assert pin in sets["source"].files[0].url
    for key in ("linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64"):
        d = sets[f"rust-{key}"]
        assert d.platforms == (key,)
        assert [f.url.rsplit("/", 1)[1].split("-1.99")[0] for f in d.files] == [
            "rustc", "rust-std", "cargo", "rustfmt", "clippy"]


# Returns: A sender's context of a run with a published build, whose person answers ``choice``.
def _ctx(tmp_path, choice, asked):
    scratch = tmp_path / "scratch"
    (scratch / runner.TOOLS_DIR).mkdir(parents=True, exist_ok=True)
    (scratch / runner.TOOLS_DIR / selfdev.ABOUT).write_text("{}", "utf-8")
    built = scratch / "jcode" / "builds" / "versions" / "abc-dirty-1"
    built.mkdir(parents=True, exist_ok=True)
    (built / "jcode").write_bytes(b"the build")

    def ask(question, choices):
        asked.append((question, choices))
        return {"answered": True, "choice": choice}
    return types.SimpleNamespace(folder=scratch / "senders", ask=ask, entry=registry.get("jcode"))


def test_a_build_is_kept_only_on_a_yes_and_forgotten_again(downloads, tmp_path):
    e, asked = registry.get("jcode"), []
    kept = homes.home("jcode") / runner.HOME_DIR
    req = {"version": "abc-dirty-1", "changes": " README.md | 2 +-"}
    assert not selfdev.use_build(req, _ctx(tmp_path, 1, asked))["sent"]
    assert selfdev.chosen(kept) is None
    ctx = _ctx(tmp_path, 0, asked)
    assert selfdev.use_build(req, ctx)["sent"]
    question = asked[-1][0]
    digest = hashlib.sha256(b"the build").hexdigest()
    assert digest in question and "README.md | 2 +-" in question and "abc-dirty-1" in question
    build = selfdev.chosen(kept)
    assert build["program"].read_bytes() == b"the build" and build["sha256"] == digest
    (item,) = [x for g in setup.kept(e)["groups"] for x in g["items"]]
    assert item["detail"] == "abc-dirty-1"
    # A build that is not the one they said yes to is never started.
    build["program"].chmod(0o700)
    build["program"].write_bytes(b"another")
    assert selfdev.chosen(kept) is None
    assert selfdev.use_build(req, ctx)["sent"]
    assert setup.forget_item(e, runner.OWN_BUILD) and selfdev.chosen(kept) is None


def test_a_build_is_a_plain_file_of_the_run(downloads, tmp_path):
    asked = []
    ctx = _ctx(tmp_path, 0, asked)
    versions = tmp_path / "scratch" / "jcode" / "builds" / "versions"
    secret = tmp_path / "secret"
    secret.mkdir()
    (secret / "jcode").write_text("the person's file", "utf-8")
    os.symlink(secret, versions / "link")
    (versions / "file").mkdir()
    os.symlink(secret / "jcode", versions / "file" / "jcode")
    for version in ("link", "file", "..", "../../../secret", "gone", ""):
        assert not selfdev.use_build({"version": version}, ctx)["sent"]
    (tmp_path / "scratch" / runner.TOOLS_DIR / selfdev.ABOUT).unlink()
    assert not selfdev.use_build({"version": "abc-dirty-1"}, ctx)["sent"]
    assert not selfdev.crates({}, ctx)["sent"]
    assert not asked


@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_the_real_jcode_builds_a_copy_of_itself_and_a_later_run_uses_it(downloads, tmp_path):
    heard, asked = [], []
    tools = {}

    def wait(r):
        heard.append(r[-1])
        tools["names"] = {t["function"]["name"]
                          for t in ScriptedModel.seen[0]["body"]["tools"]}
        return ("bg", {"action": "wait", "intent": "wait for the build",
                       "task_id": r[-1].split("- Task ID: `")[1].split("`")[0]})

    ScriptedModel.scripts = {"Say hello in the README": [
        ("write", {"file_path": "README.md", "content": "hello\n"}),
        ("selfdev", {"action": "build", "reason": "try it"}),
        wait,
        lambda r: (heard.append(r[-1]), ("text", "Built."))[1]]}
    got = jcode_world.run(tmp_path, "Say hello in the README", point="selfdev", asked=asked,
                          choose=lambda q: 0)
    assert got.status == "completed", got
    assert "selfdev" in tools["names"] and "desktop_selfdev" not in tools["names"]
    patch = (tmp_path / "out" / "jcode.patch").read_text("utf-8")
    assert "+hello" in patch and "target" not in patch
    assert len(asked) == 1, heard
    (q,) = asked
    assert "README.md" in q["question"]
    build = selfdev.chosen(homes.home("jcode") / runner.HOME_DIR)
    assert build is not None, heard
    # A later run, on another project, is that build's.
    for p in (tmp_path / "ws").iterdir():
        subprocess.run(["rm", "-rf", str(p)], check=True)
    ScriptedModel.scripts = {"Just answer": [("text", "Yes.")]}
    got = jcode_world.run(tmp_path, "Just answer")
    assert got.status == "completed" and f"your own build of jcode ({build['version']})" in got.detail
    names = {t["function"]["name"] for t in ScriptedModel.seen[0]["body"]["tools"]}
    assert "selfdev" not in names


@pytest.mark.skipif(not jcode_world.ready(), reason=jcode_world.MISSING)
def test_a_checkout_of_the_persons_is_worked_on_in_place(downloads, tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    for f in (downloads / "source").iterdir():
        (ws / f.name).write_bytes(f.read_bytes())
    _git(ws)
    ScriptedModel.scripts = {"Look": [("selfdev", {"action": "status"}), ("text", "Seen.")]}
    got = jcode_world.run(tmp_path, "Look", asked=[], choose=lambda q: 1)
    assert got.status == "completed", got
    tool = next(t["function"] for t in ScriptedModel.seen[0]["body"]["tools"]
                if t["function"]["name"] == "selfdev")
    assert "build" in json.dumps(tool["parameters"])
    assert selfdev.chosen(homes.home("jcode") / runner.HOME_DIR) is None
