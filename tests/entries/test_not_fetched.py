# tests/entries/test_not_fetched.py
# Purpose: What a run changed on a machine is never taken away there while nobody has it here (harness.entries.remote): its
#   folder stays when fetching fails, or when the connection breaks before the machine says that the run began, and the
#   person is told where it is.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

from harness.entries import remote
from tests.entries.test_remote_entries import machine, machine_root, on_machine  # noqa: F401 - its fixtures
from tests.entries.test_sbom_config_doc_entries import _ready

pytestmark = pytest.mark.skipif(not _ready("spec-kit"), reason="spec-kit is not installed here, or no sandbox")


# Returns: The outcome of a run of Spec Kit, which writes in the project, on the machine at ``root``, from ``run``.
def _spec_kit(root: Path, run: Path):
    for old in (root / "runs").glob("*"):
        shutil.rmtree(old)
    (run / "ws").mkdir(parents=True)
    (run / "ws" / "README.md").write_text("# x\n")
    return on_machine(root, "spec-kit", run, workspace=run / "ws", task="Set it up.\nintegration: claude\n", point="init")[0]


def test_the_folder_stays_when_fetching_fails(machine, tmp_path, monkeypatch):  # noqa: F811
    real = remote.LocalTransport.run

    def run(self, command, **kw):
        if "pack" in shlex.split(command):
            return subprocess.CompletedProcess(command, 255, b"", b"no route to host")
        return real(self, command, **kw)

    monkeypatch.setattr(remote.LocalTransport, "run", run)
    out = _spec_kit(machine, tmp_path / "one")
    (left,) = (machine / "runs").iterdir()
    assert list(left.glob("places/*/.specify")) and out.status != "completed"
    assert len([p for p in out.problems if str(left) in p and "delete it when you do not need it" in p]) == 1, out
    monkeypatch.setattr(remote.LocalTransport, "run", real)
    assert _spec_kit(machine, tmp_path / "two").status == "completed" and not list((machine / "runs").iterdir())


def test_the_folder_stays_when_nobody_knows_whether_it_began(machine, tmp_path, monkeypatch):  # noqa: F811
    real, said = remote._event, []

    def event(session):
        said.append(real(session))
        if len(said) > 1:
            return said[-1]
        real(session)           # (It went on to its end meanwhile.)
        return {}

    monkeypatch.setattr(remote, "_event", event)
    out = _spec_kit(machine, tmp_path / "one")
    (left,) = (machine / "runs").iterdir()
    assert said[0]["event"] == "started" and list(left.glob("places/*/.specify"))
    assert out.status == "failed" and str(left) in out.detail, out


# A machine that refuses says so: nothing ran, so nothing stays.
def test_nothing_stays_of_a_run_the_machine_refused(machine, tmp_path, monkeypatch):  # noqa: F811
    real = remote._event

    def event(session):
        real(session), real(session)
        return {"event": "refused", "reason": "it has no sandbox"}

    monkeypatch.setattr(remote, "_event", event)
    out = _spec_kit(machine, tmp_path / "one")
    assert out.status == "failed" and "did not start on the machine: it has no sandbox" in out.detail, out
    assert not list((machine / "runs").iterdir())
