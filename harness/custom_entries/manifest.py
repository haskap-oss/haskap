# harness/custom_entries/manifest.py
# Purpose: The manifest of a custom entry (adapter/manifest.yaml) and the full manifest Haskap
#   completes from it, so a custom entry goes through the same code, with the same abilities and
#   the same controls, as a built-in one.
# Used by: harness.custom_entries (registry, checking, making's kit, store's approval).
#
# It is written as a built-in entry's is (harness.entries.manifest), with every field one of
# those has, but for the facts Haskap writes itself (FORBIDDEN): the id and the pin come from the
# folder and its hash, and the controls are Haskap's. What may be left out is filled in (completed).
# Its own are ``made_by`` and ``licence`` in place of the upstream record, ``tests`` (the commands
# that test it), and an account of its own among ``accounts`` (harness.custom_entries.accounts).
# Its text is another person's: read as data, never as an instruction.

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from harness.custom_entries import accounts as own_accounts
from harness.custom_entries import folder
from harness.custom_entries.refusals import CustomRefused
from harness.entries import manifest as built_in
from harness.platform import native
from harness.runtime.typed import refusals

# (Its text is read in Rust: harness/platform/shared/native/src/custom_entries/manifest.rs.)
_RUST = native.part("custom_entry_manifest")

PREFIX = "custom-"
# What stands for a licence nobody gave (never shown as one).
NO_LICENCE = "LicenseRef-not-stated"
MAX_MANIFEST = 256 << 10
_ALIAS = "it has a YAML alias (*name)"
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
# What of its controls it may say itself: whether a stopped run goes on in its own session.
_SAYS = ("resume",)
_TIERS = ("R0", "R1", "R2", "R3")
# The lines a person reads on its card: (path in the manifest, longest).
_LINES = {"name": 60, "summary": 1200, "outcome": 120, "made_by": 60, "licence": 80}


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


# Returns: Whether entry point ``p`` of manifest ``m`` is the one Haskap gave it (CALL).
def is_call(m, p) -> bool:
    return p.id == CALL and list(p.argv) == [CALL] and m.pack is not None and bool(m.pack.mcp)


# The full manifest of a custom entry (completed), a class of its own so every place that is
# given one can tell it is custom.
class CustomManifest(built_in.EntryManifest):
    @property
    def custom(self) -> bool:
        return True


# What adapter/manifest.yaml holds: ``data`` as it was written (checked), the accounts of its own
# it declares, by their short names, and ``full``, the manifest it completes to (under a
# stand-in id: completed gives the entry's own).
@dataclass(frozen=True)
class Authored:
    data: dict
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


# Returns: ``v`` as one plain line of at most ``longest`` characters.
# Errors: CustomRefused when it is no text or too long.
def _line(v, what: str, longest: int) -> str:
    v = " ".join(str(v if v is not None else "").split())
    if len(v) > longest:
        raise CustomRefused("Its manifest cannot be used: {why}.",
                            why=f"{what}: longer than {longest} characters")
    return v


# Refuses a text with control or invisible characters (a bidi mark can make a line read as
#   another), anywhere in ``v``. ``at`` says where it is.
def _plain_texts(v, at: str = "the manifest", depth: int = 0) -> None:
    if depth > 24:
        raise CustomRefused("Its manifest cannot be used: {why}.", why=f"{at}: nested too deep")
    if isinstance(v, str):
        if any(unicodedata.category(c) in ("Cc", "Cf", "Co", "Cs") and c not in "\n\t"
               for c in v):
            raise CustomRefused("Its manifest cannot be used: {why}.",
                                why=f"{at}: a text may not hold control or invisible characters")
    elif isinstance(v, dict):
        for k, x in v.items():
            if not isinstance(k, str):
                raise CustomRefused("Its manifest cannot be used: {why}.",
                                    why=f"{at}: a name that is not text")
            _plain_texts(k, at, depth + 1)
            _plain_texts(x, k if depth == 0 else f"{at}.{k}", depth + 1)
    elif isinstance(v, list):
        for n, x in enumerate(v):
            _plain_texts(x, f"{at}.{n}", depth + 1)


