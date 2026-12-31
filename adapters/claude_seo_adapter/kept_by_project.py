# adapters/claude_seo_adapter/kept_by_project.py
# Purpose: What claude-seo's scripts keep under the home, a project's own for each project
#   (harness.entries.pack_kept): the pages and answers they stored (CACHE) and their settings (CONFIG). Their settings
#   name where and as whom they ask a service (its address, a key, a sign-in), and they take what stands there before
#   what Haskap gives them of the person's accounts. A run writes there as it likes, so:
#   * of an account connected in Haskap, everything that says where or as whom is taken out of those files before each
#     run, address and key together, and kept aside (ASIDE); the run's outcome says so;
#   * what was stored while the folder was every project's is offered to the project, not given: the person is shown on
#     the run's page which address goes with which service and what is stored for it, never a key, and a run is given it
#     once they said yes. What holds neither an address nor a key is copied at once.
#   The scripts read these files and no others that stay after a run (google_auth.py, backlinks_auth.py,
#   matomo_auth.py, keyword_planner.py, dataforseo_costs.py; drift_baseline.py, commoncrawl_graph.py, moz_api.py).
# Used by: harness.entries.pack_kept, tests/entries/test_claude_seo_kept.py.

from __future__ import annotations

import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path

from harness.entries import accounts, pack_kept
from harness.runtime import anchored

CACHE, CONFIG = ".cache/claude-seo", ".config/claude-seo"
BY_PROJECT = (CACHE, CONFIG)
# In the project's folder, given to no run: what is offered to the person, and what was taken out of the settings.
OFFERED, ASIDE = "haskap-offered", "haskap-set-aside"
# What is offered that is no service's.
REST = "other settings and files"
# How large a settings file may be.
MOST = 1 << 20


# A service of claude-seo's: its name, the account of Haskap's it is, and where its scripts read where and as whom to
# ask it: the fields of a settings file, and files of its own.
@dataclass(frozen=True)
class Service:
    name: str
    account: str
    file: str
    fields: tuple[str, ...]
    files: tuple[str, ...] = ()


SERVICES = (
    Service("Matomo", "matomo", "matomo.json", ("matomo_url", "matomo_token", "matomo_site_id")),
    Service("Moz", "moz", "backlinks-api.json", ("moz_api_key",)),
    Service("Bing Webmaster Tools", "bing-webmaster", "backlinks-api.json", ("bing_api_key",)),
    Service("Keywords Everywhere", "keywords-everywhere", "backlinks-api.json", ("keywordseverywhere_api_key",)),
    Service("Google API key", "google-api-key", "google-api.json", ("api_key",)),
    Service("Google service account", "google-service-account", "google-api.json", ("service_account_path",)),
    # (A sign-in stored here goes before the service account; its client's file names where it is renewed.)
    Service("Google sign-in", "google-service-account", "google-api.json", ("oauth_client_path",),
            ("oauth-token.json", "oauth-pending.json")),
    Service("Google Ads", "google-ads-keyword-planner", "google-api.json",
            ("ads_developer_token", "ads_customer_id", "ads_login_customer_id")),
)
_ACCOUNTS = {s.name: s.account for s in SERVICES}
SETTINGS = tuple(dict.fromkeys(s.file for s in SERVICES))
# A property that is the account's too, where the person named one with it.
PROPERTIES = {"default_property": "GSC_PROPERTY", "ga4_property_id": "GA4_PROPERTY_ID"}
# What says neither where nor as whom: which sites, where in the kept folder, and the count of what was spent.
PLAIN = ("sites", *PROPERTIES, "bing_verified_sites", "commoncrawl_cache_dir")
PLAIN_FILES = ("dataforseo-costs.json", "dataforseo-ledger.json", "dataforseo-ledger.lock")


# Copies to ``making``, the folder of a project that has none yet, what is kept in home ``home`` for every project.
# Returns: Haskap's note of it: "offer" ("new" when the person is to be asked, else ""), "left" (what was not copied).
def first(home: Path, making: Path) -> dict:
    left = [*pack_kept.copied(home, CACHE, making, CACHE), *pack_kept.copied(home, CONFIG, making, OFFERED)]
    anchored.folder(making, CONFIG, mode=0o700)
    for name in PLAIN_FILES:
        got = _bytes(making, f"{OFFERED}/{name}")
        if got:
            anchored.put_bytes(making, f"{CONFIG}/{name}", got, mode=0o600)
        anchored.remove(making, f"{OFFERED}/{name}")
    for name in SETTINGS:
        doc = _read(making, f"{OFFERED}/{name}")
        if doc is not None:
            _write(making, f"{CONFIG}/{name}", {k: v for k, v in doc.items() if k in PLAIN})
            _write(making, f"{OFFERED}/{name}", {k: v for k, v in doc.items() if k not in PLAIN})
    return {"offer": "new" if _said(making / OFFERED) else "", "left": left}


