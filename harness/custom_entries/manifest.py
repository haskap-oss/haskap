# harness/custom_entries/manifest.py
# Purpose: The manifest of a custom entry (adapter/manifest.yaml) and the full manifest Haskap
#   completes from it, so a custom entry goes through the same code, with the same abilities and
#   the same controls, as a built-in one.
# Used by: harness.custom_entries (registry, checking, making's kit, store's approval).
#
# What reads, checks and completes it is Rust (harness/platform/shared/native/src/custom_entries/manifest.rs);
# here are what an entry may not say and why, and the sentences it is refused with.
#
# It is written as a built-in entry's is (harness.entries.manifest), with every field one of
# those has, but for the facts Haskap writes itself (FORBIDDEN): the id and the pin come from the
# folder and its hash, and the controls are Haskap's. What may be left out is filled in (completed).
# Its own are ``made_by`` and ``licence`` in place of the upstream record, ``tests`` (the commands
# that test it), and an account of its own among ``accounts`` (harness.custom_entries.accounts).
# Its text is another person's: read as data, never as an instruction.

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from harness.custom_entries import accounts as own_accounts
from harness.custom_entries.refusals import CustomRefused
from harness.entries import manifest as built_in
from harness.platform import native
from harness.runtime.typed import refusals

_RUST = native.part("custom_entry_manifest")

PREFIX = "custom-"
# What stands for a licence nobody gave (never shown as one).
NO_LICENCE = "LicenseRef-not-stated"
# The fields Haskap writes itself, each with why the entry does not say it.
FORBIDDEN = {
    "id": "Haskap makes the id from the folder's name, so no entry can take another's",
    "upstream": "Haskap pins a custom entry by the hash of its folder; say made_by and licence",
    "source": "its source is its tool folder, pinned by the folder's hash",
    "shelf": "custom entries have a section of their own in the Catalog",
    "group": "custom entries have a section of their own in the Catalog",
    "sandbox.signin": "the Claude plan's own sign-in is given to Claude Code itself alone; an "
                      "entry's requests reach the plan through Haskap, and the Claude Code it "
                      "starts signs in by itself in a sandbox of its own",
}


# The way of working Haskap gives every entry with MCP servers: one of their tools called with no
# agent (harness.custom_entries.tools), as a step or as an agent's tool. Its plan is Haskap's own
# (harness.custom_entries.confined), so its author writes no runner for it.
CALL = "call"
_CALL_POINT = {
    "id": CALL, "summary": "Calls one tool of its MCP server, with no agent. Its task is JSON: "
                           '{"tool": its name, "arguments": {...}}.',
    "argv": [CALL], "inputs": [{"name": "task", "kind": "task"}],
    "outputs": [{"name": "answer", "kind": "document", "glob": "answer.md"},
                {"name": "files", "kind": "document", "glob": "files/*", "required": False}],
    "timeout_s": 1800}
# How deep a manifest may be nested (DEEPEST in the Rust that reads it).
_DEEPEST = _RUST.DEEPEST


# is_call(m, p) -> bool. Returns: Whether entry point ``p`` of manifest ``m`` is the one Haskap gave it (CALL).
is_call = _RUST.is_call


# The full manifest of a custom entry (completed), a class of its own so every place that is
# given one can tell it is custom.
class CustomManifest(built_in.EntryManifest):
    @property
    def custom(self) -> bool:
        return True


# What adapter/manifest.yaml holds: ``data``, what was written there (checked, and held in Rust for
# ``completed``), the accounts of its own it declares, by their short names, and ``full``, the manifest it
# completes to (under a stand-in id: completed gives the entry's own).
@dataclass(frozen=True)
class Authored:
    data: object
    own: dict[str, own_accounts.Own]
    full: CustomManifest = field(repr=False)
    made_by: str = ""
    licence: str = ""
    # The commands that run its own tests (harness.custom_entries.checking), each its arguments,
    # with {tool}, {adapter}, {tests}, {install} and {scratch} for those folders.
    tests: tuple[tuple[str, ...], ...] = ()

    @property
    def name(self) -> str:
        return self.full.name

    @property
    def summary(self) -> str:
        return self.full.summary

    @property
    def outcome(self) -> str:
        return self.full.outcome

    @property
    def entry_points(self) -> tuple:
        return self.full.entry_points

    @property
    def choose(self):
        return self.full.choose


