# tests/entries/test_hermes_agent_terminal.py
# Purpose: What a person may ask of Hermes Agent beyond a task: the lines above it (its own chat
#   options, where its commands run, another command of its terminal) and what each refuses; its
#   terminal, jailed, with a person typing in it (a message answered by a stand-in model, a line
#   after "!" checked by Haskap first, an earlier session gone on with, another of its commands); its
#   commands in a container of an image; and its Modal and Daytona sandboxes, asked for first, with
#   the working copy sent and what changed brought back, against stand-ins of both services.
# Used by: pytest (scripts/run_tests.py collects it). The jailed runs are skipped where Hermes Agent
#   is not installed or no sandbox can start; the container's where Haskap's daemon cannot.

from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import sys
import types
from pathlib import Path

import pytest
import yaml

from adapters._shared import terminal
from adapters.hermes_agent_adapter import choices, runner
from harness.entries import accounts, homes, needs
from harness.runtime import toolchains
from tests.entries import test_hermes_agent_adapter as hermes
from tests.entries import test_mini_swe_agent_adapter as mini
from tests.support import preview_run
from tests.support.terminal_talk import plain, talk

jailed = pytest.mark.skipif(not hermes._ready(), reason="Hermes Agent is not installed here, or no "
                                                        "sandbox")
screen = pytest.mark.skipif(
    not hermes._ready() or not sys.platform.startswith("linux") or toolchains.ttyd() is None,
    reason="Hermes Agent or ttyd is not installed here, or no sandbox")


def test_the_lines_above_a_task_give_its_own_options_and_its_place():
    got = choices.choices('options: --resume latest --skills "a,b"\nenvironment: docker\n\nFix it.\n'
                          "options: this one is the task's", False)
    assert got["options"] == ["--resume", "latest", "--skills", "a,b"]
    assert got["place"] == ("docker", choices.IMAGE)
    assert got["task"] == "Fix it.\noptions: this one is the task's"
    assert choices.choices("Environment: modal python:3.13\nGo", False)["place"] == (
        "modal", "python:3.13")
    assert choices.choices("command: hermes sessions list", True)["command"] == ["sessions", "list"]
    assert choices.choices("options: --tui", True)["options"] == ["--tui"]
    for text, opened, why in (
            ("options: --model=x\nGo", False, "chosen in Haskap"),
            ("options: -mx\nGo", False, "chosen in Haskap"),
            ("options: --yolo\nGo", True, "safety check"),
            ("options: --safe-mode\nGo", True, "safety check"),
            ("options: --format text\nGo", False, "use its terminal"),
            ("options: 'x\nGo", False, "cannot be read"),
            ("command: chat --provider openai", True, "chosen in Haskap"),
            ("command: sessions list\nGo", True, "no task"),
            ("command: sessions list", False, "terminal"),
            ("environment: ssh me@there\nGo", False, "environment: is local"),
            ("environment: docker -v/:/x\nGo", False, "environment: is local")):
        with pytest.raises(ValueError, match=why):
            choices.choices(text, opened)


