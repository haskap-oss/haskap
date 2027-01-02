# adapters/paper_qa_adapter/runner.py
# Purpose: How Haskap starts PaperQA (unmodified, its pinned release on its pinned
#   installation, asked through its documented Python API by shim/haskap_pqa_ask.py) and
#   reads how it ended. Its models are the run's model through LiteLLM at Haskap's proxy
#   with the run's grant token, or a model a "summary:", "agent:" or "enrichment:" task line
#   names for that role, any model the run's own connection serves (role_models, checked at
#   launch); its embeddings are its preset's own (dense, hybrid or sparse;
#   an "embedding:" task line chooses another), the dense ones at Haskap's proxy's embeddings
#   route (harness.runtime.embeddings: OpenAI's own models on an OpenAI API key, any other
#   case Haskap's own embedding model on this computer); it looks up no paper metadata
#   online unless asked (details: on); LiteLLM's model
#   map download and every telemetry are off; tiktoken reads the encodings LiteLLM
#   ships in its wheel. With a search grant (manifest network.search: haskap), the ask
#   program first searches the web once for the question through Haskap's search service and
#   has Haskap open the pages it found (each counted against the run's search and fetch
#   limits), and adds them as text papers to a copy of its papers folder in its scratch, so
#   PaperQA answers from them and the given papers alike, with its own citations. Its PDFs
#   are read by the reader a "reader:" task line names (its own packages: pypdf, its
#   default; pypdf-enhanced; pymupdf; docling, its layer of the installation with Docling's
#   pinned models, fetched the first time; nemotron, Nvidia's nemotron-parse on NVIDIA's API
#   with the person's NVIDIA key, on another server its settings name, or on their own AWS
#   SageMaker endpoint with their AWS credentials, that host alone reached). Its local extra:
#   an "embedding: st-all-MiniLM-L6-v2" line embeds on the CPU with sentence-transformers (in
#   its PyTorch layer) and that pinned model, read offline from a Hugging Face cache of the
#   run's own. A "zotero:" line adds the papers of the person's Zotero library its options
#   find (paperqa.contrib.ZoteroDB, on their Zotero account; the PDFs kept in its home), and a
#   "qdrant:" line keeps its passages' vectors in its QdrantVectorStore (Qdrant's local mode in
#   its home, or the person's Qdrant server on https, its key from their account); both are
#   answered through its Docs API, as its README shows, since its agent clears the Docs it is
#   given. The person's own servers, each at the address its account gives (manifest
#   network.account_ports: on this computer's loopback too): "qdrant: server" its Qdrant
#   server, "zotero: desktop" Zotero desktop's local API (pyzotero's local mode; its stored
#   PDFs put where ZoteroDB keeps the PDFs it has), and its nemotron reader's own
#   nemotron-parse server (its api_base when the task names none). More of its local extra's
#   models are pinned (ST_MODELS), each one whose licence is declared. Its clinical trials tool
#   (its clinical_trials presets) searches ClinicalTrials.gov's public API (a host of its
#   manifest's), and its metadata lookups send the person's Semantic Scholar key when their
#   account is connected (SEMANTIC_SCHOLAR_API_KEY, read from the run's private file).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import json
import re
import stat
from pathlib import Path

from adapters._shared import model_env, offline, search_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent


# The paper types it indexes and reads: its index's own default files (its settings'
# files_filter), Word, PowerPoint and Excel among them with its office extra, installed here.
PAPER_TYPES = frozenset({"pdf", "txt", "md", "html", "docx", "pptx", "xlsx"})


# Returns: The wire protocol of the provider ``model`` is on (harness.providers).
def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Returns: The names of the papers under ``folder`` it reads, sorted.
def papers_in(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.rglob("*")
                  if p.is_file() and p.suffix.lower().lstrip(".") in PAPER_TYPES)


# Returns: The folder of papers: the ``documents`` input, else the workspace.
#   None when ``optional`` (the run can search the web) and neither holds a paper.
# Errors: ValueError when it is not a folder or holds no paper it reads.
def papers_dir(ctx, optional: bool = False) -> Path | None:
    given = ctx.inputs.get("documents")
    folder = Path(given) if given is not None else ctx.workspace
    if not folder.is_dir():
        if optional and given is None:
            return None
        raise ValueError(f"its papers must be a folder: {folder}")
    if not papers_in(folder):
        if optional:
            return None
        raise ValueError(f"{folder} holds no paper it can read ("
                         + ", ".join(sorted(PAPER_TYPES)) + ")")
    return folder


# Returns: A writable copy of the papers (or an empty folder) in ctx's scratch, which the
#   ask program adds the pages it found on the web to.
def web_papers_dir(ctx, papers: Path | None) -> Path:
    from harness.runtime import plain_copy

    dest = ctx.scratch / "papers"
    dest.mkdir(parents=True, exist_ok=True)
    if papers is not None:
        for name in papers_in(papers):
            src = next(p for p in sorted(papers.rglob(name)) if p.is_file())
            if not src.is_symlink():
                plain_copy.copy_file(papers, src.relative_to(papers).as_posix(), dest / name)
    return dest


