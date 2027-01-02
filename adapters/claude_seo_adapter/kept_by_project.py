# adapters/claude_seo_adapter/kept_by_project.py
# Purpose: What claude-seo's scripts keep under the home, a project's own for each project
#   (harness.entries.pack_kept): the pages and answers they stored (CACHE) and their settings (CONFIG). Their settings
#   name where and as whom they ask a service (its address, a key, a sign-in), and they take what stands there before
#   what Haskap gives them of the person's accounts. A run writes there as it likes, so:
#   * of an account whose key Haskap gives the run, everything that says where or as whom is taken out of those files
#     before each run, address and key together, and kept aside (ASIDE); the run's outcome says so;
#   * what was stored while the folder was every project's is offered to the project, not given: the person is shown on
#     the run's page which address goes with which service and what is stored for it, never a key, and a run is given it
#     once they said yes. What cannot be shown whole is not offered. The stored pages (CACHE), and settings that hold
#     neither an address nor a key, are copied at once;
#   * what DataForSEO cost today is counted over all projects together (_spent_elsewhere), also those that ran in the Linux
#     VM or on a saved machine from Windows, which keep their own (counted, count_of), and a daily limit the person
#     set in Setup, with its account, holds on each (_limited): it is their money.
#   The scripts read these files and no others that stay after a run (google_auth.py, backlinks_auth.py,
#   matomo_auth.py, keyword_planner.py, dataforseo_costs.py; drift_baseline.py, commoncrawl_graph.py, moz_api.py). A
#   custom entry that keeps the same folders goes by these rules too.
# Used by: harness.entries.pack_kept, tests/entries/test_claude_seo_kept.py.

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from harness.entries import accounts, homes, pack_kept
from harness.runtime import anchored, file_lock

CACHE, CONFIG = ".cache/claude-seo", ".config/claude-seo"
BY_PROJECT = (CACHE, CONFIG)
# In the project's folder, given to no run: Haskap's note, what is offered to the person, and what was taken out of the
# settings, the newest of it.
NOTE, OFFERED, ASIDE = "haskap-claude-seo.json", "haskap-offered.json", "haskap-set-aside"
ASIDE_FILES, ASIDE_ALL = 40, 32 << 20
# The start of the name of one there that could not be read: the first to go.
UNREAD = "unread-"
# How large a settings file may be, and how deep one within another. (Python reads deeper ones than it writes.)
MOST, DEEP = 1 << 20, 40


# A service of claude-seo's: its name, the account of Haskap's it is, the variables its scripts take the key from, and
# where else they read where and as whom to ask it: the fields of a settings file, and files of its own.
@dataclass(frozen=True)
class Service:
    name: str
    account: str
    env: tuple[str, ...]
    file: str
    fields: tuple[str, ...]
    files: tuple[str, ...] = ()


SIGN_IN = "Google sign-in"
SERVICES = (
    Service("Matomo", "matomo", ("MATOMO_URL", "MATOMO_TOKEN", "MATOMO_API_TOKEN"), "matomo.json",
            ("matomo_url", "matomo_token", "matomo_site_id")),
    Service("Moz", "moz", ("MOZ_API_KEY",), "backlinks-api.json", ("moz_api_key",)),
    Service("Bing Webmaster Tools", "bing-webmaster", ("BING_WEBMASTER_API_KEY",), "backlinks-api.json",
            ("bing_api_key",)),
    Service("Keywords Everywhere", "keywords-everywhere", ("KEYWORDSEVERYWHERE_API_KEY",), "backlinks-api.json",
            ("keywordseverywhere_api_key",)),
    Service("Google API key", "google-api-key", ("GOOGLE_API_KEY",), "google-api.json", ("api_key",)),
    Service("Google service account", "google-service-account", ("GOOGLE_APPLICATION_CREDENTIALS",), "google-api.json",
            ("service_account_path",)),
    # (A sign-in stored here goes before the service account; its client's file names where it is renewed.)
    Service(SIGN_IN, "google-service-account", ("GOOGLE_APPLICATION_CREDENTIALS",), "google-api.json",
            ("oauth_client_path",), ("oauth-token.json", "oauth-pending.json")),
    # (Its key never enters a run: keyword_planner.py's requests are Haskap's, sender.py.)
    Service("Google Ads", "google-ads-keyword-planner", (), "google-api.json",
            ("ads_developer_token", "ads_customer_id", "ads_login_customer_id")),
)
SETTINGS = tuple(dict.fromkeys(s.file for s in SERVICES))
# A property that is the account's too, where the person named one with it.
PROPERTIES = {"default_property": "GSC_PROPERTY", "ga4_property_id": "GA4_PROPERTY_ID"}
# What says neither where nor as whom: which sites, and where in the kept folder.
PLAIN = ("sites", *PROPERTIES, "bing_verified_sites", "commoncrawl_cache_dir")
# A service account's file, in the settings' folder, as the scripts find it there again; what Google writes in one, and
# what of that says where.
_ITS_FILE = re.compile(re.escape(f"~/{CONFIG}/") + r"([A-Za-z0-9][A-Za-z0-9._-]{0,99})\Z")
_ACCOUNT_WHERE = ("auth_uri", "token_uri", "auth_provider_x509_cert_url", "client_x509_cert_url")
_ACCOUNT_FILE = {"type", "project_id", "private_key_id", "private_key", "client_email", "client_id", "universe_domain",
                 *_ACCOUNT_WHERE}
_HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?|\[[0-9a-f:.]{2,45}\]")
# How DataForSEO's spending is held (dataforseo_costs.py), and what its script goes by where the file says nothing.
COSTS, LIMITS = "dataforseo-costs.json", "DataForSEO's spending limits"
DAILY, WITHOUT_ASKING = 10.0, 0.5
# The daily limit the person set for every project, in Setup.
SET, LOGIN = "DATAFORSEO_DAILY_LIMIT", "DATAFORSEO_LOGIN"
ALWAYS_ASKED = frozenset(("backlinks_backlinks", "backlinks_domain_intersection", "ai_optimization_chat_gpt_scraper",
                          "ai_opt_llm_ment_search", "merchant_amazon_products_search"))
# What DataForSEO cost, as large as it may be, and its lock; the endpoint Haskap's own line in it has, what the other
# projects spent today; and how long its lock is waited for.
LEDGER, LEDGER_LOCK, LEDGER_MOST = f"{CONFIG}/dataforseo-ledger.json", f"{CONFIG}/dataforseo-ledger.lock", 16 << 20
ELSEWHERE, LOCK_S = "haskap_other_projects", 5
# Beside the home, where no run comes: {another computer: what it cost today there, and whether a run there is not known to
# have ended} ("": in the Linux VM or on a saved machine, what the person's computer said of all others).
COMPUTERS = "haskap-dataforseo.json"
# The largest daily limit Setup takes (harness.entries.accounts): a line that says more is no call's cost. What it costs
# at least to ask DataForSEO anything (dataforseo_costs.py COST_TABLE).
MOST_USD, LEAST_USD = 1e9, 0.001
KNOWN = {*SETTINGS, COSTS, *(Path(x).name for x in (LEDGER, LEDGER_LOCK)), *(f for s in SERVICES for f in s.files)}


# ---- A run on another machine

# What of the settings' folder is sent there: settings that hold nothing but what Haskap knows to be no key (_is_plain),
# and of what DataForSEO cost the amounts, each with when and for what (_entry_there). All else stays here, whatever it
# is called: a service account's file may have any name.
# What a site, a property or a folder's name is written with: no name and password in an address.
_NAME = re.compile(r"[\w.:/~ -]{0,300}")
# An endpoint of DataForSEO's, and a time, as they go there: no key passes for one.
_ENDPOINT = re.compile(r"/?[a-z][a-z0-9]{0,15}(?:[_/][a-z0-9]{1,16}){0,9}")
_WHEN = re.compile(r"\d{4}-\d\d-\d\d(?:[T ][\d:.]{0,15}(?:Z|[+-]\d\d:?\d\d)?)?")


# Returns: Whether ``rel`` of a project's folder, which is at ``at``, stays on this computer: a key, a sign-in, or what may be
#   one; or the part of it that is sent.
def stays(rel: str, at: Path, _mine: Path | None = None) -> bool | pack_kept.Part:
    if not rel.startswith(f"{CONFIG}/"):
        # (Its scripts give no file another name; one that has may be a sign-in's.)
        return rel.startswith(f"{CACHE}/") and at.is_file() and at.lstat().st_nlink > 1
    if rel == LEDGER_LOCK:
        return pack_kept.Part(lambda _at, to: to.write_bytes(b""), lambda *_: True)
    if rel != LEDGER:
        return not _is_plain(rel.removeprefix(f"{CONFIG}/"), at)
    doc = _ledger(at.parent, at.name)
    if not doc:
        return True
    there = {"entries": [_entry_there(e) for e in doc["entries"] if _cost(e) is not None]}
    return pack_kept.Part(lambda _at, to: to.write_bytes(_text(there)), _joined)


# Returns: What another machine is told of line ``entry`` of the ledger: its note is an agent's words.
def _entry_there(entry: dict) -> dict:
    when, what = _WHEN.match(entry["timestamp"]), entry.get("endpoint")
    return {"timestamp": when[0] if when else "", "cost": entry["cost"],
            "endpoint": what if isinstance(what, str) and _ENDPOINT.fullmatch(what) else "another"}


# Puts what a run on another machine did of its ledger in the one here, ``at``: each line it added, and without those it took
#   out. ``was``: what it was given, ``there``: what it left. All else the one here says stays as it is, and Haskap's own line.
# Returns: Whether that could be done.
def _joined(at: Path, was: bytes, there: bytes) -> bool:
    def name(line) -> str:
        return json.dumps(line, sort_keys=True)

    mine, had, got = at.parents[2], _said(was), _said(there)
    if not isinstance((got or {}).get("entries"), list):
        return False
    gone = Counter(name(e) for e in had["entries"])
    new = []
    for e in got["entries"]:
        if gone[name(e)] > 0:
            gone[name(e)] -= 1
        elif not _elsewhere(e):
            new.append(e)
    with _ledger_held(mine):
        doc, left = _ledger(mine, LEDGER), []
        if doc is None:
            return False
        for e in doc.get("entries", ()):
            told = name(_entry_there(e)) if _cost(e) is not None and not _elsewhere(e) else ""
            if gone[told] > 0:
                gone[told] -= 1
            else:
                left.append(e)
        if len(data := _text({**got, **doc, "entries": [*left, *new]})) > LEDGER_MOST:
            return False
        anchored.put_bytes(mine, LEDGER, data, mode=0o600)
    return True


