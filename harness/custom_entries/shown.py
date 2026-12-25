# harness/custom_entries/shown.py
# Purpose: Custom entries as the page shows them: each one's row in the Catalog's own section, one
#   somebody sent, and the one card of a conversation (the offer to make an entry, how its making
#   goes, what it can access before Add).
# Used by: harness.ui.custom_entries_routes, tests/custom_entries.
#
# What a card says an entry can access is read from its checked manifest (manifest.access), never
# from its readme; its maker's words are said as theirs. Nothing here runs or changes an entry.

from __future__ import annotations

import time

from harness.custom_entries import folder, making, manifest, sharing, store
from harness.custom_entries.refusals import CustomRefused
from harness.ui.words import said_error_text, saying_text

# How long a chat goes on saying that an entry was added, or did not pass, with nothing more to
#   offer there: the Catalog has it.
SAID_S = 3600


# Returns: What the page shows of an entry read as ``a`` (its authored manifest) with ``packages``:
#   {"name", "summary", "licence", "access"}.
def _of(a: manifest.Authored, packages) -> dict:
    from harness.entries import tiers

    can = manifest.access(a, list(packages))
    return {"name": a.name, "summary": a.summary, "licence": a.licence,
            "access": {**can, "risk_name": tiers.risk_name_shown(can["risk"])}}


# Returns: Entry ``v`` (store.View) as the Catalog's section shows it: {"slug", "id", "name",
#   "state" (View's, "running" while it is made or checked), "digest", "version", "made_by",
#   "summary", "licence", "access", "problem", "problems", "run_id", "changes", "updating" (a new
#   version of an approved one, made and checked, waits for the person)}.
def row(state, v: store.View) -> dict:
    out = {"slug": v.slug, "id": v.id, "name": v.slug, "state": v.state, "digest": v.digest,
           "version": v.digest[:8], "problem": "", "problems": [], "run_id": "", "changes": None,
           "origin": str(v.record.get("origin") or "folder"), "passed": v.passed,
           "made_by": store.maker(v.record, v.authored.made_by if v.authored else ""),
           "approved": bool(v.record.get("approved"))}
    if v.authored is not None:
        out.update(_of(v.authored, v.packages))
    if v.problem is not None:
        out["problem"] = said_error_text(v.problem)
    stands = making.standing(state, v.slug)
    if stands is not None:
        out["run_id"] = stands["run_id"]
        if stands["state"] == "running":
            out["state"] = "running"
    if v.state == "failed":
        said = (v.record.get("checks") or {}).get(v.digest) or {}
        out["problems"] = [saying_text(p) for p in said.get("problems") or [] if p]
    if v.state == "changed":
        out["changes"] = store.difference(v)
        out["updating"] = v.passed
    return out


# Returns: Every custom entry whose folder is there, for the Catalog's section, those that wait for
#   the person first.
def rows(state) -> list[dict]:
    waiting = {"changed": 0, "new": 0, "failed": 1, "unchecked": 1, "broken": 1}
    out = [row(state, v) for v in store.views()]
    return sorted(out, key=lambda r: waiting.get(r["state"], 2))


# Returns: The received entry ``rid`` as a card shows it before anything of it is run: a row whose
#   state is "received", with who sent it and the entry it would be a new version of ("replaces").
def received(rid: str) -> dict:
    got = sharing.Received().look(rid)
    a = got["authored"]
    out = {"received": rid, "state": "received", "name": "", "digest": got["digest"],
           "version": got["digest"][:8], "from": got["from"], "origin": got["origin"],
           "crew": got["crew"], "replaces": got["slug"], "problem": "",
           "made_by": store.maker({"from": got["from"], "origin": got["origin"]},
                                  a.made_by if a else "")}
    if a is not None:
        out.update(_of(a, got["packages"]))
    if got["problem"] is not None:
        out["problem"] = said_error_text(got["problem"])
    return out


# Returns: Every received entry that waits, newest first; one that is gone meanwhile is left out.
def all_received(crew: str = "") -> list[dict]:
    out = []
    for r in sharing.Received().rows():
        if crew and r["crew"] != crew:
            continue
        try:
            out.append(received(r["id"]))
        except CustomRefused:
            continue
    return out


# Returns: The one card of conversation ``v`` (its view), or None: {"kind", ...} with kind
#   "received" (a teammate sent one: ``received``), "offer" (make one: "offer", "name", "need",
#   "from", "about"), "making" ("name", "run_id"), "failed" (also "problems"; with the offer to try
#   again), "ready" (made and checked, to look at and add: row's fields) or "added".
def card(state, v: dict) -> dict | None:
    cid = str(v.get("id") or "")
    crew = v.get("crew") if isinstance(v.get("crew"), dict) else {}
    came = all_received(str(crew.get("id") or "")) if crew.get("id") else []
    if came:
        return {"kind": "received", "more": len(came) - 1, **came[0]}
    asked = v.get("custom_entry") if isinstance(v.get("custom_entry"), dict) else None
    wants = {**asked, "offer": str(asked.get("id") or "")} if asked else None
    if wants is not None and store.declined(wants["offer"]):
        wants = None
    if wants is None:
        found = making.offer(state, v)
        wants = {"offer": found["key"], **found} if found else None
    ran = store.runs_of(cid)
    # (What the person made here last is said until something else is offered.)
    slug = next((s for s, r in reversed(ran.items())
                 if wants is None or r.get("offer") == wants["offer"]), "")
    if slug:
        got = _of_run(state, slug, ran[slug], wants is not None)
        if got is not None:
            return {**({"offer": wants["offer"], "from": wants["from"], "need": "",
                        "about": wants.get("about") or ""} if wants else {}), **got}
    if wants is None:
        return None
    return {"kind": "offer", "offer": wants["offer"], "name": wants["name"],
            "from": wants["from"], "need": wants.get("need") or "",
            "about": wants.get("about") or ""}


# Returns: The card of entry ``slug`` that run row ``ran`` (store.making) made or checks, or None
#   when there is nothing (more) to say of it. ``offered``: the offer to make it still stands.
def _of_run(state, slug: str, ran: dict, offered: bool) -> dict | None:
    stands = making.standing(state, slug)
    if stands is None:
        return None
    base = {"slug": slug, "name": str(ran.get("name") or slug), "run_id": stands["run_id"],
            "checks": bool(ran.get("checks"))}
    last = max(float(ran.get("at") or 0), float(store.record(slug).get("approved_at") or 0))
    old = time.time() - last > SAID_S
    if stands["state"] == "running":
        return {"kind": "making", **base}
    # (Not now to it: nothing more is said of it here. The Catalog still has what was made.)
    left = bool(ran.get("offer")) and store.declined(ran["offer"])
    if stands["state"] != "passed":
        if left or (old and not offered):
            return None
        return {"kind": "failed", **base, "problems": stands["problems"],
                "stopped": stands["state"] == "stopped"}
    if not folder.of(slug).is_dir():
        return None
    got = row(state, store.view(slug))
    if old if got["state"] == "ready" else left:
        return None
    return {**base, **got, "kind": "added" if got["state"] == "ready" else "ready"}


__all__ = ("all_received", "card", "received", "row", "rows")