# Its presets (paperqa/configs), and the settings a "paperqa:" line may set (section.key=value
# under these sections; its models, embeddings and folders are the run's).
PRESETS = ("high_quality", "fast", "wikicrow", "contracrow", "clinical_trials",
           "search_only_clinical_trials", "openreview", "debug", "tier1_limits",
           "tier2_limits", "tier3_limits", "tier4_limits", "tier5_limits")
SETTING_SECTIONS = ("answer", "parsing", "prompts", "agent", "temperature", "batch_size",
                    "verbosity", "texts_index_mmr_lambda", "manifest_file")
REFUSED_KEYS = ("llm", "llm_config", "summary_llm", "summary_llm_config", "embedding",
                "embedding_config", "enrichment_llm", "enrichment_llm_config", "agent_llm",
                "agent_llm_config", "paper_directory", "index_directory", "max_concurrent_requests")


# Its PDF readers (shim/haskap_pqa_ask.py READERS), by the name a "reader:" line gives.
READERS = ("pypdf", "pypdf-enhanced", "pymupdf", "docling", "nemotron")

# The index a "index:" line has its search read: the papers' own (default), or the index of
# prior answers PaperQA keeps as it answers (its "answers" index, in the same index folder), so
# a later search reuses earlier work (its `pqa --index answers search`). Prior answers are the
# search entry point's; an "answer" run always writes to the answers index but reads the papers.
INDEXES = ("papers", "answers")