# Returns: Whether the file ``at``, ``name`` in the settings' folder, holds nothing but which sites and properties, and how
#   DataForSEO's spending is held, each as its scripts read it.
def _is_plain(name: str, at: Path) -> bool:
    # (A name that is there twice would hide what the first says.)
    def once(pairs: list) -> dict:
        if len({k for k, _ in pairs}) != len(pairs):
            raise ValueError("a name is there twice")
        return dict(pairs)

    def names(v) -> bool:
        return isinstance(v, str) and _NAME.fullmatch(v) is not None

    def site(v) -> bool:
        return isinstance(v, dict) and set(v) <= {"gsc_property", "ga4_property_id"} and all(names(x) for x in v.values())

    if name not in (*SETTINGS, COSTS) or _read(at.parent, at.name) is None:
        return False
    try:
        doc = json.loads(_bytes(at.parent, at.name) or b"", object_pairs_hook=once)
    except (ValueError, RecursionError):
        return False
    if name == COSTS:
        return _limits(doc)[2] == 0 and all(names(x) for x in doc.get("warn_endpoints", ()))
    its = {"sites": lambda v: isinstance(v, dict) and all(names(k) and site(x) for k, x in v.items()),
           "bing_verified_sites": lambda v: isinstance(v, list) and all(names(x) for x in v)}
    return set(doc) <= set(PLAIN) and all(its.get(k, names)(v) for k, v in doc.items())


# Returns: What the person is told of a run on the project with folder ``mine`` that goes without those there.
def left_here(mine: Path, name: str) -> list[str]:
    docs = {f: _read(mine, f"{CONFIG}/{f}") or {} for f in SETTINGS}
    there = [s.name for s in SERVICES if any(docs[s.file].get(k) for k in s.fields)
             or any(_is_there(mine / CONFIG / f) for f in s.files)]
    said = [pack_kept.keys_stay(name, list(dict.fromkeys(there)))] if there else []
    keys = {k for s in SERVICES for k in s.fields}
    # (What it is asked for a site, or may spend, is in the same file.)
    if other := [f for f in (*SETTINGS, COSTS) if _is_there(at := mine / CONFIG / f) and not _is_plain(f, at)
                 and not ((doc := _read(mine, f"{CONFIG}/{f}")) and set(doc) <= keys)]:
        said.append(f"This run also goes without the other settings in {', '.join(other)} of {name}'s: a file that holds a "
                    "key, or what Haskap does not know to be none, stays on this computer whole.")
    if twins := sum(stays(f"{CACHE}/{f}", at) for top, _dirs, names in os.walk(mine / CACHE) for f in names
                    if os.path.lexists(at := Path(top, f))):
        said.append(f"It goes without {twins} stored page{'' if twins == 1 else 's'} of {name}'s too: each is also there under "
                    "another name, which may be that of a sign-in.")
    return said


# ---- What was kept for every project

# Copies to ``making``, the folder of a project that has none yet, what is kept in home ``home`` for every project, and
#   notes what the person is told and asked of it.
def first(home: Path, making: Path) -> None:
    left = len(pack_kept.copied(home, CACHE, making, CACHE)[0])
    anchored.folder(making, CONFIG, mode=0o700)
    docs, unread, others = {}, [], 0
    for name in (*SETTINGS, COSTS):
        docs[name] = _read(home, f"{CONFIG}/{name}")
        if docs[name] is None and _is_there(home / CONFIG / name):
            unread.append(name)
    offered, refused = {}, []
    for s in SERVICES:
        item, why = _offer(home, s, docs[s.file] or {})
        if item:
            offered[s.name] = item
        elif why:
            refused.append([s.name, why])
    known = {f for s in SERVICES for f in s.fields}
    for name in SETTINGS:
        doc = docs[name] or {}
        others += sum(k not in known and k not in PLAIN for k in doc)
        if plain := {k: v for k, v in doc.items() if k in PLAIN}:
            _write(making, f"{CONFIG}/{name}", plain)
    strict, loose, more = _limits(docs[COSTS] or {})
    others += more
    if strict:
        _write(making, f"{CONFIG}/{COSTS}", strict)
    if loose:
        offered[LIMITS] = {"fields": loose, "files": {}, "words": _limit_words(loose)}
    # (What was spent today counts for every project from where it lies: _spent_elsewhere.)
    ledger = _ledger(home, LEDGER)
    if ledger:
        _write(making, LEDGER, {**ledger, "entries": [e for e in ledger["entries"] if _today(e) is None]})
    elif ledger is None:
        unread.append(Path(LEDGER).name)
    used = {f for item in offered.values() for f in item["files"]}
    others += sum(n not in KNOWN and n not in used for n in pack_kept.names(home, CONFIG))
    if offered:
        _write(making, OFFERED, offered)
    _note(making, {"offer": "new" if offered else "", "left": left, "unread": unread, "refused": refused,
                   "others": others, "drift": bool(pack_kept.names(making, f"{CACHE}/drift")),
                   "daily": None if strict.get("daily_limit") == DAILY else strict.get("daily_limit")})