# "advisors:" names other models of the run's connection, "advice:" when they are asked.
def test_the_models_that_advise_it_come_from_the_task(tmp_path, monkeypatch):
    got = choices.choices("advisors: gpt-5.4, openai/o3 gpt-5.4\nadvice: every 3 steps\nGo", False)
    assert (got["advisors"], got["advice"], got["task"]) == (["gpt-5.4", "openai/o3"], "every_n:3", "Go")
    for text, advice in (("advice: once\nGo", "user_turn"), ("advice: every step\nGo", "per_iteration")):
        assert choices.choices(text, False)["advice"] == advice
    for text in ("advisors: a;b\nGo", "advice: sometimes\nGo", "advice: every 0 steps\nGo"):
        with pytest.raises(ValueError, match=text.split(":")[0]):
            choices.choices(text, False)
    monkeypatch.setattr(homes, "home", lambda _id: tmp_path / "kept")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    ctx = hermes._ctx(tmp_path)
    hermes._python_of(ctx)
    route, own = ctx.model.split("/", 1)
    Path(ctx.inputs["task"]).write_text(f"advisors: gpt-5.4, {route}/o3, {own}\nGo.\n", encoding="utf-8")
    plan = runner.RUNNER.prepare(ctx)
    line = hermes._inner(plan)
    assert line[-2:] == ("-m", "moa:advisors")
    # Each on the run's own connection; its own model needs no word for itself.
    assert plan.role_models == {"gpt-5.4": "gpt-5.4", "o3": "o3"}
    conf = yaml.safe_load((ctx.scratch / "hermes-home" / "config.yaml").read_text(encoding="utf-8"))
    preset = conf["moa"]["presets"]["advisors"]
    assert [m["model"] for m in preset["reference_models"]] == ["gpt-5.4", "o3", own]
    assert preset["aggregator"] == {"provider": "custom", "model": own}


def test_its_launch_takes_the_lines_and_its_configuration_names_the_place(tmp_path, monkeypatch):
    monkeypatch.setattr(homes, "home", lambda _id: tmp_path / "kept")
    monkeypatch.setattr(accounts, "env_for", lambda _m: {})
    ctx = hermes._ctx(tmp_path)
    hermes._python_of(ctx)
    Path(ctx.inputs["task"]).write_text(
        "options: --resume latest\nenvironment: docker alpine:3\nWrite it.\n", encoding="utf-8")
    plan = runner.RUNNER.prepare(ctx)
    line = hermes._inner(plan)
    assert line[-2:] == ("--resume", "latest") and "--oneshot" in line
    own = Path(line[line.index("--query-file") + 1])
    assert own.read_text(encoding="utf-8") == "Write it.\n"
    conf = yaml.safe_load((ctx.scratch / "hermes-home" / "config.yaml").read_text(encoding="utf-8"))
    assert conf["terminal"]["backend"] == "docker" and conf["terminal"]["docker_image"] == "alpine:3"
    assert conf["terminal"]["docker_mount_cwd_to_workspace"] is True
    assert plan.container_daemon is True and "HASKAP_HERMES_SEND" not in plan.env
    # Its working copy, as before: no container daemon is started for it.
    Path(ctx.inputs["task"]).write_text("Write it.\n", encoding="utf-8")
    plan = runner.RUNNER.prepare(ctx)
    assert plan.container_daemon is False
    conf = yaml.safe_load((ctx.scratch / "hermes-home" / "config.yaml").read_text(encoding="utf-8"))
    assert "terminal" not in conf
    # A sandbox elsewhere needs the person's own account; with it, their working copy is named.
    Path(ctx.inputs["task"]).write_text("environment: daytona\nWrite it.\n", encoding="utf-8")
    with pytest.raises(ValueError, match="connect Daytona"):
        runner.RUNNER.prepare(ctx)
    monkeypatch.setattr(accounts, "env_for", lambda _m: {"DAYTONA_API_KEY": "not-real-0000"})
    plan = runner.RUNNER.prepare(ctx)
    assert plan.env["HASKAP_HERMES_SEND"] == str(ctx.workspace)
    assert "hermes-agent[daytona]" in plan.argv
    Path(ctx.inputs["task"]).write_text("options: --resume latest\n", encoding="utf-8")
    with pytest.raises(ValueError, match="needs a task"):
        runner.RUNNER.prepare(ctx)


