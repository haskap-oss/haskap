# harness/entries/areas.py
# Purpose: Which area of the catalog an entry is in, by Debian's model (Debian Policy ch. 2,
#   https://www.debian.org/doc/debian-policy/ch-archive.html, and the Debian Free Software
#   Guidelines, https://www.debian.org/social_contract): a written list of free licences
#   decides, never the entry. "main": its licence is free and it runs without anything
#   non-free; "contrib": its licence is free but every way it can run needs a non-free entry
#   or runtime (a skill pack whose only host is Claude Code, or one that needs a vendor's program,
#   pack.requires: Google's Android SDK for Android Skills); "non-free": its licence is not
#   on the list (Claude Code's "proprietary", a non-commercial licence: the DFSG's point 6,
#   no discrimination against fields of endeavour). The area is classified here from the
#   manifest's licence, kind, hosts, agents, connections and toolchain; a manifest cannot
#   set its own (its schema has no such field). The licences, their terms and how an SPDX
#   expression is read are Rust: harness/platform/shared/native/src/entries/areas.rs.
# Used by: harness.entries.manifest (a non-free source lives in nonfree_upstream/),
#   scripts/upstream_import.py (--non-free), harness.cli (`harness entries list`),
#   harness.ui (the catalog's cards and pages, the library, credit lines),
#   harness.haskap_agents (asking before a plan uses an entry whose licence limits its use),
#   tests/entries/test_areas.py.

from __future__ import annotations

from functools import cache

from harness.platform import native

_LICENCES = native.part("areas")

MAIN, CONTRIB, NON_FREE = "main", "contrib", "non-free"
AREAS = (MAIN, CONTRIB, NON_FREE)

# The free licences, by SPDX id (a licence not on the list is non-free until it is added there by hand, after
# reading it), and the exceptions a free licence may carry.
PERMISSIVE = frozenset(_LICENCES.PERMISSIVE)
COPYLEFT = frozenset(_LICENCES.COPYLEFT)
FREE = PERMISSIVE | COPYLEFT
FREE_EXCEPTIONS = frozenset(_LICENCES.FREE_EXCEPTIONS)
# What a non-free licence allows, in one plain sentence, and the limit on its use that Haskap asks the person
# about before a plan uses it.
NON_FREE_TERMS: dict[str, tuple[str, str]] = {i: (says, limit)
                                              for i, says, limit in _LICENCES.NON_FREE_TERMS}
# A program whose maker states no licence (a custom entry).
NOT_STATED = "LicenseRef-not-stated"
# How a licence id is written for people where its SPDX id is not how it is known.
SHOWN = dict(_LICENCES.SHOWN)

# The plans whose sessions run on a program of the catalog: an entry reached on that plan
# goes through it (the Claude plan and the GLM Coding Plan through Claude Code, the ChatGPT
# plan through Codex). API keys, OpenRouter and a local model need no program of the catalog.
CONNECTION_RUNTIME = {"claude_sub": "claude-code", "glm_sub": "claude-code",
                      "chatgpt_sub": "codex"}


# Returns: Whether licence expression ``expr`` is free: a single id on the list (with a free
#   exception, if any); "A OR B" when either is; "A AND B" when both are. An expression that
#   cannot be read is not free.
def is_free(expr: str) -> bool:
    return _LICENCES.is_free(native.text(expr or ""))


# Returns: The ids named in ``expr`` (SPDX's spelling where known); [expr] when it cannot be read.
def ids_of(expr: str) -> list[str]:
    return _LICENCES.ids_of(native.text(expr or ""))


# Returns: Licence expression ``expr`` as people know it ("CC-BY-NC-4.0" is "CC BY-NC 4.0").
def shown(expr: str) -> str:
    return _LICENCES.shown(native.text(expr or ""))


# Returns: (what licence ``expr`` allows in one plain sentence, the limit on its use Haskap
#   asks about: "non-commercial", "unknown", or "" when it asks nothing).
def terms(expr: str) -> tuple[str, str]:
    return _LICENCES.terms(native.text(expr or ""))


# ------------------------------------------------------------------ entries

# Returns: The manifest of catalog entry ``entry_id`` (listed or not), or None when it cannot
#   be read: what ``needs`` looks hosts and agents up in by default.
@cache
def _manifest_of(entry_id: str):
    from harness.entries import registry

    try:
        return registry.load_one(entry_id).manifest
    except (ValueError, OSError):
        return None


