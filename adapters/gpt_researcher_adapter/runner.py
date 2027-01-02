# adapters/gpt_researcher_adapter/runner.py
# Purpose: How Haskap starts GPT Researcher (unmodified: its own command line, cli.py, run
#   from the pinned upstream folder on its pinned installation) and reads how it ended.
#   Everything is set through its documented options and configuration variables: a
#   research report from the web through Haskap's search service when the run has a search
#   grant (its search provider the retriever plugin "haskap": every search counted and
#   recorded by Haskap, with no search limit; --report_source web, or hybrid with
#   documents given too), else from local documents only (--report_source local, DOC_PATH,
#   the retriever plugin that searches nothing), its passages ranked by keyword as its own
#   default does without a Typesafe key (CONTEXT_FILTER=keyword), or by embeddings with a
#   "context: embeddings" task line (its OpenAI-compatible embeddings, text-embedding-3-small,
#   at Haskap's proxy's embeddings route: OpenAI's on an OpenAI API key, else Haskap's own
#   embedding model; harness.runtime.embeddings), by TypeSafe's Jev on the person's account
#   ("context: jev"), or not at all ("context: none"), its three model
#   roles (FAST_LLM, SMART_LLM, STRATEGIC_LLM) the run's model at Haskap's proxy with the run's
#   grant token, or a model a "fast:", "smart:" or "strategic:" task line names for a role, any
#   model the run's own connection serves (role_models, checked at launch), its PDF and Word copies of the
#   report (its md2pdf with WeasyPrint, and htmldocx, as its command line makes them), and every
#   telemetry, tracing and model-map download off. Settings on the task's first lines
#   (settings_of): ``arxiv: on`` adds its arXiv retriever (export.arxiv.org and arxiv.org,
#   through its one way out, network.hosts), ``images: on`` its inline pictures (Gemini's image
#   models through Haskap's Gemini route on the run's grant, network.gemini, paid by the Gemini
#   API key), ``pdf: off`` and ``docx: off`` leave out a copy. Every document type its loader
#   reads is read (langdetect, unstructured's, is built from source at install time).
#   MCP servers the person or the plan gives it (the "mcp" input, or an ```mcp block of the
#   task; mcp_servers) are given to its GPTResearcher by its shim (shim/haskap_gptr_main.py:
#   its command line takes no MCP settings), its MCP retriever on: a local server is started
#   by its MCP client inside its jail, its command checked first by Haskap's safety check from
#   the shim (risky_commands: environment-shim); a remote one is reached through its one way out, which
#   allows exactly the hosts the servers name (LaunchPlan.hosts, port 443, recorded with the
#   run).
#   Every other setting its configuration has (gpt_researcher/config/variables/default.py) is a
#   line too: by a plain name (CONFIG: "language: french", "words: 3000", "citations: MLA",
#   "depth: 3"...) or its own ("setting: SIMILARITY_THRESHOLD=0.5"; config_of), but those Haskap
#   sets. "url:" lines have it read those pages (its source_urls, through its own scraper and the
#   one way out, to those hosts alone), with "also-search: on" the web beside them; "search-with:"
#   has it search with an engine on the person's own account (ENGINES: GPT Researcher's own
#   retriever for it, the key kept outside the jail), "haskap" among them for Haskap's search too,
#   the pages they find read through Haskap's fetch when the run may search.
#   Its quick answer (the "quick" entry point) is the same research through its documented Python
#   API instead (shim/haskap_gptr_quick.py): one round of queries on the web, then a short answer
#   with numbered citations instead of a report (its write_report's custom_prompt). It takes only
#   the question; it needs web search.
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from adapters._shared import grant_env, model_env, offline, search_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
SHARED = HERE.parent / "_shared" / "injail"
# The document types its loader reads (gpt_researcher/document/document.py): PDF, text and
# HTML, and through unstructured (with langdetect, built from source at install time:
# source-builds.txt) Markdown, Word, PowerPoint, CSV, Excel and EPUB.
DOCUMENT_TYPES = frozenset({"pdf", "txt", "html", "htm", "md", "doc", "docx", "pptx", "csv",
                            "xls", "xlsx", "epub"})
# Its settings on the task's first lines, "name: value", and their defaults: its arXiv
# retriever and its inline pictures off (as upstream), its PDF and Word copies on (as its
# command line makes them).
SETTINGS = {"arxiv": False, "images": False, "pdf": True, "docx": True,
            "pubmed": False, "semantic-scholar": False, "openalex": False,
            "report": "research_report", "tone": "objective", "domains": "",
            "context": "keyword", "fast": "", "smart": "", "strategic": "",
            "also-search": False, "search-with": (), "url": (), "config": {}}
_SETTING = re.compile(r"^\s*(arxiv|images|pdf|docx|pubmed|semantic-scholar|openalex|"
                      r"also-search)\s*:\s*"
                      r"(on|off|yes|no|true|false|google|modelslab)\s*$", re.IGNORECASE)
# Its three model roles (gpt_researcher's FAST_LLM, SMART_LLM, STRATEGIC_LLM): a task may name a
# model for each, any model the run's own connection serves (checked at launch); unset, each
# stays the run's model, as before.
_VALUE = re.compile(r"^\s*(report|tone|domains|context|fast|smart|strategic)\s*:\s*(\S.*?)\s*$",
                    re.IGNORECASE)
# Its configuration by plain names, and the names of it that are not a line's to set: what Haskap
# sets for the run (its models and embeddings at the proxy, its retrievers, its folders).
CONFIG = {"language": "LANGUAGE", "words": "TOTAL_WORDS", "citations": "REPORT_FORMAT",
          "rounds": "MAX_ITERATIONS", "results": "MAX_SEARCH_RESULTS_PER_QUERY",
          "subtopics": "MAX_SUBTOPICS", "curate": "CURATE_SOURCES", "effort": "REASONING_EFFORT",
          "temperature": "TEMPERATURE", "breadth": "DEEP_RESEARCH_BREADTH",
          "depth": "DEEP_RESEARCH_DEPTH", "role": "AGENT_ROLE", "mcp": "MCP_STRATEGY"}
CONFIG_SET = ("RETRIEVER", "EMBEDDING", "EMBEDDING_KWARGS", "CONTEXT_FILTER", "FAST_LLM",
              "SMART_LLM", "STRATEGIC_LLM", "REPORT_SOURCE", "DOC_PATH", "MEMORY_BACKEND",
              "MCP_SERVERS", "MCP_ALLOWED_ROOT_PATHS", "SCRAPER", "IMAGE_GENERATION_ENABLED",
              "IMAGE_GENERATION_PROVIDER")
