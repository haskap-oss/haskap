# harness/providers/local_models.py
# Purpose: The Local model connection, two ways: "Haskap runs it for you" (a pinned runtime and
#   model Haskap installed and starts itself when a request needs it: harness.local_llm), or
#   "Your own server": an OpenAI-compatible model server the person runs on this computer or
#   their network (llama.cpp's server, Ollama, vLLM), set up in Settings with its address and
#   the names of the models it serves, and a key only when the server was started with one
#   (kept in the key store like every key, LOCAL_MODEL_API_KEY). Saves and reads that setup,
#   checks the server by reading its model list, and says each local model's family.
# Used by: harness.providers (the "local" adapter), harness.providers.accounts (whether the
#   connection is set up), harness.runtime.proxy (where its requests go), harness.review
#   .families (a local model's family), harness.ui.server (Settings, Models),
#   tests/providers/test_local_models.py.
#
# Every request to it goes through Haskap's model proxy like any connection's: on a grant,
# counted against the run's request, token and context limits, recorded in the run's
# proxy.jsonl with its model and family, priced at $0 (the server bills nobody). The address
# is the person's own server: Haskap sends it nothing else, follows no redirect from it, and
# sends a key only when one is saved.
#
# The way is the person's choice (harness.local_llm.settings: "own" unless they opted in to
# local models and chose Haskap's). Haskap's way: the connection is set up once a downloaded
# model is picked; it serves that one model, under its served name; its address is the server
# Haskap starts on demand (prepare() starts it before the proxy sends a request; base_url() is
# then its address), and nothing is saved here.
#
# A local model's family is the family of the weights it runs (who trained them): for a model
# Haskap pins, the family its pin names; otherwise read from its name: a local gpt-oss is
# OpenAI's, a local GLM is Z.ai's, a Qwen is Alibaba's. The family rule exists so a reviewer
# is never from the builder's family; serving a model on your own computer does not make it
# another family, so "local" is never one. A name Haskap
# cannot read has the unknown family, and separation is never assumed for it (fail closed:
# its results are marked not reviewed unless a model of a known other family reviews them).

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

ADAPTER = "local"
KEY_ENV = "LOCAL_MODEL_API_KEY"
FILE = "local_models.json"
# What a sandboxed process is handed instead of reading the file (the settings folder is
# hidden from every sandbox): the same JSON, no key in it.
ENV = "HASKAP_LOCAL_MODEL"
MAX_MODELS = 32
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}$")
CHECK_TIMEOUT = 10.0

# The families of open-weights models, by the leading letters of a model name's first word
# (its organisation's, when the name has one: "Qwen/Qwen3-Coder" is read by "qwen").
_FAMILIES = {
    "gpt-oss": "openai", "openai": "openai",
    "glm": "zai", "zai": "zai", "zhipuai": "zai", "chatglm": "zai",
    "kimi": "moonshot", "moonshot": "moonshot", "moonshotai": "moonshot",
    "qwen": "alibaba", "qwq": "alibaba",
    "llama": "meta", "codellama": "meta", "meta": "meta",
    "mistral": "mistral", "mixtral": "mistral", "devstral": "mistral", "codestral": "mistral",
    "magistral": "mistral", "ministral": "mistral", "mistralai": "mistral",
    "gemma": "google", "codegemma": "google", "google": "google",
    "deepseek": "deepseek", "phi": "microsoft", "microsoft": "microsoft",
    "granite": "ibm", "ibm": "ibm", "olmo": "ai2", "allenai": "ai2",
    "command": "cohere", "cohere": "cohere", "nemotron": "nvidia", "nvidia": "nvidia",
}


class LocalModelError(ValueError):
    pass


# The connection's setup: the server's address (its OpenAI-compatible root, ending /v1 for
# llama.cpp, Ollama and vLLM), the model names it serves, and, for a model Haskap runs, that
# model's id ("managed"; the address is then "": the server is started on demand).
@dataclass(frozen=True)
class Setup:
    address: str
    models: tuple[str, ...]
    managed: str = ""

    def view(self) -> dict:
        out = {"address": self.address, "models": list(self.models)}
        if self.managed:
            out["managed"] = self.managed
        return out


