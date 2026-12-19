# tests/host/test_host_second_connection.py
# Purpose: Checks that a host run's second connection (`harness host run --second-model`)
#   is saved with the run and given to exactly the entry steps that take two connections
#   (manifest models.max_connections, as Ralph Orchestrator's review does), never to the
#   others, and that a second connection on the run's own connection is refused before
#   anything starts.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from types import SimpleNamespace

from harness.cli import main
from harness.entries import run as entry_run
from harness.entries.manifest import PLATFORMS
from harness.host import workflow as hw
from tests.host import host_world
from tests.host.host_world import MODEL, World, _point, act

SECOND = "openai/gpt-6-luna"
WORKFLOW = {"format": hw.FORMAT, "name": "Research, then review", "start": "research",
            "nodes": [{"id": "research", "type": "entry", "entry": "researcher",
                       "entry_point": "report", "task": "Find out how it greets."},
                      {"id": "review", "type": "entry", "entry": "reviewers",
                       "entry_point": "review", "task": "Review the change."}],
            "edges": [{"from": "research", "to": "review"},
                      {"from": "review", "to": "end"}]}


def _reviewers_entry():
    m = SimpleNamespace(id="reviewers", name="Reviewers", kind="own-client",
                        summary="reviews", entry_points=[
                            _point("review", ("report", "report", True, "report.md"))],
                        models=SimpleNamespace(connections={"api_key": "proxy"},
                                               max_connections=2),
                        # What a machine must give it (harness.machines.fit): any platform.
                        platforms=tuple(PLATFORMS),
                        compute=SimpleNamespace(memory_mb=1024, gpu="none", machine=True, local=True),
                        sandbox=SimpleNamespace(needs=()),
                        exception=lambda connection, compute: None)
    return SimpleNamespace(id="reviewers", manifest=m)


# Returns: The World, with the entry that takes two connections listed, and every
#   run_entry call's keyword arguments recorded in the list returned.
def _world(tmp_path, monkeypatch) -> tuple[World, list[dict]]:
    w = World(tmp_path, monkeypatch)
    monkeypatch.setitem(host_world.CATALOG, "reviewers", _reviewers_entry())
    w.script = {"researcher": lambda n: act(outputs={"report": ("report", "report.md", "# R\n")}),
                "reviewers": lambda n: act(outputs={"report": ("report", "report.md", "# V\n")})}
    seen: list[dict] = []
    inner = entry_run.run_entry

    def spy(entry_id, entry_point_id, **kw):
        seen.append({"entry": entry_id, **kw})
        return inner(entry_id, entry_point_id, **kw)

    monkeypatch.setattr(entry_run, "run_entry", spy)
    return w, seen


def test_only_the_entries_that_take_two_are_given_the_second_connection(tmp_path, monkeypatch):
    w, seen = _world(tmp_path, monkeypatch)
    status = w.host(WORKFLOW, second_model=SECOND).start()
    assert status["outcome"] == "completed", status
    by = {s["entry"]: s for s in seen}
    assert "second" not in by["researcher"]
    assert by["reviewers"]["second"] == ("openai", SECOND)
    # On the run's one budget: the same ledger admits it as one call.
    assert by["reviewers"]["call_id"].startswith("entry-reviewers-")


def test_the_cli_saves_the_second_connection_and_refuses_the_runs_own(tmp_path, monkeypatch,
                                                                       capsys):
    _w, seen = _world(tmp_path, monkeypatch)
    wf = tmp_path / "wf.json"
    wf.write_text(json.dumps(WORKFLOW), encoding="utf-8")
    root = tmp_path / "host-runs"
    rc = main(["host", "run", str(wf), "--model", MODEL, "--second-model", "anthropic/other",
               "--runs-root", str(root), "--run-id", "same"])
    assert rc == 2 and "another connection" in capsys.readouterr().err
    assert not (root / "same").exists() and seen == []
    rc = main(["host", "run", str(wf), "--model", MODEL, "--second-model", SECOND,
               "--runs-root", str(root), "--run-id", "two"])
    capsys.readouterr()
    assert rc == 0
    settings = json.loads((root / "two" / "host" / "run.json").read_text(encoding="utf-8"))
    assert settings["second_model"] == SECOND
    assert [s.get("second") for s in seen] == [None, ("openai", SECOND)]
