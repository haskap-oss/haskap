# harness/entries/shelves.py
# Purpose: The catalog's shelves and their groups, chosen by hand: each entry's manifest names
#   its shelf (and, on a shelf that has groups, its group); nothing is guessed from its words,
#   its outputs or its risk tier.
# Used by: harness.entries.manifest (the closed sets a manifest's shelf and group are checked
#   against), harness.ui.entries_routes (GET /api/catalog: the shelves in order, with their
#   titles, blurbs and groups).

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Group:
    id: str
    title: str


@dataclass(frozen=True)
class Shelf:
    id: str
    title: str
    blurb: str
    # () for a shelf whose entries are not grouped.
    groups: tuple[Group, ...] = ()


SHELVES: tuple[Shelf, ...] = (
    Shelf("software", "Build software",
          "Agents that change your code, test it and make it look good. You read every change "
          "before it is kept.",
          (Group("coding-agents", "Coding agents"),
           Group("skills", "Skills for your coding agent"),
           Group("teams", "Teams of agents"),
           Group("testing", "Testing"))),
    Shelf("content", "Create content", "Videos, voice, music, slides, diagrams, designs and copy.",
          (Group("video", "Video"),
           Group("audio", "Voice, podcasts and music"),
           Group("slides", "Slides"),
           Group("diagrams", "Diagrams"),
           Group("design-copy", "Design and copy"))),
    Shelf("games", "Games and 3D",
          "Design and build games you can play, and models and parts in 3D."),
    Shelf("research", "Research and science",
          "Answer a question from sources, write science, run experiments, or stress-test a "
          "plan."),
    Shelf("docs", "Documents and data",
          "Read, convert and translate documents; ask questions of your data."),
    Shelf("secure", "Secure it",
          "Find secrets, vulnerable code and dependencies; test a running app; examine a "
          "binary."),
    Shelf("quality", "Check quality",
          "Check docs, web pages and a change, and report what to fix."),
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
