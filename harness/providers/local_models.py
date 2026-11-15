# harness/providers/local_models.py
# Purpose: The Local model connection: an OpenAI-compatible model server the person runs on
#   this computer or their network (llama.cpp's server, Ollama, vLLM), set up in Settings
#   with its address and the names of the models it serves, and a key only when the server
#   was started with one (kept in the key store like every key, LOCAL_MODEL_API_KEY). Saves
#   and reads that setup, checks the server by reading its model list, and says each local
#   model's family.
# Used by: harness.providers (the "local" adapter), harness.providers.accounts (whether the
#   connection is set up), harness.runtime.proxy (where its requests go), harness.review
#   .families (a local model's family), harness.ui.server (Settings, Model providers),
#   tests/providers/test_local_models.py.
#
# Every request to it goes through Haskap's model proxy like any connection's: on a grant,
# counted against the run's request, token and context limits, recorded in the run's
# proxy.jsonl with its model and family, priced at $0 (the server bills nobody). The address
# is the person's own server: Haskap sends it nothing else, follows no redirect from it, and
# sends a key only when one is saved.
#
# A local model's family is the family of the weights it runs (who trained them), read from
# its name: a local gpt-oss is OpenAI's, a local GLM is Z.ai's, a Qwen is Alibaba's. The
# family rule exists so a reviewer is never from the builder's family; serving a model on
# your own computer does not make it another family, so "local" is never one. A name Haskap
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
# llama.cpp, Ollama and vLLM), the model names it serves, and whether a key is saved for it.
@dataclass(frozen=True)
class Setup:
    address: str
    models: tuple[str, ...]

    def view(self) -> dict:
        return {"address": self.address, "models": list(self.models)}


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


# Returns: The saved setup, or None when the connection is not set up (or what is saved
#   cannot be read). In a sandbox, what it was handed (ENV).
def load() -> Setup | None:
    try:
        if _sandboxed():
            doc = json.loads(os.environ.get(ENV) or "{}")
        else:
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


# Removes the setup (the connection is then not set up). Its key, if any, is deleted by
#   the key store's own Disconnect.
def clear() -> None:
    from harness.paths import guard_write

    p = _path()
    guard_write(p)
    p.unlink(missing_ok=True)


# Returns: The JSON a sandboxed process is handed (ENV), "" when not set up.
def handoff() -> str:
    s = load()
    return json.dumps(s.view(), sort_keys=True) if s is not None else ""


# Returns: The server's address requests go to ("" when not set up).
def base_url() -> str:
    s = load()
    return s.address if s is not None else ""


# Returns: The model names Settings saved (() when not set up).
def models() -> tuple[str, ...]:
    s = load()
    return s.models if s is not None else ()


# Returns: The model references of the connection ("local/<name>" each).
def refs() -> list[str]:
    return [f"{ADAPTER}/{m}" for m in models()]


# Returns: The family of local model ``name`` (the weights' trainer: "openai", "alibaba",
#   "meta", ...), or the unknown family when its name says none.
def family(name: str) -> str:
    from harness.review.families import UNKNOWN_FAMILY

    text = str(name or "").strip().lower()
    if text.startswith(ADAPTER + "/"):
        text = text[len(ADAPTER) + 1:]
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