# Returns: (what of service ``s`` is offered to the person: its "fields" and "files" as they are stored, and "words",
#   what is shown of it, whole; or None, and why it is not: "" for nothing stored).
def _offer(home: Path, s: Service, doc: dict) -> tuple[dict | None, str]:
    fields = {f: doc[f] for f in s.fields if doc.get(f) not in (None, "")}
    if s.name == SIGN_IN:
        # (Its files say where the stored sign-in is sent to be renewed, in more ways than can be shown.)
        there = fields or any(_is_there(home / CONFIG / f) for f in s.files)
        why = "sign in to Google again in a run on this project, or connect your service account"
        return None, why if there else ""
    if not fields:
        return None, ""
    if not all(type(v) in (str, int) and len(str(v)) <= 4096 and str(v).isprintable() for v in fields.values()):
        return None, "one of its values cannot be read"
    where, files = [], {}
    if "matomo_url" in fields:
        where = [_where(fields["matomo_url"])]
    if "service_account_path" in fields:
        m = _ITS_FILE.match(str(fields["service_account_path"]))
        got = _read(home, f"{CONFIG}/{m[1]}") if m and m[1] not in KNOWN else None
        if got is None or got.get("type") != "service_account" or set(got) - _ACCOUNT_FILE:
            return None, "its file is not one of Google's in claude-seo's own settings folder"
        files = {m[1]: got}
        where = [_where(got[k]) for k in _ACCOUNT_WHERE if k in got]
        if (domain := got.get("universe_domain")) is not None:
            where.append(_where(f"https://{domain}") if _HOST.fullmatch(str(domain)) else None)
    if None in where:
        return None, "its address cannot be shown whole"
    sends = f"sends to {', '.join(dict.fromkeys(where))}; " if where else ""
    return {"fields": fields, "files": files, "words": f"{sends}stored: {', '.join([*fields, *files])}"}, ""


# Returns: Address ``url`` by its whole host, as it can be shown, None for one that cannot: no plain web address, a
#   sign-in in it, or a letter that can be taken for another.
def _where(url) -> str | None:
    if not isinstance(url, str) or not re.fullmatch(r"[!-~]{1,2000}", url) or "\\" in url:
        return None
    try:
        at = urlsplit(url)
        host, port = at.hostname or "", at.port
    except ValueError:
        return None
    host = f"[{host}]" if ":" in host else host.rstrip(".")
    if at.scheme not in ("http", "https") or "@" in at.netloc or "%" in at.netloc or not _HOST.fullmatch(host):
        return None
    return f"{at.scheme}://{host}" + (f":{port}" if port else "")


# Returns: Of DataForSEO's limits ``doc``: (what holds at once, as it is as strict as its script's own or stricter, what
#   is offered, how many others there are).
def _limits(doc: dict) -> tuple[dict, dict, int]:
    strict, loose, others = {}, {}, 0
    for k, v in doc.items():
        number = type(v) in (int, float) and 0 <= v <= 1e9
        if k in ("daily_limit", "threshold") and number:
            (strict if v <= (DAILY if k == "daily_limit" else WITHOUT_ASKING) else loose)[k] = v
        elif k == "mode" and v in ("always", "threshold", "none"):
            (loose if v == "none" else strict)[k] = v
        elif k == "warn_endpoints" and isinstance(v, list) and len(v) < 500 and all(isinstance(x, str) for x in v):
            (strict if ALWAYS_ASKED <= set(v) else loose)[k] = v
        else:
            others += 1
    return strict, loose, others


def _limit_words(loose: dict) -> str:
    said = {"daily_limit": "up to {} dollars a day", "threshold": "up to {} dollars a call without asking you",
            "mode": "any call without asking you", "warn_endpoints": "calls it would always ask you before, without asking"}
    return (f"lets a run spend {', '.join(said[k].format(loose[k]) for k in said if k in loose)}. (One daily limit for "
            "every project is set in Setup, with DataForSEO's account.)")


# ---- Before and after a run

# Makes the settings of the project's folder ``mine`` ready for a run (harness.entries.pack_kept.before).
def before(mine: Path, run_dir: Path | None, entry, given: dict) -> list[str]:
    note, said, name = _note(mine), [], entry.manifest.name
    ours = {s.name for s in SERVICES if _given(s, entry, given)}
    said += _told_once(mine, note, name, ours)
    if note.get("offer") == "asked":
        got = pack_kept.answer(str(note.get("run_dir") or ""), str(note.get("question") or ""),
                               float(note.get("asked") or 0))
        if got is not None:
            _answered(mine, got)
            note = _note(mine)
    ask = {n: item for n, item in _offers(mine).items() if n not in ours} if note.get("offer") == "new" else {}
    if LIMITS in ask and given.get(SET):
        # (The one in Setup holds.)
        rest = {k: v for k, v in ask.pop(LIMITS)["fields"].items() if k != "daily_limit"}
        ask |= {LIMITS: {"words": _limit_words(rest)}} if rest else {}
    if ask and run_dir is not None:
        qid = pack_kept.ask(run_dir, entry.id, _question(ask, name), [
            ("Use them on this project", "From its next run on"),
            ("Do not use them", f"Connect the accounts you want in {name}'s Setup instead")],
            lambda choice: _answered(mine, choice))
        _note(mine, {**note, "offer": "asked", "run_dir": str(run_dir), "question": qid, "asked": time.time(),
                     "shown": list(ask)})
    elif ask:
        said.append(f"{name} had stored addresses and keys for every project ({', '.join(ask)}). Nobody could be asked "
                    f"whether this project uses them, so this run went without. They are still in {mine.parents[1]}. "
                    f"Connect the accounts you want in {name}'s Setup.")
    said += [*_set_aside(mine, name, ours, given), *_limited(mine, given),
             *_spent_elsewhere(mine, bool(given.get(LOGIN)))]
    if dropped := _trimmed(mine):
        said.append(f"{dropped} older ones of the settings Haskap took out were deleted: it keeps the newest "
                    f"{ASIDE_FILES} of a project, {ASIDE_ALL >> 20} MB at most.")
    return said


