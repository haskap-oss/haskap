# tests/spending/test_key_spend_cap.py
# Purpose: Checks the spending cap for pay-per-use keys (harness.runtime.key_spend_cap): no cap
#   until the owner sets one; once set, a paid request is refused before it is sent when what
#   keys spent today plus the most it can cost would pass the cap (a request whose cost cannot be
#   bounded too); each answered request's cost is added to the day; a saved value that cannot be
#   used caps at $0 (fails restricted); the proxy asks the cap before a paid request (and a plan
#   is never asked); Settings' route reads and saves it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json

import pytest

from harness.runtime import key_spend_cap as cap
from harness.runtime import private_json


# Each test starts with no cap and nothing spent (the data folder is the module's).
@pytest.fixture(autouse=True)
def _fresh():
    import shutil

    shutil.rmtree(cap._day_dir(), ignore_errors=True)
    (private_json.config_dir() / cap.NAME).unlink(missing_ok=True)
    yield


def test_no_cap_until_one_is_set():
    assert cap.current() == {"usd_per_day": None, "problem": ""}
    assert cap.refusal(1000.0) == "" and cap.refusal(None) == ""


def test_a_request_that_could_pass_the_day_s_cap_is_refused_before_it_is_sent():
    assert cap.save(5)["ok"]
    assert cap.refusal(4.99) == ""
    cap.add(3.0)
    cap.add(None)        # an answer with no cost adds nothing
    assert cap.spent() == pytest.approx(3.0)
    assert cap.refusal(1.5) == ""
    why = cap.refusal(2.5)
    assert "spending cap for pay-per-use keys ($5.00 a day)" in why and "$3.00 spent today" in why
    assert why.endswith("or wait until tomorrow")
    # A cost that cannot be bounded is not sent while a cap stands.
    assert "cannot be bounded" in cap.refusal(None)
    # $0 a day: nothing that costs anything; a local server ($0) still goes.
    assert cap.save(0)["ok"] and cap.refusal(0.0001) and cap.refusal(0.0) == ""
    # Cleared: no cap again.
    assert cap.save(None)["ok"] and cap.refusal(100.0) == ""
    assert cap.view()["spent_today"] == pytest.approx(3.0)


@pytest.mark.parametrize("bad", [-1, "lots", 10 ** 9, True, float("nan")])
def test_a_cap_that_is_not_a_number_of_dollars_is_refused_and_nothing_is_written(bad):
    out = cap.save(bad)
    assert out["ok"] is False and out["error"]
    assert cap.current()["usd_per_day"] is None


@pytest.mark.parametrize("text", ["{not json", json.dumps({"usd_per_day": "ten"}),
                                  json.dumps({"usd_per_day": -3}), json.dumps(["x"])])
def test_a_damaged_cap_file_caps_at_nothing_until_it_is_saved_again(text):
    p = private_json.config_dir() / cap.NAME
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    now = cap.current()
    assert now["usd_per_day"] == 0.0 and "saved again" in now["problem"]
    assert cap.refusal(0.0).endswith("not sent")
    assert cap.save(20)["ok"] and cap.current() == {"usd_per_day": 20.0, "problem": ""}


def test_a_damaged_day_record_refuses_while_a_cap_is_set():
    assert cap.save(5)["ok"]
    day = cap._day_dir() / f"{cap._today()}.json"
    day.parent.mkdir(parents=True, exist_ok=True)
    day.write_text(json.dumps({"usd": "a lot"}), encoding="utf-8")
    assert "could not be read" in cap.refusal(0.01)
    assert cap.view()["spent_today"] is None


# An answer charged while the day's record cannot be read (a request admitted before it was
# damaged) never writes it over from $0: it stays unreadable, so the cap keeps refusing.
@pytest.mark.parametrize("bad", ['{"usd": true}', '{"usd": NaN}', "not json"])
def test_a_damaged_day_record_is_never_written_over_from_nothing(bad):
    assert cap.save(10)["ok"]
    day = cap._day_dir() / f"{cap._today()}.json"
    day.parent.mkdir(parents=True, exist_ok=True)
    day.write_text(bad, encoding="utf-8")
    cap.add(0.5)
    held = cap._hold({}, 0.25)      # (one whose request was sent before the damage)
    cap.settle(held, 0.5)
    assert day.read_text(encoding="utf-8") == bad
    assert "could not be read" in cap.refusal(1.0)
    assert cap.hold(1.0)[0] is None and day.read_text(encoding="utf-8") == bad