# Returns: The authored manifest in folder ``where``.
# Errors: CustomRefused saying what is wrong with it: not there, too long, not YAML, a fact Haskap
#   writes itself, or a value that is not allowed.
def authored(where: Path) -> Authored:
    raw = folder.read(where, f"{folder.ADAPTER}/{folder.MANIFEST}")
    if len(raw) > MAX_MANIFEST:
        raise CustomRefused("Its manifest cannot be used: {why}.", why="it is too long")
    got = _RUST.document(raw)
    if got is None:
        return parsed(_rare(raw))
    data, aliased = got
    # (An alias repeats what it names: a small file could stand for a huge one.)
    if aliased:
        raise CustomRefused("Its manifest cannot be used: {why}.", why=_ALIAS)
    return parsed(data)


# Returns: What manifest ``raw`` holds, by PyYAML: one with what is rare in YAML, or no YAML at all.
# Errors: CustomRefused, as authored().
def _rare(raw: bytes):
    import yaml

    try:
        text = raw.decode("utf-8")
        if any(isinstance(t, yaml.AliasToken) for t in yaml.scan(text)):
            raise CustomRefused("Its manifest cannot be used: {why}.", why=_ALIAS)
        return yaml.safe_load(text)
    except (UnicodeDecodeError, yaml.YAMLError, RecursionError) as exc:
        raise CustomRefused("Its manifest cannot be used: {why}.", why="it is not plain YAML"
                            ) from exc


# Returns: ``data`` (a mapping) as an authored manifest.
# Errors: CustomRefused, as authored().
def parsed(data) -> Authored:
    if not isinstance(data, dict):
        raise CustomRefused("Its manifest cannot be used: {why}.", why="it is not a mapping")
    _plain_texts(data)
    for key, why in FORBIDDEN.items():
        top, _, sub = key.partition(".")
        held = data.get(top)
        if (not sub and top in data) or (sub and isinstance(held, dict) and held.get(sub)):
            raise CustomRefused("Its manifest says “{field}”, which Haskap writes itself: "
                                "{why}.", field=key, why=why)
    held = data.get("entry_points")
    if any(isinstance(p, dict) and "controls" in p for p in (held if isinstance(held, list) else ())):
        raise CustomRefused("Its manifest says “{field}”, which Haskap writes itself: "
                            "{why}.", field="entry_points.controls",
                            why="every entry has the same controls")
    if data.get("kind") == "host-agent":
        raise CustomRefused("Its manifest cannot be used: {why}.",
                            why="kind: a coding agent that runs by itself is own-client")
    pack = data.get("pack") if isinstance(data.get("pack"), dict) else {}
    for at, held in (("controls", data.get("controls")), ("pack.controls", pack.get("controls"))):
        stray = [k for k in held if k not in _SAYS] if isinstance(held, dict) else []
        if stray or (held is not None and not isinstance(held, dict)):
            raise CustomRefused("Its manifest says “{field}”, which Haskap writes itself: "
                                "{why}.", field=f"{at}.{stray[0]}" if stray else at,
                                why="every entry has the same controls")
    data = dict(data)
    for what, longest in _LINES.items():
        if what in data:
            data[what] = _line(data[what], what, longest)
    made_by, licence = data.pop("made_by", ""), data.pop("licence", "")
    if "@" in made_by:
        raise CustomRefused("Its manifest cannot be used: {why}.",
                            why="made_by is a name, not an e-mail address")
    if data.pop("schema", None) != 1:
        raise CustomRefused("Its manifest cannot be used: {why}.", why="schema: must be 1")
    tests = data.pop("tests", None) or []
    if not isinstance(tests, list) or len(tests) > 20 or any(
            not isinstance(c, list) or not c or not all(isinstance(a, str) for a in c)
            for c in tests):
        raise CustomRefused("Its manifest cannot be used: {why}.",
                            why="tests: a list of commands, each a list of its arguments")
    names, own = own_accounts.declared(data.pop("accounts", None) or [])
    data["accounts"] = names
    _quick_patterns(data.get("signals"))
    full = _full(data, own, made_by, licence, "entry", "0" * 64)
    if len(full.name) < 2:
        raise CustomRefused("Its manifest cannot be used: {why}.", why="name: too short")
    if not runs(full):
        raise CustomRefused("“{name}” holds only instructions for an agent, and nothing that "
                            "runs without one. Save it as an agent instead.", name=full.name)
    return Authored(data, own, full, made_by, licence, tuple(tuple(c) for c in tests))