_CONFIG = re.compile(rf"^\s*({'|'.join(CONFIG)})\s*:\s*(\S.*?)\s*$", re.IGNORECASE)
_OWN = re.compile(r"^\s*setting\s*:\s*([A-Za-z_]+)\s*=\s*(\S.*?)\s*$", re.IGNORECASE)
_MANY = re.compile(r"^\s*(url|search-with)\s*:\s*(\S.*?)\s*$", re.IGNORECASE)
# The search engines it has a retriever for that take a key ("search-with:"): each one's own name
# for it, the account that holds the key, the key's variable, and the host it asks.
ENGINES = {"tavily": ("tavily", "TAVILY_API_KEY", "api.tavily.com"),
           "brave": ("brave-search", "BRAVE_API_KEY", "api.search.brave.com"),
           "serpapi": ("serpapi", "SERPAPI_API_KEY", "serpapi.com"),
           "serper": ("serper", "SERPER_API_KEY", "google.serper.dev"),
           "searchapi": ("searchapi", "SEARCHAPI_API_KEY", "www.searchapi.io"),
           "bocha": ("bocha", "BOCHA_API_KEY", "api.bochaai.com"),
           "groundroute": ("groundroute", "GROUNDROUTE_API_KEY", "api.groundroute.ai"),
           "crw": ("fastcrw", "CRW_API_KEY", "fastcrw.com"),
           "xquik": ("xquik", "XQUIK_API_KEY", "xquik.com"),
           "getxapi": ("getxapi", "GETXAPI_API_KEY", "api.getxapi.com")}
# How it ranks its passages (its CONTEXT_FILTER); jev is TypeSafe's Jev on the person's account
# (gpt_researcher/context/jev_filter.py), its key kept outside the jail as an engine's is.
CONTEXTS = ("keyword", "embeddings", "none", "jev")
JEV = ("jcode-typesafe", "TYPESAFE_API_KEY", "api.typesafe.ai")
# Its embeddings for "context: embeddings": its own OpenAI-compatible client ("custom", which
# sends the texts, not token ids) at Haskap's proxy, its default model.
EMBEDDING = "custom:text-embedding-3-small"
# Its report types and tones (its cli.py's choices), and the keyless academic retrievers a
# task may turn on with their hosts (gpt_researcher/retrievers/).
REPORTS = ("research_report", "detailed_report", "resource_report", "outline_report",
           "custom_report", "subtopic_report", "deep")
TONES = ("objective", "formal", "analytical", "persuasive", "informative", "explanatory",
         "descriptive", "critical", "comparative", "speculative", "reflective", "narrative",
         "humorous", "optimistic", "pessimistic", "simple", "casual")
# The two of them its command line does not list (gpt_researcher/utils/enum.py has them): its shim
# gives them (HASKAP_GPTR_GIVE).
UNLISTED_TONES = ("simple", "casual")
ACADEMIC = {"pubmed": ("pubmed_central", ("eutils.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov")),
            "semantic-scholar": ("semantic_scholar", ("api.semanticscholar.org",)),
            "openalex": ("openalex", ("api.openalex.org",))}
# Its picture providers (gpt_researcher/skills/image_generator.py): "google" (Gemini's image
# models, through Haskap's Gemini route) or "modelslab" (ModelsLab's, on the person's own
# account, its key read from a file of the run's scratch by the shim).
IMAGE_PROVIDERS = ("google", "modelslab")
# The file of the run's scratch its shim reads the person's account keys from (never its
# environment), mode 0600, gone with the scratch when the run ends.
ACCOUNTS_FILE = "haskap-accounts.json"
# The hosts its arXiv retriever reaches: arXiv's API, and the papers it then reads.
ARXIV_HOSTS = ("export.arxiv.org", "arxiv.org")


# Returns: (the question, its settings) from the task's text: its first lines "arxiv: on",
#   "images: on" (or "images: modelslab"), "pdf: off" or "docx: off", in any order, are its
#   settings: each True or False, but "images", which is False or its picture provider.
def settings_of(text: str) -> tuple[str, dict]:
    lines = text.strip().splitlines()
    out: dict = dict(SETTINGS)
    out["config"], more = {}, {"url": [], "search-with": []}
    while lines and any(p.match(lines[0]) for p in (_SETTING, _VALUE, _CONFIG, _OWN, _MANY)):
        if _CONFIG.match(lines[0]) or _OWN.match(lines[0]):
            out["config"].update(config_of(lines[0]))
            lines = lines[1:]
            continue
        if _MANY.match(lines[0]):
            key, value = _MANY.match(lines[0]).groups()
            more[key.lower()] += [v for v in re.split(r"[,\s]+", value) if v]
            lines = lines[1:]
            continue
        if _VALUE.match(lines[0]):
            key, value = _VALUE.match(lines[0]).groups()
            key = key.lower()
            if key == "report" and value.lower() not in REPORTS:
                raise ValueError(f"its report types are {', '.join(REPORTS)}")
            if key == "tone" and value.lower() not in TONES:
                raise ValueError(f"its tones are {', '.join(TONES)}")
            if key == "context" and value.lower() not in CONTEXTS:
                raise ValueError(f"context: is {', '.join(CONTEXTS)}")
            # Model ids and domains keep their case; the fixed-choice settings are lowercased.
            out[key] = value if key in ("domains", "fast", "smart", "strategic") else value.lower()
            lines = lines[1:]
            continue
        key, value = (g.lower() for g in _SETTING.match(lines[0]).groups())
        on = value in ("on", "yes", "true", *IMAGE_PROVIDERS)
        if key == "images":
            out[key] = (value if value in IMAGE_PROVIDERS else "google") if on else False
        else:
            out[key] = on
        lines = lines[1:]
    if bad := [u for u in more["url"] if not _page_host(u)]:
        raise ValueError(f"a url: line takes the https:// address of a page, not {bad[0]!r}")
    out["url"] = tuple(dict.fromkeys(more["url"]))
    out["search-with"] = engines_of(more["search-with"])
    return "\n".join(lines).strip(), out


# Returns: The search engines ``said`` ("search-with:" lines' words) names, in order, each once.
# Errors: ValueError for one it has no retriever for here.
def engines_of(said: list[str]) -> tuple[str, ...]:
    engines = tuple(dict.fromkeys(e.lower() for e in said))
    if bad := [e for e in engines if e != "haskap" and e not in ENGINES]:
        raise ValueError(f"search-with: takes haskap, {', '.join(ENGINES)}, not {bad[0]!r}")
    return engines


