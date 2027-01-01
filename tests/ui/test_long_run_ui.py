# tests/ui/test_long_run_ui.py
# Purpose: Checks the page of a run that did very much, in a real Chrome (page/activity_panel.js paReader,
#   page/conversation_run.js crRun): where it stands and the last it did are shown at once, all it did before
#   that arrives by itself, whole and in order, also when the connection is lost on the way and while the run
#   goes on; and however often it is asked for, a run is read by one reader.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from harness.entries import signals
from harness.record import events
from harness.ui import host_runs
from tests.journeys.test_ui_journey import CHROME
from tests.support import host_records as hr
from tests.support import signin
from tests.support.browser import Page

pytestmark = [pytest.mark.browser, pytest.mark.skipif(CHROME is None, reason="no headless Chrome here")]

RID = "host-20261201-100000-0000f1"
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
# Every request of the page's, by what follows /live; one for older events waits for `go`, and the second fails once.
WATCHED = """const own = api; window.asked = []; window.go = null; let n = 0;
api = async (p, o) => { const live = p.split('/live')[1];
  if (/^\\/api\\/entry-runs\\/[^/]+$/.test(p)) asked.push('run');
  if (live != null) asked.push(live.split('=')[0]);
  if (live && live.startsWith('?before=')) { if (!window.go) await until(() => window.go, 30000); if (++n === 2) throw new Error('away'); }
  return own(p, o); }; return 1"""


# A run at work whose first step did ``many`` things and whose second does some still, one line of each thousand
# written late. Returns: its folder.
def _long(root, many: int):
    wf = hr.plan_workflow("Read it all")
    wf["nodes"].insert(1, {**wf["nodes"][0], "id": "read", "label": "Read it"})
    wf["edges"][:2] = [{"from": "report", "to": "read"}, {"from": "read", "to": "check", "when": ["completed"]}]
    d = hr.write_run(root, RID, wf=wf, pid=hr.live_pid())
    first, second = "report", "read"
    at = lambda n: (T0 + timedelta(seconds=n)).isoformat()
    row = lambda node, n, event, **kw: {"ts": at(n), "run_id": RID, "event": event, "ticket_id": RID, "state": node,
                                        "entry_id": "mini-swe-agent", "entry_point": "solve", **kw}
    rows = [row(first, 1, "adapter_started", grant_id="g1", connections=[])]
    rows += [row(first, 5 if n % 1000 == 700 else n + 2, "adapter_signal", signal="file", path=f"workspace/f{n}.py",
                 change="added", size=1, lines_added=1, lines_removed=0) for n in range(many)]
    rows += [row(first, many + 3, "adapter_finished", status="completed", grant_id="g1"),
             row(second, many + 4, "adapter_started", grant_id="g2", connections=[])]
    rows += [row(second, many + 5 + n, "adapter_signal", signal="log", text=f"line {n}") for n in range(600)]
    with open(d / "audit.jsonl", "a", encoding="utf-8") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in rows)
    return d, first, second


def _opened(journey, tmp_path, monkeypatch):
    monkeypatch.setattr(host_runs, "_drives", lambda _pid, _rid: True)
    page = Page(tmp_path / "chrome")
    signin.open_signed_in(page, journey, "/")
    page.js(WATCHED)
    page.js(f"location.hash = '#entryrun/{RID}'; await until(() => typeof wsNow !== 'undefined' && wsNow.run && wsNow.run.v, 30000);"
            " wsOpen('activity'); await until(() => document.querySelector('[data-part=activity-line][data-kind=step]'), 30000); return 1")
    return page


def test_the_last_of_a_long_run_is_shown_at_once_and_the_rest_arrives(journey, tmp_path, monkeypatch):
    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    d, first, second = _long(state.host_runs_root, 4700)
    page = _opened(journey, tmp_path, monkeypatch)
    shown = """() => { const list = document.querySelector('[data-part=ws-activity]') || document.querySelector('[data-part=activity-list]').parentNode;
      const wait = list.querySelector('[data-part=activity-loading]'), line = n => { const x = list.querySelector('[data-part=activity-line][data-node="' + n + '"]'); return x && x.innerText; };
      return {wait: !!wait && !!wait.querySelector('.ui-arc'), has: wsNow.run.act.all.length, first: line('FIRST'), second: line('SECOND')}; }""".replace("FIRST", first).replace("SECOND", second)
    try:
        # The step at work and the one before it, with how long it took; what that one did is on its way, and it is said.
        got = page.js(f"return ({shown})()")
        assert got["wait"] and got["has"] == 500 + 3 and got["first"] and got["second"], got
        assert "1 h 18 min" in got["first"], got
        # What is written meanwhile comes too.
        hr.append(d, *(events.AdapterSignal(ticket_id=RID, state=second, entry_id="mini-swe-agent", signal="file", path="workspace/new.py",
                                            change="added", size=1, lines_added=1, lines_removed=0) for _ in range(3)))
        page.js("window.go = 1; await until(() => !wsNow.run.act.loading, 30000); return 1")
        page.js("await until(() => !document.querySelector('[data-part=activity-loading]'), 10000); return 1")
        told = page.js("return wsNow.run.act.all.map(e => e.id)")
        whole = [e["id"] for e in signals.collect(d)["events"]]
        assert len(told) == len(set(told)) and set(told) == set(whole)
        assert [x for x in whole if x in set(told[:5303])] == told[:5303]
        got = page.js(f"return ({shown})()")
        assert not got["wait"] and "4700 files" in got["first"].replace(",", ""), got
        assert page.js("return asked.filter(x => x === '?before').length") == 4      # three parts, one of them asked for twice
        assert not page.errors, page.errors
    finally:
        page.close()


def test_a_run_is_read_by_one_reader_however_often_it_is_asked_for(journey, tmp_path, monkeypatch):
    state = journey["state"]
    state.host_runs_root = tmp_path / "host-runs"
    _long(state.host_runs_root, 3)
    page = _opened(journey, tmp_path, monkeypatch)
    try:
        page.js("window.go = 1; for (let i = 0; i < 8; i++) { wsNow.run.again(); await new Promise(r => setTimeout(r, 350)); } return 1")
        # (Read every two seconds.)
        many = page.js("asked.length = 0; await new Promise(r => setTimeout(r, 6500)); return asked.filter(x => x === 'run').length")
        assert 2 <= many <= 4, many
    finally:
        page.close()