# Returns: ``address`` as Haskap keeps it: an http or https URL with a host, no user name or
#   password, no query or fragment, no trailing "/".
# Errors: LocalModelError naming what is wrong.
def clean_address(address: str) -> str:
    raw = str(address or "").strip()
    try:
        u = urlsplit(raw)
        u.port  # noqa: B018 - a port that is not a number is refused here
    except ValueError as exc:
        raise LocalModelError(f"the server's address is not a URL: {exc}") from None
    if u.scheme not in ("http", "https") or not u.hostname:
        raise LocalModelError("the server's address is an http:// or https:// URL with a "
                              "host, such as http://127.0.0.1:8080/v1")
    if u.username or u.password:
        raise LocalModelError("the server's address may not hold a user name or password; "
                              "save the server's key as its key instead")
    if u.query or u.fragment:
        raise LocalModelError("the server's address has no query or fragment")
    return urlunsplit((u.scheme, u.netloc, u.path.rstrip("/"), "", ""))


# Returns: The model names, each once, in their order.
# Errors: LocalModelError for none, too many, or a name that is not a model name.
def clean_models(models) -> tuple[str, ...]:
    names = [str(m).strip() for m in (models or ()) if str(m).strip()]
    if not names:
        raise LocalModelError("name at least one model the server serves")
    if len(names) > MAX_MODELS:
        raise LocalModelError(f"name at most {MAX_MODELS} models")
    bad = [n for n in names if not _MODEL.match(n)]
    if bad:
        raise LocalModelError(f"not a model name: {bad[0]!r}")
    return tuple(dict.fromkeys(names))


def _path() -> Path:
    from harness.paths import config_dir

    return config_dir() / FILE


def _sandboxed() -> bool:
    from harness.runtime.sandbox import MARKER

    return bool(os.environ.get(MARKER))


# Returns: The setup of a model Haskap runs: its picked model when the person chose Haskap's
#   way and a downloaded model is picked, else None.
def managed() -> Setup | None:
    from harness.local_llm import server, settings

    if settings.way() != "haskap":
        return None
    _r, m = server.picked()
    return Setup("", (m.served,), managed=m.id) if m is not None else None


# Returns: Whether the connection works Haskap's way (a model Haskap runs), whether or not one is
#   picked yet.
def haskap_way() -> bool:
    if _sandboxed():
        try:
            return bool(json.loads(os.environ.get(ENV) or "{}").get("managed"))
        except (ValueError, AttributeError):
            return False
    from harness.local_llm import settings

    return settings.way() == "haskap"


# Returns: The setup, or None when the connection is not set up (or what is saved cannot be
#   read): Haskap's way, the picked model (managed()); else the saved server. In a sandbox,
#   what it was handed (ENV).
def load() -> Setup | None:
    try:
        if _sandboxed():
            doc = json.loads(os.environ.get(ENV) or "{}")
            if doc.get("managed"):
                return Setup("", clean_models(doc.get("models")), managed=str(doc["managed"]))
        else:
            if haskap_way():
                return managed()
            doc = json.loads(_path().read_text(encoding="utf-8"))
        return Setup(clean_address(doc.get("address")), clean_models(doc.get("models")))
    except (OSError, ValueError, AttributeError, TypeError):
        return None


# Saves the setup (address and models), 0600 in the settings folder.
# Returns: The Setup as saved.
# Errors: LocalModelError for an address or models that are not sound; OSError.
def save(address: str, models) -> Setup:
    from harness.runtime.provider_keys import _write_private

    setup = Setup(clean_address(address), clean_models(models))
    _write_private(_path(), setup.view())
    return setup


# Removes the setup (the connection is then not set up): the saved server, and Haskap's way
#   (its server stops; what was downloaded stays until the person removes it in Settings). Its
#   key, if any, is deleted by the key store's own Disconnect.
def clear() -> None:
    from harness.paths import guard_write

    p = _path()
    guard_write(p)
    p.unlink(missing_ok=True)
    clear_params()
    from harness.local_llm import server, settings

    if settings.way() == "haskap":
        server.stop()
        settings.save(way=None)


# Returns: The JSON a sandboxed process is handed (ENV), "" when not set up.
def handoff() -> str:
    s = load()
    return json.dumps(s.view(), sort_keys=True) if s is not None else ""