# Its local embedding models (its local extra, sentence-transformers), by the name an "st-"
# embedding gives: (the optional data it is pinned as, its Hugging Face repository, the commit
# pinned). PaperQA's README's example, multi-qa-MiniLM-L6-cos-v1, declares no licence and is
# not pinned (nor are the other multi-qa and msmarco models, which declare none either); each
# pinned one declares Apache-2.0.
ST_MODELS = {
    "all-MiniLM-L6-v2": ("st-all-minilm-l6-v2", "sentence-transformers/all-MiniLM-L6-v2",
                         "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"),
    "all-MiniLM-L12-v2": ("st-all-minilm-l12-v2", "sentence-transformers/all-MiniLM-L12-v2",
                          "a50ef00143b4d5391434df20ae11632588ac25be"),
    "all-mpnet-base-v2": ("st-all-mpnet-base-v2", "sentence-transformers/all-mpnet-base-v2",
                          "e8c3b32edf5434bc2275fc9bab85f82640a19130"),
    "all-distilroberta-v1": ("st-all-distilroberta-v1",
                             "sentence-transformers/all-distilroberta-v1",
                             "842eaed40bee4d61673a81c92d5689a8fed7a09f"),
    "paraphrase-multilingual-MiniLM-L12-v2": (
        "st-paraphrase-multilingual-minilm-l12-v2",
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"),
    "paraphrase-multilingual-mpnet-base-v2": (
        "st-paraphrase-multilingual-mpnet-base-v2",
        "sentence-transformers/paraphrase-multilingual-mpnet-base-v2",
        "4328cf26390c98c5e3c738b4460a05b95f4911f5"),
}


# Returns: The ST_MODELS row of embedding ``name`` ("st-all-MiniLM-L6-v2", or its repository's
#   full name after "st-"), or None for a model that is not pinned or not an "st-" one.
def st_model(name: str) -> tuple[str, str, str] | None:
    if not name.startswith("st-"):
        return None
    bare = name[len("st-"):].strip()
    return next((row for key, row in ST_MODELS.items() if bare in (key, row[1])), None)


# Returns: The folder to use as HF_HOME for local embedding model ``row`` (ST_MODELS), made in
#   ``scratch``: a Hugging Face cache whose snapshot of the pinned commit is a link to the
#   model's pinned files (``files``, read-only), and whose "main" names that commit, so
#   sentence-transformers loads it offline by its own name.
def st_cache(scratch: Path, row: tuple[str, str, str], files: Path) -> Path:
    home = scratch / "hf"
    repo = home / "hub" / ("models--" + row[1].replace("/", "--"))
    (repo / "refs").mkdir(parents=True, exist_ok=True)
    (repo / "snapshots").mkdir(exist_ok=True)
    (repo / "refs" / "main").write_text(row[2], encoding="utf-8")
    link = repo / "snapshots" / row[2]
    if not link.is_symlink():
        link.symlink_to(files, target_is_directory=True)
    return home


# Its Zotero papers' options (a "zotero:" line's key=value words: paperqa.contrib.ZoteroDB's
# iterate, whose collection_name is "collection"), and the values its text options take.
ZOTERO_OPTIONS = ("q", "qmode", "since", "tag", "sort", "direction", "limit", "start",
                  "collection")
ZOTERO_CHOICES = {"qmode": ("titleCreatorYear", "everything"), "direction": ("asc", "desc")}
# The collection its Qdrant vector store keeps its passages in when a "qdrant:" line names none.
QDRANT_COLLECTION = "paper-qa"
# The person's own servers, by the account each is connected with and its address's variable
# (harness.entries.accounts; manifest network.account_ports reaches each): a "qdrant: server"
# line's Qdrant server, a "zotero: desktop" line's Zotero desktop (its local API, whose
# attachments are read from the data folder's storage/), and its nemotron reader's own server.
QDRANT_SERVER = ("qdrant-server", "QDRANT_SERVER_URL", "QDRANT_SERVER_API_KEY")
ZOTERO_DESKTOP = ("zotero-desktop", "ZOTERO_LOCAL_URL", "ZOTERO_DATA_DIR")
NEMOTRON_SERVER = ("nemotron-server", "NEMOTRON_PARSE_URL", "NEMOTRON_PARSE_API_KEY")


# Returns: The address ``url`` of a server of the person's own (an account's), without a
#   trailing slash.
# Errors: ValueError naming ``what`` for an address its client cannot use (http:// or
#   https://, a host, no login, query or fragment).
def server_url(url: str, what: str) -> str:
    from urllib.parse import urlsplit

    try:
        u = urlsplit(url.strip())
        _ = u.port  # (a port out of range raises here)
    except ValueError:
        u = None
    if u is None or u.scheme not in ("http", "https") or not u.hostname or "@" in u.netloc \
            or u.query or u.fragment:
        raise ValueError(f"your {what}'s address is not one PaperQA can use (http://host:port "
                         "or https://host:port, with no login in it)")
    return url.strip().rstrip("/")


# Returns: (its Zotero papers' options, or None for none; its Qdrant vector store as
#   {"where": "local" or the server's https address, "collection": its name}, or None for
#   none) from the task's first lines: "zotero: q=\"protein folding\" limit=20" (or
#   "zotero: on" for its default, the first 25 items; "zotero: desktop ..." for the library of
#   Zotero desktop on this computer, its options {"desktop": True, ...}), "qdrant: local",
#   "qdrant: server mypapers" (the person's own Qdrant server, its account's address; where
#   "server") or "qdrant: https://<cluster>.cloud.qdrant.io mypapers".
# Errors: ValueError for an option it does not have, or a Qdrant server not on https port 443.
def task_sources(text: str) -> tuple[dict | None, dict | None]:
    import shlex
    from urllib.parse import urlsplit

    zotero, qdrant = None, None
    for line in text.strip().splitlines():
        m = re.match(r"^\s*(preset|details|paperqa|embedding|reader|zotero|qdrant|index)\s*:"
                     r"\s*(.+?)\s*$", line, re.IGNORECASE)
        if not m:
            break
        key, value = m.group(1).lower(), m.group(2)
        if key == "zotero":
            zotero = {}
            words = shlex.split(value)
            if words and words[0].lower() in ("desktop", "local"):
                zotero["desktop"] = True
                words = words[1:]
            if len(words) == 1 and words[0].lower() in ("on", "yes", "true", "all"):
                words = []
            for word in words:
                name, eq, v = word.partition("=")
                if not eq or name not in ZOTERO_OPTIONS or not v:
                    raise ValueError("a zotero: line gives " + ", ".join(
                        f"{o}=..." for o in ZOTERO_OPTIONS) + f", not {word!r}")
                if name in ("limit", "start"):
                    if not v.isdigit() or (name == "limit" and not 1 <= int(v) <= 10000):
                        raise ValueError(f"zotero: {name} is a number, not {v!r}")
                    zotero[name] = int(v)
                elif name in ZOTERO_CHOICES and v not in ZOTERO_CHOICES[name]:
                    raise ValueError(f"zotero: {name} is one of "
                                     + ", ".join(ZOTERO_CHOICES[name]))
                else:
                    zotero["collection_name" if name == "collection" else name] = v
        elif key == "qdrant":
            words = value.split()
            if len(words) > 2:
                raise ValueError("a qdrant: line is local or a server's https address, then "
                                 "its collection's name")
            where = words[0]
            if where.lower() == "server":
                where = "server"
            elif where.lower() != "local":
                url = urlsplit(where)
                if url.scheme != "https" or url.port not in (None, 443) or not url.hostname \
                        or url.path not in ("", "/"):
                    raise ValueError("a qdrant: line's server is an https address on port 443 "
                                     f"(a Qdrant Cloud cluster's), not {where!r}")
                where = f"https://{url.hostname.lower()}"
            else:
                where = "local"
            name = words[1] if len(words) == 2 else QDRANT_COLLECTION
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
                raise ValueError(f"not a Qdrant collection's name: {name!r}")
            qdrant = {"where": where, "collection": name}
    return zotero, qdrant


# Returns: (the question, its preset or "", whether its papers' metadata is looked up, its
#   settings as section.key=value, its PDF reader or "" for its default, a model for each named
#   role, the index a search reads ("papers" its default, "answers" the index of prior answers))
#   from the task: its first lines "preset: high_quality", "details: on",
#   "paperqa: answer.evidence_k=15", "reader: docling", "index: answers", the question what
#   follows.
# Errors: ValueError for a preset, reader or index it does not have, or a setting it may not set.
def task_settings(text: str) -> tuple[str, str, bool, list[str], str, dict[str, str], str]:
    lines = text.strip().splitlines()
    preset, details, settings, reader, index = "", False, [], "", "papers"
    # A model the task names for one of its roles (summary_llm, agent_llm, enrichment_llm), any
    # model the run's own connection serves; unset, each role stays the run's model.
    roles: dict[str, str] = {}
    while lines:
        m = re.match(r"^\s*(preset|details|paperqa|embedding|reader|zotero|qdrant"
                     r"|summary|agent|enrichment|index)\s*:\s*(.+?)\s*$", lines[0], re.IGNORECASE)
        if not m:
            break
        key, value = m.group(1).lower(), m.group(2)
        if key in ("zotero", "qdrant"):
            # Where its papers and vectors come from (task_sources).
            pass
        elif key in ("summary", "agent", "enrichment"):
            # A model id (kept with its own case), for its summary_llm, agent_llm or
            # enrichment_llm role.
            roles[key] = value
        elif key == "reader":
            if value.lower() not in READERS:
                raise ValueError(f"PaperQA's PDF readers are {', '.join(READERS)}")
            reader = value.lower()
        elif key == "preset":
            if value not in PRESETS:
                raise ValueError(f"PaperQA's presets are {', '.join(PRESETS)}")
            preset = value
        elif key == "details":
            details = value.lower() in ("on", "yes", "true")
        elif key == "index":
            # Which index a search reads: the papers' own, or the index of prior answers.
            if value.lower() not in INDEXES:
                raise ValueError(f"index: is {' or '.join(INDEXES)} (its papers' index, or the "
                                 "index of prior answers a later search reuses)")
            index = value.lower()
        elif key == "embedding":
            # Its embedding (sparse, a dense model's name at Haskap's proxy, hybrid-<dense>),
            # or a local sentence-transformers model of its local extra that is pinned
            # (st-all-MiniLM-L6-v2: ST_MODELS).
            dense = value.removeprefix("hybrid-")
            if not re.fullmatch(r"[\w.:/-]+", value) or (
                    dense.startswith("st-") and st_model(dense) is None):
                raise ValueError("embedding: is sparse, a dense embedding model's name (at "
                                 "Haskap's proxy), st-" + ", st-".join(ST_MODELS)
                                 + " (a local model) or hybrid-<one of those>")
            settings.append(f"embedding={value}")
        else:
            name = value.split("=", 1)[0].strip()
            if "=" not in value or name.split(".", 1)[0] not in SETTING_SECTIONS \
                    or name.rsplit(".", 1)[-1] in REFUSED_KEYS:
                raise ValueError(f"a paperqa: line sets section.key=value of its answer, "
                                 f"parsing, prompts or agent settings, not {value!r}")
            settings.append(value)
        lines = lines[1:]
    return "\n".join(lines).strip(), preset, details, settings, reader, roles, index


# Returns: The settings ``settings`` (section.key=value, each value JSON or text) give,
#   as the ask program applies them over its own: a nested dict.
def settings_doc(settings: list[str]) -> dict:
    import json

    doc: dict = {}
    for item in settings:
        key, _, raw = item.partition("=")
        try:
            value = json.loads(raw)
        except ValueError:
            value = raw
        node = doc
        parts = key.split(".")
        for part in parts[:-1]:
            nxt = node.get(part)
            node[part] = nxt = nxt if isinstance(nxt, dict) else {}
            node = nxt
        node[parts[-1]] = value
    return doc


# Returns: Whether its reader ``reader`` or its settings use its PDF reader package
#   ``package`` (paperqa_docling): as its parse_pdf, or as nemotron's failover parser.
def uses(package: str, reader: str, settings: list[str]) -> bool:
    named = {"paperqa_docling": "docling", "paperqa_nemotron": "nemotron"}.get(package)
    return reader == named or any(package in s for s in settings)


# NVIDIA's API, where its nemotron reader sends each page by default (paper-qa-nemotron's
# api.py _call_nvidia_api; since 2026-11-16 NVIDIA answers there that its hosted
# nemotron-parse has reached its end of life, so a NIM of the person's own, DGX Cloud Lepton or
# SageMaker serves it), and the SageMaker region it calls by default (_call_sagemaker_api).
NVIDIA_API, NVIDIA_HOST = "https://integrate.api.nvidia.com/v1", "integrate.api.nvidia.com"
SAGEMAKER_REGION = "us-west-2"
# What its nemotron reader sends as its key to a nemotron-parse server of the person's own that
# asks for none (it always sends one: its NVIDIA_API_KEY, else it stops).
NO_KEY = "no-key"
# The file of the run's scratch the ask program reads the person's account keys from (never
# its environment, which Haskap's jail clears of keys), mode 0600, gone with the scratch.
ACCOUNTS_FILE = "haskap-accounts.json"


# Returns: (the hosts its nemotron reader reaches that its manifest does not name, the
#   variables of the person's accounts it reads) for its reader_config's api_params
#   (``params``): NVIDIA's API with their NVIDIA key (NVIDIA_API_KEY); another server at an
#   https api_base (a NIM of their own, DGX Cloud Lepton), that host, with their NVIDIA key
#   when one is connected (an api_key of the task's own otherwise); a model_name
#   "sagemaker/..." their SageMaker endpoint in its aws_region, with their AWS credentials.
# Errors: ValueError for a server it cannot reach (not https on port 443), or an account it
#   needs that is not connected.
def nemotron_hosts(params: dict, keys: dict[str, str]) -> tuple[tuple[str, ...], dict]:
    from urllib.parse import urlsplit

    shaped = isinstance(params, dict)
    if not shaped:
        raise ValueError("its nemotron reader's api_params are a JSON object")
    model = str(params.get("model_name") or "nvidia/nemotron-parse")
    if model.startswith("sagemaker/"):
        region = str(params.get("aws_region") or SAGEMAKER_REGION)
        if not re.fullmatch(r"[a-z]{2}(-[a-z]+)+-\d{1,2}", region):
            raise ValueError(f"not an AWS region: {region!r}")
        aws = {k: keys[k] for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                                    "AWS_SESSION_TOKEN") if keys.get(k)}
        if "AWS_SECRET_ACCESS_KEY" not in aws:
            raise ValueError("its nemotron reader on SageMaker needs your AWS SageMaker "
                             "account: connect it on PaperQA's page")
        return (f"runtime.sagemaker.{region}.amazonaws.com",), aws
    base = urlsplit(str(params.get("api_base") or NVIDIA_API))
    _a, url_var, key_var = NEMOTRON_SERVER
    own = urlsplit(keys.get(url_var) or "")
    if own.hostname and (base.scheme, base.hostname, base.port) == (
            own.scheme, own.hostname, own.port):
        # The person's own nemotron-parse server: reached at its account's address
        # (network.account_ports), with its own key, or none (its reader sends one, so a
        # placeholder in place of the key a server of one's own does not ask for).
        return (), {"NVIDIA_API_KEY": keys.get(key_var) or NO_KEY}
    if base.scheme != "https" or base.port not in (None, 443) or not base.hostname:
        raise ValueError("its nemotron reader's api_base is an https address on port 443: "
                         f"{params.get('api_base')!r}")
    key = {"NVIDIA_API_KEY": keys["NVIDIA_API_KEY"]} if keys.get("NVIDIA_API_KEY") else {}
    if not key and not params.get("api_key"):
        raise ValueError("its nemotron reader needs your NVIDIA API key: connect your NVIDIA "
                         "API account on PaperQA's page")
    host = base.hostname.lower()
    return (() if host == NVIDIA_HOST else (host,)), key


