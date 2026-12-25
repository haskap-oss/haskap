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
#   set its own (its schema has no such field).
# Used by: harness.entries.manifest (a non-free source lives in nonfree_upstream/),
#   scripts/upstream_import.py (--non-free), harness.cli (`harness entries list`),
#   harness.ui (the catalog's cards and pages, the library, credit lines),
#   harness.haskap_agents (asking before a plan uses an entry whose licence limits its use),
#   tests/entries/test_areas.py.

from __future__ import annotations

import re
from functools import cache

MAIN, CONTRIB, NON_FREE = "main", "contrib", "non-free"
AREAS = (MAIN, CONTRIB, NON_FREE)

# The free licences, by SPDX id: each is an open-source licence (OSI) that also meets the
# DFSG. Every licence the catalog uses is here, with the common others. A licence not on this
# list is non-free until it is added here by hand, after reading it.
PERMISSIVE = frozenset({
    "MIT", "MIT-0", "Apache-2.0", "BSD-2-Clause", "BSD-3-Clause", "ISC", "Zlib", "0BSD",
    "Unlicense", "BSL-1.0", "PSF-2.0", "Python-2.0", "CC0-1.0", "CC-BY-4.0", "Artistic-2.0",
    "X11", "NCSA", "UPL-1.0",
})
COPYLEFT = frozenset({
    "GPL-2.0", "GPL-2.0-only", "GPL-2.0-or-later", "GPL-3.0", "GPL-3.0-only",
    "GPL-3.0-or-later", "LGPL-2.1", "LGPL-2.1-only", "LGPL-2.1-or-later", "LGPL-3.0",
    "LGPL-3.0-only", "LGPL-3.0-or-later", "AGPL-3.0", "AGPL-3.0-only", "AGPL-3.0-or-later",
    "MPL-2.0", "EPL-1.0", "EPL-2.0", "CC-BY-SA-4.0", "OFL-1.1",
})
FREE = PERMISSIVE | COPYLEFT
# The exceptions a free licence may carry ("GPL-2.0-only WITH Classpath-exception-2.0"): each
# only gives more permission.
FREE_EXCEPTIONS = frozenset({"Classpath-exception-2.0", "LLVM-exception", "GCC-exception-3.1",
                             "Autoconf-exception-3.0", "Bison-exception-2.2"})