# Returns: Whether something of manifest ``m`` runs without a model: a program of its own, or one
#   (an MCP server, a tool, a service) it gives the agents that use it. Instructions alone (skills
#   and a brief for a host agent) are a saved agent's (harness.catalog.custom), never an entry's.
def runs(m) -> bool:
    pack = m.pack
    return pack is None or any(not p.uses for p in m.entry_points if not is_call(m, p)) or bool(
        pack.tools or pack.platform_tools or pack.mcp or pack.remote_mcp or pack.adapter_tools
        or pack.platform_adapter_tools or pack.container_tools or pack.own_programs
        or m.sandbox.stack)


# Refuses a signal rule's pattern (signals.*.log and the like, matched against a run's lines in
#   Haskap itself) that one line could keep busy for hours: a repeat inside a repeat, or more than
#   two unbounded ones.
def _quick_patterns(v) -> None:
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

    if isinstance(v, dict):
        for k, x in v.items():
            if k in ("log", "command", "text") and isinstance(x, str):
                try:
                    slow = not 0 <= repeats(parser.parse(x), False) <= 2
                except (re.error, OverflowError, RecursionError):
                    slow = True
                if slow:
                    raise CustomRefused("Its manifest cannot be used: {why}.",
                                        why=f"signals: the pattern “{x[:60]}” is not one that is "
                                            "quick to look for")
            _quick_patterns(x)
    elif isinstance(v, list):
        for x in v:
            _quick_patterns(x)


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
    return _full(a.data, a.own, a.made_by, a.licence, slug, digest)