# Puts a copy of each PDF attachment of a Zotero data folder's ``storage`` (storage/<attachment
# key>/<file>.pdf, a folder holding one PDF) where ZoteroDB keeps the PDFs it has
# (``cache``/<key>.pdf, its get_pdf's own layout); one it already holds is copied again only when
# the person's file changed (its size or time). A copy, never a link of any kind: its jail may
# write there, and what it wrote would be in the person's own file.
def zotero_cache(storage: Path, cache: Path) -> None:
    from harness.runtime import anchored

    # (Haskap once put the person's files here as hard links: this name of them goes. A link that a run left in the
    # folder's own place goes too, and what it leads to stays.)
    anchored.swept(cache.parent, cache.name, lambda _n, st: stat.S_ISREG(st.st_mode) and st.st_nlink > 1)
    for folder in sorted(storage.iterdir()):
        if not folder.is_dir() or folder.is_symlink() \
                or not re.fullmatch(r"[A-Z0-9]{8}", folder.name):
            continue
        pdfs = [f for f in folder.iterdir()
                if f.suffix.lower() == ".pdf" and f.is_file() and not f.is_symlink()]
        if len(pdfs) != 1:
            continue
        src, dest = pdfs[0], cache / f"{folder.name}.pdf"
        mine = src.stat()
        if dest.is_file() and not dest.is_symlink():
            held = dest.stat()
            if (held.st_size, int(held.st_mtime)) == (mine.st_size, int(mine.st_mtime)):
                continue
        anchored.put_file(storage, f"{folder.name}/{src.name}", cache.parent, f"{cache.name}/{dest.name}")