# Returns: The non-free entries (their names, in order) that every way ``m`` can run needs:
#   its only hosts (a skill pack), its only agents (an orchestrator), the program of its only
#   connections (an entry reached only on plans whose sessions run on a non-free program) or
#   the toolchain it is installed from. () when some way needs none, or for a non-free entry
#   itself (its own licence decides). ``lookup`` gives another entry's manifest by id (None
#   when there is none); the checkout's by default.
def needs(m, lookup=None) -> tuple[str, ...]:
    look = lookup or _manifest_of
    if not is_free(m.upstream.licence):
        return ()
    out: list[str] = []

    def nonfree(ids) -> list[str]:
        names = []
        for i in ids:
            other = look(i) if i != m.id else None
            if other is None or is_free(other.upstream.licence):
                return []
            names.append(other.name)
        return names

    if m.pack is not None and m.pack.hosts:
        out += nonfree(m.pack.hosts)
    if m.agents:
        out += nonfree(m.agents)
    if m.models is not None:
        ways = [c for c, how in m.models.connections.items() if how != "unsupported"]
        if ways:
            runtimes = [CONNECTION_RUNTIME.get(c, "") for c in ways]
            if all(runtimes):
                out += nonfree(dict.fromkeys(runtimes))
    tool = getattr(m.install, "toolchain", "") or ""
    if tool and tool != m.id and look(tool) is not None:
        out += nonfree([tool])
    for r in required(m, look):
        # A vendor's program it needs (pack.requires): every run uses it.
        out += nonfree([r.id])
    return tuple(dict.fromkeys(out))


# Returns: The manifests of the vendor programs ``m`` needs (pack.requires), in its order.
def required(m, lookup=None) -> list:
    look = lookup or _manifest_of
    pack = getattr(m, "pack", None)
    got = [look(i) for i in (getattr(pack, "requires", None) or ())]
    return [r for r in got if r is not None]


# Returns: The manifest whose licence limits what ``m`` may be used for: its own when that is not
#   free, else the vendor program's it needs whose terms do (Google's Android SDK for Android Skills), else
#   ``m`` itself, whose licence limits nothing.
def limiting(m, lookup=None):
    if not is_free(m.upstream.licence):
        return m
    return next((r for r in required(m, lookup) if not is_free(r.upstream.licence)), m)


# Returns: The credit lines of the vendor programs ``m`` needs, as its card shows them beside its
#   own licence: [{"id", "name", "words" (what it asks, pack.requires), "licence_line", "allows",
#   "repo", "version"}]; [] for none.
def requirement_facts(m, lookup=None) -> list[dict]:
    return [{"id": r.id, "name": r.name, "words": m.pack.requires.get(r.id, ""),
             "licence_line": licence_line(r, lookup),
             "allows": terms(r.upstream.licence)[0] + ".",
             "authors": r.upstream.authors, "repo": r.upstream.repo,
             "version": r.upstream.tag or r.upstream.commit[:12]}
            for r in required(m, lookup)]


# Returns: The area of manifest ``m``: "non-free" when its licence is not free, "contrib" when
#   it is free but every way it runs needs a non-free entry (``needs``), else "main".
def area(m, lookup=None) -> str:
    if not is_free(m.upstream.licence):
        return NON_FREE
    return CONTRIB if needs(m, lookup) else MAIN


# Returns: The licence as a credit line shows it: "MIT"; "CC BY-NC 4.0 · non-free";
#   "MIT · needs Claude Code".
# Returns: Licence ``expr`` as the person reads it: its name (shown), "proprietary" in their
#   language (the one licence that is a word, not a name).
def _shown_words(expr: str) -> str:
    from harness.ui.words import tr

    lic = shown(expr)
    if expr == NOT_STATED:
        return tr("no licence stated")
    return tr("proprietary{#a program's licence: not open}") if lic.strip().lower() == "proprietary" \
        else lic


def licence_line(m, lookup=None) -> str:
    from harness.ui.words import tr

    lic = _shown_words(m.upstream.licence)
    a = area(m, lookup)
    if m.upstream.licence == NOT_STATED:
        return lic
    if a == NON_FREE:
        return tr("{licence} · non-free", licence=lic)
    if a == CONTRIB:
        got = list(needs(m, lookup))
        what = got[0] if len(got) == 1 else tr("{list} and {last}", list=", ".join(got[:-1]),
                                                   last=got[-1]) if got else ""
        return tr("{licence} · needs {what}", licence=lic, what=what)
    return lic