# Returns: ``data`` completed: the facts Haskap writes, and what the author left out.
# Errors: CustomRefused, as completed().
def _full(data: dict, own: dict, made_by: str, licence: str, slug: str, digest: str
          ) -> CustomManifest:
    from harness.entries import areas

    out = own_accounts.renamed(data, own, slug)
    points = out.get("entry_points")
    points = [p for p in points if isinstance(p, dict)] if isinstance(points, list) else []
    pack = out.get("pack")
    if isinstance(pack, dict) and pack.get("mcp") and not _mapping(out, "sandbox").get("stack") \
            and not any(p.get("id") == CALL for p in points):
        points = out["entry_points"] = [*points, dict(_CALL_POINT)]
        # (With a way of its own to run it is no longer only for the agents that use it.)
        if out.get("kind") == "skill-pack":
            out["kind"] = "own-client"
    on_host = [p for p in points if p.get("uses")]
    kind = out.get("kind") or ("skill-pack" if pack and len(on_host) == len(points)
                               else "own-client")
    lic = licence or NO_LICENCE
    area = "catalog_upstream" if areas.is_free(lic) else "nonfree_upstream"
    out.update({
        "schema": 1, "id": PREFIX + slug, "kind": kind,
        # (Its repository does not exist: this names the folder's hash as the pin.)
        "upstream": {"repo": "https://custom.invalid/" + slug, "commit": digest[:40],
                     "tag": digest[:8], "licence": lic, "licence_files": [], "authors": made_by},
        "source": {"path": f"{area}/{PREFIX}{slug}"},
        "install": _install(out.get("install"), kind, pack),
        "network": {"models": "proxy-only", **_mapping(out, "network")},
        "sandbox": {"workspace": "ro", **_mapping(out, "sandbox")},
        "compute": {"machine": True, **_mapping(out, "compute")},
    })
    if kind != "skill-pack":
        out["models"] = _models(_mapping(out, "models"))
    elif _mapping(out, "models").get("protocol", "none") == "none":
        out.pop("models", None)         # (The agents that use it have the model.)
    net = out["network"]
    searches = net.get("search", "none") != "none" or net.get("hosted_search") is True
    says = _mapping(out, "controls")
    base = {"pause": "proxy-hold-and-stop", "resume": says.get("resume", "restart"),
            "search": "recorded" if searches or kind == "skill-pack" else "blocked",
            "risky_commands": "hooks" if kind == "skill-pack" else "execve-audit",
            "result_checks": "by-output-kind", "approval": "settings-mode",
            "credit": "graph-node"}
    out["controls"] = base
    if kind == "skill-pack":
        # (Its own entry points, with no agent and no model: checked as any program of its own is.)
        out["entry_points"] = [p if p.get("uses") or p.get("model") is not False else {
            **p, "controls": {**base, "resume": "restart", "search": "blocked",
                              "risky_commands": "execve-audit"}} for p in points]
    if isinstance(pack, dict):
        pack = dict(pack)
        said = _mapping(pack, "controls")
        pack.pop("controls", None)
        if kind == "own-client":
            pack["controls"] = {**base, "resume": said.get("resume", "restart"),
                                "search": "recorded", "risky_commands": "hooks"}
        out["pack"] = pack
    if isinstance(out.get("choose"), dict):
        out["choose"] = {"sources": ["manifest.yaml"], **out["choose"]}
    risk = _mapping(out, "risk")
    said = risk.pop("tier", None)
    if said is not None and said not in _TIERS:
        raise CustomRefused("Its manifest cannot be used: {why}.",
                            why=f"risk.tier: one of {', '.join(_TIERS)}")
    # (Checked first with the highest, then given the tier the rules come to.)
    out["risk"] = {**risk, "tier": "R3"}
    try:
        with own_accounts.declaring(slug, own):
            m = CustomManifest.model_validate(out)
            tier = max(said or "R0", tier_floor(m))
            return CustomManifest.model_validate({**out, "risk": {**risk, "tier": tier}})
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        raise CustomRefused("Its manifest cannot be used: {why}.", why=_said(exc)) from exc


# Returns: ``data``'s mapping ``key`` as a copy ({} when it is left out).
# Errors: CustomRefused when it is something else.
def _mapping(data: dict, key: str) -> dict:
    got = data.get(key)
    if got is None:
        return {}
    if not isinstance(got, dict):
        raise CustomRefused("Its manifest cannot be used: {why}.", why=f"{key}: not a mapping")
    return dict(got)


# Returns: How it is installed, with what its author left out: Python packages from
#   requirements.lock beside its own source, Node packages from package-lock.json, and nothing for
#   a skill pack that brings no programs.
def _install(got, kind: str, pack) -> dict:
    got = _mapping({"install": got}, "install")
    brings = isinstance(pack, dict) and any(pack.get(k) for k in (
        "tools", "platform_tools", "mcp", "python", "container_tools"))
    method = got.setdefault("method", "none" if kind == "skill-pack" and not brings
                            else "pip-venv")
    if method == "pip-venv":
        got = {"lockfile": folder.LOCK, "python": "3.12", "source_use": "path", **got}
        got["python"] = str(got["python"])
    elif method == "npm-ci":
        got = {"lockfile": "package-lock.json", **got}
    elif method == "release" and got.get("lockfile"):
        got = {"python": "3.12", "source_use": "path", **got}
    return got