# The person's Semantic Scholar API key, which its metadata lookups send as x-api-key when it is
# in their environment (paperqa/clients/semantic_scholar.py: semantic_scholar_headers).
SEMANTIC_SCHOLAR_KEY = "SEMANTIC_SCHOLAR_API_KEY"


# Returns: Whether its papers' metadata is looked up online (its parsing.use_doc_details: a
#   "details: on" line, or a paperqa: setting of it).
def looks_up(details: bool, settings: list[str]) -> bool:
    parsing = settings_doc(settings).get("parsing")
    named = parsing.get("use_doc_details") if isinstance(parsing, dict) else None
    if named is None:
        return details
    return named is True or str(named).lower() in ("true", "1", "yes", "on")


# Its `pqa search` entry point: the papers' index searched for the task's words, or (an
# "index: answers" line) the index of prior answers, so a later search reuses earlier work.
SEARCH = "search"


# Returns: The folder of what it keeps for the person's project the run is on, apart from every other's: an index and a
#   local Qdrant collection hold pickles, which run as they are read, and the answers runs gave. (Earlier versions kept
#   them for every project together: they are not used.)
def kept_of(ctx) -> Path:
    from harness.entries import homes, project_names
    from harness.runtime import anchored

    whose = getattr(ctx, "project", "") or project_names.of(ctx.workspace)
    return anchored.folder(homes.home(ctx.entry.id), f"projects/{whose}")


