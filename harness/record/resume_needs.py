# harness/record/resume_needs.py
# Purpose: Finds which agents of a run a resume of it needs a usable connection for.
# Used by: harness.cli, harness.record.resume_preview, harness.subscription.continuation,
#   harness.ui.resume_words.
# A resume makes requests only for the work it does: calls asked again, calls continued
# in their own thread, and calls not made yet. A finished call taken up from the run's
# records (harness.record.resume_identity verdicts, the rule the resume applies) makes no
# request, so its agent's connection may be at a limit, signed out or off and the resume
# still answers it from the records (harness.agents.answered_only). An agent is settled
# (its connection is not checked before the resume) only when every call it can make is
# taken up: its role runs once per run before the rounds (ONCE: the research lead and the
# test engineer), it finished at least one call and every one is taken up, and for the
# test engineer no later round can ask it to correct its tests (the run reached its last
# round, or already made that correction). Every other agent needs a usable connection;
# when the preview cannot be computed, nothing is settled. Settling only removes the
# connection precondition; it does not authorize any request. Read only; the preview is
# cached per run by its lineage's records' size and time (records_stamp).

from __future__ import annotations

import threading
from pathlib import Path

# Roles a run calls once, before its rounds (and the stage they run in).
ONCE = {"rnd_compare": "compare", "test_engineer": "test_design"}
_CACHE: dict[tuple, dict] = {}
_LOCK = threading.Lock()


# Returns: The cache key of a run's records and of the runs it continues (the lineage, nearest
#   first): each run's name, then (mtime_ns, size) of its audit.jsonl, spans.jsonl,
#   conversations folder and request_ledger.jsonl, None for each that is missing. A call that settles after its run
#   stopped, in this run or an earlier one, changes what a resume is given; a lineage that
#   cannot be walked gives the run's own records only.
def records_stamp(run_dir: Path) -> tuple:
    from harness.record import lineage

    try:
        runs = lineage.dirs(Path(run_dir))
    except Exception:  # noqa: BLE001 - the run's own records still key the cache
        runs = [Path(run_dir)]
    out: list = []
    for d in runs:
        out.append(d.name)
        for p in (d / "audit.jsonl", d / "spans.jsonl", d / "conversations",
                  d / "request_ledger.jsonl"):
            try:
                st = p.stat()
                out.append((st.st_mtime_ns, st.st_size))
            except OSError:
                out.append(None)
    return tuple(out)


# Returns: The configuration file the run was started with (its run_start `config`, when it
#   is a file and not in another installation's data), else config/pipeline.yaml of this
#   checkout.
def config_path_of(run_dir: Path) -> Path:
    from harness import paths
    from harness.record.jsonl import read_jsonl

    try:
        for e in read_jsonl(Path(run_dir) / "audit.jsonl"):
            if e.get("event") == "run_start":
                # Not one in another installation's data (harness.runtime.own_data).
                from harness.runtime.own_data import refusal

                if e.get("config") and not refusal(e["config"]) and Path(e["config"]).is_file():
                    return Path(e["config"])
                break
    except Exception:  # noqa: BLE001,S110 - unreadable: the default
        pass
    return paths.harness_root() / "config" / "pipeline.yaml"


# Returns: harness.record.resume_preview.preview of the run, cached by its records' stamp
#   (the cache is cleared past 64 entries); {"error": ...} when it could not be computed
#   (errors are not cached).
def report(run_dir: Path, config_path: Path | None = None) -> dict:
    run_dir = Path(run_dir)
    config_path = Path(config_path) if config_path else config_path_of(run_dir)
    key = (str(run_dir), str(config_path), records_stamp(run_dir))
    with _LOCK:
        if key in _CACHE:
            return _CACHE[key]
    try:
        from harness.record import resume_preview

        rep = resume_preview.preview(run_dir, config_path=config_path)
    except Exception as exc:  # noqa: BLE001 - not computed: nothing is settled
        return {"error": f"what a resume would do could not be computed: {exc}"[:300]}
    with _LOCK:
        if len(_CACHE) > 64:
            _CACHE.clear()
        _CACHE[key] = rep
    return rep


