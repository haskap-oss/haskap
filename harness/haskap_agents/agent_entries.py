# harness/haskap_agents/agent_entries.py
# Purpose: The catalog entries Haskap's own agents need, taken from the agents themselves (each
#   guest's Guest.needs in harness.haskap_agents.groupchat; the programs that host Haskap's
#   agents and their steps in hosting, gateway and harness.host.workflow), so a new agent's
#   entries are installed with every size without a list of their own.
# Used by: harness.setup_sizes (what Light, Medium and the default installation add to the
#   popular entries), harness.setup_cli (whose agents an entry that does not run here is for),
#   harness.ui.agents_page (the entries a guest runs), tests/haskap_agents/test_agent_entries.py,
#   tests/installation/test_setup_sizes.py.
#
# An agent uses an entry in one of three ways:
#   host   the pinned program its session (or a saved agent's step) runs on: Claude Code and
#          Codex, of which each connection uses one (a skill pack's step chooses between the
#          same two, harness.entries.packs.choose_host).
#   run    it starts the entry as a run, so the entry is installed (the Researcher: Vane and GPT
#          Researcher).
#   skill  it is given the pack's SKILL.md as text, from the pack's pinned source. Nothing of
#          the pack runs, so only its source has to be here: a pack that is nothing else is
#          installed (its install fetches the source), one whose installation is more (Scientific
#          Skills: 6.7 GB of tools and models the Reviewer never uses) has its source fetched
#          alone (``sources``).

from __future__ import annotations

from dataclasses import dataclass

HOST, RUN, SKILL = "host", "run", "skill"


# One entry Haskap's agents need: its id, how it is used (HOST, RUN or SKILL) and the names of
# the agents that use it so (for a host: "Haskap's agents").
@dataclass(frozen=True)
class Need:
    entry: str
    use: str
    agents: tuple[str, ...]


# Returns: The catalog entries whose programs host Haskap's agents and the steps of saved agents,
#   on every kind of connection, sorted.
def hosts() -> list[str]:
    from harness.haskap_agents import gateway, hosting
    from harness.host import workflow

    return sorted({*hosting.HOST_ENTRY.values(), *gateway.RUNTIME_NAMES,
                   workflow.SAVED_AGENT_HOST, workflow.DEFAULT_HOST_AGENT})


# Returns: Every entry Haskap's own agents need, each use of it once: the hosts, then each guest's
#   in their order.
def needs() -> list[Need]:
    from harness.haskap_agents import groupchat

    out: dict[tuple[str, str], list[str]] = {(e, HOST): ["Haskap's agents"] for e in hosts()}
    for g in groupchat.GUESTS.values():
        for entry, use in g.needs():
            out.setdefault((entry, use), []).append(g.name)
    return [Need(e, use, tuple(names)) for (e, use), names in out.items()]


# Returns: Whether pack ``entry``'s installation is something besides its source, which a skill
#   given as text does not need (its source is then fetched alone).
def _source_alone(entry) -> bool:
    return entry.manifest.install.method != "none"


# Returns: The ids of the entries of catalog ``listed`` ({id: Entry}) that must be installed for
#   every one of Haskap's agents to work, in the catalog's order: their hosts, the entries they
#   run and the packs that are only their source.
def entries(listed: dict) -> list[str]:
    need = {n.entry for n in needs() if n.entry in listed
            and not (n.use == SKILL and _source_alone(listed[n.entry]))}
    return [i for i in listed if i in need]


# Returns: The ids of the packs of ``listed`` whose pinned source must be here for an agent's
#   skill, whose own installation is not needed for it, in the catalog's order. An entry that is
#   installed has its source already.
def sources(listed: dict) -> list[str]:
    need = {n.entry for n in needs() if n.use == SKILL and n.entry in listed
            and _source_alone(listed[n.entry])}
    return [i for i in listed if i in need]


# Returns: The names of the agents that use entry ``entry_id`` (not as their host), in order.
def users(entry_id: str) -> list[str]:
    return list(dict.fromkeys(x for n in needs() if n.entry == entry_id and n.use != HOST
                              for x in n.agents))


# Returns: The manifests of the listed entries guest ``g`` runs (not a pack whose skill it is
#   given as text), in order.
def runs(g) -> list:
    from harness.entries import registry

    found = []
    for entry_id, use in g.needs():
        e = registry.get(entry_id) if use == RUN else None
        if e is not None:
            found.append(e.manifest)
    return found
