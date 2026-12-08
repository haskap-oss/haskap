# harness/entries/shelves.py
# Purpose: The catalog's shelves and their groups, chosen by hand: each entry's manifest names
#   its shelf (and, on a shelf that has groups, its group); nothing is guessed from its words,
#   its outputs or its risk tier.
# Used by: harness.entries.manifest (the closed sets a manifest's shelf and group are checked
#   against), harness.ui.entries_routes (GET /api/catalog: the shelves in order, with their
#   titles, short names, blurbs and groups).

from __future__ import annotations

from dataclasses import dataclass

from harness.ui.words import N_


@dataclass(frozen=True)
class Group:
    id: str
    title: str


@dataclass(frozen=True)
class Shelf:
    id: str
    title: str
    # The Catalog's tab for it: a word or two (the title shows on hover).
    short: str
    blurb: str
    # () for a shelf whose entries are not grouped.
    groups: tuple[Group, ...] = ()


SHELVES: tuple[Shelf, ...] = (
    Shelf("software", N_("Build software"), N_("Software"),
          N_("Agents that change your code, test it and make it look good. You read every change "
          "before it is kept."),
          (Group("coding-agents", N_("Coding agents")),
           Group("skills", N_("Skills for your coding agent")),
           Group("teams", N_("Teams of agents")),
           Group("testing", N_("Testing")))),
    Shelf("content", N_("Create content"), N_("Content"),
          N_("Videos, voice, music, slides, diagrams, designs and copy."),
          (Group("video", N_("Video")),
           Group("audio", N_("Voice, podcasts and music")),
           Group("slides", N_("Slides")),
           Group("diagrams", N_("Diagrams")),
           Group("design-copy", N_("Design and copy")))),
    Shelf("games", N_("Games and 3D"), N_("Games and 3D"),
          N_("Design and build games you can play, and models and parts in 3D."),
          (Group("games", N_("Games")),
           Group("3d", N_("3D models and parts")))),
    Shelf("research", N_("Research and science"), N_("Research"),
          N_("Answer a question from sources, write science, run experiments, or stress-test a "
          "plan."),
          (Group("answer", N_("Answer from sources")),
           Group("write", N_("Write science")),
           Group("experiment", N_("Experiments and tuning")),
           Group("plans", N_("Stress-test a plan")))),
    Shelf("docs", N_("Documents and data"), N_("Documents"),
          N_("Read, convert and translate documents; ask questions of your data."),
          (Group("documents", N_("Documents")),
           Group("data", N_("Data")))),
    Shelf("secure", N_("Secure it"), N_("Security"),
          N_("Find secrets, vulnerable code and dependencies; test a running app; examine a "
          "binary."),
          (Group("code", N_("Your code")),
           Group("dependencies", N_("Dependencies")),
           Group("apps", N_("Running apps and binaries")))),
    Shelf("quality", N_("Review docs, pages and changes"), N_("Review"),
          N_("Check docs, web pages and a change, and report what to fix."),
          (Group("docs", N_("Docs and writing")),
           Group("pages", N_("Web pages and changes")),
           Group("lint", N_("Code and scripts")))),
)

BY_ID: dict[str, Shelf] = {s.id: s for s in SHELVES}


# Returns: Why ``shelf`` and ``group`` are not a shelf and one of its groups (or no group, on
#   a shelf that has none), or "".
def problem(shelf: str, group: str | None) -> str:
    s = BY_ID.get(shelf)
    if s is None:
        return f"unknown shelf {shelf!r} (one of: {', '.join(BY_ID)})"
    ids = [g.id for g in s.groups]
    if not ids:
        return f"the shelf {shelf!r} has no groups, so it takes no group" if group else ""
    if group not in ids:
        return (f"an entry on the shelf {shelf!r} names its group (one of: {', '.join(ids)})"
                if not group else f"unknown group {group!r} on the shelf {shelf!r} "
                f"(one of: {', '.join(ids)})")
    return ""