# Makes the settings of the project's folder ``mine`` ready for a run (harness.entries.pack_kept.before).
def before(mine: Path, run_dir: Path | None, entry_id: str) -> list[str]:
    note, said = pack_kept.note(mine), []
    if note.get("left"):
        said.append(f"Not copied from what claude-seo kept for every project, as it is a link or too large: "
                    f"{', '.join(_shown(x) for x in note['left'][:10])}. It is still in {mine.parents[1]}.")
        note = pack_kept.note(mine, {**note, "left": []})
    if note.get("offer") == "asked":
        got = pack_kept.answer(str(note.get("run_dir") or ""), str(note.get("question") or ""),
                               float(note.get("asked") or 0))
        if got is not None:
            _answered(mine, got)
            note = pack_kept.note(mine)
    there, connected = _said(mine / OFFERED) if note.get("offer") in ("new", "asked") else [], _connected()
    offered = [x for x in there if _ACCOUNTS.get(x[0]) not in connected]
    # What goes with an account connected in Haskap is offered only once it is not connected any more; said once.
    if other := [x for x in there if x not in offered and x[0] not in note.get("told", [])]:
        said.append(f"claude-seo had also stored this for every project: {'; '.join(f'{n} ({w})' for n, w in other)}. "
                    "This run used the accounts you connected in Haskap instead. If you worked on a project you do not "
                    "trust, replace such a stored key at its service.")
        note = pack_kept.note(mine, {**note, "told": [*note.get("told", []), *(n for n, _ in other)]})
    if offered:
        if note["offer"] == "new" and run_dir is not None:
            qid = pack_kept.ask(run_dir, entry_id, _question(offered), [
                ("Use them on this project", "From its next run on"),
                ("Do not use them", "Connect the accounts you want in claude-seo's Setup instead")],
                lambda choice: _answered(mine, choice))
            pack_kept.note(mine, {**note, "offer": "asked", "run_dir": str(run_dir), "question": qid,
                                  "asked": time.time(), "shown": [name for name, _ in offered]})
        said.append("This run went without the addresses and keys claude-seo had stored for every project "
                    f"({', '.join(name for name, _ in offered)}): " + (
                        "whether this project uses them is asked on the run's page." if run_dir is not None else
                        f"they are still in {mine.parents[1]}. Connect the accounts you want in claude-seo's Setup."))
    return said + _set_aside(mine)


# Returns: The accounts of claude-seo's that are connected in Haskap.
def _connected() -> set[str]:
    return {a for a in {s.account for s in SERVICES} if accounts.connected(a)}


# Returns: What the person is asked, ``offered`` being what _said says.
def _question(offered: list[tuple[str, str]]) -> str:
    lines = "\n".join(f"- {name}: {what}" for name, what in offered)
    words = ("claude-seo stored these addresses and keys in a folder that runs on all your projects could read and "
             "change until now:\n\n{}\n\nMay runs on this project use them? This run goes on without them. Say no if "
             "you do not know an address: whoever is behind it gets the key. If you worked on a project you do not "
             "trust, replace these keys at their services.")
    room = 3800 - len(words)
    return words.format(lines if len(lines) <= room else f"{lines[:room]}\u2026 ({len(lines) - room} more characters)")


# Takes the person's answer on what is offered to the project in ``mine``: ``choice`` 0 gives what they were shown to
#   the project's runs, each service whole and only where the project has nothing of its own for it, so that no key goes
#   to an address that was not shown with it; 1 leaves it; -1, none came, asks again in the next run. What they were not
#   shown stays offered.
def _answered(mine: Path, choice) -> None:
    note = pack_kept.note(mine)
    if note.get("offer") != "asked":
        return
    if choice in (0, 1):
        _taken(mine, note.get("shown") or [], give=choice == 0)
    left = bool(_said(mine / OFFERED))
    pack_kept.note(mine, {**note, "offer": "new" if left else ""})
    if not left:
        anchored.remove(mine, OFFERED)