# Returns: The host of page address ``url``, "" for one that is not an https:// page of a public
#   name on 443.
def _page_host(url: str) -> str:
    from urllib.parse import urlsplit

    from harness.entries.manifest import _HOST, MODEL_HOSTS

    try:
        u = urlsplit(url)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        return ""
    ok = u.scheme == "https" and port in (None, 443) and "@" not in u.netloc \
        and _HOST.match(host) and host not in MODEL_HOSTS
    return host if ok else ""


# Returns: Every setting of GPT Researcher's configuration with its default, from its own source.
def config_defaults() -> dict:
    import ast

    file = (HERE.parents[1] / "catalog_upstream" / "gpt-researcher" / "gpt_researcher" / "config"
            / "variables" / "default.py")
    for node in ast.parse(file.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.AnnAssign) and getattr(node.target, "id", "") == "DEFAULT_CONFIG":
            return ast.literal_eval(node.value)
    return {}


# Returns: {setting: its value as its environment takes it} of one line of the task that names a
#   setting of its configuration, plainly (CONFIG) or by its own name ("setting: NAME=value").
# Errors: ValueError for a setting it has not, one Haskap sets, or a value of another kind.
def config_of(line: str) -> dict[str, str]:
    plain, own = _CONFIG.match(line), _OWN.match(line)
    said, value = (plain or own).groups()
    name = CONFIG[said.lower()] if plain else said.upper()
    known = config_defaults()
    if name not in known:
        raise ValueError(f"GPT Researcher has no setting {name}: it has "
                         + ", ".join(k for k in known if k not in CONFIG_SET))
    if name in CONFIG_SET:
        raise ValueError(f"{name} is one of the settings Haskap sets for the run")
    default = known[name]
    if isinstance(default, bool):
        if value.lower() not in ("on", "off", "yes", "no", "true", "false"):
            raise ValueError(f"{said}: is on or off")
        return {name: "true" if value.lower() in ("on", "yes", "true") else "false"}
    try:
        if isinstance(default, (int, float)):
            type(default)(value)
        elif isinstance(default, (dict, list)) and type(json.loads(value)) is not type(default):
            raise ValueError
    except ValueError:
        kind = {int: "a whole number", float: "a number", dict: "a JSON object",
                list: "a JSON list"}[type(default)]
        raise ValueError(f"{said}: is {kind}, not {value!r}") from None
    return {name: value}


# Returns: The accounts a run on ``task`` needs connected, each with what for: ModelsLab for
#   "images: modelslab", TypeSafe for "context: jev", and each search engine's a "search-with:"
#   line names. A plan waits for it before Start (harness.ui.plan_runs.task_accounts_missing), as
#   prepare refuses without it.
def accounts_needed(task: str) -> list[tuple[str, str]]:
    # (Its multi-agent mode's own lines are not settings_of's.)
    _question, settings = settings_of("\n".join(
        ln for ln in task.splitlines() if not (_TEAM.match(ln) or _REVIEW.match(ln))))
    return [*([("modelslab", "its report's ModelsLab pictures")]
              if settings["images"] == "modelslab" else []),
            *([(JEV[0], "picking its passages with Jev")] if settings["context"] == "jev" else []),
            *((ENGINES[e][0], "its searches") for e in settings["search-with"] if e != "haskap")]


# Returns: The wire protocol of the provider ``model`` is on (harness.providers).
def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Its quick answer's entry point, and how it is set (gpt_researcher/config/variables/default.py,
# gpt_researcher/context/select.py): one query beside the question itself, and the passages that
# fit it best, so it stays quick and fits a small model's context.
QUICK = "quick"
# Its own web app (the app entry point: main.py's server) and its port.
APP = "app"
APP_PORT = 8000
# Its multi-agent mode (multi_agents/: LangGraph), and its own lines of the task.
MULTI = "multi-agent"
_TEAM = re.compile(r"^\s*(sections|revisions|guidelines?|formats)\s*:\s*(.+?)\s*$", re.IGNORECASE)
_REVIEW = re.compile(r"^\s*review\s*:\s*(on|off|yes|no)\s*$", re.IGNORECASE)
QUICK_SETTINGS = {"MAX_ITERATIONS": "1", "MAX_SEARCH_RESULTS_PER_QUERY": "5",
                  "KEYWORD_MAX_RESULTS": "12", "HASKAP_GPTR_ONCE": "1"}
# The notes its retriever plugin keeps of the searches it made, in its scratch.
SEARCH_NOTES = "haskap-searches.jsonl"
# The MCP servers it was given, as its shim reads them, in its scratch.
MCP_FILE = "haskap-mcp.json"
MAX_SERVERS = 16
# An ```mcp fenced block of the task: its MCP servers, given in the task's own words.
_FENCE = re.compile(r"```mcp[ \t]*\n(.*?)\n```", re.DOTALL)
_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
# What a local server's environment may never set: where programs and libraries are found.
_ENV_REFUSED = ("PATH", "PYTHONPATH", "PYTHONHOME", "NODE_OPTIONS", "HOME", "TMPDIR")


# Returns: (the question without its ```mcp block, the MCP servers it is given, each in GPT
#   Researcher's own config format: {"name", and "command", "args", "env" for a local server
#   started in its jail, or "connection_url" (https or wss, on port 443), "connection_type",
#   "connection_headers", "connection_token" for a remote one}), from the run's "mcp" input
#   (a JSON file) or an ```mcp block of the task: a list of such servers, or {"mcpServers":
#   {name: {"command", "args", "env"} | {"url", "headers"}}} as other MCP clients write them.
# Errors: ValueError naming what is wrong (given twice, not JSON, a server neither local nor
#   remote, a remote one not on https or wss port 443, a host that is not a plain name).
def mcp_servers(ctx, question: str) -> tuple[str, list[dict]]:
    raw = None
    given = ctx.inputs.get("mcp")
    if given is not None:
        raw = Path(given).read_text(encoding="utf-8")
    found = _FENCE.search(question)
    if found:
        if raw is not None:
            raise ValueError("its MCP servers are given twice (the mcp input and the task)")
        raw = found.group(1)
        question = (question[:found.start()] + question[found.end():]).strip()
    if raw is None or not raw.strip():
        return question, []
    try:
        doc = json.loads(raw)
    except ValueError as exc:
        raise ValueError(f"its MCP servers are not JSON ({exc})") from None
    if isinstance(doc, dict):
        named = doc.get("mcpServers", doc.get("servers"))
        if not isinstance(named, dict):
            raise ValueError(  # noqa: TRY004 - a refusal of the task, as every other
                "its MCP servers are a list, or {\"mcpServers\": {name: ...}}")
        doc = [{**({"connection_url": v.get("url")} if isinstance(v, dict) and v.get("url")
                   else {}),
                **({"connection_headers": v.get("headers")}
                   if isinstance(v, dict) and v.get("headers") else {}),
                **{k: v[k] for k in ("command", "args", "env") if isinstance(v, dict) and k in v},
                "name": str(k)} for k, v in named.items()]
    if not isinstance(doc, list) or not all(isinstance(s, dict) for s in doc):
        raise ValueError("its MCP servers are a list of servers")
    if len(doc) > MAX_SERVERS:
        raise ValueError(f"it takes at most {MAX_SERVERS} MCP servers")
    out = [_server(s, i) for i, s in enumerate(doc)]
    names = [s["name"] for s in out]
    if len(set(names)) != len(names):
        raise ValueError("its MCP servers' names must differ")
    return question, out