# Its Mixture of Agents, for real: the model the task names gives its advice first, with no tool of its
# own, and the run's model does the work with it.
@screen
def test_another_model_advises_it(tmp_path):
    with _around(tmp_path, [None]):
        got = hermes.run_once(tmp_path, hermes.StandIn, hermes.Checker(),
                              task="advisors: gpt-5.4\nSay hello.\n")
        paths = [s["path"] for s in hermes.StandIn.seen]
        asked = [s["body"] for s in hermes.StandIn.seen if s["path"] == "/chat/completions"]
    assert got.status == "completed", got
    advice = [b for b in asked if "reference advisor in a Mixture of Agents" in json.dumps(b["messages"])]
    assert advice and {b["model"] for b in advice} == {"gpt-5.4"}, (
        [b["model"] for b in asked], paths)
    assert not any(b.get("tools") for b in advice)
    worked = [b for b in asked if b.get("tools")]
    assert worked and {b["model"] for b in worked} == {"gpt-4.1-mini"}
    assert "Done: hello.txt is written." in json.dumps(worked[-1]["messages"])


# Haskap's home for it and its accounts, standing in, around the runs of one test.
@contextlib.contextmanager
def _around(tmp_path: Path, steps: list, connected: dict | None = None):
    hermes.StandIn.seen, hermes.StandIn.searched, hermes.StandIn.steps = [], [], steps
    hermes.Checker.asked = []
    with hermes.haskap(tmp_path / "config", tmp_path / "kept", connected or {}):
        yield


@screen
def test_its_terminal_answers_a_person_and_checks_what_they_type(tmp_path):
    with _around(tmp_path, [None]):
        asked = hermes.Checker.asked
        with preview_run.serving("hermes-agent", "terminal", tmp_path, "Say hello.", terminal.PORT,
                                 model=hermes.StandIn, checker=hermes.Checker()) as page:
            drawn = talk(page, terminal.PORT, (
                (b"Done: hello.txt is written.", b"!echo mine > typed.txt; echo TYPED-$((40+2))\r"),
                (b"TYPED-42", b"!touch blocked.txt\r"),
                (b"did not allow", b"/exit\r"), (b"", b"")), wait=240)
            page.run.join(90)
            assert not page.run.is_alive(), plain(drawn)[-3000:]
        assert page.outcome.status == "completed", (page.outcome, plain(drawn)[-3000:])
        assert (tmp_path / "ws" / "typed.txt").read_text(encoding="utf-8") == "mine\n"
        assert not (tmp_path / "ws" / "blocked.txt").exists()
        assert any("typed.txt" in a for a in asked) and "touch blocked.txt" in asked
        # That session is kept: a later run goes on with it, and its commands list it.
        first = len(hermes.StandIn.seen)
        again = tmp_path / "again"
        got = hermes.run_once(again, hermes.StandIn, hermes.Checker(),
                              task="options: --resume latest\nAnd again.\n")
        assert got.status == "completed", got
        said = json.dumps([s["body"].get("messages") for s in hermes.StandIn.seen[first:]])
        assert "Say hello." in said and "And again." in said
        # So is one that a later run began, by its own name, in a run after that.
        got = hermes.run_once(tmp_path / "new", hermes.StandIn, hermes.Checker(),
                              task="Another day.\n")
        assert got.status == "completed", got
        with contextlib.closing(sqlite3.connect(tmp_path / "kept" / "state.db")) as con:
            made = con.execute("SELECT id FROM sessions ORDER BY started_at DESC").fetchone()[0]
        first = len(hermes.StandIn.seen)
        got = hermes.run_once(tmp_path / "more", hermes.StandIn, hermes.Checker(),
                              task=f"options: --resume {made}\nAnd more.\n")
        assert got.status == "completed", got
        said = json.dumps([s["body"].get("messages") for s in hermes.StandIn.seen[first:]])
        assert "Another day." in said and "And more." in said and "Say hello." not in said
        third = tmp_path / "third"
        third.mkdir()
        with preview_run.serving("hermes-agent", "terminal", third, "command: sessions list",
                                 terminal.PORT, model=hermes.StandIn,
                                 checker=hermes.Checker()) as page:
            # Its answer stays to be read, and its next command is typed there; one that would leave
            # the safety check out is not run.
            drawn = talk(page, terminal.PORT, (
                (b"hermes>", b"chat --yolo\r"), (b"safety check", b"sessions --help\r"),
                (b"usage: hermes sessions", b""), (b"hermes>", b"exit\r")), wait=120)
            page.run.join(60)
        assert page.outcome.status == "completed", page.outcome
        assert "Traceback" not in plain(drawn) and made in plain(drawn), plain(drawn)[-3000:]


