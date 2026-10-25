# harness/agents/answered_only.py
# Purpose: Answers a resumed run's call from the records, whatever connection the call has now.
# Used by: harness.subscription.plan_role, harness.agents.roles, harness.agents.sdk_stages.
#
# A call the run being resumed finished is taken up from its record and no request
# is made, so the connection its agent used may be at a usage limit, signed out or
# turned off now and the call is still answered. The chain loop
# (harness.agents.sdk_stages._chained_call) checks each entry's connection before
# it runs a call. For an entry ruled out only by connection checks
# (CONNECTION_CHECKS) it asks recorded() whether the run being resumed holds this
# call's finished answer, found as the call itself finds it (roles.origin_key) and
# read as the resume reads it (resume_lineage.unreadable). If so the call runs with
# ON set: the role call (harness.agents.roles, harness.subscription.plan_role)
# returns the recorded answer, or raises NotAnswered (built by refuse) before any
# request would be made. The chain loop then treats the entry as ruled out.

from __future__ import annotations

from contextvars import ContextVar
from pathlib import Path

ON: ContextVar[bool] = ContextVar("haskap_answered_only", default=False)
# The checks that are about the connection only: nothing a recorded answer needs.
CONNECTION_CHECKS = frozenset({"availability", "permitted"})


# Raised when a call run only to be answered from the records was not; nothing was sent.
class NotAnswered(Exception):
    pass


# Tells whether a chain entry was ruled out by connection checks alone.
# Inputs: checks maps check name to a result with an ok attribute.
# Returns: True when at least one check failed and every failed one is in CONNECTION_CHECKS.
def connection_only(checks: dict) -> bool:
    failed = {n for n, c in checks.items() if not c.ok}
    return bool(failed) and failed <= CONNECTION_CHECKS


# Tells whether the run being resumed (or an older run of its lineage) holds this call's
# finished, readable answer, located as the call would locate it.
# Inputs: kwargs are the role call's keyword arguments (replay_from, resume_dir,
#   response_schema, identity or message, config); a call with images is never answered.
# Returns: True only when the record is found and readable; any lookup error gives False.
def recorded(kwargs: dict, role, model: str, agent: str | None) -> bool:
    rf = kwargs.get("replay_from")
    schema = kwargs.get("response_schema")
    if rf is None or kwargs.get("resume_dir") is None or schema is None or kwargs.get("images"):
        return False
    from harness.agents import resume_lineage, roles

    identity = kwargs.get("identity") if kwargs.get("identity") is not None else kwargs.get("message")
    try:
        key = roles.origin_key(Path(rf), role, model, schema, identity,
                               instructions=roles.role_instructions(role, kwargs["config"], agent))
        # Where the call finds it: the run being resumed, or an older run of
        # its lineage (``resume_lineage.located``).
        where = resume_lineage.located(Path(rf), key.hex)
        store = where.parent if where is not None else Path(rf)
        return not resume_lineage.unreadable(store, key.hex, schema)
    except Exception:  # noqa: BLE001 - a lookup that fails finds nothing
        return False


# Returns the NotAnswered error for a call not answered from the records, saying what.
def refuse(what: str) -> NotAnswered:
    return NotAnswered(f"not answered from the records ({what}); its connection cannot be "
                       "used now, so nothing was sent")


__all__ = ("CONNECTION_CHECKS", "ON", "NotAnswered", "connection_only", "recorded", "refuse")