# Returns: Its models section, with every connection it does not name: through Haskap's proxy for
#   an entry that calls a model, none for one that does not.
def _models(got: dict) -> dict:
    protocol = got.setdefault("protocol", "none")
    env = got.get("env") if isinstance(got.get("env"), dict) else {}
    for name in env.values():
        if name and not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", str(name)):
            raise CustomRefused("Its manifest cannot be used: {why}.",
                                why=f"models.env: “{str(name)[:40]}” is not a variable's name")
    given = got.get("connections") if isinstance(got.get("connections"), dict) else {}
    plain = {c: "unsupported" if protocol == "none"
             else "proxy" if c in ("api_key", "openrouter", "local") else "rehost"
             for c in built_in.CONNECTIONS}
    return {**got, "connections": {**plain, **given}}


# Returns: The least risk tier manifest ``m`` may have, by the rules every built-in entry keeps
#   (tests/custom_entries/test_custom_manifest.py holds them to it): its skills' own highest; Medium
#   with a service stack, whose programs its host drives; High when it cannot do its work
#   without a secret account of the person's, which it acts with.
def tier_floor(m) -> str:
    floor = "R0"
    if m.pack is not None:
        floor = max(floor, m.pack.tier)
    if m.sandbox.stack is not None:
        floor = max(floor, "R1")
    for i, use in m.account_use.items():
        from harness.entries.accounts import ACCOUNTS

        a = ACCOUNTS.get(i)
        if use.required and a is not None and any(f.secret for f in a.fields):
            floor = max(floor, "R2")
    return floor


# ------------------------------------------------------------------ what it installs

_LOCKED = re.compile(
    r"^(?P<name>[A-Za-z0-9][A-Za-z0-9._-]{0,99})(\[[A-Za-z0-9,._ -]{1,100}\])?"
    r"==(?P<version>[A-Za-z0-9][A-Za-z0-9.!+_-]{0,60})"
    r"(\s*;\s*[A-Za-z0-9_.\"'<>=!() ,-]{1,300}?)?(\s+--hash=sha256:[0-9a-f]{64})+$")


# Returns: What the entry in ``where`` installs, as [(name, version)]: its Python and Node
#   packages from every lock its manifest ``a`` names, then the programs and files it downloads
#   (their address, and the start of their sha256).
# Errors: CustomRefused for a lock that names anything but pinned packages with their hashes: an
#   option, a URL, a path or an unpinned package could fetch from anywhere.
def locked(where: Path, a: Authored | None = None) -> list[tuple[str, str]]:
    a = a if a is not None else authored(where)
    i = a.full.install
    out: dict[tuple[str, str], None] = {}
    pythons = [i.source_builds, i.source_build_requirements]
    nodes = [i.node_packages, *(b.lockfile for b in i.node_builds)]
    methods = {i.method, *i.platform_method.values()}
    if "pip-venv" in methods or ("release" in methods and i.lockfile):
        pythons.append(i.lockfile)
    if "npm-ci" in methods:
        nodes.append(i.lockfile)
    for env in i.environments.values():
        pythons += [env.lockfile, env.builds, env.build_requirements]
    for rel in dict.fromkeys(x for x in pythons if x):
        out.update(dict.fromkeys(_python_lock(where, f"{folder.ADAPTER}/{rel}")))
    for rel in dict.fromkeys(x for x in nodes if x):
        out.update(dict.fromkeys(_node_lock(where, f"{folder.ADAPTER}/{rel}")))
    if i.node_lockfile:
        out.update(dict.fromkeys(_node_lock(where, f"{folder.TOOL}/{i.node_lockfile}")))
    downloads = [*i.release.values(), *(d for ds in i.extra.values() for d in ds), *i.data,
                 *(d for o in i.optional_data.values() for d in o.files)]
    for d in downloads:
        pin = getattr(d, "sha256", "") or getattr(d, "oid", "")
        out[(d.url, pin[:12])] = None
    return list(out)


