"""Setup duration reporting preserves sequential order and failure semantics."""
from types import SimpleNamespace

import pytest

from harness import install, setup_cli


def args(required_only=False):
    return SimpleNamespace(required_only=required_only, no_start=True, no_browser=True,
                           port=None, restart=False)


# The popular catalog entries setup installs by default: a stand-in that records what it was
# asked for and installs nothing (tests/entries/test_install_queue.py checks the real one).
@pytest.fixture(autouse=True)
def entries_asked(monkeypatch):
    asked = []
    monkeypatch.setattr(setup_cli, 'install_entries', lambda names: asked.append(names) or 0)
    return asked


# A default run installs the popular catalog entries after the runtimes; --required-only none.
def test_a_default_run_installs_the_popular_entries_and_required_only_none(
        monkeypatch, capsys, entries_asked):
    monkeypatch.setattr(install, 'components', list)
    monkeypatch.setattr(install, 'missing_required', lambda found: [])
    assert setup_cli._run(args()) == 0
    assert entries_asked == [[setup_cli.ENTRIES_POPULAR]]
    assert "those Haskap's own agents need" in capsys.readouterr().out
    entries_asked.clear()
    assert setup_cli._run(args(required_only=True)) == 0
    assert entries_asked == []
    assert 'With --required-only setup installs none of them' in capsys.readouterr().out


@pytest.mark.parametrize('ok', [True, False])
def test_optional_install_reports_elapsed_time_without_changing_result(monkeypatch, capsys, ok):
    components = [install.Component(name, name, False, 'test', 'missing', installable=True)
                  for name in ('node', 'documents')]
    calls = []
    monkeypatch.setattr(install, 'components', lambda: components)
    monkeypatch.setattr(install, 'missing_required', lambda found: [])

    def run(cid):
        calls.append(cid)
        return ok, 'verified install' if ok else 'refused digest'

    monkeypatch.setattr(install, 'install_component', run)
    ticks = iter([10, 12.25, 20, 25.5])
    monkeypatch.setattr(setup_cli.time, 'monotonic', lambda: next(ticks))
    assert setup_cli._run(args()) == 0
    assert calls == ['node', 'documents']
    text = capsys.readouterr().out
    state = 'completed' if ok else 'failed'
    assert f'node: {state} in 2.2s' in text
    assert f'documents: {state} in 5.5s' in text
    assert ('Not installed:' in text) is not ok
    assert ('refused digest' in text) is not ok


def test_required_install_is_timed_even_in_required_only_mode(monkeypatch, capsys):
    component = install.Component('git', 'git', True, 'test', 'missing', installable=True)
    installed = []
    monkeypatch.setattr(install, 'components', lambda: [component])
    monkeypatch.setattr(install, 'missing_required', lambda found: [] if installed else found)
    monkeypatch.setattr(install, 'install_component', lambda cid: (installed.append(cid) or True, 'verified git'))
    ticks = iter([1, 4])
    monkeypatch.setattr(setup_cli.time, 'monotonic', lambda: next(ticks))
    assert setup_cli._run(args(required_only=True)) == 0
    assert installed == ['git']
    assert 'git: completed in 3.0s' in capsys.readouterr().out


def test_interrupted_install_never_reports_completed(monkeypatch, capsys):
    component = install.Component('documents', 'documents', False, 'test', 'missing', installable=True)
    monkeypatch.setattr(install, 'components', lambda: [component])
    monkeypatch.setattr(install, 'missing_required', lambda found: [])

    def interrupt(cid):
        raise KeyboardInterrupt

    monkeypatch.setattr(install, 'install_component', interrupt)
    assert setup_cli.cmd_run(args()) == 130
    text = capsys.readouterr().out
    assert 'Interrupted' in text
    assert 'completed in' not in text