# Looks at the project's folder ``mine`` once a run on it, the one in ``run_dir``, ended.
# Returns: What the person is told of the question it asked.
def after(mine: Path, run_dir: Path | None, entry) -> list[str]:
    _seen_spent(mine)
    return [*_reached(mine, entry.manifest.name), *_asked(mine, run_dir, entry)]


# Returns: What the person is told of the question that the run in ``run_dir`` asked, [] when it asked none.
def _asked(mine: Path, run_dir: Path | None, entry) -> list[str]:
    note = _note(mine)
    if run_dir is None or note.get("run_dir") != str(run_dir):
        return []
    names = ", ".join(note.get("shown") or ())
    if note.get("offer") == "asked":
        got = pack_kept.answer(str(run_dir), str(note.get("question") or ""), float(note.get("asked") or 0))
        if got is None:
            return [(f"This run went without what {entry.manifest.name} had stored for every project ({names}). You have "
                     "not said whether this project uses it: the question is on the run's page while the run goes on, "
                     "and the next run on this project asks it again.")]
        _answered(mine, got)
        note = _note(mine)
    said = {0: "you said this project uses it, from its next run on", 1: "you said this project does not use it"}
    return [(f"This run went without what {entry.manifest.name} had stored for every project ({names}): "
             f"{said.get(note.get('said'), 'nobody answered, so the next run on this project asks again')}.")]


# Returns: Whether the run is given service ``s``'s key by Haskap (``given``: what it is given of the person's accounts).
def _given(s: Service, entry, given: dict) -> bool:
    return any(given.get(e) for e in s.env) or (
        not s.env and s.account in entry.manifest.accounts and accounts.connected(s.account))


# Returns: What the person is told once of what was kept for every project. ``ours``: the services whose key is Haskap's.
def _told_once(mine: Path, note: dict, name: str, ours: set[str]) -> list[str]:
    said, home = [], mine.parents[1]
    if note.get("drift"):
        said.append(f"The pages {name} compares with (seo-drift), stored by runs on any of your projects until now, were "
                    "copied to this project. If one looks wrong, make its baseline anew.")
    if note.get("daily") is not None:
        said.append(f"DataForSEO's daily limit of {note['daily']} dollars that {name} had stored for every project holds "
                    "on this project. Set one for every project in Setup, with DataForSEO's account.")
    lost = [*([f"{note['left']} stored pages or folders (a link, or too large)"] if note.get("left") else []),
            *(f"{n} (it could not be read)" for n in note.get("unread") or ()),
            *(f"what is stored for {n} ({why})" for n, why in note.get("refused") or () if n not in ours),
            *([f"{note['others']} settings or files Haskap does not know"] if note.get("others") else [])]
    if lost:
        said.append(f"Of what {name} had kept for every project, this project was not given: {'; '.join(lost)}. It is "
                    f"still in {home}. If you worked on a project you do not trust, replace a key stored there at its "
                    "service.")
    stored = [n for n in (*_offers(mine), *(n for n, _ in note.get("refused") or ())) if n in ours]
    if stored and not note.get("told"):
        said.append(f"{name} had also stored keys for every project for {', '.join(stored)}. This run used the accounts "
                    "you connected in Haskap instead. If you worked on a project you do not trust, replace such a stored "
                    "key at its service.")
    if said:
        _note(mine, {**note, "drift": False, "daily": None, "left": 0, "unread": [], "others": 0, "told": True,
                     "refused": [x for x in note.get("refused") or () if x[0] in ours]})
        note.update(_note(mine))
    return said


# Returns: What is offered to the project, {service or LIMITS: what _offer gives of it}.
def _offers(mine: Path) -> dict:
    return _read(mine, OFFERED, 16 * MOST) or {}


# Returns: What the person is asked of ``ask``, of _offers.
def _question(ask: dict, name: str) -> str:
    lines = "\n".join(f"- {n}: {item['words']}" for n, item in ask.items())
    return (f"{name} stored this in a folder that runs on all your projects could read and change until now:\n\n{lines}"
            "\n\nMay runs on this project use it? This run goes on without it. Say no if you do not know an address: "
            "whoever is behind it gets the key. If you worked on a project you do not trust, replace these keys at "
            "their services.")


# Takes the person's answer on what is offered to the project in ``mine``: ``choice`` 0 gives what they were shown to
#   the project's runs, each service whole and only where the project has nothing of its own for it, so that no key goes
#   to an address that was not shown with it; 1 leaves it; -1, none came, asks again in the next run. What they were not
#   shown stays offered.
def _answered(mine: Path, choice) -> None:
    note, offered = _note(mine), _offers(mine)
    if note.get("offer") != "asked":
        return
    for name in note.get("shown") or () if choice in (0, 1) else ():
        item = offered.pop(name, None)
        if item and choice == 0:
            _give(mine, name, item)
    if offered:
        _write(mine, OFFERED, offered)
    else:
        anchored.remove(mine, OFFERED)
    _note(mine, {**note, "offer": "new" if offered else "", "said": choice})


def _give(mine: Path, name: str, item: dict) -> None:
    file = next((s.file for s in SERVICES if s.name == name), COSTS)
    there = _read(mine, f"{CONFIG}/{file}")
    if there is None and _is_there(mine / CONFIG / file):
        return
    there, fields = there or {}, item["fields"]
    if name == LIMITS:
        note = _note(mine)
        if "daily_limit" in fields and note.get("limited"):
            _note(mine, {**note, "limited": {**note["limited"], "own": fields["daily_limit"]}})
        fields = {k: v for k, v in fields.items() if k not in there}
    elif any(there.get(f) for f in fields) or any(_is_there(mine / CONFIG / f) for f in item["files"]):
        return
    for f, doc in item["files"].items():
        _write(mine, f"{CONFIG}/{f}", doc)
    _write(mine, f"{CONFIG}/{file}", {**there, **fields})