# Returns: The server's address requests go to ("" when not set up): for a model Haskap runs,
#   its server's address while it runs (prepare() starts it), marked used.
def base_url() -> str:
    s = load()
    if s is not None and s.managed:
        from harness.local_llm import server

        base = server.running_base()
        if base:
            server.touch()
        return base
    return s.address if s is not None else ""


# Makes the connection ready for a request: for a model Haskap runs, starts its server when it
# does not run (waiting until it is ready); for the person's own server, nothing.
# Returns: "" when a request can be sent, else why not, in plain words.
def prepare() -> str:
    s = load()
    if s is None:
        return "the local model is not set up (Settings, Models, Local model)"
    if not s.managed:
        return ""
    if _sandboxed():
        return "a sandboxed process does not start the local model"
    from harness.local_llm import server

    try:
        server.ensure()
    except server.ServerError as exc:
        return str(exc)
    return ""


# Returns: The model names Settings saved (() when not set up).
def models() -> tuple[str, ...]:
    s = load()
    return s.models if s is not None else ()


# Returns: The model references of the connection ("local/<name>" each).
def refs() -> list[str]:
    return [f"{ADAPTER}/{m}" for m in models()]


# Returns: The family of local model ``name`` (the weights' trainer: "openai", "alibaba",
#   "meta", ...): a pinned model's family (harness.local_llm.catalogue), else read from its
#   name, else the unknown family when its name says none.
def family(name: str) -> str:
    from harness.local_llm import catalogue
    from harness.review.families import UNKNOWN_FAMILY

    raw = str(name or "").strip()
    if raw.startswith(ADAPTER + "/"):
        raw = raw[len(ADAPTER) + 1:]
    pinned = catalogue.by_served(raw)
    if pinned is not None:
        # A model Haskap pins: the family its pin names (who trained its weights).
        return pinned.family
    text = raw.lower()
    for part in [p for p in re.split(r"[/]", text) if p]:
        words = re.split(r"[^a-z0-9]+", part)
        joined = "-".join(w for w in words if w)
        for n in (2, 1):
            head = "-".join(joined.split("-")[:n])
            if head in _FAMILIES:
                return _FAMILIES[head]
            letters = re.match(r"[a-z]+", head)
            if n == 1 and letters and letters.group(0) in _FAMILIES:
                return _FAMILIES[letters.group(0)]
    return UNKNOWN_FAMILY


# Asks the server which models it serves (GET <address>/models, the OpenAI-compatible list
# llama.cpp, Ollama and vLLM each serve), with the saved key when there is one. Sends nothing
# else, follows no redirect.
# Returns: {"ok": bool, "served": [model ids], "missing": [saved names it does not list],
#   "reason": why not ok}.
def check(address: str | None = None, names=None, key: str | None = None,
          timeout: float = CHECK_TIMEOUT) -> dict:
    from harness.runtime import egress_guard

    try:
        base = clean_address(address if address is not None else base_url())
    except LocalModelError as exc:
        return {"ok": False, "served": [], "missing": [], "reason": str(exc)}
    if key is None:
        from harness.runtime import provider_keys

        key, _ = provider_keys.effective_key(ADAPTER)
    req = urllib.request.Request(base + "/models", method="GET")
    from harness.providers import wire

    req.add_header("User-Agent", wire.user_agent())
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    try:
        with egress_guard.urlopen(req, timeout=timeout, redirects=False) as r:
            doc = json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as exc:
        why = ("the server asks for a key: save the key it was started with"
               if exc.code in (401, 403) else f"the server answered HTTP {exc.code}")
        return {"ok": False, "served": [], "missing": [], "reason": why}
    except (urllib.error.URLError, OSError, ValueError) as exc:
        reason = getattr(exc, "reason", exc)
        return {"ok": False, "served": [], "missing": [],
                "reason": f"the server at {base} could not be reached: {reason}"}
    rows = doc.get("data") if isinstance(doc, dict) else None
    served = sorted({str(r.get("id")) for r in rows or () if isinstance(r, dict) and r.get("id")})
    wanted = list(clean_models(names)) if names else list(models())
    missing = [n for n in wanted if n not in served]
    return {"ok": not missing, "served": served, "missing": missing,
            "reason": (f"the server does not list {', '.join(missing)}" if missing else "")}