# Returns: MCP server ``s`` (the ``i``-th) checked, with only the fields GPT Researcher reads.
# Errors: ValueError naming what is wrong with it.
def _server(s: dict, i: int) -> dict:
    from urllib.parse import urlsplit

    name = str(s.get("name") or f"mcp_server_{i + 1}")
    if not _NAME.match(name):
        raise ValueError(f"MCP server name {name!r} is not a plain name")
    url, command = s.get("connection_url"), s.get("command")
    if bool(url) == bool(command):
        raise ValueError(f"MCP server {name}: give either its command (a server started in the "
                         "sandbox) or its connection_url (a remote server), not both or neither")
    if command:
        args = s.get("args") or []
        if isinstance(args, str):
            args = args.split()
        env = s.get("env") or {}
        if not isinstance(command, str) or "\0" in command or not isinstance(args, list) \
                or not all(isinstance(a, str) for a in args) or not isinstance(env, dict):
            raise ValueError(f"MCP server {name}: its command, args and env are text")
        bad = [k for k in env if not isinstance(k, str) or not _ENV_NAME.match(k)
               or k in _ENV_REFUSED or k.startswith(("LD_", "HASKAP_"))
               or not isinstance(env[k], str)]
        if bad:
            raise ValueError(f"MCP server {name}: its env may not set {sorted(map(str, bad))}")
        return {"name": name, "command": command, "args": list(args), "env": dict(env)}
    parts = urlsplit(str(url))
    host = (parts.hostname or "").lower()
    if parts.scheme.lower() not in ("https", "wss") or (parts.port not in (None, 443)):
        raise ValueError(f"MCP server {name}: a remote server is reached on https or wss, port "
                         f"443 only, not {url}")
    from harness.entries.manifest import _HOST, MODEL_HOSTS

    if not _HOST.match(host) or host in MODEL_HOSTS:
        raise ValueError(f"MCP server {name}: {host or url!r} is not a host it may reach")
    out = {"name": name, "connection_url": str(url)}
    ctype = s.get("connection_type")
    if ctype:
        if ctype not in ("streamable_http", "http", "websocket", "sse"):
            raise ValueError(f"MCP server {name}: connection_type {ctype!r} is not one it reads")
        out["connection_type"] = ctype
    headers = s.get("connection_headers")
    if headers:
        if not isinstance(headers, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                    for k, v in headers.items()):
            raise ValueError(f"MCP server {name}: its headers are names and text")
        out["connection_headers"] = dict(headers)
    if s.get("connection_token"):
        out["connection_token"] = str(s["connection_token"])
    return out


# Returns: The host names of the remote servers among ``servers``, in order, each once.
def remote_hosts(servers: list[dict]) -> tuple[str, ...]:
    from urllib.parse import urlsplit

    return tuple(dict.fromkeys((urlsplit(s["connection_url"]).hostname or "").lower()
                               for s in servers if s.get("connection_url")))


# Returns: The folder of documents to research: the ``documents`` input, else the
#   workspace; None when ``optional`` (the run can search the web) and neither holds a
#   document it reads.
# Errors: ValueError when it is not a folder or holds no document GPT Researcher reads.
def documents_dir(ctx, optional: bool = False) -> Path | None:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        if optional and given is None:
            return None
        raise ValueError(f"its documents must be a folder: {folder}")
    if not documents_in(folder):
        if optional:
            return None
        raise ValueError(f"{folder} holds no document it can read ("
                         + ", ".join(sorted(DOCUMENT_TYPES)) + ")")
    return folder


# Returns: The links its searches returned, as its retriever plugin noted them.
def searched_urls(ctx) -> list[str]:
    import json

    out: list[str] = []
    try:
        lines = (ctx.scratch / SEARCH_NOTES).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for ln in lines:
        try:
            row = json.loads(ln)
        except ValueError:
            continue
        out += [u for u in row.get("results") or [] if isinstance(u, str) and u not in out]
    return out


# Returns: The run's quick answer document from its outputs ({} when it cannot be read).
def quick_document(outputs) -> dict:
    got = next((o for o in outputs if o.name == "sources"), None)
    try:
        doc = json.loads(got.path.read_text(encoding="utf-8")) if got else {}
    except (OSError, ValueError):
        doc = {}
    return doc if isinstance(doc, dict) else {}


# Returns: The numbers ``text`` cites ([1], [2][3], [1, 2]).
def cited_numbers(text: str) -> set[int]:
    out: set[int] = set()
    for m in re.finditer(r"\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\]", text or ""):
        out |= {int(x) for x in m.group(1).split(",")}
    return out


# Returns: The names of the documents under ``folder`` it reads, sorted.
def documents_in(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*")
                  if p.is_file() and p.suffix.lower().lstrip(".") in DOCUMENT_TYPES)


# Returns: (its LLM setting "provider:model", extra environment) for ``ctx``: its OpenAI
#   client at the proxy, or its Anthropic client (langchain-anthropic, whose base URL is
#   ANTHROPIC_API_URL) for a provider that speaks Messages (re-hosting answers Chat
#   Completions on every plan).
def _llm(ctx) -> tuple[str, dict[str, str]]:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    if not rehosted and _protocol(ctx.model) == "anthropic_messages":
        return (f"anthropic:{bare}", {"ANTHROPIC_API_KEY": ctx.proxy_token,
                                      "ANTHROPIC_API_URL": model_env.base_url(ctx)})
    return f"openai:{bare}", model_env.for_manifest(ctx)