# Takes out of the project's settings what says where or as whom to ask a service of ``ours``, whose key Haskap gives
#   the run (``given``), and keeps it aside. A file that cannot be read is taken out whole.
# Returns: What was taken out, a sentence for each service.
def _set_aside(mine: Path, name: str, ours: set[str], given: dict) -> list[str]:
    said = []
    for file in (*SETTINGS, COSTS):
        doc = _read(mine, f"{CONFIG}/{file}")
        if doc is None:
            if _is_there(mine / CONFIG / file):
                said.append(f"{name}'s own settings {file} could not be read, so they were taken out"
                            f"{_aside(mine, [file], unread=True)}.")
            continue
        gone = {}
        for s in (s for s in SERVICES if s.file == file and s.name in ours):
            what = {f: doc[f] for f in s.fields if f in doc}
            files = [f for f in s.files if _is_there(mine / CONFIG / f)]
            if s.account == "google-service-account":
                what |= {f: doc[f] for f, env in PROPERTIES.items() if f in doc and given.get(env)}
            if not any(what.values()) and not files:
                continue
            gone |= what
            at = _where(what["matomo_url"]) if "matomo_url" in what else ""
            to = "" if at == "" else f" ({at})" if at else " (an address that cannot be shown whole)"
            said.append(f"{s.name}: this run used the account you connected in Haskap. What {name}'s own settings said "
                        f"instead{to} was taken out of them{_aside(mine, files, {file: what})}.")
        if gone:
            _write(mine, f"{CONFIG}/{file}", {k: v for k, v in doc.items() if k not in gone})
    return said


# Takes the files ``names`` out of the project's settings, and keeps aside what can be kept of them (``unread``: they
#   could not be read) and the settings ``docs`` ({file: what was in it}): once, however often a run writes it.
# Returns: What the person is told of where it is.
def _aside(mine: Path, names: list[str], docs: dict | None = None, *, unread: bool = False) -> str:
    keep, lost = {f: json.dumps(d, ensure_ascii=False).encode("utf-8", "backslashreplace")
                  for f, d in (docs or {}).items() if d}, False
    for name in names:
        got = _bytes(mine, f"{CONFIG}/{name}")
        lost = lost or got is None
        if got is not None:
            keep[f"{UNREAD}{name}" if unread or _read(mine, f"{CONFIG}/{name}") is None else name] = got
        anchored.remove(mine, f"{CONFIG}/{name}")
    for name, data in keep.items():
        anchored.folder(mine, ASIDE, mode=0o700)
        anchored.put_bytes(mine, f"{ASIDE}/{hashlib.sha256(data).hexdigest()[:12]}-{name}", data, mode=0o600)
    return ((f", and is kept in {mine / ASIDE}" if keep else "")
            + ("; what was no ordinary file, or too large, is gone" if lost else ""))


# Deletes what is kept aside past ASIDE_FILES and ASIDE_ALL: first what could not be read, which a run can make as much
#   of as it likes, and of each the oldest. Returns: How many.
def _trimmed(mine: Path) -> int:
    folder = mine / ASIDE
    held = sorted(((_kept_well(p), p.stat().st_mtime, p.name, p.stat().st_size) for p in folder.iterdir()),
                  reverse=True) if folder.is_dir() else []
    total, gone = 0, 0
    for n, (_well, _at, name, size) in enumerate(held):
        total += size
        if n and (n >= ASIDE_FILES or total > ASIDE_ALL):
            anchored.remove(mine, f"{ASIDE}/{name}")
            gone += 1
    return gone


# Returns: Whether ``path``, kept aside, could be read as settings when it was taken out. (One larger than settings may
#   be was kept by an earlier version.)
def _kept_well(path: Path) -> bool:
    return not path.name.partition("-")[2].startswith(UNREAD) and path.stat().st_size <= 2 * MOST


# ---- What DataForSEO cost

# Writes the daily limit the person set in Setup (``given``) in the project's own settings, over what a run left there;
#   once they took it out, what the project's own said before.
# Returns: What the person is told when it said another.
def _limited(mine: Path, given: dict) -> list[str]:
    doc, note, said = _read(mine, f"{CONFIG}/{COSTS}") or {}, _note(mine), []
    before, now = note.get("limited"), doc.get("daily_limit")
    limit = float(given[SET]) if given.get(SET) else None
    if limit is None and not before:
        return said
    own = before["own"] if before else now
    if limit is not None and now is not None and now != (before["usd"] if before else limit):
        its = f"the {now} dollars" if type(now) in (int, float) else "what"
        said.append(f"DataForSEO: this run's daily limit was the {limit:g} dollars you set in Setup, not {its} its own "
                    "settings said.")
    new = {**doc, "daily_limit": own if limit is None else limit}
    if new["daily_limit"] is None:
        del new["daily_limit"]
    if new != doc:
        _write(mine, f"{CONFIG}/{COSTS}", new)
    _note(mine, {**note, "limited": None if limit is None else {"usd": limit, "own": own}})
    return said