# Returns: The packages of the requirements-style lock ``rel`` of the entry in ``where``.
def _python_lock(where: Path, rel: str) -> list[tuple[str, str]]:
    raw = folder.read(where, rel)
    text = raw.decode("utf-8", errors="replace").replace("\\\r\n", " ").replace("\\\n", " ")
    out = []
    for line in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", line).strip()
        if not line:
            continue
        got = _LOCKED.match(line)
        if got is None:
            raise CustomRefused("Its {file} may hold only pinned packages with their hashes, "
                                "not “{line}”.", file=Path(rel).name, line=line[:80])
        out.append((got["name"].lower(), got["version"]))
    return out


# Returns: The packages of the package-lock.json ``rel`` of the entry in ``where``: each fetched
#   over https and checked against its own hash, or part of the project itself.
def _node_lock(where: Path, rel: str) -> list[tuple[str, str]]:
    import json

    def refuse(line: str):
        raise CustomRefused("Its {file} may hold only pinned packages with their hashes, "
                            "not “{line}”.", file=Path(rel).name, line=line[:80])

    try:
        doc = json.loads(folder.read(where, rel))
        rows = doc["packages"]
        items = list(rows.items())
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        refuse("(not a package-lock.json of npm 7 or later)")
    out = []
    for at, row in items:
        if not isinstance(row, dict):
            refuse(str(at))
        if "node_modules/" not in str(at):
            continue        # (The project itself.)
        if row.get("inBundle"):
            continue        # (Comes inside the package that bundles it, under that one's hash.)
        name = str(at).rpartition("node_modules/")[2]
        if row.get("link") or not str(row.get("resolved") or "").startswith("https://") \
                or not str(row.get("integrity") or "").startswith(("sha512-", "sha256-",
                                                                   "sha384-", "sha1-")):
            refuse(name)
        out.append((name, str(row.get("version") or "")[:60]))
    return out


# ------------------------------------------------------------------ its name

# Returns: ``name`` as names are compared: its letters and digits, whatever their form or case.
def plain_name(name: str) -> str:
    folded = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", name).casefold())
    return "".join(c for c in folded if c.isalnum())