# Returns: The licence in one short line, as a pop-up's Licence row shows it: its name, with
#   " · non-free" when it is not free ("MIT"; "Proprietary · non-free"). What it needs (a
#   contrib entry's) is not said here.
def licence_short(m, lookup=None) -> str:
    from harness.ui.words import tr

    lic = _shown_words(m.upstream.licence)
    lic = lic[:1].upper() + lic[1:]
    return tr("{licence} · non-free", licence=lic) if area(m, lookup) == NON_FREE \
        and m.upstream.licence != NOT_STATED else lic


# Returns: What Haskap asks before a plan uses ``m``, or "" when it asks nothing (a free
#   licence, or a non-free program used on the person's own subscription's terms): whether the
#   work is non-commercial, open-source code (CodeQL's terms), covered by the person's own plan
#   with the maker (Burp Suite's), or allowed by a licence Haskap does not know.
#   A free project that needs a vendor's program is asked about for that program's terms.
def question(m) -> str:
    held = limiting(m)
    limit = terms(held.upstream.licence)[1]
    if held is not m:
        its = m.pack.requires.get(held.id, held.name)
        if limit == "android-apps":
            return (f"{m.name} needs {its}: Google's licence allows the SDK only to make apps "
                    "for Android. Is this work an Android app?")
    if limit == "non-commercial":
        return f"{m.id} is free for non-commercial use only. Is this work non-commercial?"
    if limit == "open-source-only":
        return (f"{m.id} may be used only on open-source code, for academic research or a "
                "demonstration, unless you have a GitHub Advanced Security licence. Is this "
                "work one of those?")
    if limit == "own-plan":
        return (f"{m.id} is used under its maker's terms with your own account, and what you "
                "may do with it depends on your plan with them. Does your plan cover this work?")
    if limit == "android-apps":
        return (f"{m.id} may be used only to make apps for Android, under Google's licence "
                "agreement. Is this work an Android app?")
    if limit == "unreal-eula":
        return (f"{m.id} is used under Epic's Unreal Engine EULA: free below its revenue "
                "thresholds, with seats or a royalty above them, and never sent to a model that "
                "trains on what it is sent. Does your plan with Epic cover this work, and does "
                "your model connection keep what it is sent out of training?")
    if limit == "no-licence":
        return (f"{m.id} has no licence: its authors have given no one permission to use it, so "
                "you use it at your own discretion. Do you want to use it for this work?")
    if limit == "unknown":
        return (f"{m.id} is under {shown(m.upstream.licence)}, a licence that is not open "
                "source and that Haskap does not know. Does its licence allow this work?")
    return ""


# Returns: Non-free part ``name`` of manifest ``m`` (its nonfree_parts: Scientific Skills'
#   rowan) as what reads a manifest's licence reads it (question, facts, licence_line,
#   limiting): its id "<entry>/<part>" (the key a plan's licence answer is kept under), its name,
#   its own licence and authors at the entry's repository and pin, the entry's shelf; ``of`` is
#   the entry's id.
def part(m, name: str):
    from types import SimpleNamespace

    p = m.nonfree_parts[name]
    up = SimpleNamespace(licence=p.licence, licence_files=p.licence_files,
                         authors=p.authors or m.upstream.authors, repo=m.upstream.repo,
                         commit=m.upstream.commit, tag=m.upstream.tag, kind="git")
    return SimpleNamespace(id=f"{m.id}/{name}", name=f"{m.name}: {name}", upstream=up,
                           shelf=m.shelf, group=m.group, pack=None, agents=(), models=None,
                           install=SimpleNamespace(toolchain=""), nonfree_parts={}, of=m.id,
                           part=name)


# Returns: The licence facts of each non-free part of ``m`` (its nonfree_parts), as its card and
#   page show each beside the entry's own licence: [{"id", "part", "name", "licence",
#   "licence_line", "allows", "authors", "skills"}]; [] for an entry with none.
def part_facts(m) -> list[dict]:
    out = []
    for name in getattr(m, "nonfree_parts", None) or {}:
        v = part(m, name)
        skills = [s.name for s in (m.pack.skills if m.pack else ()) if s.part == name]
        out.append({"id": v.id, "part": name, "name": name, "licence": v.upstream.licence,
                    "licence_line": licence_line(v), "allows": terms(v.upstream.licence)[0] + ".",
                    "authors": v.upstream.authors, "skills": skills})
    return out


# Returns: {"area", "licence", "licence_line", "allows", "needs"}: the facts a credit, a card
#   or a listing shows of ``m``'s licence.
def facts(m, lookup=None) -> dict:
    return {"area": area(m, lookup), "licence": m.upstream.licence,
            "licence_line": licence_line(m, lookup),
            "allows": terms(m.upstream.licence)[0] + ".",
            "needs": list(needs(m, lookup))}
