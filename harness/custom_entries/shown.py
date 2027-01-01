# harness/custom_entries/shown.py
# Purpose: Custom entries as the page shows them: each one's row in the Catalog's own section, one
#   somebody sent, and the one card of a conversation (the offer to make an entry, how its making
#   goes, what it can access before Add), and what it can access in plain words (can).
# Used by: harness.ui.custom_entries_routes, tests/custom_entries.
#
# What a card says an entry can access is read from its checked manifest (manifest.access), never
# from its readme; its maker's words are said as theirs. Nothing here runs or changes an entry.

from __future__ import annotations

import time

from harness.custom_entries import folder, making, manifest, registry, sharing, store
from harness.custom_entries.refusals import CustomRefused
from harness.ui.words import N_, said_error_text, saying_text, tr, tr_known

# How long a chat goes on saying that an entry was added, or did not pass, with nothing more to
#   offer there: the Catalog has it.
SAID_S = 3600

# What else its sandbox has, or it keeps, by manifest.access's "needs".
NEEDS = {"display": N_("a screen of its own"), "container": N_("a container"),
         "container-engine": N_("containers"), "container-daemon": N_("containers"),
         "service-stack": N_("services of its own in containers"), "gpu": N_("your graphics card"),
         "browser": N_("a browser you connect"), "machine-appliance": N_("a machine kept for it"),
         "home": N_("a folder it keeps between runs"), "cache": N_("the models it downloaded, kept"),
         "preview": N_("pages it serves, shown to you")}
# What it reaches beyond websites, by manifest.access's "network"; {value} is its ports or hosts.
WAYS = {"local_ports": N_("Programs on this computer, on ports {value}"),
        "on_request": N_("With an account connected, also {value}"),
        "account_ports": N_("The servers your accounts name: {value}"),
        "target": N_("The address of your own app that you give it"),
        "inbound": N_("Your services can call it, on this computer’s ports {value}"),
        "input_hosts": N_("The servers its task names"),
        "whois": N_("Looks up who a domain belongs to"),
        "mail": N_("Asks mail servers whether an address exists")}
# What it has made or read by models of the person's beside the run's own.
MAKES = {"images": N_("pictures"), "gemini": N_("Gemini"), "speech": N_("speech"),
         "transcription": N_("speech to text"), "embeddings": N_("embeddings"),
         "hosted_search": N_("the model’s own web search")}


# Returns: What an entry that can do ``a`` (manifest.access) can access, in the person's language:
#   [{"what", "says": [sentences], "told" (its maker's words)}], each kind of thing said, with that
#   it cannot where it cannot, so the person never has to guess.
def can(a: dict, licence: str = "") -> list[dict]:
    from harness.entries import registry, tiers

    out: list[dict] = []

    def row(what: str, *says: str, told: bool = False) -> None:
        kept = [s for s in says if s]
        if kept:
            out.append({"what": what, "says": kept, "told": told})

    # Returns: The names of catalog entries ``ids``.
    def names(ids) -> str:
        found = [registry.get(i) for i in ids]
        return ", ".join(e.manifest.name if e is not None else i
                         for i, e in zip(ids, found, strict=True))

    row(tr("Your project"),
        tr("Reads and changes the copy a run works on") if a["files"] == "rw" else
        tr("Reads the copy a run works on") if a["files"] == "ro" else
        tr("Not at all: only what a run gives it"))
    ways = [tr_known(WAYS[w["what"]], value=", ".join(w["value"]))
            for w in a["network"] if w["what"] in WAYS]
    net = [tr("Every public website") if a["web"] else
           tr("Only {hosts}", hosts=", ".join(a["hosts"])) if a["hosts"] else "",
           tr("Searches the web through Haskap") if a["search"] else
           tr("Reads web pages through Haskap") if a["fetch"] else "", *ways]
    row(tr("Internet and network"), *(net if any(net) else [tr("None")]))
    made = [tr_known(MAKES[w["what"]]) for w in a["network"] if w["what"] in MAKES]
    row(tr("Model"), tr("Calls the run’s model, within its spending limit") if a["model"]
        else tr("Calls none"),
        tr("Also uses, within that limit: {what}", what=", ".join(made)) if made else "")
    row(tr("Accounts and keys"), *([_account(x) for x in a["accounts"]] or [tr("None")]))
    row(tr("How it runs"), tr("Its own program, in the sandbox, for at most {n} minutes",
                       n=max(1, a["minutes"])),
        tr("Also has: {what}", what=", ".join(dict.fromkeys(
            tr_known(NEEDS[n]) for n in a["needs"] if n in NEEDS))) if a["needs"] else "",
        _kept_for(a),
        tr("Starts {agents}, each in a sandbox of its own", agents=names(a["agents"]))
        if a["agents"] else "",
        tr("Gives {agents} these tools: {tools}", agents=names(a["hosts_of_pack"]),
           tools=", ".join(a["programs"] or a["skills"]))
        if a["hosts_of_pack"] and (a["programs"] or a["skills"]) else "",
        "" if a["machine"] else tr("On this computer only"))
    row(tr("Installs"), ", ".join(a["packages"]))
    row(tr("Risk"), tiers.risk_name_shown(a["risk"]))
    row(tr("Asks you before each run"), a["confirm"], told=True)
    row(tr("Licence"), licence, told=True)
    row(tr("What it does, its maker says"), *(p["summary"] for p in a["points"]), told=True)
    return out


