# harness/entries/shelves.py
# Purpose: The catalog's shelves and their groups, chosen by hand: each entry's manifest names
#   its shelf (and, on a shelf that has groups, its group); nothing is guessed from its words,
#   its outputs or its risk tier.
# Used by: harness.entries.manifest (the closed sets a manifest's shelf and group are checked
#   against), harness.ui.entries_routes (GET /api/catalog: the shelves in order, with their
#   titles, short names, blurbs and groups).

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
    # The Catalog's tab for it: a word or two (the title shows on hover).
    short: str
    blurb: str
    # () for a shelf whose entries are not grouped.
    groups: tuple[Group, ...] = ()


SHELVES: tuple[Shelf, ...] = (
    Shelf("software", "Build software", "Software",
          "Agents that change your code, test it and make it look good. You read every change "
          "before it is kept.",
          (Group("coding-agents", "Coding agents"),
           Group("skills", "Skills for your coding agent"),
           Group("teams", "Teams of agents"),
           Group("testing", "Testing"))),
    Shelf("content", "Create content", "Content",
          "Videos, voice, music, slides, diagrams, designs and copy.",
          (Group("video", "Video"),
           Group("audio", "Voice, podcasts and music"),
           Group("slides", "Slides"),
           Group("diagrams", "Diagrams"),
           Group("design-copy", "Design and copy"))),
    Shelf("games", "Games and 3D", "Games and 3D",
          "Design and build games you can play, and models and parts in 3D.",
          (Group("games", "Games"),
           Group("3d", "3D models and parts"))),
    Shelf("research", "Research and science", "Research",
          "Answer a question from sources, write science, run experiments, or stress-test a "
          "plan.",
          (Group("answer", "Answer from sources"),
           Group("write", "Write science"),
           Group("experiment", "Experiments and tuning"),
           Group("plans", "Stress-test a plan"))),
    Shelf("docs", "Documents and data", "Documents",
          "Read, convert and translate documents; ask questions of your data.",
          (Group("documents", "Documents"),
           Group("data", "Data"))),
    Shelf("secure", "Secure it", "Security",
          "Find secrets, vulnerable code and dependencies; test a running app; examine a "
          "binary.",
          (Group("code", "Your code"),
           Group("dependencies", "Dependencies"),
           Group("apps", "Running apps and binaries"))),
    Shelf("quality", "Review docs, pages and changes", "Review",
          "Check docs, web pages and a change, and report what to fix.",
          (Group("docs", "Docs and writing"),
           Group("pages", "Web pages and changes"),
           Group("lint", "Code and scripts"))),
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