# What a non-free licence allows, in one plain sentence, and the limit on its use that Haskap
# asks the person about before a plan uses it ("non-commercial"; "" when Haskap does not ask:
# a program used on the person's own plan or key is that subscription's own terms).
NON_FREE_TERMS: dict[str, tuple[str, str]] = {
    "CC-BY-NC-4.0": ("Free for non-commercial use only", "non-commercial"),
    "CC-BY-NC-SA-4.0": (("Free for non-commercial use only; changed copies keep the same "
                         "licence"), "non-commercial"),
    "CC-BY-NC-ND-4.0": ("Free for non-commercial use only, and only as published",
                        "non-commercial"),
    "CC-BY-NC-3.0": ("Free for non-commercial use only", "non-commercial"),
    "CC-BY-NC-SA-3.0": (("Free for non-commercial use only; changed copies keep the same "
                         "licence"), "non-commercial"),
    "PolyForm-Noncommercial-1.0.0": ("Free for non-commercial use only", "non-commercial"),
    "proprietary": ("Used under its maker's own terms; it may not be copied or changed", ""),
    # One of the person's custom entries whose maker states none (harness.custom_entries): they saw
    # that when they approved it, so a plan asks nothing.
    "LicenseRef-not-stated": ("Its maker states no licence", ""),
    "LicenseRef-proprietary": (("Used under its maker's own terms; it may not be copied or "
                                "changed"), ""),
    # GitHub's CodeQL Terms and Conditions (the CodeQL CLI's LICENSE.md): use on open-source
    # code, for academic research or a demonstration only, unless the person's organisation
    # has a GitHub Advanced Security licence.
    "LicenseRef-GitHub-CodeQL-Terms": (("Free only for open-source code, academic research and "
                                        "demonstrations; any other code needs a GitHub Advanced "
                                        "Security licence"), "open-source-only"),
    # The GitHub Copilot CLI License (github/copilot-cli's LICENSE.md, the npm packages'
    # LICENSE.md): installed and run as published, redistributed unmodified only as part of an
    # application that does more than it; its models are reached on the person's own connection.
    "LicenseRef-GitHub-Copilot-CLI": (("Free from GitHub to install and run as "
                                               "published; it may not be copied or changed"),
                                              ""),
    # Google's Android Software Development Kit License Agreement: the SDK may be used only to
    # develop apps for compatible implementations of Android, and the person accepts it in the
    # entry's Setup before it is installed (harness.entries.licence_accept).
    "LicenseRef-Android-SDK-License": (("Free from Google, only for making apps for Android, "
                                        "once you accept Google's licence agreement; it may not "
                                        "be copied or changed"), "android-apps"),
    # Rowan Scientific's own terms (its skill's SKILL.md: "Proprietary (API key required)"; its
    # Terms of Service, https://labs.rowansci.com/terms-of-service, last updated September 17,
    # 2025): its hosted service, with its documentation, used with the person's own Rowan account
    # and credits, for research, development and education; what the account's plan includes is
    # the person's to say, so Haskap asks.
    "LicenseRef-Rowan-Terms": (("Used with your own Rowan account under Rowan's Terms of "
                                "Service: free credits each week, more paid; it may not be "
                                "copied or changed"), "own-plan"),
    # MotherDuck's terms of service (its Master Subscription Agreement): its DuckDB extension is
    # licensed to its customers, to install for reaching MotherDuck's service on their own
    # account; the person accepts the terms in the entry's Setup before it is installed.
    "LicenseRef-MotherDuck-Terms": (("Free from MotherDuck to install for using MotherDuck on "
                                     "your own account, once you accept MotherDuck's terms of "
                                     "service; it may not be copied or changed"), ""),
    # The Commons Clause License Condition v1.0 on the LGPL 2.1 (opengrep-rules' LICENSE, the
    # Semgrep rules it forked): used and changed as the LGPL allows, but never sold, nor a
    # paid product or service (hosting, consulting, support) whose value comes from it; the
    # person accepts it in the entry's Setup before it is fetched.
    "LicenseRef-Commons-Clause-LGPL-2.1": (("Free to use and change, but not to sell, nor to "
                                            "sell a product or service whose value comes from "
                                            "it (the Commons Clause), once you accept its "
                                            "licence"), ""),
    # Valve's Steam Subscriber Agreement, which SteamCMD is used under with the person's own
    # Steam account (publishing a game also needs their Steamworks partner account); the person
    # accepts it in the entry's Setup before it is installed.
    "LicenseRef-Steam-Subscriber-Agreement": (("Used with your own Steam account under Valve's "
                                               "Steam Subscriber Agreement, once you accept it; "
                                               "it may not be copied or changed"), "own-plan"),
    # Unity's Terms of Service, which the Unity CLI and the person's own Unity editors are used
    # under with their own Unity account and licence; an agent may use Unity only through the
    # Unity CLI (17.2(ff), section 26 "Authorized Agentic Access"); the person accepts them in
    # the entry's Setup before it is installed.
    "LicenseRef-Unity-Terms-of-Service": (("Used with your own Unity account and licence under "
                                           "Unity's Terms of Service, once you accept them; an "
                                           "agent drives Unity only through the Unity CLI; it "
                                           "may not be copied or changed"), "own-plan"),
    # Epic's Unreal Engine End User License Agreement, which the person's own Unreal Engine
    # installation is used under: free below its revenue thresholds, seats or royalties above
    # them, and never "as prompt-based input where the Generative AI Program trains on input
    # data" (its 6(e)); the person accepts it in the entry's Setup.
    "LicenseRef-Unreal-Engine-EULA": (("Used on your own Unreal Engine installation under Epic's "
                                       "Unreal Engine EULA, once you accept it: free below its "
                                       "revenue thresholds, seats or a royalty above them; it "
                                       "may not be copied or changed"), "unreal-eula"),
    # No licence at all (Paper2All: no licence file, none named in its README): its authors
    # keep every right, so no one has their permission to use, change or share it
    # (choosealicense.com's "No License", which the person accepts in the entry's Setup before
    # it is fetched from its own repository); it is used at the person's own discretion.
    "LicenseRef-No-Licence": (("No licence: its authors have given no one permission to use, "
                               "change or share it, so you use it at your own discretion, "
                               "once you accept that; it may not be copied or changed"),
                              "no-licence"),
}
# A non-free licence this table does not know: Haskap cannot say what it allows, so it asks.
NOT_STATED = "LicenseRef-not-stated"
UNKNOWN = ("Not an open-source licence Haskap knows; its licence text says what it allows",
           "unknown")

