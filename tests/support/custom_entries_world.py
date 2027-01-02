# tests/support/custom_entries_world.py
# Purpose: What tests of custom entries share: the worked example as an entry in the person's
#   folder, approved or not, and whether this computer's sandbox starts.
# Used by: tests/custom_entries, tests/ui/test_custom_entries_ui.py.

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from harness import paths
from harness.custom_entries import folder, store
from harness.entries import install
from tests.entries.test_run_entry import _bwrap_works, _exec_check_works

EXAMPLE = Path(folder.__file__).parent / "example" / "word-count"

# Whether this computer can really hold an entry in its sandbox, every command checked.
needs_sandbox = pytest.mark.skipif(not (_bwrap_works() and _exec_check_works()),
                                   reason="this computer's sandbox for entries does not start")


# Puts the worked example into the person's folder as ``slug``. Returns: its folder.
def put(slug: str = "word-count", **changed: str) -> Path:
    where = folder.root() / slug
    paths.guard_write(where)
    shutil.copytree(EXAMPLE, where)
    for rel, text in changed.items():
        (where / rel).write_text(text, encoding="utf-8")
    return where


# Replaces ``old`` with ``new`` in file ``rel`` of the entry in ``where``.
def change(where: Path, rel: str, old: str, new: str) -> None:
    path = Path(where) / rel
    text = path.read_text(encoding="utf-8")
    assert old in text, (rel, old)
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


# Approves entry ``slug`` as it is (put there when it is not) and says its checks passed, without
#   running them; from ``origin`` and ``sender`` when given.
def usable(slug: str = "word-count", origin: str = "", sender: str = "") -> store.View:
    if not (folder.root() / slug).is_dir():
        put(slug)
    if origin:
        store.came_from(slug, origin, sender)
    v = store.approve(slug, store.view(slug).digest)
    store.checked(slug, v.digest, [])
    return store.view(slug)


# Installs entry ``entry_id`` as its pin says, in the test's data: with uv where this session has
#   it (or $HASKAP_TEST_UV names one), else with Python's own venv in its place, which is the same
#   for an entry with no packages.
def installed(entry_id: str, monkeypatch) -> None:
    from harness.entries import registry

    with_uv(monkeypatch)
    install.install(registry.get(entry_id))


# Lets install find a uv here (installed, above, says which). Returns: whether it is a real one.
def with_uv(monkeypatch) -> bool:
    uv = install.toolchains.uv() or os.environ.get("HASKAP_TEST_UV")
    if uv:
        monkeypatch.setattr(install.toolchains, "uv", lambda: Path(uv))
        return True

    def venv(entry, _uv, work: Path, _tmp: Path, index_url: str = "") -> None:
        text = (entry.adapter_dir / "requirements.lock").read_text(encoding="utf-8")
        if any(x.strip() and not x.startswith("#") for x in text.splitlines()):
            pytest.skip("needs uv for an entry with packages")
        subprocess.run([install.python_for("3.12"), "-m", "venv", "--without-pip",
                        str(work / "venv")], check=True)
        install.jail_hook(work / "venv")

    monkeypatch.setattr(install.toolchains, "uv", lambda: Path("uv"))
    monkeypatch.setattr(install, "_venv_into", venv)
    return False


# Replaces the coding agent's turns by ``turns`` (functions of the working copy and the step's
#   task, called in order, or with ``whole`` of everything its run is given): no model is asked. Every
#   other entry really runs.
# Returns: The tasks the agent was given.
def scripted_agent(monkeypatch, *turns, whole: bool = False) -> list[str]:
    from harness.entries import run as entry_run
    from harness.entries.contract import Outcome

    real, seen, left = entry_run.run_entry, [], list(turns)

    def run_entry(entry_id, point, **kw):
        if entry_id not in ("claude-code", "codex"):
            return real(entry_id, point, **kw)
        task = Path(kw["inputs"]["task"]).read_text(encoding="utf-8")
        seen.append(task)
        if whole:
            left.pop(0)(kw)
        else:
            left.pop(0)(Path(kw["workspace"]), task)
        for event in ({"event": "adapter_started", "commit": "abc", "connection": "api_key",
                       "model": kw["model"]},
                      {"event": "adapter_finished", "status": "completed", "detail": "",
                       "outputs": [], "problems": []}):
            kw["on_event"]({**event, "entry_id": entry_id, "entry_point": point,
                            "grant_id": "g"})
        return Outcome(status="completed")

    monkeypatch.setattr(entry_run, "run_entry", run_entry)
    return seen


# Runs host workflow ``wf`` on a copy of folder ``repo`` ("" for none) as `harness host run`
#   does, in this process. Returns: (its exit code, its run folder).
def host_run(base: Path, wf: dict, repo="", run_id: str = "host-20260101-000000-abcdef"
             ) -> tuple[int, Path]:
    import json

    from harness.cli import main

    base.mkdir(parents=True, exist_ok=True)
    (base / "wf.json").write_text(json.dumps(wf), encoding="utf-8")
    code = main(["host", "run", str(base / "wf.json"), "--model", "anthropic/claude-haiku-4-5",
                 "--runs-root", str(base / "runs"), "--run-id", run_id, "--max-usd", "1",
                 "--no-search", *(["--repo", str(repo)] if repo else [])])
    return code, base / "runs" / run_id


# A runner that starts ``argv`` (Python text for a list, with ctx in scope).
RUNNER = '''from harness.entries.contract import LaunchPlan, Outcome


class Runner:
    def prepare(self, ctx):
        return LaunchPlan(argv=tuple(str(a) for a in {argv}), env={env}, chdir=ctx.scratch)

    def interpret(self, ctx, returncode, outputs, problems):
        done = returncode == 0 and not problems
        return Outcome(status="completed" if done else "failed", outputs=outputs,
                       problems=problems, detail=f"ended with {{returncode}}")


RUNNER = Runner()
'''


# Writes entry ``slug`` into the person's folder: ``manifest`` (its fields over a plain one with the
#   entry point "go" that takes a task and makes out.txt), ``argv`` its runner starts, and
#   ``files`` ({path: text or bytes}; a path that starts with "+" may be run).
# Returns: Its folder.
def write(slug: str, manifest: dict | None = None, argv: str = "", files: dict | None = None,
          env: str = "{}") -> Path:
    import yaml

    where = folder.root() / slug
    paths.guard_write(where)
    doc = {"schema": 1, "name": slug.replace("-", " ").capitalize(),
           "summary": "Does one thing for a test and writes what it saw.",
           "outcome": "See what a tool can do",
           "entry_points": [{"id": "go", "summary": "Writes out.txt.", "argv": ["go"],
                             "inputs": [{"name": "task", "kind": "task", "required": False}],
                             "outputs": [{"name": "said", "kind": "document", "glob": "out.txt"}],
                             "timeout_s": 120}],
           "models": {"protocol": "none"}, "risk": {"reasons": ["A test's own tool."]},
           **(manifest or {})}
    every = {"README.md": "# A test's tool\n", "adapter/manifest.yaml": yaml.safe_dump(doc),
             "tests/go/task.md": "Go.\n", **(files or {})}
    if argv:
        every["adapter/runner.py"] = RUNNER.format(argv=argv, env=env)
    if (doc.get("install") or {}).get("method", "pip-venv") == "pip-venv" \
            and "adapter/requirements.lock" not in every:
        every["adapter/requirements.lock"] = "# none\n"
    for rel, data in every.items():
        path = where / rel.removeprefix("+")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data.encode() if isinstance(data, str) else data)
        path.chmod(0o755 if rel.startswith("+") else 0o644)
    return where
