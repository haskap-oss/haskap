# harness/ui/one_request.py
# Purpose: One request to Haskap's own model (the model the planner uses, chosen in Agents and
#   workflows) from the server, outside any run: through Haskap's model proxy
#   (harness.runtime.proxy, the same path and grants as a review, harness.checks.review.ask) on a
#   spending limit of its own; never a direct call to a vendor.
# Used by: harness.ui.theme_maker ("Describe a theme"), harness.host.change_message (the
#   message of an approved change and of its merge).

from __future__ import annotations

import secrets
from pathlib import Path


# The request could not be made or failed; why is in plain words. no_model says no model is
# connected for Haskap at all.
class RequestFailed(Exception):
    def __init__(self, why: str, *, no_model: bool = False, model: str = ""):
        super().__init__(why)
        self.no_model, self.model = no_model, model


# Returns: The connection Haskap's planner uses ("route/model", the model chosen for Haskap in
#   Agents and workflows), or "" with why. One request needs no agent program, so the
#   connection is used as chosen (a connection that cannot answer fails the request plainly).
def connection(state) -> tuple[str, str]:
    from harness import providers
    from harness.ui.words import tr

    try:
        opts = state.planner_options()
    except Exception:  # noqa: BLE001 - no options is no model
        opts = None
    selected = opts.get("selected") if isinstance(opts, dict) else None
    if not isinstance(selected, dict) or not selected.get("route") or not selected.get("model"):
        return "", tr("Haskap has no model yet.")
    model = providers.split(str(selected["model"]))[1] or str(selected["model"])
    return f"{selected['route']}/{model}", ""


# Returns: Where requests of kind ``name`` keep their proxy records: a folder of their own beside
#   the host runs (the proxy makes it when it writes its log: nothing is made here).
def records_root(state, name: str) -> Path:
    from harness.ui import host_runs

    return Path(host_runs.root_of(state)).parent / name


# Asks Haskap's model once: ``system`` and ``user`` through the proxy, on the planner's
# connection, spending at most ``usd`` (never more than a planning conversation may).
# Inputs: name, the kind of request (its records' folder and its id's prefix); role, stage and
#   use, as the ledger and the grant record them; ref, the connection to ask ("route/model"),
#   default the planner's (connection); post, a stand-in for the proxy's HTTP request (tests).
# Returns: {"answer", "model", "request_id"}.
# Errors: RequestFailed (no_model when no model is connected).
def ask(state, *, user: str, system: str, name: str, usd: float, role: str, stage: str,
        use: str, timeout: float, max_tokens: int, ref: str | None = None, post=None) -> dict:
    from harness.checks import review
    from harness.haskap_agents import gateway
    from harness.record.budget import BudgetExceeded, Ledger
    from harness.runtime import proxy
    from harness.ui.words import tr

    why = ""
    if ref is None:
        ref, why = connection(state)
    if not ref:
        raise RequestFailed(why, no_model=True)
    run_id = f"{name}-{secrets.token_hex(6)}"
    ledger = Ledger(run_usd_ceiling=min(usd, gateway.planning_usd()))
    call_id = f"{run_id}-ask"
    try:
        with proxy.egress(runs_root=records_root(state, name), run_id=run_id, ledger=ledger) as p:
            try:
                ledger.admit(call_id=call_id, stage=stage, role=role, model=ref)
            except BudgetExceeded as exc:
                raise RequestFailed(tr("Its spending limit does not cover a request: {error}",
                                       error=exc), model=ref) from None
            try:
                answer, meta = review.ask(
                    state=p.state, base_url=p.base_url, model=ref, call_id=call_id,
                    user=user, images=[], agent=run_id, post=post, timeout=timeout,
                    system=system, role=role, use=use, max_tokens=max_tokens)
            finally:
                ledger.settle(call_id, cost=0.0, tokens=0, outcome=use)
    except review.ReviewError as exc:
        raise RequestFailed(tr("The request failed: {error}.",
                               error="the ".join(str(exc).split("the reviewer's "))),
                            model=ref) from None
    return {"answer": answer, "model": ref, "request_id": str(meta.get("request_id") or "")}