# Takes what is offered of the services ``shown`` (and REST) out of the offer, with ``give`` to the project's settings.
def _taken(mine: Path, shown: list[str], *, give: bool) -> None:
    there = {name: _read(mine, f"{CONFIG}/{name}") or {} for name in SETTINGS}
    offered = {name: _read(mine, f"{OFFERED}/{name}") or {} for name in SETTINGS}
    files = _files(mine / OFFERED)
    known, ours = {f for s in SERVICES for f in s.fields}, {f for s in SERVICES for f in s.files}
    gone: list[str] = []
    for s in SERVICES:
        if s.name not in shown:
            continue
        theirs = any(there[s.file].get(f) for f in s.fields) or any(_is_there(mine / CONFIG / f) for f in s.files)
        got = {f: offered[s.file].pop(f) for f in s.fields if f in offered[s.file]}
        gone += [f for f in s.files if f in files]
        if give and not theirs:
            there[s.file] |= got
            _hand_over(mine, [f for f in s.files if f in files])
    if REST in shown:
        for name in SETTINGS:
            got = {k: offered[name].pop(k) for k in [*offered[name]] if k not in known}
            there[name] = {**got, **there[name]} if give else there[name]
        rest = [f for f in files if f not in ours and (f not in SETTINGS or _read(mine, f"{OFFERED}/{f}") is None)]
        gone += rest
        if give:
            _hand_over(mine, [f for f in rest if not _is_there(mine / CONFIG / f)])
    for name in SETTINGS:
        if give and there[name]:
            _write(mine, f"{CONFIG}/{name}", there[name])
        if name in files and name not in gone:
            _write(mine, f"{OFFERED}/{name}", offered[name])
    for f in gone:
        anchored.remove(mine, f"{OFFERED}/{f}")


def _hand_over(mine: Path, names: list[str]) -> None:
    for f in names:
        got = _bytes(mine, f"{OFFERED}/{f}", 64 * MOST)
        if got is not None:
            anchored.put_bytes(mine, f"{CONFIG}/{f}", got, mode=0o600)


# Takes out of the project's settings what says where or as whom to ask a service whose account is connected in Haskap,
#   and keeps it aside. A file that cannot be read as its scripts read it is taken out whole.
# Returns: What was taken out, a sentence for each service.
def _set_aside(mine: Path) -> list[str]:
    connected, said = _connected(), []
    given = accounts.held("google-service-account") if "google-service-account" in connected else {}
    for name in SETTINGS:
        services = [s for s in SERVICES if s.file == name and s.account in connected]
        if not services:
            continue
        doc = _read(mine, f"{CONFIG}/{name}")
        if doc is None:
            if _is_there(mine / CONFIG / name):
                said.append(f"claude-seo's own file {name} could not be read, and an account it is for is connected in "
                            f"Haskap: it was taken out, and is kept in {_aside(mine, name)}.")
            continue
        gone = {}
        for s in services:
            what = {f: doc[f] for f in s.fields if f in doc}
            files = {f: got for f in s.files if (got := _whole(mine, f)) is not None}
            if s.account == "google-service-account":
                what |= {f: doc[f] for f, env in PROPERTIES.items() if f in doc and given.get(env)}
            if not any(what.values()) and not files:
                continue
            gone |= what
            said.append(f"{s.name}: this run used the account you connected in Haskap. What claude-seo's own settings "
                        f"said instead was taken out of them ({_words(what, files)}) and is kept in {mine / ASIDE}.")
            for f in files:
                _aside(mine, f)
        if gone:
            _put_aside(mine, name, json.dumps(gone, indent=2).encode())
            _write(mine, f"{CONFIG}/{name}", {k: v for k, v in doc.items() if k not in gone})
    return said


# Takes file ``name`` out of the project's settings, keeping it aside when it is an ordinary one. Returns: Where.
def _aside(mine: Path, name: str) -> Path:
    got = _bytes(mine, f"{CONFIG}/{name}", 64 * MOST)
    if got is not None:
        _put_aside(mine, name, got)
    anchored.remove(mine, f"{CONFIG}/{name}")
    return mine / ASIDE