# Returns: The refusal of a manifest or a lock, of the few ``kind``s Rust tells: "cannot" (``a`` says why),
#   "written" (field ``a``, which Haskap writes itself: ``b`` says why, FORBIDDEN where it is ""),
#   "instructions" (the entry's name ``a``) and "lock" (its file ``a``, and the line ``b`` of it).
def _refused(kind: str, a: str, b: str = "") -> CustomRefused:
    if kind == "written":
        return CustomRefused("Its manifest says “{field}”, which Haskap writes itself: {why}.",
                             field=a, why=b or FORBIDDEN[a])
    if kind == "instructions":
        return CustomRefused("“{name}” holds only instructions for an agent, and nothing that "
                             "runs without one. Save it as an agent instead.", name=a)
    if kind == "lock":
        return CustomRefused("Its {file} may hold only pinned packages with their hashes, "
                             "not “{line}”.", file=a, line=b)
    return CustomRefused("Its manifest cannot be used: {why}.", why=a)


# Returns: The authored manifest in folder ``where``.
# Errors: CustomRefused saying what is wrong with it: not there, too long, not YAML, a fact Haskap
#   writes itself, a value that is not allowed, or a text with control or invisible characters (a bidi
#   mark can make a line read as another).
def authored(where: Path) -> Authored:
    return Authored(*_RUST.authored(where))


# Returns: What manifest ``raw`` holds, by PyYAML: one with what is rare in YAML, or no YAML at all.
# Errors: CustomRefused, as authored().
def _rare(raw: bytes):
    import yaml

    try:
        text = raw.decode("utf-8")
        _shallow(yaml, text)
        return yaml.safe_load(text)
    except (UnicodeDecodeError, yaml.YAMLError, RecursionError) as exc:
        raise _refused("cannot", "it is not plain YAML") from exc


# Refuses YAML ``text`` that has an alias, or something nested deeper than a manifest may be, as soon as
#   that is come to: with every level PyYAML is slower for all that is in it, and would be busy for a minute
#   with a manifest of nothing but "[".
def _shallow(yaml, text: str) -> None:
    # (What the walk is inside of, each [where it is, whether it is a mapping, how many it had, its last key].)
    inside: list[list] = []
    for e in yaml.parse(text, Loader=yaml.SafeLoader):
        if isinstance(e, yaml.AliasEvent):
            raise _refused("cannot", "it has a YAML alias (*name)")
        if isinstance(e, yaml.CollectionEndEvent):
            inside.pop()
        if not isinstance(e, yaml.NodeEvent):
            continue
        at = "the manifest"
        if inside:
            at, mapping, n, key = inside[-1]
            inside[-1][2] += 1
            if mapping and n % 2 == 0:
                inside[-1][3] = getattr(e, "value", "?")
            else:
                step = key if mapping else n
                at = step if mapping and len(inside) == 1 else f"{at}.{step}"
        if len(inside) > _DEEPEST:
            raise _refused("cannot", f"{at}: nested too deep")
        if isinstance(e, yaml.CollectionStartEvent):
            inside.append([at, isinstance(e, yaml.MappingStartEvent), 0, ""])


# Returns: ``data`` (a mapping) as an authored manifest.
# Errors: CustomRefused, as authored().
def parsed(data) -> Authored:
    return Authored(*_RUST.parsed(data))


# runs(m) -> bool. Returns: Whether something of manifest ``m`` runs without a model: a program of its own, or one
#   (an MCP server, a tool, a service) it gives the agents that use it. Instructions alone (skills
#   and a brief for a host agent) are a saved agent's (harness.catalog.custom), never an entry's.
runs = _RUST.runs


# Returns: Whether one line could keep signal pattern ``pattern`` (matched against a run's lines in Haskap itself)
#   busy for hours: a repeat inside a repeat, or more than two unbounded ones; so too when it is no pattern.
@lru_cache(maxsize=1024)
def _slow(pattern: str) -> bool:
    import re._parser as parser

    # Returns: How many unbounded repeats are in ``tree``; -1 for one inside another repeat.
    def repeats(tree, inside: bool) -> int:
        n = 0
        for op, arg in tree:
            many = str(op) in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT")
            if many and arg[1] > 1:
                if inside:
                    return -1
                n += arg[1] is parser.MAXREPEAT or arg[1] > 64
            for sub in arg if isinstance(arg, (list, tuple)) else (arg,):
                for tree_in in sub if isinstance(sub, list) else (sub,):
                    if isinstance(tree_in, parser.SubPattern):
                        got = repeats(tree_in, inside or (many and arg[1] > 1))
                        if got < 0:
                            return -1
                        n += got
        return n

    try:
        return not 0 <= repeats(parser.parse(pattern), False) <= 2
    except (parser.error, OverflowError, RecursionError):
        return True