# Classifies the run's top-level agents from a preview report.
# Inputs: params are the workflow parameters (read from the saved definition when None).
# Returns: {"settled": {agent: why}, "needed": {agent: why}}; both empty when the run has no
#   agents. Every agent is "needed" when the report failed.
def of_report(run_dir: Path, rep: dict, params: dict | None = None) -> dict:
    from harness.record.jsonl import read_jsonl
    from harness.workflow import agents as wa

    run_dir = Path(run_dir)
    if params is None:
        from harness.workflow import definition as wf

        saved = wf.load_saved(run_dir)
        params = (saved or {}).get("parameters") if isinstance(saved, dict) else None
    params = params if isinstance(params, dict) else {}
    agents = params.get("agents") if isinstance(params.get("agents"), dict) else {}
    out: dict = {"settled": {}, "needed": {}}
    if not agents:
        return out
    try:
        from harness.workflow import v4

        role_of = {s.id: s.role for s in v4.slots_of(params)}
    except Exception:  # noqa: BLE001 - who does what is not known: nothing settled
        role_of = {}
    try:
        audit = list(read_jsonl(run_dir / "audit.jsonl"))
    except Exception:  # noqa: BLE001
        audit = []
    agent_of = {e.get("conversation_id"): e.get("agent_id") for e in audit
                if e.get("conversation_id") and e.get("agent_id")}
    rounds = [int(e["round"]) for e in audit if isinstance(e.get("round"), int)
              and e.get("event") in ("round_start", "role_started")]
    reached = max(rounds) if rounds else 0
    max_rounds = params.get("max_rounds")
    repaired = any(e.get("event") == "acceptance_tests_repaired" for e in audit)
    finished = rep.get("finished") if isinstance(rep.get("finished"), list) else None
    calls = list(rep.get("calls") or [])
    failed = bool(rep.get("error")) or finished is None

    # Returns: The rows recorded with this agent, or with no agent and this role (a
    #   once-per-run role has one agent).
    def mine(rows: list[dict], aid: str, role: str) -> list[dict]:
        return [r for r in rows if (agent_of.get(r.get("conversation_id")) == aid)
                or (agent_of.get(r.get("conversation_id")) is None and r.get("role") == role)]

    for aid, a in agents.items():
        if not isinstance(a, dict) or a.get("parent") is not None:
            continue
        role = role_of.get(aid, "")
        label = wa.label_of(params, aid)
        if failed:
            out["needed"][aid] = "what a resume would do could not be computed"
            continue
        if role not in ONCE:
            out["needed"][aid] = "it works in the rounds a resume runs"
            continue
        done = mine(finished, aid, role)
        open_ = mine(calls, aid, role)
        # A call the run ended without an answer that is answered from its
        # runtime's own record (``recover``) makes no request either, while
        # it is still the same call to this build (the research call's
        # identity, which the preview checks).
        research = rep.get("research_identity") or {}
        recovered = [r for r in open_ if r.get("action") == "recover" and role == "rnd_compare"
                     and research.get("state") == "same call"
                     and research.get("recorded") == r.get("conversation_id")]
        again = [r for r in done if r.get("verdict") != "take_up"]
        moving = [r for r in open_ if r.get("action") != "take_up" and r not in recovered]
        done = [*done, *recovered]
        if not done:
            out["needed"][aid] = f"{label} finished no call in this run"
        elif again:
            out["needed"][aid] = f"{label}'s call is asked again ({again[0].get('by') or ''})".rstrip(" ()")
        elif moving:
            out["needed"][aid] = (f"{label}'s call is {str(moving[0].get('action')).replace('_', ' ')}"
                                  " by a resume")
        elif role == "test_engineer" and not repaired and not (
                isinstance(max_rounds, int) and reached >= max_rounds):
            out["needed"][aid] = (f"{label} may be asked to correct its tests before a round the "
                                  "run has not reached")
        else:
            out["settled"][aid] = (f"every call {label} made ({len(done)}) is taken up from the "
                                   "records: no request is made for it")
    return out