# Returns: The context window, in tokens, model ``name`` is served with (0 when it cannot be
#   told): for a model Haskap runs, the context it starts its server with (the catalogue's
#   ``context``, harness.local_llm.catalogue); for the person's own server, what it reports,
#   asked with the saved key and following no redirect: the model's row in its list (GET
#   <address>/models): vLLM's ``max_model_len``, llama.cpp's server's ``meta.n_ctx`` (the
#   context it runs with, not ``n_ctx_train``); else llama.cpp's ``n_ctx`` (GET <root>/props).
#   Ollama reports none (it cuts a longer prompt to its own context): 0.
def context(name: str, timeout: float = CHECK_TIMEOUT) -> int:
    s = load()
    if s is None:
        return 0
    if s.managed:
        from harness.local_llm import catalogue

        m = next((m for r in catalogue.runtimes() for m in r.models
                  if m.id == s.managed and m.served == name), None)
        return int(m.context) if m is not None else 0
    if not s.address:
        return 0
    from harness.providers import wire
    from harness.runtime import egress_guard, provider_keys

    key, _ = provider_keys.effective_key(ADAPTER)

    def get(url: str):
        req = urllib.request.Request(url, method="GET")
        req.add_header("User-Agent", wire.user_agent())
        if key:
            req.add_header("Authorization", f"Bearer {key}")
        try:
            with egress_guard.urlopen(req, timeout=timeout, redirects=False) as r:
                return json.loads(r.read() or b"{}")
        except (urllib.error.URLError, OSError, ValueError):
            return None

    listed = get(s.address + "/models")
    for row in (listed.get("data") or ()) if isinstance(listed, dict) else ():
        if not isinstance(row, dict) or row.get("id") != name:
            continue
        for n in (row.get("max_model_len"), (row.get("meta") or {}).get("n_ctx")):
            if isinstance(n, int) and n > 0:
                return n
    props = get(s.address.removesuffix("/v1") + "/props")
    n = ((props.get("default_generation_settings") or {}).get("n_ctx")
         if isinstance(props, dict) else None)
    return n if isinstance(n, int) and n > 0 else 0


# vLLM's reasoning parsers whose thinking is marked by a start and an end token, so that the
# pinned vLLM honours a request's thinking_token_budget (vllm/config/reasoning.py: reasoning is
# on only when the parser's tokens are found): the pinned catalogue's Qwen models' parser.
VLLM_BUDGET_PARSERS = frozenset({"qwen3"})
# llama.cpp's server lists its models as owned by "llamacpp" (GET <address>/models).
_LLAMA_CPP_OWNER = "llamacpp"
_BUDGET_SEEN: dict[str, tuple[float, str]] = {}
_BUDGET_FOR = 300.0


# Returns: The request field the local server reads as a cap on a model's thinking, in tokens
#   ("" when it reads none, or which server it is cannot be told): llama.cpp's server's
#   thinking_budget_tokens (a model Haskap runs on it, or the person's own server whose model
#   list says llama.cpp); vLLM's thinking_token_budget for a model Haskap runs with a parser of
#   VLLM_BUDGET_PARSERS. Ollama reads none. The person's server's answer is kept for
#   _BUDGET_FOR seconds.
def thinking_budget_field() -> str:
    import time

    s = load()
    if s is None:
        return ""
    if s.managed:
        from harness.local_llm import server

        r, m = server.picked()
        if r is None or m is None:
            return ""
        if r.id == "llama_cpp":
            return "thinking_budget_tokens"
        if r.id == "vllm" and m.reasoning_parser in VLLM_BUDGET_PARSERS:
            return "thinking_token_budget"
        return ""
    if not s.address:
        return ""
    seen = _BUDGET_SEEN.get(s.address)
    if seen is not None and time.monotonic() - seen[0] < _BUDGET_FOR:
        return seen[1]
    from harness.providers import wire
    from harness.runtime import egress_guard, provider_keys

    key, _ = provider_keys.effective_key(ADAPTER)
    req = urllib.request.Request(s.address + "/models", method="GET")
    req.add_header("User-Agent", wire.user_agent())
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    field = ""
    try:
        with egress_guard.urlopen(req, timeout=3.0, redirects=False) as r:
            doc = json.loads(r.read() or b"{}")
        rows = doc.get("data") if isinstance(doc, dict) else None
        if any(isinstance(x, dict) and x.get("owned_by") == _LLAMA_CPP_OWNER for x in rows or ()):
            field = "thinking_budget_tokens"
    except (urllib.error.URLError, OSError, ValueError):
        pass
    _BUDGET_SEEN[s.address] = (time.monotonic(), field)
    return field