# How a licence id is written for people where its SPDX id is not how it is known.
SHOWN = {
    "CC-BY-NC-4.0": "CC BY-NC 4.0", "CC-BY-NC-SA-4.0": "CC BY-NC-SA 4.0",
    "CC-BY-NC-ND-4.0": "CC BY-NC-ND 4.0", "CC-BY-NC-3.0": "CC BY-NC 3.0",
    "CC-BY-NC-SA-3.0": "CC BY-NC-SA 3.0", "CC-BY-4.0": "CC BY 4.0",
    "CC-BY-SA-4.0": "CC BY-SA 4.0", "CC0-1.0": "CC0 1.0",
    "PolyForm-Noncommercial-1.0.0": "PolyForm Noncommercial 1.0.0",
    "LicenseRef-GitHub-CodeQL-Terms": "GitHub CodeQL Terms",
    "LicenseRef-Android-SDK-License": "Android SDK License",
    "LicenseRef-GitHub-Copilot-CLI": "GitHub Copilot CLI License",
    "LicenseRef-Rowan-Terms": "Rowan Terms",
    "LicenseRef-MotherDuck-Terms": "MotherDuck Terms",
    "LicenseRef-Commons-Clause-LGPL-2.1": "LGPL 2.1 with the Commons Clause",
    "LicenseRef-Steam-Subscriber-Agreement": "Steam Subscriber Agreement",
    "LicenseRef-Unity-Terms-of-Service": "Unity Terms of Service",
    "LicenseRef-Unreal-Engine-EULA": "Unreal Engine EULA",
    "LicenseRef-No-Licence": "No licence",
}

# The plans whose sessions run on a program of the catalog: an entry reached on that plan
# goes through it (the Claude plan and the GLM Coding Plan through Claude Code, the ChatGPT
# plan through Codex). API keys, OpenRouter and a local model need no program of the catalog.
CONNECTION_RUNTIME = {"claude_sub": "claude-code", "glm_sub": "claude-code",
                      "chatgpt_sub": "codex"}

_FOLD = {x.lower(): x for x in (*FREE, *NON_FREE_TERMS, *FREE_EXCEPTIONS)}
_TOKEN = re.compile(r"\s*(\(|\)|[A-Za-z0-9.+:-]+)")


class LicenceError(ValueError):
    pass


# Returns: The tokens of SPDX expression ``expr``.
# Errors: LicenceError for an empty expression or a character no SPDX expression has.
def _tokens(expr: str) -> list[str]:
    out, pos, s = [], 0, str(expr or "").strip()
    while pos < len(s):
        m = _TOKEN.match(s, pos)
        if not m:
            raise LicenceError(f"{expr!r} is not an SPDX licence expression")
        out.append(m.group(1))
        pos = m.end()
        while pos < len(s) and s[pos].isspace():
            pos += 1
    if not out:
        raise LicenceError("no licence is named")
    return out