# A plan's request is never asked about the cap, and one a key pays for is asked before it is sent and counted once it
# was answered.
def test_only_the_paid_path_asks_the_cap(tmp_path, monkeypatch):
    import http.client
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from harness.runtime import proxy

    class Provider(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            sent.append(self.path)
            out = json.dumps({"model": "gpt-5.6-terra", "usage": {"prompt_tokens": 1000, "completion_tokens": 1000,
                                                                  "input_tokens": 1000, "output_tokens": 1000}}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(out)))
            self.end_headers()
            self.wfile.write(out)

        def log_message(self, *_args):
            pass

    sent, asked, added = [], [], []
    real_refusal, real_add = cap.refusal, cap.add
    monkeypatch.setattr(cap, "refusal", lambda *a, **k: asked.append(a) or real_refusal(*a, **k))
    monkeypatch.setattr(cap, "add", lambda usd: added.append(usd) or real_add(usd))
    monkeypatch.setattr(proxy, "plan_token", lambda route: "a-plan-token")
    provider = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
    threading.Thread(target=provider.serve_forever, daemon=True).start()
    for route in ("openai", "chatgpt"):
        monkeypatch.setitem(proxy.UPSTREAM, route, f"http://127.0.0.1:{provider.server_address[1]}")

    def ask(p, adapter):
        token, _ = p.state.mint(role="entry", entry_id="x", adapter=adapter, call_id="c")
        c = http.client.HTTPConnection(*p.base_url.removeprefix("http://").split(":"), timeout=20)
        c.request("POST", "/responses", json.dumps({"model": "gpt-5.6-terra", "input": "hi", "max_output_tokens": 9}),
                  {"Authorization": f"Bearer {token}"})
        answer = c.getresponse()
        return answer.status, answer.read().decode()

    try:
        with proxy.Proxy({"OPENAI_API_KEY": "sk-x"}, log_path=tmp_path / "proxy.jsonl", run_id="r") as p:
            assert ask(p, "chatgpt")[0] == 200 and sent == ["/responses"] and not asked and not added
            assert ask(p, "openai")[0] == 200 and len(sent) == 2 and len(asked) == 1 and added[0] > 0
            # A request with no known price is not sent while a cap stands.
            assert cap.save(5.0)["ok"]
            monkeypatch.setattr("harness.record.prices.price_of", lambda model: None)
            status, why = ask(p, "openai")
            assert status == 400 and "cannot be bounded" in why and len(sent) == 2
            monkeypatch.undo()
            for route in ("openai", "chatgpt"):
                monkeypatch.setitem(proxy.UPSTREAM, route, f"http://127.0.0.1:{provider.server_address[1]}")
            monkeypatch.setattr(proxy, "plan_token", lambda route: "a-plan-token")
            assert cap.save(0.0)["ok"]
            status, why = ask(p, "openai")
            assert status == 400 and "not sent" in why and len(sent) == 2 and len(added) == 1
            assert ask(p, "chatgpt")[0] == 200 and len(sent) == 3
    finally:
        provider.shutdown()
        provider.server_close()


# Requests admitted at once count against a step's limit before any is answered: a limit of one
# admits one, the rest are refused unsent; an admission is given back when its request is
# recorded (refused or answered) or released.
def test_requests_admitted_at_once_cannot_pass_a_step_s_request_limit():
    from harness.runtime.proxy import CallRecord, ProxyState

    s = ProxyState({}, generations={})
    _tok, gid = s.mint(role="entry", entry_id="x", adapter="openai", call_id="c1")
    s.cap([gid], max_requests=1, what="this run's limit")
    calls = [CallRecord(grant_id=gid, role="entry", builder_id=None, provider="openai",
                        route="/v1/chat/completions", status=0) for _ in range(3)]
    why = [s.cap_admit(gid, c) for c in calls]
    assert why[0] == "" and all("not sent" in w for w in why[1:])
    s.cap_release(calls[0])
    assert s.cap_admit(gid, calls[1]) == ""
    calls[1].status = 200
    s.record(calls[1])
    assert s.cap_admit(gid, calls[2]) != ""
    assert s.requests_on([gid]) == 1


# What admitted requests are held at counts against a step's dollar cap too: the next has no room until
# they cost what they cost, and is refused only once that is spent.
def test_the_dollars_admitted_requests_are_held_at_count_against_a_step_s_cap():
    from harness.runtime.proxy import CallRecord, ProxyState

    s = ProxyState({}, generations={})
    _tok, gid = s.mint(role="entry", entry_id="x", adapter="openai", call_id="c1")
    s.cap([gid], max_usd=1.0)
    a, b = (CallRecord(grant_id=gid, role="entry", builder_id=None, provider="openai",
                       route="/v1/chat/completions", status=0) for _ in range(2))
    assert s.cap_admit(gid, a) == s.cap_admit(gid, b) == ""
    assert s.cap_hold(a, 1.5) == "" and s.cap_hold(b, 0.1) is None
    assert s.cap_refusal(gid) == ""
    a.status, a.calculated_usd = 200, 0.5
    s.record(a)
    assert s.cap_hold(b, 0.6) == ""
    b.status, b.calculated_usd = 200, 0.6
    s.record(b)
    assert "spending cap" in s.cap_refusal(gid)


# A cost that is not a finite number of dollars bounds nothing and counts as nothing:
# refused before it is sent while a cap stands (as an unbounded cost is), never held,
# and settling with one leaves what was spent as it was instead of rewriting the day
# from a NaN, which would read back as $0 spent and lift the cap.
def test_a_cost_that_is_not_a_finite_number_neither_passes_nor_counts():
    nan, inf = float("nan"), float("inf")
    assert cap.save(5)["ok"]
    cap.add(3.0)
    for bad in (nan, inf, -inf):
        assert "cannot be bounded" in cap.refusal(bad)
        assert cap.hold(bad)[0] is None
    cap.add(nan)
    cap.add(inf)
    assert cap.spent() == pytest.approx(3.0)
    held, why = cap.hold(1.0)
    assert held is not None and why == ""
    assert cap.spent() == pytest.approx(3.0)
    cap.settle(held, nan)       # (counted as it was held)
    assert cap.spent() == pytest.approx(4.0)
    cap.settle(held, inf)
    assert cap.spent() == pytest.approx(4.0)
    held, _why = cap.hold(0.5)
    cap.settle(held, inf)
    assert cap.spent() == pytest.approx(4.5)
    # With no cap either, a NaN estimate is not held: counting it would poison the
    # day's record for a cap set later.
    assert cap.save(None)["ok"]
    assert cap.hold(nan)[0] is None
    assert cap.spent() == pytest.approx(4.5)