# Returns: For which projects an entry that can do ``a`` keeps what it keeps between its runs, "" for one that keeps
#   nothing.
def _kept_for(a: dict) -> str:
    if "home" not in a["needs"]:
        return ""
    if "." in a["shared_home"]:
        return tr("What it keeps is one folder for all your projects: a run on one can change what a run on another "
                  "finds there")
    if a["shared_home"]:
        return tr("These folders of what it keeps are shared by all your projects: {folders}. A run on one can change "
                  "what a run on another finds there", folders=", ".join(a["shared_home"]))
    return tr("Each project has its own of what it keeps")


# Returns: Account ``x`` (one of manifest.access's) in one line: its name, whether the entry needs it,
#   what it is for, and for one of its own which variables it is given and where they may be sent.
def _account(x: dict) -> str:
    said = tr("{name} (needed): {why}", name=x["name"], why=x["what"]) if x["required"] else \
        tr("{name} (optional): {why}", name=x["name"], why=x["what"])
    if not x["own"]:
        return said
    given = ", ".join(x["fields"])
    said += " " if said.endswith((".", "!", "?", "。")) else ". "
    return said + (tr("It is given {variables}, sent only to {hosts}.", variables=given,
                      hosts=", ".join(x["hosts"])) if x["hosts"] else
                   tr("It is given {variables}.", variables=given))


# Returns: What the page shows of an entry read as ``a`` (its authored manifest) with ``packages``:
#   {"name", "summary", "licence", "access"} (``can``'s rows).
def _of(a: manifest.Authored, packages) -> dict:
    return {"name": a.name, "summary": a.summary, "licence": a.licence,
            "access": can(manifest.access(a, list(packages)), a.licence)}