_WINDOW_SEEN: dict[tuple, tuple[float, int]] = {}


# Returns: The smallest context window of the connection's models (context; 0 when none can be
#   told), kept for _BUDGET_FOR seconds.
def window() -> int:
    import time

    s = load()
    if s is None:
        return 0
    key = (s.address, s.managed, s.models)
    seen = _WINDOW_SEEN.get(key)
    if seen is None or time.monotonic() - seen[0] >= _BUDGET_FOR:
        known = [n for n in (context(m, timeout=3.0) for m in s.models) if n]
        seen = _WINDOW_SEEN[key] = (time.monotonic(), min(known, default=0))
    return seen[1]


# ------------------------------------------------------------------ per-model generation settings
#
# Advanced generation settings a person tunes per local model, applied only on the Local model
# connection's OpenAI-compatible chat path (harness.runtime.proxy) and only for the fields they
# set: a field left on "Auto" is UNSET and nothing is injected (exactly today's behaviour, save
# for the existing thinking guard). A set field OVERRIDES what the calling agent put in that
# field, mapped to the wire name the runtime reads. Kept per served model name (``managed()``'s
# served name, or each name on the person's own server) in a file of its own, so the managed way
# (which saves nothing in local_models.json) and the own-server way tune models the same way, and
# editing the address or the model list does not touch the tuning. Nothing here is secret.
PARAMS_FILE = "local_model_params.json"
# What a sandboxed process would read instead of the file; the proxy that shapes requests runs on
# the host, so this is unused there, but kept for symmetry with ENV above.
PARAMS_ENV = "HASKAP_LOCAL_MODEL_PARAMS"

# The sampling fields, each with the OpenAI-chat wire name the runtimes read, its kind and sound
# range, and one plain line on what it does (shown in Settings). ``thinking`` is special (Auto / a
# token budget / Off) and handled on its own below, not here.
#   id: (wire name, kind "float"|"int", low, high, effect)
PARAM_FIELDS: dict[str, tuple] = {
    "temperature": ("temperature", "float", 0.0, 2.0,
                    "Higher is more random, lower is steadier; 0 is almost always the same answer."),
    "top_p": ("top_p", "float", 0.0, 1.0,
              "Keeps only the most likely words whose chance adds up to this; lower is narrower."),
    "top_k": ("top_k", "int", 0, 100000,
              "Keeps only this many of the most likely next words (0 turns the limit off)."),
    "min_p": ("min_p", "float", 0.0, 1.0,
              "Drops words less likely than this share of the top word; higher is stricter."),
    "max_output_tokens": ("max_tokens", "int", 1, 1000000,
                           "The most tokens the model may write in one answer (your limits still apply)."),
}
# What each thinking choice does, said under it for the one chosen (harness.runtime.proxy:
# _thinking_capped for Auto, the runtime's budget field or enable_thinking for the others).
THINKING_SAYS = {
    "auto": "Haskap caps thinking at half the answer's room, unless the agent sets its own limit.",
    "set": "The model thinks for at most this many tokens, whatever the agent asked for.",
    "off": "Thinking is turned off where the runtime allows it, so the model answers straight away.",
}
# The highest thinking budget (tokens) accepted; 0 is read as Off.
THINKING_MAX = 1000000


# Which sampling fields a runtime reads on its OpenAI-compatible chat endpoint (PARAM_FIELDS ids),
# by runtime kind. temperature/top_p/max_output_tokens are standard OpenAI fields every runtime
# takes; top_k and min_p are extensions llama.cpp's server and vLLM read but Ollama's OpenAI
# endpoint ignores (its num_ctx/top_k/min_p live on its native /api path, not here). ``server`` is
# a person's own server whose runtime Haskap cannot name from its model list: every field is
# offered, with a note, and only what it set is sent.
_PARAM_SUPPORT: dict[str, frozenset[str]] = {
    "llama_cpp": frozenset(PARAM_FIELDS),
    "vllm": frozenset(PARAM_FIELDS),
    "ollama": frozenset({"temperature", "top_p", "max_output_tokens"}),
    "server": frozenset(PARAM_FIELDS),
}
# Fields offered only with a caveat for an own server whose runtime is unnamed (sent if the server
# reads them; llama.cpp and vLLM do, Ollama's OpenAI endpoint ignores them).
_PARAM_UNSURE = frozenset({"top_k", "min_p"})
_RUNTIME_KIND_SEEN: dict[str, tuple[float, str]] = {}
# How a server's model list names its runtime (GET <address>/models, owned_by).
_OWNER_KIND = {"llamacpp": "llama_cpp", "vllm": "vllm", "library": "ollama"}