# Returns: The first problems of a manifest that did not validate, each with where it is.
def _said(exc) -> str:
    if not isinstance(exc, refusals()):
        return str(exc)[:300] or "it is not a usable mapping"
    rows = []
    for e in exc.errors(include_input=False, include_url=False, include_context=False)[:3]:
        at = ".".join(str(x) for x in e.get("loc") or ()) or "the manifest"
        rows.append(f"{at}: {str(e.get('msg') or '').removeprefix('Value error, ')[:400]}")
    return "; ".join(rows)


# Returns: The full manifest of ``a`` as the entry ``slug`` whose folder's hash is ``digest``.
# Errors: CustomRefused for a value the built-in manifest refuses (an unknown kind of file).
def completed(a: Authored, slug: str, digest: str) -> CustomManifest:
    return _RUST.completed(a.data, a.own, a.made_by, a.licence, slug, digest)


# tier_floor(m) -> str. Returns: The least risk tier manifest ``m`` may have, by the rules every built-in entry keeps
#   (tests/custom_entries/test_custom_manifest.py holds them to it): its skills' own highest; Medium
#   with a service stack, whose programs its host drives; High when it cannot do its work
#   without a secret account of the person's, which it acts with.
tier_floor = _RUST.tier_floor


# ------------------------------------------------------------------ what it installs

# Returns: What the entry in ``where`` installs, as [(name, version)]: its Python and Node
#   packages from every lock its manifest ``a`` names, then the programs and files it downloads
#   (their address, and the start of their sha256).
# Errors: CustomRefused for a lock that names anything but pinned packages with their hashes: an
#   option, a URL, a path or an unpinned package could fetch from anywhere.
def locked(where: Path, a: Authored | None = None) -> list[tuple[str, str]]:
    return _RUST.locked(where, (a if a is not None else authored(where)).full)


# ------------------------------------------------------------------ its name

# plain_name(name) -> str. Returns: ``name`` as names are compared: its letters and digits, whatever their form or case.
plain_name = _RUST.plain_name

# name_refusal(name, others) -> str. Returns: Why ``name`` cannot be a custom entry's, or "": one that a built-in
#   entry or another custom entry has (``others``, {id: name}), or that mixes alphabets so it could look like one.
name_refusal = _RUST.name_refusal


# ------------------------------------------------------------------ what it can access

# Returns: What a custom entry can access, as facts the page says in the person's words (and the
#   planner reads). Every value is from its checked manifest and locks, never from its readme:
#   files        "rw", "ro" or "none", the most any entry point has of the working copy
#   hosts        the hosts it names; web: any public site; search, fetch: through Haskap
#   network      its other ways out, each {"what", "value"}: local_ports, target, account_ports,
#                inbound, input_hosts, on_request, whois, mail, images, gemini, speech,
#                transcription, embeddings, hosted_search
#   model, requests, risk, reasons, confirm, memory_mb, minutes, packages, points
#   accounts     [{"id", "name", "what", "own", "required", "fields", "hosts"}] it can use
#   needs        its sandbox's parts (needs, optional_needs), home, preview, gpu,
#   shared_home  of the home it keeps, the folders every project's runs share, "." for all of it (one
#                with no account of the person's, or that says so: harness.entries.project_homes)
#   agents, hosts_of_pack, skills, programs   the coding agents it starts, those that use it, its
#                skills, and the tools and MCP servers it gives them
def access(a: Authored, packages: list[tuple[str, str]]) -> dict:
    return _RUST.access(a.full, own_accounts.used(a.full, a.own), packages)


# grew(was, now) -> list[str]. Returns: What of ``now`` (access) goes beyond ``was``, as the names of its fields:
#   more files, another host, account, way out, part of the sandbox, agent or skill, more of its home shared by every
#   project, or a higher risk.
#   A change that only takes something away, or changes only its code, packages or memory, is
#   not one.
grew = _RUST.grew