class _Runner:
    # Should its program not have removed it.
    key_files = (ACCOUNTS_FILE,)

    # Returns: The launch of the ask program for the task's question over its papers.
    # Errors: ValueError without a task, or without papers to read.
    def prepare(self, ctx):
        task = ctx.inputs.get("task")
        if task is None:
            raise ValueError("PaperQA needs a question (the task)")
        text = Path(task).read_text(encoding="utf-8")
        question, preset, details, settings, reader, roles, index_kind = task_settings(text)
        if not question:
            raise ValueError("the question is empty")
        searching = getattr(getattr(ctx, "entry_point", None), "id", "") == SEARCH
        # Its prior-answers index is the search entry point's; an answer run reads the papers.
        answers = index_kind == "answers"
        if answers and not searching:
            raise ValueError("index: answers searches prior answers, so use it with PaperQA's "
                             "search entry point, not its answer")
        web = bool(ctx.search_token) and not searching
        # Its Zotero papers and its Qdrant vector store (its Docs API, as its README shows).
        zotero, qdrant = task_sources(text) if not searching else (None, None)
        sourced = zotero is not None or qdrant is not None
        try:
            given = papers_dir(ctx, optional=web or sourced)
        except ValueError as exc:
            if ctx.search_refusal:
                raise ValueError(f"{exc}; and it has no web search here: "
                                 f"{ctx.search_refusal}") from None
            raise
        papers = web_papers_dir(ctx, given) if web or given is None else given
        kept = kept_of(ctx)
        # Its index: kept in its home for a folder of papers of the person's own (PaperQA
        # brings it up to date with the folder, as its own does), so a later question or
        # search reads it again; in the run's scratch when the run's web pages are among its
        # papers (a folder of this run's own).
        index = ctx.scratch / "index" if papers.is_relative_to(ctx.scratch) else kept / "indexes"
        index.mkdir(parents=True, exist_ok=True)
        # Where ZoteroDB keeps the PDFs it downloads (its own default is ~/.paperqa/zotero) and
        # where Qdrant's local mode keeps its collections: both in its home, across the project's runs.
        writable: list[Path] = []
        if zotero is not None:
            writable.append(kept / ("zotero-desktop" if zotero.get("desktop") else "zotero"))
        if qdrant is not None and qdrant["where"] == "local":
            qdrant = {**qdrant, "path": str(kept / "qdrant")}
            writable.append(kept / "qdrant")
        for d in writable:
            d.mkdir(parents=True, exist_ok=True)
        from harness.entries import install

        python = install.venv_python(ctx.install_dir / "venv")
        rehosted = ctx.entry.manifest.models.connections.get(ctx.connection) == "rehost"
        # A different model for the task's named roles (summary_llm, agent_llm, enrichment_llm),
        # all on the run's connection: each in LiteLLM form with the run model's own provider
        # prefix (one connection, one protocol), and stood for itself in the grant's role models
        # (run.py checks the connection serves each; the proxy forwards a request naming it).
        run_litellm = model_env.litellm_model(ctx, _protocol(ctx.model))
        prefix = run_litellm.split("/", 1)[0] + "/"
        run_bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
        role_args: list[str] = []
        role_models: dict[str, str] = {}
        for role, flag in (("summary", "--summary-llm"), ("agent", "--agent-llm"),
                           ("enrichment", "--enrichment-llm")):
            named = roles.get(role)
            if not named:
                continue
            bare = named.split("/", 1)[1] if "/" in named else named
            role_args += [flag, prefix + bare]
            if bare != run_bare:
                role_models[bare] = bare
        argv = (str(python), "-m", "haskap_pqa_ask", "--question", question,
                "--papers", str(papers), "--index", str(index),
                "--out", str(ctx.outputs_dir),
                "--model", model_env.litellm_model(ctx, _protocol(ctx.model)),
                "--api-base", model_env.base_url(ctx),
                # A re-hosted plan answers one request at a time.
                "--max-concurrent", "1" if rehosted else "4",
                # Each answer waited for as long as the proxy waits (its own default is 60
                # seconds, which a local model thinking first on a CPU outlasts).
                "--timeout", str(int(model_env.answer_timeout(ctx))),
                *(("--preset", preset) if preset else ()),
                *(("--details",) if details else ()),
                *(f"--setting={x}" for x in settings),
                *(("--web",) if web else ()),
                *(("--search",) if searching else ()),
                *(("--answers-index",) if answers else ()),
                *(("--reader", reader) if reader else ()),
                *(("--zotero", json.dumps(zotero), "--zotero-storage",
                   str(kept / ("zotero-desktop" if zotero.get("desktop") else "zotero")))
                  if zotero is not None else ()),
                *(("--qdrant", json.dumps(qdrant)) if qdrant is not None else ()),
                *role_args)
        env = {
            "HOME": str(ctx.scratch), "TMPDIR": str(ctx.scratch), "LANG": "C.UTF-8",
            "TERM": "dumb", "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            "PYTHONUNBUFFERED": "1", "XDG_CACHE_HOME": str(ctx.scratch / "cache"),
            "PYTHONPATH": str(HERE / "shim"),
            # The grant token for whichever provider LiteLLM's route is (never a key).
            "OPENAI_API_KEY": ctx.proxy_token, "ANTHROPIC_API_KEY": ctx.proxy_token,
            # Its dense embeddings' OpenAI route: Haskap's proxy (harness.runtime.embeddings).
            "OPENAI_API_BASE": model_env.base_url(ctx), "OPENAI_BASE_URL": model_env.base_url(ctx),
            "LITELLM_LOCAL_MODEL_COST_MAP": "True", "LITELLM_TELEMETRY": "False",
            "HF_HUB_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
            # tiktoken's encodings from LiteLLM's wheel, never downloaded.
            **offline.tiktoken_env(ctx.install_dir),
            **search_env.for_run(ctx),
        }
        interpreter = install.interpreter_root(ctx.install_dir)
        ro = [ctx.install_dir, HERE / "shim", ctx.workspace,
              *((interpreter,) if interpreter else ())]
        if given is not None and given != ctx.workspace:
            ro.append(given)
        hosts: tuple[str, ...] = ()
        # The person's account keys the ask program reads (from a private file, never its
        # environment).
        secrets: dict[str, str] = {}
        embedding = next((s.split("=", 1)[1] for s in settings if s.startswith("embedding=")),
                         "")
        local = st_model(embedding.removeprefix("hybrid-"))
        if local is not None:
            # Its local extra's embedding model: sentence-transformers in its layer (on
            # PyTorch), its pinned files (fetched the first time) in a Hugging Face cache of
            # the run's own, read offline.
            if not (ctx.install_dir / install.ENVS / "docling").is_dir():
                raise ValueError("PaperQA's local embeddings (its local extra, on PyTorch) are "
                                 "installed on x86-64 Linux only")
            files = install.optional_ready(ctx.entry, local[0]) or install.fetch_optional(
                ctx.entry, local[0])
            env["HF_HOME"] = str(st_cache(ctx.scratch, local, files))
            ro.append(files)
        if zotero is not None or (qdrant is not None and qdrant["where"] != "local"):
            from harness.entries import accounts

            saved = accounts.env_for(ctx.entry.manifest)
            if zotero is not None \
                    and not (ctx.install_dir / install.ENVS / "zotero").is_dir():
                raise ValueError("PaperQA's Zotero papers (its zotero extra) are installed "
                                 "on Linux only")
            if zotero is not None and zotero.get("desktop"):
                # Zotero desktop's local API (pyzotero's local mode), which answers an
                # attachment with a file:// link into the person's Zotero data folder: each
                # stored PDF is put first where ZoteroDB keeps the PDFs it has (its storage, by
                # attachment key), so it reads them there.
                _a, url_var, dir_var = ZOTERO_DESKTOP
                if not saved.get(url_var) or not saved.get(dir_var):
                    raise ValueError("PaperQA's Zotero desktop papers need your Zotero desktop "
                                     "account (its local API's address and your data folder): "
                                     "connect it on PaperQA's page")
                url = server_url(saved[url_var], "Zotero desktop")
                storage = Path(saved[dir_var]).expanduser()
                if not storage.is_absolute() or not (storage / "storage").is_dir() \
                        or (storage / "storage").is_symlink():
                    raise ValueError("your Zotero data folder is the folder holding Zotero's "
                                     f"storage/ folder: {saved[dir_var]!r} has none")
                secrets["ZOTERO_LOCAL_URL"] = url
                zotero_cache(storage / "storage", kept / "zotero-desktop")
            elif zotero is not None:
                if not (saved.get("ZOTERO_API_KEY") and saved.get("ZOTERO_LIBRARY_ID")):
                    raise ValueError("PaperQA's Zotero papers need your Zotero account (its "
                                     "API key and library ID): connect it on PaperQA's page")
                secrets.update({k: saved[k] for k in ("ZOTERO_API_KEY", "ZOTERO_LIBRARY_ID",
                                                      "ZOTERO_LIBRARY_TYPE") if saved.get(k)})
            if qdrant is not None and qdrant["where"] == "server":
                # The person's own Qdrant server, at their account's address.
                _a, url_var, key_var = QDRANT_SERVER
                if not saved.get(url_var):
                    raise ValueError("a qdrant: server line needs your Qdrant server account "
                                     "(its address): connect it on PaperQA's page")
                secrets[url_var] = server_url(saved[url_var], "Qdrant server")
                if saved.get(key_var):
                    secrets[key_var] = saved[key_var]
            elif qdrant is not None and qdrant["where"] != "local":
                hosts += (qdrant["where"].removeprefix("https://"),)
                if saved.get("QDRANT_API_KEY"):
                    secrets["QDRANT_API_KEY"] = saved["QDRANT_API_KEY"]
        if uses("paperqa_docling", reader, settings):
            # Docling's reader: its layer of the installation, and its pinned models (fetched
            # the first time), read from its artifacts path; nothing is downloaded in the jail.
            if not (ctx.install_dir / install.ENVS / "docling").is_dir():
                raise ValueError("PaperQA's Docling reader is installed on x86-64 Linux only")
            models = install.optional_ready(ctx.entry, "docling") or install.fetch_optional(
                ctx.entry, "docling")
            env["DOCLING_ARTIFACTS_PATH"] = str(models)
            ro.append(models)
        if uses("paperqa_nemotron", reader, settings):
            from harness.entries import accounts

            params: object = settings_doc(settings)
            for part in ("parsing", "reader_config", "api_params"):
                params = params.get(part) if isinstance(params, dict) else None
            params = params or {}
            saved = accounts.env_for(ctx.entry.manifest)
            _a, url_var, key_var = NEMOTRON_SERVER
            if saved.get(url_var) and not params.get("api_base") \
                    and not str(params.get("model_name") or "").startswith("sagemaker/"):
                # The person's own nemotron-parse server (their account's address), its
                # reader's api_base where the task names none.
                base = server_url(saved[url_var], "nemotron-parse server")
                params = {**params, "api_base": base}
                argv += ("--setting=parsing.reader_config.api_params.api_base="
                         + json.dumps(base),)
            more, keys = nemotron_hosts(params, saved)
            hosts += more
            secrets.update(keys)
        if looks_up(details, settings):
            # Its metadata lookups on Semantic Scholar on the person's own key, when connected
            # (its own rate limit is shared by every caller without one).
            from harness.entries import accounts

            key = accounts.env_for(ctx.entry.manifest).get(SEMANTIC_SCHOLAR_KEY)
            if key:
                secrets[SEMANTIC_SCHOLAR_KEY] = key
        if secrets:
            import os

            path = ctx.scratch / ACCOUNTS_FILE
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(secrets, fh)
            env["HASKAP_PQA_ACCOUNTS"] = str(path)
        return LaunchPlan(argv=argv, env=env, chdir=ctx.scratch, ro=tuple(ro),
                          rw=(ctx.outputs_dir, ctx.scratch,
                              *(() if index.is_relative_to(ctx.scratch) else (index,)),
                              *writable),
                          hosts=tuple(dict.fromkeys(hosts)), role_models=role_models)

    # Returns: Completed when PaperQA answered and its report cites at least one paper;
    #   failed when it answered that the papers do not answer the question (exit 3), or
    #   failed otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if getattr(getattr(ctx, "entry_point", None), "id", "") == SEARCH:
            if returncode in (0, 3) and not problems:
                return Outcome(status="completed", outputs=outputs, detail=(
                    "PaperQA's search found matching papers." if returncode == 0 else
                    "PaperQA's search found no paper matching the words."))
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"PaperQA's search exited with status {returncode}.")
        if returncode == 3 and not problems:
            return Outcome(status="failed", outputs=outputs,
                           problems=("PaperQA found no answer in the papers",),
                           detail="PaperQA could not answer the question from the papers.")
        if returncode != 0 or problems:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"PaperQA exited with status {returncode}.")
        report = next((o for o in outputs if o.name == "report"), None)
        text = report.path.read_text(encoding="utf-8", errors="replace") if report else ""
        if "## References" not in text:
            return Outcome(status="failed", outputs=outputs,
                           problems=("report: its answer cites no paper",),
                           detail="PaperQA answered without citing any paper.")
        return Outcome(status="completed", outputs=outputs,
                       detail="PaperQA answered from the papers, citing them.")


RUNNER = _Runner()