# Returns: Why ``name`` cannot be a custom entry's, or "": one that a built-in entry or another
#   custom entry has (``others``), or that mixes alphabets so it could look like one.
def name_refusal(name: str, others: dict[str, str]) -> str:
    alphabets = {unicodedata.name(c, "?").split()[0] for c in name if c.isalpha()}
    if len(alphabets & {"LATIN", "CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "FULLWIDTH",
                        "MATHEMATICAL"}) > 1 or alphabets & {"MATHEMATICAL", "FULLWIDTH"}:
        return name
    plain = plain_name(name)
    if not plain or plain in ("haskap", "claude", "claudecode", "codex", "openai", "anthropic"):
        return name
    return next((n for n in others.values() if plain_name(n) == plain), "")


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
#   agents, hosts_of_pack, skills, programs   the coding agents it starts, those that use it, its
#                skills, and the tools and MCP servers it gives them
def access(a: Authored, packages: list[tuple[str, str]]) -> dict:
    from harness.entries.accounts import ACCOUNTS

    m = a.full
    net, box, pack = m.network, m.sandbox, m.pack
    # (Its own ways of working: the one Haskap adds reaches nothing the others do not.)
    own = [p for p in m.entry_points if not is_call(m, p)]
    spaces = {built_in.workspace_of(m, p) for p in own}
    ways = []
    for what in ("local_ports", "on_request", "account_ports"):
        got = getattr(net, what)
        if got:
            ways.append({"what": what, "value": sorted(
                {str(x) for v in got.values() for x in v} | (
                    set(got) if what == "account_ports" else set())
                if isinstance(got, dict) else {str(x) for x in got})})
    if net.target != "none":
        ways.append({"what": "target", "value": []})
    if net.inbound:
        ways.append({"what": "inbound", "value": sorted({str(x.port) for x in net.inbound})})
    ways += [{"what": what, "value": []} for what in (
        "input_hosts", "whois", "mail", "images", "gemini", "speech", "transcription",
        "embeddings", "hosted_search") if getattr(net, what)]
    accounts = []
    with own_accounts.declaring("entry", a.own):
        for i in m.accounts:
            acc, use = ACCOUNTS.get(i), m.account_use.get(i)
            mine = a.own.get(i.partition(".")[2]) if i.startswith(PREFIX) else None
            accounts.append({
                "id": i.partition(".")[2] if mine is not None else i,
                "name": acc.name if acc is not None else i, "own": mine is not None,
                "what": (use.why if use is not None and use.why else
                         acc.what if acc is not None else ""),
                "required": bool(use is not None and use.required),
                "fields": [f.env for f in acc.fields] if acc is not None else [],
                "hosts": list(mine.service.hosts) if mine is not None else []})
    needs = list(dict.fromkeys((*box.needs, *box.optional_needs)))
    for what, on in (("gpu", m.compute.gpu != "none"), ("home", box.home), ("preview", m.shows_preview()),
                     ("cache", m.cache is not None)):
        if on and what not in needs:
            needs.append(what)
    return {
        "files": "rw" if "rw" in spaces else "ro" if "ro" in spaces else "none",
        "hosts": list(net.hosts),
        "web": net.web == "public" or any(p.web == "public" for p in own),
        "search": net.search == "haskap", "fetch": net.fetch == "haskap",
        "network": ways,
        "model": built_in.calls_model(m) or built_in.on_host(m),
        "requests": m.limits.requests if m.limits else 0,
        "packages": [f"{n} {v}" for n, v in packages],
        "accounts": accounts, "needs": needs, "agents": list(m.agents),
        "hosts_of_pack": list(pack.hosts) if pack else [],
        "skills": [s.name for s in pack.skills] if pack else [],
        "programs": sorted({*pack.tools, *pack.mcp, *pack.remote_mcp, *pack.adapter_tools,
                            *pack.container_tools, *(o.name for o in pack.own_programs)})
        if pack else [],
        "machine": m.compute.machine,
        # (Held to it only with max_tasks, as harness.entries.broker does; 0: no limit.)
        "memory_mb": m.compute.memory_mb if m.compute.max_tasks or "container" in box.needs
        else 0,
        "minutes": max(p.timeout_s for p in own) // 60,
        "risk": m.risk.tier, "reasons": list(m.risk.reasons), "confirm": m.risk.confirm,
        "points": [{"id": p.id, "summary": p.summary,
                    "inputs": [i.name for i in p.inputs], "outputs": [o.name for o in p.outputs]}
                   for p in own],
    }


_FILES = ("none", "ro", "rw")


# Returns: What of ``now`` (access) goes beyond ``was``, as the names of its fields: more files,
#   another host, account, way out, part of the sandbox, agent or skill, or a higher risk.
#   A change that only takes something away, or changes only its code, packages or memory, is
#   not one.
def grew(was: dict, now: dict) -> list[str]:
    out = []
    if _FILES.index(now["files"]) > _FILES.index(was["files"]):
        out.append("files")
    out += [k for k in ("web", "search", "fetch", "model", "machine") if now[k] and not was[k]]
    out += [k for k in ("hosts", "needs", "agents", "hosts_of_pack", "skills", "programs")
            if set(now[k]) - set(was[k])]
    ways = {(w["what"], v) for w in was["network"] for v in (w["value"] or [""])}
    if {(w["what"], v) for w in now["network"] for v in (w["value"] or [""])} - ways:
        out.append("network")

    def uses(rows: list) -> set:
        return {(r["id"], r["own"], *(("f", f) for f in r["fields"]),
                 *(("h", h) for h in r["hosts"])) for r in rows}

    if uses(now["accounts"]) - uses(was["accounts"]):
        out.append("accounts")
    if now["risk"] > was["risk"]:
        out.append("risk")
    return out