# Keeps ``data``, what was in file ``name``, aside: once, however often a run writes it.
def _put_aside(mine: Path, name: str, data: bytes) -> None:
    anchored.folder(mine, ASIDE, mode=0o700)
    anchored.put_bytes(mine, f"{ASIDE}/{hashlib.sha256(data).hexdigest()[:12]}-{name}", data, mode=0o600)


# ---- What a file says

# Returns: [(service, what is stored for it: its addresses, and the names of the fields and files with a key)] of what
#   lies in ``folder``. Never a key.
def _said(folder: Path) -> list[tuple[str, str]]:
    out, known = [], {f for s in SERVICES for f in s.fields}
    ours = {f for s in SERVICES for f in s.files}
    docs = {name: _read(folder, name) or {} for name in SETTINGS}
    for s in SERVICES:
        what = {f: docs[s.file][f] for f in s.fields if docs[s.file].get(f)}
        files = {f: got for f in s.files if (got := _bytes(folder, f)) is not None}
        if what or files:
            out.append((s.name, _words(what, files)))
    rest = {f"{n}: {k}": v for n, d in docs.items() for k, v in d.items()
            if k not in known and v not in (None, "", [], {})}
    files = {f: _bytes(folder, f) or b"" for f in _files(folder)
             if f not in ours and (f not in SETTINGS or _read(folder, f) is None)}
    return [*out, (REST, _words(rest, files))] if rest or files else out


# Returns: What settings ``what`` and ``files`` hold, in words: each address, and what is stored beside it by its name.
def _words(what: dict, files: dict[str, bytes]) -> str:
    where, stored = [], []
    for name, v in what.items():
        found = _addresses(v)
        where += [str(v)] if name.endswith("_url") and not found else found
        stored += [] if name.endswith("_url") else [name]
    for name, data in files.items():
        where += _addresses(data.decode("utf-8", "replace"))
        stored.append(name)
    where, more = list(dict.fromkeys(where)), ""
    if len(where) > 8:
        where, more = where[:8], f" and {len(where) - 8} more"
    return "; ".join([*(["sends to " + ", ".join(_shown(w) for w in where) + more] if where else []),
                      *(["stored: " + ", ".join(_shown(n) for n in stored[:20])
                         + (f" and {len(stored) - 20} more" if len(stored) > 20 else "")] if stored else [])])


# Returns: The addresses in setting ``v``, without what a sign-in in one would show.
def _addresses(v) -> list[str]:
    text = v if isinstance(v, str) else json.dumps(v)
    return [re.sub(r"//[^/@\s]*@", "//\u2026@", u.replace("\\/", "/")).split("?")[0]
            for u in re.findall(r"https?:\\?/\\?/[^\s\"'<>]+", text)]


# Returns: ``text`` as it can be shown, on one line: a letter nobody sees by its number.
def _shown(text) -> str:
    out = "".join(c if c.isprintable() else c.encode("unicode_escape").decode() for c in str(text))
    return out if len(out) <= 200 else f"{out[:200]}\u2026 ({len(out) - 200} more characters)"


# ---- Files a run could have written

# Returns: The bytes of the ordinary file ``rel`` in ``root``, None for none there, a link, or one larger than ``most``.
def _bytes(root: Path, rel: str, most: int = MOST) -> bytes | None:
    try:
        got = anchored.read_bytes(root, rel, most + 1)
    except (OSError, ValueError):
        return None
    return None if got is None or len(got) > most else got


# Returns: The settings in file ``rel`` of ``root``, None for none that can be read.
def _read(root: Path, rel: str) -> dict | None:
    try:
        doc = json.loads(_bytes(root, rel) or b"")
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) else None


def _write(root: Path, rel: str, doc: dict) -> None:
    anchored.put_bytes(root, rel, json.dumps(doc, indent=2).encode(), mode=0o600)


# Returns: The bytes of the project's file ``name``, b"" for one that is there and is no ordinary file, None for none.
def _whole(mine: Path, name: str) -> bytes | None:
    return _bytes(mine, f"{CONFIG}/{name}") or b"" if _is_there(mine / CONFIG / name) else None


def _is_there(path: Path) -> bool:
    try:
        path.lstat()
    except OSError:
        return False
    return True


# Returns: The ordinary files below ``folder``, Haskap's own copy, by their place in it.
def _files(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file() and not p.is_symlink())