# The provider prefix its model roles name a model with (anthropic: for a connection that speaks
# Messages, else openai:), the same one ``_llm`` picks for the run's model.
def _role_provider(ctx) -> str:
    rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
    return "anthropic" if (not rehosted and _protocol(ctx.model) == "anthropic_messages") \
        else "openai"


# Returns: (the FAST_LLM/SMART_LLM/STRATEGIC_LLM overrides for the models ``settings`` names for
#   its roles, the run's role models for its grant). A role the task leaves unset is not here, so
#   it keeps the run's model (its default in _env). Each named model is sent to the proxy by its
#   own name and stood for itself in the grant's role models (harness.runtime.proxy.Grant.role_
#   models), which run.py checks the run's connection serves; the proxy forwards a request naming
#   it to that model, the run's spending limit and request bound still holding. A role set to the
#   run's own model needs no entry: it is already the run's model.
def role_models(ctx, settings: dict) -> tuple[dict[str, str], dict[str, str]]:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    provider = _role_provider(ctx)
    env: dict[str, str] = {}
    roles: dict[str, str] = {}
    for role, var in (("fast", "FAST_LLM"), ("smart", "SMART_LLM"),
                      ("strategic", "STRATEGIC_LLM")):
        model = (settings.get(role) or "").strip()
        if not model:
            continue
        env[var] = f"{provider}:{model}"
        if model != bare:
            roles[model] = model
    return env, roles


# Returns: The environment every run of it has: its folders, its retriever plugin and source, its
#   three models at the proxy with the run's grant token, Haskap's search when the run has it, and
#   every telemetry, tracing and download off.
# Returns: Its passage ranking's settings for ``context`` (CONTEXTS): its CONTEXT_FILTER, and
#   for embeddings its embedding client at Haskap's proxy with the grant token.
def context_env(ctx, context: str) -> dict[str, str]:
    if context != "embeddings":
        return {"CONTEXT_FILTER": context}
    return {"CONTEXT_FILTER": "embeddings", "EMBEDDING": EMBEDDING,
            "OPENAI_BASE_URL": model_env.base_url(ctx), "OPENAI_API_KEY": ctx.proxy_token}


# Returns: Its environment's interpreter (venv/bin/python, on Windows venv\Scripts\python.exe).
def _python(ctx) -> Path:
    from harness.entries import install

    return install.venv_python(ctx.install_dir / "venv")


# The folder of its installation that holds its PDF copy's libraries on Windows (manifest
# install.extra: MSYS2's Pango, HarfBuzz, Fontconfig and GObject and the DLLs they import, with
# Fontconfig's configuration in its fonts folder).
MSYS2 = "msys2"


# Returns: What has WeasyPrint load its libraries from ``install_dir``'s MSYS2 folder
#   (WEASYPRINT_DLL_DIRECTORIES, which it gives Windows' loader) and Fontconfig read its
#   configuration there (FONTCONFIG_PATH: Windows' own fonts, its cache in the jail's own), on
#   Windows (``windows``: this computer is) where that folder is installed; {} elsewhere, where
#   WeasyPrint finds the system's own libraries.
def weasyprint_env(install_dir: Path, windows: bool = sys.platform == "win32") -> dict[str, str]:
    libs = Path(install_dir) / MSYS2
    if not windows or not libs.is_dir():
        return {}
    return {"WEASYPRINT_DLL_DIRECTORIES": str(libs), "FONTCONFIG_PATH": str(libs / "fonts")}


def _env(ctx) -> dict[str, str]:
    llm, client_env = _llm(ctx)
    cache = ctx.scratch / "cache"
    return {
        "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
        "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(cache),
        # Its retriever plugin (shim/) first, then its own source, then the language model its
        # document reader needs (manifest.yaml install.data).
        "PYTHONPATH": os.pathsep.join([str(HERE / "shim"), str(ctx.entry.source_dir),
                                       str(ctx.install_dir / "language")]),
        **search_env.for_run(ctx),
        **({"HASKAP_SEARCH_NOTES": str(ctx.scratch / SEARCH_NOTES)} if ctx.search_token else {}),
        "FAST_LLM": llm, "SMART_LLM": llm, "STRATEGIC_LLM": llm,
        # No telemetry, tracing or downloads (LangSmith, unstructured's analytics,
        # Hugging Face, NLTK data, LiteLLM's model map).
        "LANGSMITH_TRACING": "false", "LANGCHAIN_TRACING_V2": "false",
        "SCARF_NO_ANALYTICS": "true", "DO_NOT_TRACK": "true",
        "ANONYMIZED_TELEMETRY": "false", "HF_HUB_OFFLINE": "1",
        "HF_HUB_DISABLE_TELEMETRY": "1", "TRANSFORMERS_OFFLINE": "1",
        "NLTK_DATA": str(cache / "nltk_data"), "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        # tiktoken's encodings from LiteLLM's wheel, never downloaded.
        **offline.tiktoken_env(ctx.install_dir),
        # Its PDF copy's libraries on Windows (md2pdf's WeasyPrint).
        **weasyprint_env(ctx.install_dir),
        **client_env,
    }


# Returns: ``host`` with "www." before it, or without it when it has it.
def _other_name(host: str) -> str:
    return host.removeprefix("www.") if host.startswith("www.") else f"www.{host}"


# Returns: The settings that send its clients through its one way out, but to this computer.
def _out_way(ctx) -> dict[str, str]:
    way = f"http://127.0.0.1:{ctx.proxy_port}"
    return {"HTTPS_PROXY": way, "https_proxy": way,
            "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost"}


# Returns: Its retrievers for the web with the engines ``asked`` ("search-with:"): Haskap's search
#   when the run may search and it is asked for or nothing else is, and the person's own engines.
def _retrievers(ctx, asked: tuple[str, ...]) -> list[str]:
    own = any(e != "haskap" for e in asked)
    return [*(["haskap"] if ctx.search_token and (not own or "haskap" in asked) else []),
            *(["haskap_with"] if own else [])]