# Returns: The connection's runtime kind for the sampling matrix: a model Haskap runs reports its
#   runtime exactly ("llama_cpp", "ollama", "vllm"); a person's own server is classed from its
#   model list's ``owned_by`` when it names one, else "server" (unknown). "" when not set up. The
#   own-server answer is kept for _BUDGET_FOR seconds (one model-list read, like the budget field).
def runtime_kind() -> str:
    import time

    s = load()
    if s is None:
        return ""
    if s.managed:
        from harness.local_llm import server

        r, _m = server.picked()
        return r.id if r is not None else ""
    if not s.address:
        return ""
    seen = _RUNTIME_KIND_SEEN.get(s.address)
    if seen is not None and time.monotonic() - seen[0] < _BUDGET_FOR:
        return seen[1]
    from harness.providers import wire
    from harness.runtime import egress_guard, provider_keys

    key, _ = provider_keys.effective_key(ADAPTER)
    req = urllib.request.Request(s.address + "/models", method="GET")
    req.add_header("User-Agent", wire.user_agent())
    if key:
        req.add_header("Authorization", f"Bearer {key}")
    kind = "server"
    try:
        with egress_guard.urlopen(req, timeout=3.0, redirects=False) as r:
            doc = json.loads(r.read() or b"{}")
        rows = doc.get("data") if isinstance(doc, dict) else None
        owners = {str(x.get("owned_by")) for x in rows or () if isinstance(x, dict)}
        kind = next((_OWNER_KIND[o] for o in _OWNER_KIND if o in owners), "server")
    except (urllib.error.URLError, OSError, ValueError):
        pass
    _RUNTIME_KIND_SEEN[s.address] = (time.monotonic(), kind)
    return kind


# Returns: Whether the connection's runtime takes a thinking control the panel can set (a budget
#   or Off): llama.cpp and vLLM read ``enable_thinking`` and a budget field; Ollama's OpenAI
#   endpoint reads neither. Tied to thinking_budget_field() (the tested detector) so the panel
#   never offers a thinking control the request shaping would not send.
def thinking_supported() -> bool:
    return bool(thinking_budget_field())


# Validates one model's generation settings as the panel sends them (a mapping of PARAM_FIELDS ids
# to numbers, with ``thinking`` an int, 0, or "off"), dropping any left unset.
# Returns: The clean settings, each field in range, as they are stored (only fields that are set).
# Errors: LocalModelError naming the first field out of range or of the wrong kind.
def clean_params(values) -> dict:
    if not isinstance(values, dict):
        raise LocalModelError("the generation settings are not a set of fields")
    out: dict = {}
    for fid, (_wire, kind, low, high, _eff) in PARAM_FIELDS.items():
        if fid not in values or values[fid] in (None, "", "auto"):
            continue
        raw = values[fid]
        try:
            num = float(raw) if kind == "float" else int(raw)
        except (TypeError, ValueError):
            raise LocalModelError(f"{fid.replace('_', ' ')} must be a number") from None
        if isinstance(num, bool) or not (low <= num <= high):
            lo = low if kind == "float" else int(low)
            hi = high if kind == "float" else int(high)
            raise LocalModelError(f"{fid.replace('_', ' ')} must be between {lo} and {hi}")
        out[fid] = num
    t = values.get("thinking")
    if t not in (None, "", "auto"):
        if isinstance(t, str) and t.lower() == "off":
            out["thinking"] = "off"
        else:
            try:
                n = int(t)
            except (TypeError, ValueError):
                raise LocalModelError("thinking budget must be a number of tokens, or Off") from None
            if isinstance(t, bool) or not (0 <= n <= THINKING_MAX):
                raise LocalModelError(f"thinking budget must be between 0 and {THINKING_MAX} tokens")
            out["thinking"] = "off" if n == 0 else n
    return out