@jailed
@pytest.mark.skipif(bool(needs.problem("container-daemon")) or not Path("/usr/bin/busybox").is_file(),
                    reason="no container daemon or busybox here")
def test_its_commands_run_in_a_container_of_the_image_it_is_told(tmp_path):
    # (An image made here: a test reaches no registry.)
    ref = "localhost/haskap/hermes-tiny:1"
    mini._tiny_instance_image(tmp_path, ref, entry="hermes-agent", bash=True)
    steps = [("terminal", {"command": "cat /testbed/app.txt > in.txt; pwd >> in.txt; "
                                      "env | grep -c -e HASKAP -e hx- >> in.txt"}),
             ("terminal", {"command": "touch blocked.txt"}), None]
    with _around(tmp_path, steps):
        got = hermes.run_once(tmp_path, hermes.StandIn, hermes.Checker(),
                              task=f"environment: docker {ref}\nLook.\n")
    told = hermes.tool_results(hermes.StandIn.seen)
    assert got.status == "completed", (got, told)
    lines = (tmp_path / "ws" / "in.txt").read_text(encoding="utf-8").split()
    assert lines == ["original", "/workspace", "0"], (lines, told)
    assert not (tmp_path / "ws" / "blocked.txt").exists()


# Its Modal and Daytona backends' own Python packages, answered here: a sandbox is a folder of the
# computer the test runs on, its commands run there with "/workspace" and "/tmp" read as folders of it.
class _Box:
    def __init__(self, root: Path) -> None:
        self.root, self.ended = root, 0
        (root / "tmp").mkdir(parents=True)

    def run(self, line: str, given: bytes | None = None):
        import subprocess

        line = re.sub(r"(?<![\w./])/(workspace|tmp)\b", lambda m: str(self.root / m[1]), line)
        return subprocess.run(["bash", "-c", line], input=given, capture_output=True, check=False)


# Returns: One of its backend classes as haskap_away changes it, a class of the test's with the same
#   methods in place of the real one, whose sandbox is ``box``.
def _backend(monkeypatch, tmp_path: Path, box: _Box, service: str, say):
    monkeypatch.syspath_prepend(str(Path(runner.__file__).parent / "startup"))
    monkeypatch.syspath_prepend(str(runner.SHARED))
    import away
    import haskap_ask_mcp
    import haskap_away

    monkeypatch.setattr(away, "_asked", {})
    asked = []
    monkeypatch.setattr(haskap_ask_mcp, "ask", lambda q, *a: asked.append(q) or {
        "answered": True, "answer": say})
    monkeypatch.setenv("HASKAP_HERMES_SEND", str(tmp_path / "ws"))
    monkeypatch.setenv("HASKAP_HERMES_LIFE", "28800")
    seen = {}

    class Own:
        def __init__(self, image, modal_sandbox_kwargs=None):
            seen.update(modal_sandbox_kwargs or {})
            self._sandbox = types.SimpleNamespace(
                process=types.SimpleNamespace(exec=self._there),
                fs=types.SimpleNamespace(
                    upload_file=lambda a, b: (box.root / b.lstrip("/")).write_bytes(
                        Path(a).read_bytes()),
                    download_file=lambda a, b: Path(b).write_bytes(
                        (box.root / a.lstrip("/")).read_bytes())))
            self.init_session()

        def _there(self, line, timeout):
            got = box.run(line)
            return types.SimpleNamespace(exit_code=got.returncode, result=got.stderr.decode())

        def _exec(self, cmd, *, timeout, stdin=None, fail_label=None, capture=False):
            got = box.run(cmd, stdin.encode() if stdin else None)
            assert got.returncode == 0, got.stderr
            return got.stdout.decode() if capture else None

        def init_session(self):
            seen["there"] = sorted(p.name for p in (box.root / "workspace").iterdir())

        def _run_bash(self, line):
            box.run(f"cd /workspace && {line}")
            return types.SimpleNamespace(_cancel_fn=lambda: seen.update(cancelled=True))

        def cleanup(self):
            box.ended += 1
            self._sandbox = None

    haskap_away._kept(Own, getattr(haskap_away, service))
    return Own, asked, seen


