# tests/support/earlier_planner.py
# Purpose: The earlier Task Planner's conversation (harness.decide.spec_session), reached on
#   purpose by browser tests that check what only it has: the conversation box no longer sends
#   to it (every message goes to the Task Planner of harness.haskap_agents), so these tests start
#   and continue its conversations through its own routes, as the conversation box once did
#   (POST /api/session, POST /api/session/<id>/turn and /retry), then read the page as before.
# Used by: tests/ui (test_ui_conversation.py, test_start_page.py, test_change_task_ui.py and the
#   other tests of the earlier planner's conversation page), tests/journeys, tests/planning,
#   tests/providers. Retired with the earlier planner (ROADMAP M13).

from __future__ import annotations

# Page JS: starts an earlier-planner conversation with the composer's text (or TEXT when given),
# with the draft's files and the project and workflow chosen for it, as the conversation box's
# first message once did; clears the draft and opens the conversation. Returns its session id,
# or throws with the refusal. Format with text (a JS expression, or "null" for the box's text).
START = """
  const typed = {text} === null ? document.getElementById('input').value.trim() : {text};
  const files = draftFiles('new');
  const r = await post('/api/session', {{objective: typed, request_id: requestId(),
    attachments: files.files, acknowledge_partial: files.ack, project_id: projNewIn || '',
    workflow: typeof wfNewInId === 'function' ? wfNewInId() : ''}});
  if (!r.session_id) throw new Error('not started: ' + JSON.stringify(r));
  drafts.clear('new'); const i = document.getElementById('input'); i.value = ''; drawFiles();
  if (typeof wfNewInDone === 'function') wfNewInDone();
  view = {{kind: 'session', id: r.session_id}}; composerFor = r.session_id;
  history.pushState(null, '', '#session/' + r.session_id); drawSession(r, true); loadSidebar();
  return r.session_id;"""

# Page JS: one more message in earlier-planner conversation SID (POST /api/session/<id>/turn),
# then the conversation drawn. Format with sid and text (JS expressions). Returns the answer.
SAY = """
  const r = await post('/api/session/' + {sid} + '/turn', {{text: {text}, request_id: requestId()}});
  if (r.session_id) drawSession(r, true);
  return r;"""

# Page JS: retries the saved turn of earlier-planner conversation SID (POST .../retry) with
# request id RID (the same id again is the same request). Format with sid and rid.
RETRY = """
  const r = await post('/api/session/' + {sid} + '/retry', {{request_id: {rid}}});
  if (r.session_id) drawSession(r, true);
  return r;"""


# Starts an earlier-planner conversation in ``page`` from the composer's text (or ``text``).
# Returns: its session id.
def start(page, text: str | None = None, timeout: float = 60) -> str:
    import json

    return page.js(START.format(text="null" if text is None else json.dumps(text)),
                   timeout=timeout)


# Sends ``text`` in earlier-planner conversation ``sid``. Returns: the server's answer.
def say(page, sid: str, text: str) -> dict:
    import json

    return page.js(SAY.format(sid=json.dumps(sid), text=json.dumps(text)))


# Retries the saved turn of ``sid`` with request id ``rid``. Returns: the server's answer.
def retry(page, sid: str, rid: str = "retry-1") -> dict:
    import json

    return page.js(RETRY.format(sid=json.dumps(sid), rid=json.dumps(rid)))


# The same as JS statements to put inside a longer page script: start_js starts an
# earlier-planner conversation with ``text`` (it is then the open view), say_js sends ``text`` in
# the open one, and IDLE waits until its turn has ended.
def start_js(text: str) -> str:
    import json

    body = START.format(text=json.dumps(text)).replace("return r.session_id;", "")
    return "await (async () => {" + body + "})();"


def say_js(text: str) -> str:
    import json

    return "await (async () => {" + SAY.format(sid="view.id", text=json.dumps(text)) + "})();"


IDLE = ("await until(() => view.kind === 'session' && sessionData.get(view.id)"
        " && !sessionData.get(view.id).in_flight, 30000);")