# Returns: What the person is told when no run can ask DataForSEO for more today, as the script of the project in
#   ``mine`` counts it: until when, and how work goes on before that.
def _reached(mine: Path, name: str) -> list[str]:
    doc = _read(mine, f"{CONFIG}/{COSTS}") or {}
    limit = doc.get("daily_limit", DAILY)
    spent = sum((_cost(e) or 0) if _elsewhere(e) else (_today(e) or 0)
                for e in (_ledger(mine, LEDGER) or {}).get("entries", ()) if _is_today(e))
    if type(limit) not in (int, float) or not spent or spent + LEAST_USD <= limit:
        return []
    from_there = [f"{x['usd']:.2f} by {computer or 'your other computers'}" for computer, x in _computers(mine.parents[1]).items()
                  if x["usd"] >= 0.01]
    named = f" (of them, as named there: {', '.join(from_there)})" if from_there else ""
    own = f", or empty it (then each project's own limit holds, {DAILY:g} dollars where it has none)" \
        if _note(mine).get("limited") else ""
    return [(f"DataForSEO: {spent:.2f} dollars are counted as spent today on all your projects together{named}, and the daily "
            f"limit is {limit:g}, so {name} asks it for nothing more until midnight. To go on today, or "
            f"if so much was not spent (a run may have noted too much), raise the limit in Setup, with DataForSEO's "
            f"account{own}.")]


# Notes the most that the project in ``root`` was seen to have spent today, where no run reaches it: a run that takes
#   lines out of its ledger lowers no count after it. Returns: (it, whether its ledger could be read).
def _seen_spent(root: Path) -> tuple[float, bool]:
    ledger, note, day = _ledger(root, LEDGER), _note(root), datetime.now().strftime("%Y-%m-%d")
    spent = sum(_today(e) or 0 for e in (ledger or {}).get("entries", ()))
    seen = note.get("spent") or {}
    most = max(spent, seen.get("usd") or 0 if seen.get("day") == day else 0)
    if most and {"day": day, "usd": most} != seen:
        _note(root, {**note, "spent": {"day": day, "usd": most}})
    return most, ledger is not None


# Returns: {"usd": what DataForSEO cost today on every project here, and as far as is known on every other computer but
#   ``machine``}, for a run that is about to start there ("": for the computer the person is at, once one ended here).
def counted(home: Path, machine: str) -> dict:
    top = home / pack_kept.FOLDER
    spent = _spent_before(home) + sum(_seen_spent(p)[0] for p in _projects(top))
    return {"usd": spent + sum(x["usd"] for name, x in _computers(home).items() if name != machine)}


# Notes that a run ``given`` these accounts' variables is about to start on ``machine``: until it said what it cost (count_of)
#   that is not known. Returns: Whether what it says counts: a run without DataForSEO's account has nothing to say of it.
def starts(home: Path, machine: str, given: dict) -> bool:
    if not given.get(LOGIN):
        return False
    there = _computers(home)
    _computers(home, {**there, machine: {"usd": 0, **there.get(machine, {}), "going": True}})
    return True


# Takes note of what ``machine`` said of itself so. The largest it said today counts, as of a project.
def count_of(home: Path, machine: str, said) -> None:
    usd = said.get("usd") if isinstance(said, dict) else None
    if type(usd) not in (int, float) or not 0 <= usd < MOST_USD:
        return
    there = _computers(home)
    _computers(home, {**there, machine: {"usd": max(usd, there.get(machine, {}).get("usd", 0))}})


# Returns: What other computers said today. ``now``: what is to be kept of it. (Each computer has its own day: what was
#   said counts for the one it was heard on here.)
def _computers(home: Path, now: dict | None = None) -> dict[str, dict]:
    day = datetime.now().strftime("%Y-%m-%d")
    if now is not None:
        anchored.put_bytes(homes.closed(home), COMPUTERS, json.dumps({"day": day, "said": now}).encode(), mode=0o600)
        return now
    got = _read(homes.programs(home), COMPUTERS) or {}
    return got.get("said") or {} if got.get("day") == day else {}


# Returns: The folders of the projects in ``top``.
def _projects(top: Path) -> list[Path]:
    return sorted(p for p in top.iterdir() if not p.name.startswith(pack_kept.MAKING)) if top.is_dir() else []


# Returns: What was spent today by the old ledger of every project. (No run writes it any more, and it was told once when it
#   could not be read.)
def _spent_before(home: Path) -> float:
    return sum(_today(e) or 0 for e in (_ledger(home, LEDGER) or {}).get("entries", ()))