@pytest.mark.skipif(sys.platform == "win32", reason="its stand-in sandbox is a Unix folder")
@pytest.mark.parametrize("service", ["_Modal", "_Daytona"])
def test_a_sandbox_elsewhere_is_asked_for_and_its_work_comes_back(tmp_path, monkeypatch, service):
    ws, box = tmp_path / "ws", _Box(tmp_path / "box")
    (ws / "src").mkdir(parents=True)
    (ws / "src" / "a.txt").write_text("ours\n", encoding="utf-8")
    (ws / "src" / "same.txt").write_text("same\n", encoding="utf-8")
    (ws / "old.txt").write_text("old\n", encoding="utf-8")
    own, asked, seen = _backend(monkeypatch, tmp_path, box, service, "Yes, start it")
    env = own("python:3.13")
    assert len(asked) == 1 and service[1:] in asked[0] and "3 files" in asked[0]
    assert seen["there"] == ["old.txt", "src"]
    assert seen.get("timeout") == (28800 if service == "_Modal" else None)
    # What the person changes here meanwhile stays, where the sandbox did not touch it.
    env._run_bash("echo fixed > src/a.txt; mkdir new; echo x > new/b; ln -s b new/l; rm old.txt; "
                  "ln -s /etc/passwd out")
    (ws / "src" / "same.txt").write_text("changed here\n", encoding="utf-8")
    env.cleanup()
    assert box.ended == 1 and (ws / "src" / "a.txt").read_text(encoding="utf-8") == "fixed\n"
    assert (ws / "src" / "same.txt").read_text(encoding="utf-8") == "changed here\n"
    assert (ws / "new" / "b").is_file() and (ws / "new" / "l").is_symlink()
    assert not (ws / "old.txt").exists() and not (ws / "out").is_symlink()
    # A second one is not asked for again; one that is interrupted gives its work back first.
    env = own("python:3.13")
    env._run_bash("echo late > late.txt")._cancel_fn()
    assert len(asked) == 1 and seen["cancelled"]
    assert (ws / "late.txt").read_text(encoding="utf-8") == "late\n"


@pytest.mark.skipif(sys.platform == "win32", reason="its stand-in sandbox is a Unix folder")
def test_no_sandbox_elsewhere_starts_without_the_persons_yes(tmp_path, monkeypatch):
    (tmp_path / "ws").mkdir()
    own, asked, seen = _backend(monkeypatch, tmp_path, _Box(tmp_path / "box"), "_Modal", "No")
    for _ in range(2):
        with pytest.raises(RuntimeError, match="did not say yes"):
            own("python:3.13")
    assert len(asked) == 1 and "there" not in seen


# (Its own backends keep the parts Haskap changes: read from its source, which is not installed with
# either service's client.)
def test_its_backends_have_what_haskap_changes():
    import ast

    src = hermes._source() / "tools" / "environments"
    for name, cls, used in (("modal.py", "ModalEnvironment", {"_exec", "_run_bash", "cleanup"}),
                            ("daytona.py", "DaytonaEnvironment", {"_run_bash", "cleanup"})):
        tree = ast.parse((src / name).read_text(encoding="utf-8"))
        [made] = [n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == cls]
        assert used <= {n.name for n in made.body if isinstance(n, ast.FunctionDef)}
        text = ast.unparse(made)
        assert "self.init_session()" in text and "self._sandbox" in text and "cancel_fn=cancel" in text