class _Runner:
    # Should its shim not have removed it.
    key_files = (ACCOUNTS_FILE,)

    # Returns: The launch of cli.py for the task's question: over the web through Haskap's
    #   search service when the run has a search grant (with its documents too when given),
    #   else over its documents.
    # Errors: ValueError without a task, or with neither web search nor documents to read.
    def prepare(self, ctx):
        if ctx.entry_point.id == APP:
            return self._app(ctx)
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("GPT Researcher needs a question (the task)")
        if ctx.entry_point.id == QUICK:
            return self._quick(ctx, Path(task).read_text(encoding="utf-8").strip())
        if ctx.entry_point.id == MULTI:
            return self._multi(ctx, Path(task).read_text(encoding="utf-8"))
        question, settings = settings_of(Path(task).read_text(encoding="utf-8"))
        if not question:
            raise ValueError("the question is empty")
        engines, engine_env = self._engines(ctx, settings["search-with"])
        jev = settings["context"] == "jev"
        if jev:
            engine_env.update(self._key(ctx, JEV, "picking its passages with Jev"))
        pages = settings["url"]
        search = _retrievers(ctx, settings["search-with"])
        web = bool(search or pages)
        try:
            docs = documents_dir(ctx, optional=web)
        except ValueError as exc:
            if ctx.search_refusal:
                raise ValueError(f"{exc}; and it has no web search here: "
                                 f"{ctx.search_refusal}") from None
            raise
        source = ctx.entry.source_dir
        python = _python(ctx)
        report_source = ("hybrid" if docs is not None else "web") if web else "local"
        # The MCP servers it is given (the mcp input, or an ```mcp block of the task), checked;
        # its command line takes none, so its shim gives them to GPTResearcher.
        question, servers = mcp_servers(ctx, question)
        mcp_file = None
        if servers:
            mcp_file = ctx.scratch / MCP_FILE
            mcp_file.parent.mkdir(parents=True, exist_ok=True)
            mcp_file.write_text(json.dumps(servers, indent=1), encoding="utf-8")
        hosts = tuple(dict.fromkeys((
            *remote_hosts(servers), *(ENGINES[e][2] for e in engines),
            *((JEV[2],) if jev else ()),
            # (The pages it is given, and each one's host with or without www., where a page of
            # its bare name often is.)
            *(h for u in pages for h in (_page_host(u), _other_name(_page_host(u)))))))
        # Its arXiv retriever's hosts are its manifest's own (network.hosts): through its one
        # way out, like a remote MCP server's.
        academic = [k for k in ACADEMIC if settings[k]]
        out_way = bool(hosts) or settings["arxiv"] or settings["images"] == "modelslab" \
            or bool(academic)
        accounts_file = None
        if settings["images"] == "modelslab":
            # ModelsLab's pictures on the person's own account: its key in a file of the run's
            # scratch the shim reads (never in its environment).
            from harness.entries import accounts

            key = accounts.env_for(ctx.entry.manifest).get("MODELSLAB_API_KEY", "")
            if not key:
                raise ValueError("its ModelsLab pictures need your ModelsLab account: connect it "
                                 "on GPT Researcher's page (Setup)")
            accounts_file = ctx.scratch / ACCOUNTS_FILE
            accounts_file.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(accounts_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"MODELSLAB_API_KEY": key}, fh)
        argv = (str(python), str(HERE / "shim" / "haskap_gptr_main.py"), str(source / "cli.py"),
                question,
                "--report_type", settings["report"], "--report_source", report_source,
                "--tone", ("objective" if settings["tone"] in UNLISTED_TONES
                           else settings["tone"]),
                *(("--query_domains", settings["domains"]) if settings["domains"] else ()),
                *(() if settings["pdf"] else ("--no-pdf",)),
                *(() if settings["docx"] else ("--no-docx",)))
        retrievers = [*(search or ["haskap_none"]), *(["arxiv"] if settings["arxiv"] else []),
                      *(ACADEMIC[k][0] for k in academic)]
        # What its command line has no option for, which its shim gives its GPTResearcher.
        # (reached: the hosts its scraper may read, whose names only the way out can look up.)
        reached = [*(h for u in pages for h in (_page_host(u), _other_name(_page_host(u)))),
                   *(ARXIV_HOSTS if settings["arxiv"] else ()),
                   *(h for k in academic for h in ACADEMIC[k][1])]
        given = {"report_source": report_source, "tone": settings["tone"], "reached": reached,
                 **({"source_urls": list(pages), "complement_source_urls": settings["also-search"]}
                    if pages else {})}
        env = {
            **_env(ctx),
            # What it researches and how (gpt_researcher/config/variables/default.py).
            "REPORT_SOURCE": report_source, "RETRIEVER": ",".join(retrievers),
            **({"DOC_PATH": str(docs)} if docs is not None else {}),
            # Its MCP retriever, on the servers it was given (its documented default strategy,
            # "fast": one round of tool calls on the question), else off.
            **context_env(ctx, settings["context"]),
            **settings["config"], **engine_env,
            "HASKAP_GPTR_GIVE": json.dumps(given),
            "MCP_STRATEGY": (settings["config"].get("MCP_STRATEGY", "fast") if servers
                             else "disabled"),
            **({"HASKAP_GPTR_MCP": str(mcp_file), "HASKAP_SHARED": str(SHARED)}
               if mcp_file is not None else {}),
            # Its remote MCP servers and its arXiv retriever through its one way out (the
            # hosts it was given and arXiv's, port 443); its model and Haskap's services on
            # loopback, never through it.
            **(_out_way(ctx) if out_way else {}),
            # Its inline pictures (gpt_researcher/skills/image_generator.py, its "google"
            # provider: Gemini's image models through google-genai, whose address is stood in
            # for in its jail and sent to Haskap's Gemini route; the key is the run's grant
            # token, the proxy adds the real one).
            # Or its "modelslab" provider: ModelsLab's API and the pictures it serves, through
            # its one way out (network.hosts), on the person's ModelsLab account.
            "IMAGE_GENERATION_ENABLED": "true" if settings["images"] else "false",
            **({"IMAGE_GENERATION_PROVIDER": "google", "GEMINI_API_KEY": ctx.proxy_token}
               if settings["images"] == "google" else {}),
            **({"IMAGE_GENERATION_PROVIDER": "modelslab",
                "HASKAP_GPTR_ACCOUNTS": str(accounts_file)} if accounts_file else {}),
        }
        # A different model for each role (fast/smart/strategic), all on the run's connection.
        role_env, roles = role_models(ctx, settings)
        env.update(role_env)
        from harness.entries import install

        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, source, HERE / "shim", ctx.workspace,
              *((interpreter,) if interpreter else ()),
              # Haskap's safety check client, for its shim to ask before a local MCP server.
              *((SHARED,) if mcp_file is not None else ())]
        if docs is not None and docs != ctx.workspace:
            ro.append(docs)
        # With Haskap's grant guard in its process: no program it starts holds, or can read,
        # the grant token (it runs no command or code of its model's).
        return grant_env.guard_python(LaunchPlan(
            argv=argv, env=env, chdir=ctx.outputs_dir, ro=tuple(ro),
            rw=(ctx.outputs_dir, ctx.scratch), hosts=hosts, role_models=roles,
            # (An engine's key stays outside the jail, put in each request to it on the way out.)
            keys_outside="full" if engines or jev else ""))

    # Returns: (the engines of ``asked`` (a "search-with:" line's) it searches with on the person's
    #   accounts, what its environment is given for them).
    # Errors: ValueError for one whose account is not connected.
    def _engines(self, ctx, asked: tuple[str, ...]) -> tuple[list[str], dict[str, str]]:
        engines = [e for e in asked if e != "haskap"]
        if not engines:
            return [], {}
        env: dict[str, str] = {}
        for e in engines:
            env.update(self._key(ctx, ENGINES[e], f"searching with {e}"))
        return engines, {**env, "HASKAP_GPTR_WITH": ",".join(engines),
                         "HASKAP_SEARCH_NOTES": str(ctx.scratch / SEARCH_NOTES)}

    # Returns: {its variable: the key} of the account ``of`` (id, variable, host) that ``why`` needs.
    # Errors: ValueError when it is not connected.
    def _key(self, ctx, of: tuple[str, str, str], why: str) -> dict[str, str]:
        from harness.entries import accounts

        key = accounts.env_for(ctx.entry.manifest).get(of[1])
        if not key:
            raise ValueError(f"{why} needs your {accounts.ACCOUNTS[of[0]].name} account: connect "
                             "it on GPT Researcher's page (Setup)")
        return {of[1]: key}

    # Returns: The launch of its own web app (main.py's FastAPI server, backend.server.app, with
    #   its frontend) on APP_PORT, opened by the person from the run's page (Haskap's preview):
    #   its researches on the run's model at the proxy, its retriever Haskap's search when the
    #   run may search, the person's Library documents as its my-docs folder (its local
    #   reports), what it writes (outputs/, logs/) in a working folder of the run's.
    def _app(self, ctx):
        import shutil

        from harness.entries import install

        work = ctx.scratch / "app"
        docs = work / "my-docs"
        docs.mkdir(parents=True, exist_ok=True)
        lib = (ctx.inputs or {}).get("library")
        if lib is not None:
            src = Path(lib)
            for p in ([src] if src.is_file() else sorted(src.rglob("*"))):
                if p.is_file() and not p.is_symlink():
                    shutil.copyfile(p, docs / p.name)
        env = {**_env(ctx), "DOC_PATH": str(docs),
               "RETRIEVER": "haskap" if ctx.search_token else "haskap_none",
               "CONTEXT_FILTER": "keyword", "MCP_STRATEGY": "disabled",
               "PYTHONPATH": os.pathsep.join([str(HERE / "shim"), str(ctx.entry.source_dir),
                                              str(ctx.entry.source_dir / "backend"),
                                              str(ctx.install_dir / "language")])}
        python = _python(ctx)
        interpreter = install.interpreter_root(ctx.install_dir)
        return grant_env.guard_python(LaunchPlan(
            argv=(str(python), str(HERE / "shim" / "haskap_gptr_main.py"), "uvicorn",
                  "backend.server.app:app", "--host", "127.0.0.1", "--port", str(APP_PORT)),
            env=env, chdir=work,
            ro=(ctx.install_dir, ctx.entry.source_dir, HERE / "shim", ctx.workspace,
                *((interpreter,) if interpreter else ())),
            rw=(ctx.outputs_dir, ctx.scratch)))

    # Returns: The launch of its multi-agent mode (shim/haskap_gptr_multi.py) on the task's
    #   question: its own task.json with the question and the task's "sections: N",
    #   "revisions: N", "guidelines: ..." (follow-guidelines on with any), "formats:
    #   markdown,pdf,docx" in its place, "review: on" (the person is asked about its plan) and
    #   "tone:", with its configuration's lines (config_of); its retriever Haskap's search, or a
    #   "search-with:" line's engines; written into the outputs folder.
    # Errors: ValueError for an empty question, a value that is not one, or no web search.
    def _multi(self, ctx, text: str):
        import json
        import re

        from harness.entries import install

        task: dict = {"include_human_feedback": False, "verbose": False}
        words, guidelines, config, chosen = [], [], {}, []
        for line in text.splitlines():
            if not any(w.strip() for w in words) and (_CONFIG.match(line) or _OWN.match(line)):
                config.update(config_of(line))
                continue
            if (m := _MANY.match(line)) and m.group(1).lower() == "search-with":
                chosen += [v for v in re.split(r"[,\s]+", m.group(2)) if v]
                continue
            if m := _REVIEW.match(line):
                task["include_human_feedback"] = m.group(1).lower() in ("on", "yes")
                continue
            m = _VALUE.match(line)
            if m and m.group(1).lower() == "tone" and m.group(2).lower() in TONES:
                task["haskap_tone"] = m.group(2).capitalize()
                continue
            m = _TEAM.match(line)
            if not m:
                words.append(line)
                continue
            key, value = m.group(1).lower(), m.group(2)
            if key in ("sections", "revisions"):
                if not value.isdigit() or not 1 <= int(value) <= 10:
                    raise ValueError(f"{key}: is a whole number from 1 to 10")
                task["max_sections" if key == "sections" else "max_plan_revisions"] = int(value)
            elif key.startswith("guideline"):
                guidelines.append(value)
            else:
                asked = {f.strip().lower() for f in value.split(",") if f.strip()}
                if asked - {"markdown", "pdf", "docx"}:
                    raise ValueError("formats: are markdown, pdf and docx")
                task["publish_formats"] = {f: f in asked for f in ("markdown", "pdf", "docx")}
        task["query"] = "\n".join(words).strip()
        if not task["query"]:
            raise ValueError("the question is empty")
        task["guidelines"], task["follow_guidelines"] = guidelines, bool(guidelines)
        engines, engine_env = self._engines(ctx, engines_of(chosen))
        search = _retrievers(ctx, engines_of(chosen))
        if not search:
            raise ValueError("its multi-agent research is on the web, and this run has no web "
                             "search" + (f": {ctx.search_refusal}" if ctx.search_refusal else ""))
        given = ctx.scratch / "multi-task.json"
        given.parent.mkdir(parents=True, exist_ok=True)
        given.write_text(json.dumps(task), encoding="utf-8")
        env = {**_env(ctx), "REPORT_SOURCE": "web", "RETRIEVER": ",".join(search),
               "CONTEXT_FILTER": "keyword", **config, **engine_env, "MCP_STRATEGY": "disabled",
               **(_out_way(ctx) if engines else {})}
        python = _python(ctx)
        interpreter = install.interpreter_root(ctx.install_dir)
        return grant_env.guard_python(LaunchPlan(
            argv=(str(python), str(HERE / "shim" / "haskap_gptr_multi.py"),
                  str(ctx.entry.source_dir), str(given), str(ctx.outputs_dir)),
            env=env, chdir=ctx.outputs_dir,
            ro=(ctx.install_dir, ctx.entry.source_dir, HERE / "shim", ctx.workspace,
                *((interpreter,) if interpreter else ())),
            rw=(ctx.outputs_dir, ctx.scratch), hosts=tuple(ENGINES[e][2] for e in engines),
            keys_outside="full" if engines else ""))

    # Returns: The launch of its quick answer (shim/haskap_gptr_quick.py) on ``question``.
    # Errors: ValueError without a question or without web search.
    def _quick(self, ctx, question: str):
        from harness.entries import install

        if not question:
            raise ValueError("the question is empty")
        if not ctx.search_token:
            raise ValueError("a quick answer comes from the web, and this run has no web search"
                             + (f": {ctx.search_refusal}" if ctx.search_refusal else ""))
        qfile = ctx.scratch / "question.txt"
        qfile.parent.mkdir(parents=True, exist_ok=True)
        qfile.write_text(question + "\n", encoding="utf-8")
        env = {**_env(ctx), **QUICK_SETTINGS, "REPORT_SOURCE": "web", "RETRIEVER": "haskap",
               "CONTEXT_FILTER": "keyword", "MCP_STRATEGY": "disabled", "CURATE_SOURCES": "false",
               "IMAGE_GENERATION_ENABLED": "false",
               "HASKAP_QUICK_QUESTION": str(qfile), "HASKAP_QUICK_OUT": str(ctx.outputs_dir)}
        python = _python(ctx)
        interpreter = install.interpreter_root(ctx.install_dir)
        # GPT Researcher keeps its log beside where it runs (logs/), which is its scratch.
        return grant_env.guard_python(LaunchPlan(
            argv=(str(python), str(HERE / "shim" / "haskap_gptr_quick.py")), env=env,
            chdir=ctx.scratch,
            ro=(ctx.install_dir, ctx.entry.source_dir, HERE / "shim", ctx.workspace,
                *((interpreter,) if interpreter else ())),
            rw=(ctx.outputs_dir, ctx.scratch)))

    # Returns: How a quick answer ended: completed when it cites its sources (each a link its
    #   searches returned, each number one of them) or says nothing reliable was found; failed
    #   when it cites nothing, or a source no search returned.
    def _quick_outcome(self, ctx, outputs):
        doc = quick_document(outputs)
        answer = str(doc.get("answer") or "").strip()
        sources = [s for s in doc.get("sources") or [] if isinstance(s, dict)]
        found = searched_urls(ctx)
        if doc.get("nothing_found") is True and answer and not sources:
            return Outcome(status="completed", outputs=outputs,
                           detail="GPT Researcher found nothing reliable, and said so.")
        numbers = cited_numbers(answer)
        why = [f"answer: a source no search returned: {s.get('url')}" for s in sources
               if s.get("url") not in found][:3]
        why += [f"answer: it cites [{n}], which is not one of its sources"
                for n in sorted(numbers) if n < 1 or n > len(sources)][:3]
        if not answer or not sources or not numbers:
            why = ["answer: it cites no source"]
        if why:
            return Outcome(status="failed", outputs=outputs, problems=tuple(why),
                           detail="GPT Researcher's quick answer cites no source it had."
                           if why == ["answer: it cites no source"] else
                           "GPT Researcher's quick answer cites what its searches did not return.")
        extra = len(doc.get("unverified") or [])
        return Outcome(status="completed", outputs=outputs,
                       detail=f"GPT Researcher answered, citing {len(sources)} of the "
                              f"{len(found)} links its searches returned"
                              + (f"; {extra} it named that no search returned left out"
                                 if extra else "")
                              + ("; its answer was cut off" if doc.get("cut_off") else "") + ".")

    # Returns: Completed when it exited cleanly with its report, and the report cites at
    #   least one of the documents it was given or of the links its searches returned (a
    #   report from them names them).
    def interpret(self, ctx, returncode, outputs, problems):
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"GPT Researcher exited with status {returncode}.")
        if ctx.entry_point.id == MULTI:
            if returncode == 0 and not problems and (ctx.outputs_dir / "report.md").is_file():
                return Outcome(status="completed", outputs=outputs,
                               detail="GPT Researcher's agents wrote their report.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"GPT Researcher's multi-agent research exited with status "
                                  f"{returncode}.")
        if ctx.entry_point.id == APP:
            if not problems and returncode in (0, -15, 143):
                return Outcome(status="completed", outputs=outputs,
                               detail="GPT Researcher's web app was closed.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"GPT Researcher's web app exited with status {returncode}.")
        if ctx.entry_point.id == QUICK:
            return self._quick_outcome(ctx, outputs)
        report = next((o for o in outputs if o.name == "report"), None)
        text = report.path.read_text(encoding="utf-8", errors="replace") if report else ""
        try:
            docs = documents_dir(ctx, optional=bool(ctx.search_token))
            names = documents_in(docs) if docs is not None else []
        except ValueError:
            names = []
        found = searched_urls(ctx)
        # Its arXiv retriever's papers count as its sources too.
        found += sorted({u for u in re.findall(r"https?://(?:export\.)?arxiv\.org/[^\s)\]]+",
                                               text) if u not in found})
        cited = [n for n in names if n in text]
        # (And the pages it was given to read.)
        try:
            found += [u for u in settings_of(Path(ctx.inputs["task"]).read_text(
                encoding="utf-8"))[1]["url"] if u not in found]
        except (KeyError, OSError, ValueError):
            pass
        links = [u for u in found if u.rstrip("/") in text]
        if not cited and not links:
            what = ("the documents it was given or the links its searches returned" if found
                    else "the documents it was given")
            return Outcome(status="failed", outputs=outputs,
                           problems=(f"report: it cites none of {what}",),
                           detail="GPT Researcher wrote a report that cites no source it had.")
        web_words = f"{len(links)} of the {len(found)} links its searches returned"
        said = ", ".join(cited + ([web_words] if links else []))
        return Outcome(status="completed", outputs=outputs,
                       detail=f"GPT Researcher wrote its report, citing {said}.")


RUNNER = _Runner()
