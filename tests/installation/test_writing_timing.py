"""Writing stage diagnostics never label failure or interruption as success."""
import pytest

from harness.writing import install


@pytest.mark.parametrize("error", [None, ValueError, KeyboardInterrupt])
def test_stage_reports_duration_and_actual_outcome(monkeypatch, capsys, error):
    ticks = iter([10, 12.5])
    monkeypatch.setattr(install.time, "monotonic", lambda: next(ticks))

    def run():
        with install._stage("test"):
            if error:
                raise error("stop")

    if error:
        with pytest.raises(error):
            run()
    else:
        run()
    output = capsys.readouterr().out
    expected = "failed or interrupted" if error else "completed"
    assert f"Writing: test: {expected} in 2.5s" in output
    assert ("completed" in output) is (error is None)