# Returns: Entry ``v`` (store.View) as the Catalog's section shows it: {"slug", "id", "name",
#   "state" (View's, "running" while it is made or checked), "digest", "version", "made_by",
#   "summary", "licence", "access", "problem", "problems", "run_id", "changes", "updating" (a new
#   version of an approved one, made and checked, waits for the person), "works" (an earlier
#   version goes on working meanwhile), "untried" (what of it could not be tried here yet), "setup"
#   (it has accounts, services or licences to set up) and "missing" (the accounts it needs that are
#   not connected, by name)}.
def row(state, v: store.View) -> dict:
    out = {"slug": v.slug, "id": v.id, "name": v.slug, "state": v.state, "digest": v.digest,
           "version": v.digest[:8], "problem": "", "problems": [], "run_id": "", "changes": None,
           "origin": str(v.record.get("origin") or "folder"), "passed": v.passed,
           "made_by": store.maker(v.record, v.authored.made_by if v.authored else ""),
           "approved": bool(v.record.get("approved")), "untried": [], "missing": [],
           "works": bool(v.works) and v.works != v.digest, "setup": False}
    if v.authored is not None:
        out.update(_of(v.authored, v.packages))
    if v.problem is not None:
        out["problem"] = said_error_text(v.problem)
    stands = making.standing(state, v.slug)
    if stands is not None:
        out["run_id"] = stands["run_id"]
        if stands["state"] == "running":
            out["state"] = "running"
    said = (v.record.get("checks") or {}).get(v.digest) or {}
    if v.state in ("failed", "edited"):
        out["problems"] = [saying_text(p) for p in said.get("problems") or [] if p]
    if v.state == "ready":
        out["untried"] = [saying_text(p) for p in said.get("untried") or [] if p]
    if v.works or v.state == "ready":
        out.update(_set_up(v))
    if v.state == "changed":
        out["changes"] = store.difference(v)
        out["updating"] = v.passed
    out["only"] = store.only_for(v.slug)
    return out


# Returns: What approved entry ``v`` has to set up: {"setup", "missing"} as row gives them.
def _set_up(v: store.View) -> dict:
    from harness.entries import accounts, registry

    e = registry.get(v.id)
    if e is None:
        return {}
    uses = accounts.uses(e.manifest)
    return {"setup": bool(uses or e.manifest.install.accept is not None or any(
                p.service or p.scheduled for p in e.manifest.entry_points)),
            "missing": [a["name"] for a in uses if a["required"] and not a["connected"]]}


# Returns: Every custom entry whose folder is there, for the Catalog's section, those that wait for
#   the person first.
def rows(state) -> list[dict]:
    waiting = {"changed": 0, "new": 0, "failed": 1, "unchecked": 1, "broken": 1, "edited": 1}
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
#   "received" (a teammate sent one: ``received``), "save" (save something) or "make" (make a new custom
#   entry: both harness.haskap_agents.saving.card), "saved" (its just_saved), "offer" (a custom entry that is
#   there: change it, "about", or let plans and other agents use the tool of the one agent "share"),
#   "making" ("name", "run_id"), "failed" (also "problems"; with the offer to try again), "ready"
#   (made and checked, to look at and add: row's fields) or "added". "agent": the saved agent that
#   has the entry as its tool once it is added.
def card(state, v: dict) -> dict | None:
    from harness.haskap_agents import saving

    if not registry.on():
        # (They are one of the Experiments: only an agent or a workflow is offered while those are off.)
        wants = saving.wants(state, v)
        return saving.card(state, v, wants) if wants is not None else saving.just_saved(v)
    cid = str(v.get("id") or "")
    crew = v.get("crew") if isinstance(v.get("crew"), dict) else {}
    came = all_received(str(crew.get("id") or "")) if crew.get("id") else []
    if came:
        return {"kind": "received", "more": len(came) - 1, **came[0]}
    wants = saving.wants(state, v)
    saved = (v.get("save") or {}).get("saved") or {}
    ran = store.runs_of(cid)
    # (What the person made here last is said until something else is offered.)
    slug = next((s for s, r in reversed(ran.items())
                 if wants is None or r.get("offer") == wants["id"]), "")
    if slug:
        got = _of_run(state, slug, ran[slug], wants is not None)
        if got is not None:
            mine = saved.get("as") == "agent" and ran[slug].get("offer") == v["save"].get("id")
            return {**({"offer": wants["id"], "from": wants["from"], "about": wants["about"]}
                       if wants else {}),
                    **({"agent": saved["name"]} if mine else {}), **got}
    if wants is None:
        return saving.just_saved(v)
    if (wants["from"] or {}).get("kind") == "entry":
        return {"kind": "offer", "offer": wants["id"], "name": wants["name"],
                "from": wants["from"], "about": wants["about"], "share": wants.get("share") or ""}
    return saving.card(state, v, wants)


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


__all__ = ("all_received", "can", "card", "received", "row", "rows")