# A parsed expression: ("id", "MIT"), ("with", id, exception), ("and", a, b), ("or", a, b).
# Precedence as SPDX gives it: WITH binds tightest, then AND, then OR.
def parse(expr: str) -> tuple:
    toks = _tokens(expr)
    pos = 0

    def peek() -> str:
        return toks[pos].upper() if pos < len(toks) else ""

    def take() -> str:
        nonlocal pos
        if pos >= len(toks):
            raise LicenceError(f"{expr!r} ends too early")
        pos += 1
        return toks[pos - 1]

    def atom() -> tuple:
        t = take()
        if t == "(":
            node = either()
            if take() != ")":
                raise LicenceError(f"{expr!r}: a bracket is not closed")
            return node
        if t.upper() in ("AND", "OR", "WITH", ")"):
            raise LicenceError(f"{expr!r}: {t} where a licence was expected")
        node: tuple = ("id", t)
        if peek() == "WITH":
            take()
            node = ("with", t, take())
        return node

    def both() -> tuple:
        node = atom()
        while peek() == "AND":
            take()
            node = ("and", node, atom())
        return node

    def either() -> tuple:
        node = both()
        while peek() == "OR":
            take()
            node = ("or", node, both())
        return node

    tree = either()
    if pos != len(toks):
        raise LicenceError(f"{expr!r}: {toks[pos]} is not where it can be")
    return tree


# Returns: The SPDX id as the list writes it ("mit" is "MIT"; "GPL-2.0+" is "GPL-2.0-or-later").
def _canon(lid: str) -> str:
    lid = lid.strip()
    if lid.endswith("+"):
        lid = lid[:-1] + "-or-later"
    return _FOLD.get(lid.lower(), lid)


def _free(node: tuple) -> bool:
    kind = node[0]
    if kind == "id":
        return _canon(node[1]) in FREE
    if kind == "with":
        return _canon(node[1]) in FREE and _canon(node[2]) in FREE_EXCEPTIONS
    if kind == "and":
        return _free(node[1]) and _free(node[2])
    return _free(node[1]) or _free(node[2])


# Returns: Whether licence expression ``expr`` is free: a single id on the list (with a free
#   exception, if any); "A OR B" when either is; "A AND B" when both are. An expression that
#   cannot be read is not free.
@cache
def is_free(expr: str) -> bool:
    try:
        return _free(parse(expr))
    except LicenceError:
        return False


# Returns: The ids named in ``expr`` (SPDX's spelling where known); [expr] when it cannot be read.
def ids_of(expr: str) -> list[str]:
    try:
        tree = parse(expr)
    except LicenceError:
        return [str(expr)]
    out: list[str] = []

    def walk(n: tuple) -> None:
        if n[0] in ("id", "with"):
            out.append(_canon(n[1]))
        else:
            walk(n[1])
            walk(n[2])

    walk(tree)
    return out


# Returns: Licence expression ``expr`` as people know it ("CC-BY-NC-4.0" is "CC BY-NC 4.0").
def shown(expr: str) -> str:
    s = str(expr or "")
    for lid in sorted(SHOWN, key=len, reverse=True):
        s = re.sub(rf"(?<![A-Za-z0-9.-]){re.escape(lid)}(?![A-Za-z0-9.-])", SHOWN[lid], s)
    return s


# Returns: (what licence ``expr`` allows in one plain sentence, the limit on its use Haskap
#   asks about: "non-commercial", "unknown", or "" when it asks nothing).
def terms(expr: str) -> tuple[str, str]:
    if is_free(expr):
        if _permissive(expr):
            return "Free to use, change and share, for any purpose", ""
        return ("Free to use, change and share, for any purpose; changed copies keep the "
                "same licence"), ""
    for lid in ids_of(expr):
        if lid in NON_FREE_TERMS:
            return NON_FREE_TERMS[lid]
    return UNKNOWN


# Returns: Whether ``expr`` can be taken under permissive licences only (every id of it is
#   one, or a side of an OR is).
def _permissive(expr: str) -> bool:
    try:
        tree = parse(expr)
    except LicenceError:
        return False

    def perm(n: tuple) -> bool:
        if n[0] == "id":
            return _canon(n[1]) in PERMISSIVE
        if n[0] == "with":
            return False
        if n[0] == "and":
            return perm(n[1]) and perm(n[2])
        return perm(n[1]) or perm(n[2])

    return perm(tree)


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