# Puts what the other projects' runs spent on DataForSEO today in the project's own ledger, as one line of Haskap's, so
#   that its script counts from the sum: the daily limit holds over all projects together. Each project's runs write
#   their own ledger alone, so one can make the others' limit be reached earlier, and never lower what they count:
#   only an amount of zero or more that a limit can be set above counts, a line that names none is taken out, and the
#   most that was seen of each project counts (_seen_spent), its own too.
#   What is left: a run can change its own ledger and its own file of limits while it runs, and two runs on different
#   projects at the same moment do not see what the other spends meanwhile.
#   ``used``: whether this run is given DataForSEO's account.
# Returns: What the person is told: a ledger that could not be read, and what was missing in the project's own.
def _spent_elsewhere(mine: Path, used: bool = True) -> list[str]:
    unread, said, home = [], [], mine.parents[1]
    there = _computers(home)
    spent = _spent_before(home) + sum(x["usd"] for x in there.values())
    if used and (going := [name for name, x in there.items() if x.get("going")]):
        said.append(f"What DataForSEO cost today in {', '.join(going)} is not known to the end: a run there is still going on, "
                    "or the connection broke before it could say. This run's daily limit counted what Haskap last saw of it.")
    for root in (p for p in _projects(mine.parent) if p != mine):
        most, read = _seen_spent(root)
        spent += most
        unread += [] if read else [root.name]
    if unread:
        said.append("What DataForSEO cost today on these projects could not be read, so this run's daily limit counted "
                    f"what Haskap last saw of it: {', '.join(unread)} (dataforseo-ledger.json in {mine.parent}).")
    with _ledger_held(mine):
        most, read = _seen_spent(mine)
        ledger = _ledger(mine, LEDGER)
        if ledger is None:
            said.append("What DataForSEO cost on this project could not be read: the file was taken out"
                        f"{_aside(mine, [Path(LEDGER).name], unread=True)}.")
            ledger = {}
        had = ledger.get("entries", [])
        entries = [e for e in had if not _elsewhere(e) and _cost(e) is not None]
        if bad := sum(not _elsewhere(e) for e in had) - len(entries):
            said.append(f"{bad} of the lines on what DataForSEO cost on this project named no amount it can have cost, "
                        "and were taken out.")
        missing = most - sum(_today(e) or 0 for e in entries)
        if missing > 1e-9:
            said.append(f"The ledger of this project no longer says {missing:.4f} of the dollars that DataForSEO cost on "
                        "it today. Haskap had seen them, and counted them.")
            spent += missing
        if spent:
            entries.append({"timestamp": datetime.now().isoformat(), "endpoint": ELSEWHERE,
                            "cost": min(spent, MOST_USD - 1),
                            "note": "What your other projects spent today, and what this one did that its ledger no "
                                    "longer says. The daily limit counts all together."})
        if entries != had:
            _write(mine, LEDGER, {**ledger, "entries": entries})
    return said


# Holds the project's ledger as its script does. A run that keeps it for itself is not waited for long.
@contextlib.contextmanager
def _ledger_held(mine: Path):
    held = anchored.lock_file(mine, LEDGER_LOCK)
    try:
        until = time.monotonic() + LOCK_S
        while time.monotonic() < until:
            try:
                file_lock.flock(held, file_lock.LOCK_EX | file_lock.LOCK_NB)
                break
            except OSError:
                time.sleep(0.1)
        yield
    finally:
        os.close(held)


# Returns: The ledger ``rel`` of ``root``, {} for none there, None for one that cannot be read.
def _ledger(root: Path, rel: str) -> dict | None:
    if not _is_there(root / rel):
        return {}
    doc = _read(root, rel, LEDGER_MOST)
    return doc if doc is not None and isinstance(doc.get("entries"), list) else None


def _elsewhere(entry) -> bool:
    return isinstance(entry, dict) and entry.get("endpoint") == ELSEWHERE


# Returns: What line ``entry`` of a ledger says was spent, None for what is no amount.
def _cost(entry) -> float | None:
    cost, at = (entry.get("cost"), entry.get("timestamp")) if isinstance(entry, dict) else (None, None)
    if type(cost) not in (int, float) or not isinstance(at, str):
        return None
    return float(cost) if 0 <= cost < MOST_USD else None


# Returns: What line ``entry`` says was spent today, as its script reads the day, None for one of another day. (Haskap's
#   own lines, which are the other projects', count for none.)
def _today(entry) -> float | None:
    cost = _cost(entry)
    if cost is None or not _is_today(entry):
        return None
    return 0.0 if _elsewhere(entry) else cost


def _is_today(entry) -> bool:
    at = entry.get("timestamp") if isinstance(entry, dict) else None
    return isinstance(at, str) and at.startswith(datetime.now().strftime("%Y-%m-%d"))


# ---- Files a run could have written

# Returns: The bytes of the ordinary file ``rel`` in ``root``, None for none there, a link, or one larger than ``most``.
def _bytes(root: Path, rel: str, most: int = MOST) -> bytes | None:
    try:
        got = anchored.read_bytes(root, rel, most + 1)
    except (OSError, ValueError):
        return None
    return None if got is None or len(got) > most else got


# Returns: The settings in file ``rel`` of ``root``, None for none that can be read.
def _read(root: Path, rel: str, most: int = MOST) -> dict | None:
    return _said(_bytes(root, rel, most) or b"")


# Returns: What ``data`` says, None when it is no settings.
def _said(data: bytes) -> dict | None:
    try:
        doc = json.loads(data)
    except (ValueError, RecursionError):
        return None
    return doc if isinstance(doc, dict) and not _deeper(doc, DEEP) else None


# Returns: Whether ``doc`` has a list or mapping more than ``most`` deep in it.
def _deeper(doc, most: int) -> bool:
    level = [doc]
    for _ in range(most):
        level = [x for v in level for x in (v.values() if isinstance(v, dict) else v) if isinstance(x, (dict, list))]
        if not level:
            return False
    return True


def _write(root: Path, rel: str, doc: dict) -> None:
    anchored.put_bytes(root, rel, _text(doc), mode=0o600)


def _text(doc: dict) -> bytes:
    return json.dumps(doc, indent=2).encode()


def _is_there(path: Path) -> bool:
    return os.path.lexists(path)


# Writes ``doc`` as Haskap's note in the project's folder ``mine``. Returns: It, or without one the note there.
def _note(mine: Path, doc: dict | None = None) -> dict:
    if doc is None:
        return _read(mine, NOTE) or {}
    _write(mine, NOTE, doc)
    return doc
