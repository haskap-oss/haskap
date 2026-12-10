# harness/ui/help_chat_routes.py
# Purpose: The help chat's paths (the "?" button in the lower right of the page:
#   harness.haskap_agents.helper): read the chat, ask a question (one turn, answered when it is
#   done) and start over. The helper runs on the model Haskap's planner runs on (the profile's
#   selected model, as GET /api/planner's "catalog" names it: harness.ui.plan_runs
#   .catalog_connection); with none usable it answers with the documentation's matching sections.
# Used by: harness.ui.server (Handler.do_GET and _do_post hand these paths here, after the
#   owner's session and, for a write, the same-site rule were checked).
#
# GET  /api/help-chat        {"id" ("" when none yet), "messages": [{"who": "person" | "helper",
#                             "text", "at", "sources"?: [{"title", "href"}], "actions"?:
#                             [{"action", "label"}], "stop"?}] (the last 40), "busy",
#                             "model": {"ready", "name"}}
# POST /api/help-chat {text} one turn, then GET's answer; 400 {"error"} without a question or
#                             with one over 2000 characters, 409 {"error"} while a turn runs
# POST /api/help-chat/new    a new chat (the old one is kept), then GET's answer
# Every write is made by harness.haskap_agents.helper; this module writes no file.

from __future__ import annotations

from harness.ui.words import tr


# Returns: The model the helper runs on now: the one Haskap's planner would start a conversation
#   on ("route/model"), "" when there is none or it cannot be read.
def connection(state) -> str:
    from harness.ui import plan_runs

    try:
        opts = state.planner_options()
        selected = opts.get("selected") if isinstance(opts, dict) else None
        return str(plan_runs.catalog_connection(selected).get("connection") or "")
    except Exception:  # noqa: BLE001 - unreadable: answered from the documentation
        return ""


# Answers GET /api/help-chat. Returns: True when it answered.
def get(handler, path: str, query: dict) -> bool:
    if path != "/api/help-chat":
        return False
    from harness.haskap_agents import helper

    handler._json(200, helper.view(connection(handler.state)))
    return True


# Answers POST /api/help-chat and /api/help-chat/new (body already parsed). Returns: True when
#   it answered.
def post(handler, path: str, body) -> bool:
    if path not in ("/api/help-chat", "/api/help-chat/new"):
        return False
    from harness.haskap_agents import helper
    from harness.haskap_agents.conversation import AgentError, Busy

    conn = connection(handler.state)
    if path == "/api/help-chat/new":
        handler._json(200, helper.new(conn))
        return True
    text = body.get("text") if isinstance(body, dict) else None
    text = text.strip() if isinstance(text, str) else ""
    if not text:
        handler._json(400, {"error": tr("Type a question first.")})
        return True
    if len(text) > helper.MAX_TEXT:
        handler._json(400, {"error": tr("A question can be at most 2000 characters.")})
        return True
    try:
        handler._json(200, helper.ask(text, conn))
    except Busy:
        handler._json(409, {"error": tr("Help is still answering your last question.")})
    except AgentError as exc:
        handler._json(400, {"error": str(exc)})
    return True
