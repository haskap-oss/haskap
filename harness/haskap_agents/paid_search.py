# harness/haskap_agents/paid_search.py
# Purpose: The Researcher's own searches on the person's API key, when no connected plan can search
#   and Paid web search is on (Settings, Models): sent through a model proxy of the conversation's
#   for that one search, as an entry's are (harness.providers.search.key_search), within what is
#   left of the conversation's spending limit and the day's cap on keys; and the line an agent
#   that searches is introduced with (search_line).
# Used by: harness.haskap_agents.researcher (_backend), harness.haskap_agents.conversation (what the
#   conversation spent), harness.haskap_agents.groupchat (invite), harness.ui.agents_page (the @
#   list).
#
# What a conversation's searches were billed is kept in its place (``searches-spend.json``), apart
# from its model sessions' ledger (gateway.spending), which each session writes whole; both count
# toward its one limit (Conversation.spend_allowance). Each search holds its estimate and is then
# kept at what its answer reports, or at the estimate when it reports nothing; one can so end
# slightly over the limit, and the next is not sent.

from __future__ import annotations

import json
import secrets
import threading
from pathlib import Path

SPEND = "searches-spend.json"
_LOCK = threading.Lock()


# Returns: What the searches of the conversation in ``place`` were billed, in US dollars.
def spent(place: Path) -> float:
    try:
        usd = json.loads((Path(place) / SPEND).read_text(encoding="utf-8")).get("usd")
    except FileNotFoundError:
        return 0.0
    except (OSError, ValueError, AttributeError):
        return float("inf")          # unreadable: nothing more is spent
    return float(usd) if isinstance(usd, int | float) and not isinstance(usd, bool) \
        and usd >= 0 else float("inf")


# Haskap's web search on an API key for one conversation: like key_search.KeySearch to its caller
# (the Researcher's web_search).
class ConversationSearch:
    # Inputs: conv the conversation; route the key's SearchRoute; model its small model.
    def __init__(self, conv, route, model: str) -> None:
        self.conv, self.route, self.model = conv, route, model
        self.name, self.label = route.engine, route.name
        self.last: dict = {}

    # Runs one search. Returns and errors as key_search.KeySearch.search. One search of a process
    # at a time, so two never pass the conversation's limit together.
    def search(self, query: str, limit: int = 5):
        from harness.haskap_agents import gateway
        from harness.providers.search import key_search, routes
        from harness.providers.search.search import SearchUnavailable
        from harness.record.budget import Ledger
        from harness.runtime import private_json, proxy

        with _LOCK:
            place = Path(self.conv.place())
            used = spent(place)
            left = float(self.conv.spend_allowance()) - gateway.spending(place)["usd"] - used
            if not left > 0:
                raise SearchUnavailable("this conversation's spending limit is used up, so the "
                                        "paid search was not sent")
            ledger = Ledger(run_usd_ceiling=left)
            place.mkdir(parents=True, exist_ok=True)
            p = proxy.start_egress(runs_root=place.parent, run_id=place.name, ledger=ledger)
            b = key_search.KeySearch(self.route, model=self.model, via=key_search.Via(
                state=p.state, base_url=p.base_url, call_id=f"search-{secrets.token_hex(4)}",
                role="haskap:researcher", entry_id="researcher", approved_usd=left,
                where="planner"), status=lambda: routes.paid_now(self.route.connection))
            try:
                return b.search(query, limit)
            finally:
                # (Stopped first: a request still on its way is ended, and stays at its estimate.)
                p.stop()
                self.last = b.last
                total = ledger.spent() + ledger.reserved()
                if self.last.get("cost_estimated"):
                    self.last["cost_usd"] = round(total, 6)
                if total > 0:
                    private_json.write_json(place / SPEND, {"usd": round(used + total, 6)})


# Returns: The line agent ``g`` (a built-in guest) that searches the web is introduced with in the @
#   list and as it joins: {"text", "setup", "bills"} when it cannot search now, or when its search
#   will bill a key (harness.ui.catalog_needs.search_need, the same words as its card); None
#   otherwise, and for an agent that does not search. ``ways``: harness.entries.search_service.ways
#   (read when None).
def search_line(g, ways: dict | None = None) -> dict | None:
    from harness.haskap_agents import agent_entries
    from harness.ui import catalog_needs

    try:
        found = [m for m in agent_entries.runs(g) if m.network.search == "haskap"]
        if not found:
            return None
        if ways is None:
            from harness.entries import search_service

            ways = search_service.ways()
        need = catalog_needs.search_need(
            g.name, ways["plans"], paid=ways,
            required=any(m.network.search_required for m in found))
    except Exception:  # noqa: BLE001 - the line is a convenience; the agent is still listed
        return None
    return None if need["met"] else {k: need[k] for k in ("text", "setup", "bills")}


__all__ = ("ConversationSearch", "search_line", "spent")