# Returns: of_report of the run's own cached preview; nothing settled or needed when it
#   cannot be computed.
def of_run(run_dir: Path, config_path: Path | None = None) -> dict:
    rep = report(run_dir, config_path)
    try:
        return of_report(run_dir, rep)
    except Exception:  # noqa: BLE001 - not computed: every agent is checked
        return {"settled": {}, "needed": {}}


# Returns: {agent: why} for the agents a resume of run_dir makes no request for; {} when
#   there is no run (no audit.jsonl) or it cannot be told.
def settled(run_dir: Path | None, config_path: Path | None = None) -> dict:
    if run_dir is None or not (Path(run_dir) / "audit.jsonl").is_file():
        return {}
    return of_run(run_dir, config_path)["settled"]


# Returns: `problems` (Problem objects or text) without those about a settled agent's chain
#   (path "parameters.agents.<id>.chain").
def without_settled(problems: list, settled_ids) -> list:
    ids = set(settled_ids or ())
    if not ids:
        return list(problems)
    out = []
    for p in problems:
        path = getattr(p, "path", "") or ""
        if any(path == f"parameters.agents.{aid}.chain" for aid in ids):
            continue
        out.append(p)
    return out


# Returns: The settled agents plus every helper under them, transitively: a lead whose calls
#   are all taken up starts none of its helpers.
def with_helpers(params: dict, settled_ids) -> frozenset:
    agents = (params or {}).get("agents") if isinstance((params or {}).get("agents"), dict) else {}
    out = set(settled_ids or ())
    grew = True
    while grew:
        grew = False
        for aid, a in agents.items():
            if aid not in out and isinstance(a, dict) and a.get("parent") in out:
                out.add(aid)
                grew = True
    return frozenset(out)


# Returns: Sentences saying what a resume needs: the agents that may make a request, each with
#   the connections of its chain that can be used now (connected, turned on and able to do its
#   work; one at a limit counts), then the agents none of whose connections can be used now
#   (with why), then the agents needing no connection. rts: the connections now (default
#   accounts.routes()).
def routes_line(params: dict, needs: dict, rts=None) -> list[str]:
    from harness.agents import chain as chain_mod
    from harness.providers import accounts, availability
    from harness.ui import troubleshooting as ts
    from harness.workflow import agents as wa

    chains = chain_mod.chains_of(params)
    rts = rts if rts is not None else accounts.routes()
    lines, stuck = [], []
    for aid in sorted(needs.get("needed") or {}):
        c = chains.get(aid)
        if c is None:
            continue
        conns: list[str] = []
        why: dict[str, str] = {}
        for e in c.entries:
            name = ts.connection_of(e.route)
            a = availability.of({"route": e.route, "model": e.model}, c.needs, profile=c.profile,
                                rts=rts)
            if a["available"] or a["kind"] == "limited":
                if name not in conns:
                    conns.append(name)
            else:
                why.setdefault(name, str(a.get("reason") or "not usable").rstrip("."))
        if conns:
            lines.append(f"{wa.label_of(params, aid)} on {' or '.join(conns)}")
        else:
            stuck.append(f"{wa.label_of(params, aid)} ("
                         + "; ".join(f"{n}: {w}" for n, w in why.items()) + ")")
    out = []
    if lines:
        out.append("A resume can make requests for: " + "; ".join(lines) + ".")
    if stuck:
        out.append("No connection can be used now for: " + "; ".join(stuck) + ".")
    done = needs.get("settled") or {}
    if done:
        out.append("No connection is needed for "
                   + ", ".join(wa.label_of(params, a) for a in sorted(done))
                   + ": every call made is taken up from the records, with no request.")
    return out


__all__ = ("ONCE", "of_report", "of_run", "records_stamp", "report", "routes_line", "settled",
           "with_helpers", "without_settled")