def _params_path() -> Path:
    from harness.paths import config_dir

    return config_dir() / PARAMS_FILE


# Returns: Every model's saved generation settings ({model name: clean settings}); {} when the
#   file is absent or cannot be read. Each model's settings are re-validated on read, so a value
#   that is no longer sound is dropped rather than sent.
def load_params() -> dict:
    try:
        doc = json.loads(_params_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(doc, dict):
        return {}
    out = {}
    for name, vals in doc.items():
        try:
            clean = clean_params(vals)
        except LocalModelError:
            continue
        if clean:
            out[str(name)] = clean
    return out


# Returns: The generation settings set for model ``name`` ({} when none, or a field left on Auto):
#   exactly the fields the person set, validated. The one place the proxy reads what to apply.
def params_for(name: str) -> dict:
    raw = str(name or "").strip()
    if raw.startswith(ADAPTER + "/"):
        raw = raw[len(ADAPTER) + 1:]
    return load_params().get(raw, {})


# Saves model ``name``'s generation settings (clean_params); an empty set removes the model's
#   entry. 0600 in the settings folder, beside the connection's setup.
# Returns: The settings as saved.
# Errors: LocalModelError for a field out of range; OSError.
def save_params(name: str, values) -> dict:
    from harness.runtime.provider_keys import _write_private

    raw = str(name or "").strip()
    if not raw or not _MODEL.match(raw):
        raise LocalModelError(f"not a model name: {name!r}")
    clean = clean_params(values)
    doc = load_params()
    if clean:
        doc[raw] = clean
    else:
        doc.pop(raw, None)
    _write_private(_params_path(), doc)
    return clean


# Removes every model's saved generation settings (the connection is disconnected).
def clear_params() -> None:
    from harness.paths import guard_write

    p = _params_path()
    guard_write(p)
    p.unlink(missing_ok=True)


# Returns: The panel's view of the connection's generation settings, for Settings → Models → Local
#   model: the runtime kind, each sampling field with its wire name, whether this runtime reads it
#   (and whether that is only a guess, for an own server whose runtime is unnamed), its range and
#   effect line, whether a thinking control can be set, and each model's saved settings. No request
#   is sent to the server here beyond the one cached model-list read runtime_kind() may make.
# Returns: (the served names of every model downloaded for the runtime Haskap runs, the served name
#   of the one it runs now), the running one first. Each downloaded model keeps its own generation
#   settings (load_params, keyed by served name), so every one is listed — not only the one in use —
#   and switching which one runs loses nothing. ([], "") when no runtime is picked.
def _haskap_models() -> tuple[list[str], str]:
    from harness.local_llm import catalogue, server

    r, picked = server.picked()
    if r is None:
        return [], ""
    served = [m.served for m in r.models if catalogue.model_installed(m)]
    running = picked.served if picked is not None else ""
    if running:
        if running in served:
            served.remove(running)
        served.insert(0, running)
    return served, running


def params_view() -> dict:
    s = load()
    if s is None:
        return {"ready": False, "fields": [], "models": [], "params": {}, "running": ""}
    kind = runtime_kind()
    supported = _PARAM_SUPPORT.get(kind, _PARAM_SUPPORT["server"])
    unsure = kind == "server"
    fields = []
    for fid, (wire_name, ftype, low, high, effect) in PARAM_FIELDS.items():
        on = fid in supported
        fields.append({
            "id": fid, "wire": wire_name, "type": ftype, "min": low, "max": high,
            "effect": effect, "supported": on,
            # True when the field is sent only if the (unnamed own) server happens to read it.
            "unsure": on and unsure and fid in _PARAM_UNSURE,
        })
    # Haskap's way: every downloaded model of the runtime, the running one marked. The person's own
    # server: the model names they saved, with no one of them marked (the server decides).
    models, running = (_haskap_models() if s.managed else (list(s.models), ""))
    return {
        "ready": True, "kind": kind, "fields": fields,
        "thinking": {"supported": thinking_supported(), "says": THINKING_SAYS,
                     "max": THINKING_MAX, "field": thinking_budget_field()},
        "models": models or list(s.models), "running": running, "params": load_params(),
    }
