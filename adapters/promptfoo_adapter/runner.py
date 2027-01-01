# adapters/promptfoo_adapter/runner.py
# Purpose: How Haskap starts promptfoo as a catalog entry (its pinned npm release, unmodified,
#   on the pinned Node) and reads how it ended. Two entry points, each by the adapter's
#   program (shim/haskap_promptfoo.py, on the system's python3), both on the run's model at
#   Haskap's proxy with the run's grant token, its OpenAI-compatible provider
#   ("openai:chat:<model>", OPENAI_BASE_URL) or, for an Anthropic API connection, its
#   Anthropic one ("anthropic:messages:<model>", ANTHROPIC_BASE_URL):
#   * judge: the task is the rubric; the files judged are those of the ``files`` folder, else
#     the working copy (a check of results gets their copies there); an eval of each as it is,
#     graded with its llm-rubric assertion;
#   * eval: the person's promptfooconfig.yaml (the ``config`` input, else the working copy's),
#     its providers and grader replaced by the run's model.
#   * view: its own web viewer (`promptfoo view`), served in its jail for the person to open
#     in their browser while the run lasts (manifest sandbox.preview): every eval it ran, kept
#     across runs as upstream keeps them (below), and the evals the person makes there.
#   * scan-model: its `scan-model` (ModelAudit, its Python scanner of model files, pinned as an
#     optional data set with the Python it runs on, fetched the first time a run asks) over the
#     ``files`` folder and the models the task's "model:" lines name (Hugging Face models by
#     hf:// or their huggingface.co address), saved to its database as upstream does; each
#     issue it found a SARIF finding.
#   * command: another of its own commands, by a "command:" line (COMMANDS: list, show,
#     export, import, delete, cache clear, validate, optimize, retry, logs, debug; share on the
#     person's promptfoo Cloud account), on its database in its home; `optimize` tunes one of a
#     config's prompts against a configured provider, driving models on the run's connections
#     (its providers' tool routes) as an eval does; `delete eval all` asks the person first,
#     through Haskap's ask tool, what upstream asks on its terminal (its shim answers it).
#   The remote test data an eval's config names (remote_tests: its Google Sheets, CSV files on
#   SharePoint, Azure blobs) is reached through its way out for that run alone (LaunchPlan.hosts
#   and host_patterns): a sheet on the person's Google service account when it is not public; a
#   SharePoint file on their Entra app's certificate (accounts: sharepoint); a blob by its SAS,
#   their storage account's connection string (azure-storage) or their Entra app's secret
#   (azure-app). A Google Sheet its outputPath names is written too, on the service account
#   (its own export of the eval, the writeOutput its outputPath uses), beside Haskap's results.
#   Its viewer's evals name theirs only as they run: given those hosts when its task says
#   "remote tests: on" (remote_asked).
#   Its optional packages run in its jail as they would elsewhere (shim/haskap_node_preload.mjs):
#   its transformers: providers download their models from huggingface.co into its home; its
#   browser provider drives the pinned Chrome Headless Shell Playwright 1.64.1 expects
#   (PLAYWRIGHT_BROWSERS_PATH); its anthropic:claude-agent-sdk and openai:codex-sdk agents
#   reach their models at the run's tool routes, each shell command they would run shown to
#   Haskap's command check first (its PreToolUse hook); its openai:agents run in its process.
#   Its telemetry, update check, sharing and remote generation are off by its own documented
#   settings. Its config folder (its database of evals, upstream's ~/.promptfoo), its cache and
#   its downloaded models are in the home Haskap keeps for it across runs, each project's apart
#   (kept_by_project.py); its HOME is the run's scratch. A judge and a check evaluate with an
#   empty database and no cache, and their eval is put in the project's after (--clean). Only a model that an earlier
#   run of the project downloaded is theirs too, and a check that asks one says so (_own_code).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

from adapters._shared import model_env, scanner
from adapters._shared.injail import plain_file
from adapters._shared.jail_path import jail_path
from adapters.promptfoo_adapter import kept_by_project
from harness.entries.contract import KeptDatabase, LaunchPlan
from harness.entries.install import platform_key
from harness.runtime import anchored

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim" / "haskap_promptfoo.py"
# Haskap's in-jail helpers: its Ollama API (the config's ollama: providers) and its PreToolUse
# hook (its agent SDKs' shell commands).
INJAIL = HERE.parent / "_shared" / "injail"
PYTHON = "/usr/bin/python3"
# Its pinned Node (node.exe at the top of nodejs.org's Windows zip).
NODE = "node/node.exe" if sys.platform == "win32" else "node/bin/node"
PROMPTFOO = "node_modules/promptfoo/dist/src/entrypoint.js"
CONFIGS = ("promptfooconfig.yaml", "promptfooconfig.yml", "promptfooconfig.json")
# Its eval's options a "promptfoo:" line may not give: its config, where its results go, its
# providers and grader (the config's, or the run's with "providers: run"), sharing (the
# person's account decides), its own .env files (its keys are Haskap's to give).
REFUSED = ("-c", "--config", "-o", "--output", "-r", "--providers", "--grader", "--share",
           "--no-share", "--env-file", "--env-path", "--table", "--no-table", "-t", "--tests",
           "-v", "--vars", "--model-outputs", "--assertions", "--prompts", "-p", "--watch",
           "-w", "--interactive-providers", "--remote")
# The other formats its results may be written in too (its -o: a "formats:" line).
FORMATS = ("csv", "html", "jsonl", "txt", "xml", "yaml", "junit.xml")
NONE, NOTHING = 3, 4
# Its switches for promptfoo's own service, on unless the person's account is connected.
CLOUD_SWITCHES = ("PROMPTFOO_DISABLE_SHARING", "PROMPTFOO_DISABLE_REMOTE_GENERATION",
                  "PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION")
# Its viewer's port (promptfoo's own default).
VIEW_PORT = 15500
# Its pinned browser (Chrome Headless Shell, revision 1248: Playwright 1.64.1's), where
# Playwright looks for it (PLAYWRIGHT_BROWSERS_PATH).
BROWSERS = "browsers"
# The Codex its openai:codex-sdk provider runs, by platform: the SDK's own platform package
# (as the SDK finds it; shim/haskap_mcp_env.mjs names the same for its MCP server).
CODEX = {p: f"node_modules/@openai/codex-{package}/vendor/{triple}/bin/codex{exe}"
         for p, package, triple, exe in (
             ("linux-x64", "linux-x64", "x86_64-unknown-linux-musl", ""),
             ("linux-arm64", "linux-arm64", "aarch64-unknown-linux-musl", ""),
             ("darwin-x64", "darwin-x64", "x86_64-apple-darwin", ""),
             ("darwin-arm64", "darwin-arm64", "aarch64-apple-darwin", ""),
             ("windows-x64", "win32-x64", "x86_64-pc-windows-msvc", ".exe"))}
# Its ModelAudit (scan-model): the optional data set of this platform (install.optional_data),
# the Python it runs on and its packages; on another platform scan-model is refused.
MODELAUDIT_SETS = {p: f"modelaudit-{p}" for p in (
    "linux-x64", "linux-arm64", "darwin-x64", "darwin-arm64", "windows-x64")}
# Its own commands the command entry point runs (COMMANDS), and its options a command: line
# may not give (its keys are Haskap's to give; sharing is the person's account's). optimize
# drives models (the config's provider it optimizes, and promptfoo's own suggestion and grading
# providers), each through the run's proxy on the run's grant by its providers' tool routes
# (the manifest's tool_routes), never an external key, as an eval's providers are.
COMMANDS = ("list", "show", "export", "import", "delete", "cache", "validate", "optimize",
            "retry", "logs", "debug", "share")
COMMAND_REFUSED = ("--env-file", "--env-path")
# promptfoo's own switches for everything that could reach out, and where it keeps its state.
QUIET = {"PROMPTFOO_DISABLE_TELEMETRY": "1", "PROMPTFOO_DISABLE_UPDATE": "1",
         "PROMPTFOO_DISABLE_SHARING": "1", "PROMPTFOO_DISABLE_REMOTE_GENERATION": "1",
         "PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION": "1", "DO_NOT_TRACK": "1"}


# Returns: promptfoo's provider id for the run's model (the judge's grader; the eval's every
#   provider and grader with "providers: run").
def provider_of(ctx) -> str:
    bare = ctx.model.split("/", 1)[1] if "/" in ctx.model else ctx.model
    if not bare:
        raise ValueError("promptfoo needs a model to grade with")
    # Its LiteLLM provider, an OpenAI-compatible client with variables of its own
    # (LITELLM_API_BASE, LITELLM_API_KEY): the proxy's Chat Completions, which it serves for
    # every provider and plan, on the run's grant, so OPENAI_* and ANTHROPIC_* stay the tool
    # routes of the config's own providers.
    return f"litellm:chat:{bare}"


# Returns: Whether an eval's task asks for every provider and the grader to be the run's model
#   (a leading "providers: run" line).
def replaces(ctx) -> bool:
    import re

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    return bool(re.search(r"^\s*providers:\s*run\s*$", text, re.MULTILINE | re.IGNORECASE))


# Returns: Its environment: Node first on PATH, its config folder and cache in its home
#   (harness.entries.homes: its evals kept across runs), and its own switches off (QUIET);
#   with the person's promptfoo Cloud account connected (accounts: promptfoo-cloud), its key
#   (PROMPTFOO_API_KEY: signed in) and its sharing and remote generation as its own defaults.
def _env(ctx) -> dict[str, str]:
    home = _home(ctx)
    cloud = cloud_key(ctx)
    quiet = {k: v for k, v in QUIET.items() if not (cloud and k in CLOUD_SWITCHES)}
    return {**scanner.env(ctx, PATH=jail_path(SHIM.parent / "bin",
                                              (ctx.install_dir / NODE).parent),
                          PROMPTFOO_CONFIG_DIR=str(home / "promptfoo"),
                          PROMPTFOO_CACHE_PATH=str(home / "cache"),
                          # (Its global settings are the run's own: shim/haskap_node_preload.mjs.)
                          HASKAP_PROMPTFOO_SETTINGS=str(ctx.scratch / "promptfoo-settings.yaml")),
            **quiet, **optional_env(ctx, home),
            **({"PROMPTFOO_API_KEY": cloud} if cloud else {}), **provider_keys(ctx)}


# What it keeps for the project across runs: its settings folder with its database of evals, its cache, its
# Transformers.js models.
KEPT = ("promptfoo", "cache", "transformers")
# In a check's scratch folder: the project had such models before it.
MODELS_BEFORE = "haskap-models-before"


# Returns: The project's folder in the home Haskap keeps for it across runs (kept_by_project.py).
# Errors: ValueError when it cannot be made.
def _home(ctx) -> Path:
    from harness.entries import pack_kept

    try:
        return pack_kept.folder(ctx.entry, ctx.project)
    except OSError as exc:
        raise ValueError(f"what it keeps for this project cannot be read: {exc}") from exc


# Returns: The folders of it (KEPT), made, which its jail may write in.
def _kept(ctx) -> tuple[Path, ...]:
    return tuple(anchored.folder(_home(ctx), k, mode=0o700) for k in KEPT)


# Returns: Its database of evals there, each with an id of its own.
def _databases(ctx) -> tuple[KeptDatabase, ...]:
    return (KeptDatabase(_home(ctx) / "promptfoo" / "promptfoo.db", {"evals": "id", "*": "eval_id"}),)


# Returns: What its optional packages need in its jail: the pinned browser where Playwright
#   looks; Transformers.js's model cache in its home (kept across runs, as upstream's cache in
#   its package is); Node's fetch through the jail's way out (huggingface.co), as its proxy
#   variables say; the Claude Agent SDK's Claude Code with its update check and other
#   non-essential traffic off; the Codex its Codex SDK runs; and Haskap's in-jail helpers
#   (its PreToolUse hook, for those agents' shell commands).
def optional_env(ctx, home: Path) -> dict[str, str]:
    return {"PLAYWRIGHT_BROWSERS_PATH": str(ctx.install_dir / BROWSERS),
            "PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD": "1",
            "HASKAP_TRANSFORMERS_CACHE": str(home / "transformers"),
            "NODE_USE_ENV_PROXY": "1",
            "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
            "HASKAP_CODEX_BIN": str(ctx.install_dir / CODEX.get(platform_key(), CODEX["linux-x64"])),
            "HASKAP_INJAIL": str(INJAIL),
            # Its hook's native form, where it is built (injail/helper_bin.py): "" for none.
            "HASKAP_HELPER_BIN": _helper_bin(),
            **(_windows_hook() if sys.platform == "win32" else {})}


# Returns: On Windows, what its preload runs Haskap's PreToolUse hook by: the Python its jail
#   grants (Haskap's own interpreter; no /usr/bin/python3 there), and the hook in the PowerShell
#   form Codex runs a hook by on Windows (`powershell -NoProfile -Command <hook>`), as Haskap's
#   own Codex is given it (adapters/codex_adapter); and the Claude Agent SDK's Claude Code
#   with its PowerShell tool on (Git Bash cannot run in Windows' sandbox), which the hook
#   checks as a shell (HASKAP_SHELL_TOOLS), as Haskap's own Claude Code has it.
def _windows_hook() -> dict[str, str]:
    from harness.subscription import codex_runtime, search_gate_check

    python = codex_runtime.system_python()
    hook = search_gate_check.hook_command(
        (python, "-I", str(INJAIL / "pretooluse_hook.py"), str(INJAIL)),
        windows_shell="powershell")
    return {"HASKAP_PYTHON": python, "HASKAP_CODEX_HOOK": hook,
            "CLAUDE_CODE_USE_POWERSHELL_TOOL": "1",
            "HASKAP_SHELL_TOOLS": json.dumps(["Bash", "PowerShell"])}


# Returns: The PreToolUse hook's native form for its preload (haskap-helper), or "".
def _helper_bin() -> str:
    from adapters._shared.injail import helper_bin

    return helper_bin.binary(INJAIL / "pretooluse_hook.py") or ""


# The keys its providers on other services read, by its own names (its replicate:, fal:,
# elevenlabs:, perplexity: and huggingface: providers), from the person's accounts.
PROVIDER_KEYS = ("REPLICATE_API_TOKEN", "FAL_KEY", "ELEVENLABS_API_KEY", "PERPLEXITY_API_KEY",
                 "HF_TOKEN")


# Returns: {variable: key} of its providers' accounts the person connected.
def provider_keys(ctx) -> dict[str, str]:
    from harness.entries import accounts

    mine = accounts.env_for(ctx.entry.manifest)
    return {k: mine[k] for k in PROVIDER_KEYS if mine.get(k)}


# Returns: The person's promptfoo Cloud key when its account is connected, else "".
def cloud_key(ctx) -> str:
    from harness.entries import accounts

    return accounts.env_for(ctx.entry.manifest).get("PROMPTFOO_API_KEY", "")


# Returns: The other formats a task's "formats:" line asks its results in (FORMATS).
# Errors: ValueError for one it does not write.
def formats_of(ctx) -> list[str]:
    import re

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*formats:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    asked = [f.strip().lower().lstrip(".") for f in m.group(1).split(",")] if m else []
    bad = [f for f in asked if f not in FORMATS]
    if bad:
        raise ValueError(f"formats: are {', '.join(FORMATS)}, not {bad[0]!r}")
    return [f for f in asked if f]


# Its entry points that ask no model.
MODEL_FREE = ("scan-model", "command")
# The module Node loads before promptfoo (its optional packages in its jail).
PRELOAD = SHIM.parent / "haskap_node_preload.mjs"
# The models a scan-model task may name: a Hugging Face model (hf://org/model, or its
# huggingface.co address), downloaded through its way out (huggingface.co and its CDN).
HF_MODEL = r"(hf://|https://huggingface\.co/)[A-Za-z0-9][\w.-]*/[\w.-]+(/[\w./-]*)?"
# Its scan-model options a "scan-model:" line may not give: where its results go and their
# format (Haskap reads them), sharing (the person's account decides).
SCAN_REFUSED = ("-o", "--output", "-f", "--format", "--no-write", "--share", "--no-share",
                "--list-scanners", "--sbom")


# Returns: The shim's arguments for its scan-model: what it scans (the files input's folder,
#   then each model a "model:" line names), its own options ("scan-model:" lines), and in
#   ``ro`` and ``env`` its ModelAudit (this platform's optional data set, fetched into Haskap's
#   data store the first time; HASKAP_MODELAUDIT names its folder).
# Errors: ValueError for nothing to scan, a model it cannot reach, or a platform without it.
def _scan_models(ctx, ro: list[Path], env: dict[str, str]) -> list[str]:
    import json
    import re

    from harness.entries import install

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    targets: list[str] = []
    given = ctx.inputs.get("files")
    if given is not None:
        if not Path(given).exists():
            raise ValueError(f"its files are not there: {given}")
        targets.append(str(given))
        ro.append(Path(given))
    for m in re.finditer(r"^\s*model:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE):
        if not re.fullmatch(HF_MODEL, m.group(1)):
            raise ValueError("a model: line names a Hugging Face model (hf://org/model or its "
                             f"huggingface.co address), not {m.group(1)!r}")
        targets.append(m.group(1))
    if not targets:
        raise ValueError("scan-model needs model files (the files input) or a model: line "
                         "naming a Hugging Face model")
    name = MODELAUDIT_SETS.get(platform_key())
    if name is None:
        raise ValueError("its ModelAudit has no build for this computer")
    folder = install.optional_ready(ctx.entry, name) or install.fetch_optional(ctx.entry, name)
    ro.append(folder)
    env["HASKAP_MODELAUDIT"] = str(folder)
    return [*(("--root", str(given)) if given is not None else ()),
            "--models", json.dumps(targets),
            "--options", json.dumps(scanner.task_options(ctx, "scan-model", SCAN_REFUSED))]


# Returns: The shim's arguments for one of its own commands, by the task's "command:" line
#   (COMMANDS), with ``ro`` the files it reads: import's files (the files input's JSON files,
#   when the line names none), validate's and optimize's config (the config input, else the
#   working copy's, when the line gives no -c).
#   A path it writes (export's -o) is a name in the outputs folder, where the command runs.
# Errors: ValueError for no command: line, one not offered, an option Haskap sets, a path out
#   of the outputs folder, or share without the person's promptfoo Cloud account.
def _command(ctx, ro: list[Path]) -> list[str]:
    import json
    import re
    import shlex

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*command:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if not m:
        raise ValueError("its command entry point needs a command: line (list evals, show "
                         "<id>, export eval <id> -o results.json, cache clear, validate...)")
    args = shlex.split(m.group(1))
    if args[:1] == ["promptfoo"]:
        args = args[1:]
    if not args or args[0] not in COMMANDS:
        raise ValueError(f"command: is one of {', '.join(COMMANDS)}")
    if any(a.split("=", 1)[0] in COMMAND_REFUSED for a in args):
        raise ValueError("its command: line gives an option Haskap sets for the run")
    if args[0] == "share" and not cloud_key(ctx):
        raise ValueError("promptfoo's share needs your promptfoo Cloud account: connect it on "
                         "promptfoo's page")
    for i, a in enumerate(args[:-1]):
        if a in ("-o", "--output"):
            out = Path(args[i + 1])
            if out.is_absolute() or ".." in out.parts:
                raise ValueError("its output is a file name in its outputs folder")
    given = ctx.inputs.get("files")
    if args[0] == "import" and len(args) == 1:
        found = sorted(Path(given).rglob("*.json")) if given is not None else []
        if not found:
            raise ValueError("import needs the eval files to import (the files input)")
        args += [str(p) for p in found]
        ro.append(Path(given))
    if args[0] in ("validate", "optimize") and not {"-c", "--config"} & set(args):
        cfg = ctx.inputs.get("config")
        config = Path(cfg) if cfg is not None else next(
            (ctx.workspace / c for c in CONFIGS if (ctx.workspace / c).is_file()), None)
        if config is not None:
            args += ["-c", str(config)]
            ro.append(config.parent)
        elif args[0] == "optimize":
            # optimize has nothing to optimize without a config (the prompt and provider it
            # works on are in it): fail here, as its own run would, rather than start.
            raise ValueError("optimize needs a promptfooconfig.yaml (its config input or the "
                             "working copy's): the prompt and provider it optimizes are in it")
    return ["--command", json.dumps(args)]


# A Google Sheet a config's tests name (src/util/testCaseReader.ts: its tests by the sheet's
# address), the host promptfoo reaches it at, and, with the person's Google service account
# (its GOOGLE_APPLICATION_CREDENTIALS, the Application Default Credentials its Sheets client
# reads: src/googleSheets.ts fetchCsvFromGoogleSheetAuthenticated), Google's token and Sheets
# API hosts, for a sheet that is not public. The same hosts write a sheet its outputPath names
# (src/util/output.ts writeOutput: writeCsvToGoogleSheet, on the service account).
SHEETS = "https://docs.google.com/spreadsheets/"
SHEETS_HOST = "docs.google.com"
SHEETS_API = ("oauth2.googleapis.com", "sheets.googleapis.com")
# A CSV file on SharePoint its tests name (testCaseReader's own test: any https address on a
# sharepoint.com host), fetched by src/microsoftSharepoint.ts from the site its
# SHAREPOINT_BASE_URL names, on a token MSAL gets at Microsoft's sign-in host for the
# person's Entra app (accounts: sharepoint, its certificate a file).
SHAREPOINT = r"https://[^/]+\.sharepoint\.com/"
MICROSOFT_LOGIN = "login.microsoftonline.com"
# A blob in Azure Blob Storage its tests name (az://<account>/<container>/<blob>[?<SAS>]:
# src/util/azureBlob.ts), at <account>.blob.core.windows.net: by the SAS in its address, the
# person's connection string (accounts: azure-storage), or their Entra app's client secret
# (accounts: azure-app: its DefaultAzureCredential, a token from Microsoft's sign-in host).
AZURE_BLOB = "az://"
BLOB_SUFFIX = "core.windows.net"
# Every storage account's Blob host, for an eval that names its blob only as it runs.
BLOB_PATTERN = f"*.blob.{BLOB_SUFFIX}"
# The variables of those accounts promptfoo reads, given to a run that reaches them.
TEST_DATA_KEYS = {"sharepoint": ("SHAREPOINT_BASE_URL", "SHAREPOINT_TENANT_ID",
                                 "SHAREPOINT_CLIENT_ID"),
                  "azure-storage": ("AZURE_STORAGE_CONNECTION_STRING",),
                  "azure-app": ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET")}
# The local files of its config it reads more tests from (file://...), read for sheets too.
TEST_FILES = (".yaml", ".yml", ".json")
# A task's line asking for remote test data in a run whose sources are named only as it runs
# (its viewer's evals): "remote tests: on".
REMOTE_ASKED = r"^\s*remote[ _-]tests?:\s*(on|yes|true)\s*$"


# Returns: The parsed document of a config (or a test file of it) at ``path``, or None; also for one that is not
#   truly in ``folder``, the config's own.
def _load(path: Path, folder: Path):
    import json

    import yaml

    try:
        text = plain_file.read_text(path, within=folder)
        return json.loads(text) if path.suffix == ".json" else yaml.safe_load(text)
    except (OSError, ValueError, yaml.YAMLError):
        return None


# Returns: Whether ``v`` names remote test data promptfoo reads (a Google Sheet, a SharePoint
#   file, an Azure blob).
def _remote(v: str) -> bool:
    import re

    return v.startswith((SHEETS, AZURE_BLOB)) or bool(re.match(SHAREPOINT, v, re.IGNORECASE))


# Returns: The remote test data the config at ``config`` names (in it, or in a YAML or JSON
#   file of its folder it names by file://): its Google Sheets, SharePoint files and Azure
#   blobs, each once.
def remote_tests(config: Path) -> list[str]:
    def strings(doc):
        if isinstance(doc, str):
            yield doc
        elif isinstance(doc, dict):
            for v in doc.values():
                yield from strings(v)
        elif isinstance(doc, list):
            for v in doc:
                yield from strings(v)

    found: list[str] = []
    root = config.parent.resolve()
    seen = {config.resolve()}
    doc = _load(config, root)
    # (Its outputPath is where it writes, not what it reads: output_sheets.)
    queue = [{k: v for k, v in doc.items() if k != "outputPath"} if isinstance(doc, dict)
             else doc]
    while queue:
        for v in strings(queue.pop()):
            v = v.strip()
            if _remote(v):
                found.append(v)
            elif v.startswith("file://") and v.endswith(TEST_FILES):
                f = (root / v[len("file://"):]).resolve()
                if root in f.parents and f not in seen and f.is_file():
                    seen.add(f)
                    queue.append(_load(f, root))
    return list(dict.fromkeys(found))


# Returns: The Google Sheets the config at ``config`` writes its results to (its outputPath, a
#   sheet's address or a list with some), each once.
def output_sheets(config: Path) -> list[str]:
    doc = _load(config, config.parent)
    out = doc.get("outputPath") if isinstance(doc, dict) else None
    given = [out] if isinstance(out, str) else (out if isinstance(out, list) else [])
    return list(dict.fromkeys(v.strip() for v in given
                              if isinstance(v, str) and v.strip().startswith(SHEETS)))


# Returns: The https host of address ``url``, or "".
def _host_of(url: str) -> str:
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return ""
    return (parts.hostname or "").lower() if parts.scheme == "https" else ""


# Returns: The Blob service's host of connection string ``conn`` (its BlobEndpoint's, else
#   <AccountName>.blob.<EndpointSuffix>), "" for none (the local emulator's).
def _blob_host(conn: str) -> str:
    fields = {k.strip().lower(): v.strip() for k, _, v in
              (seg.partition("=") for seg in conn.split(";") if "=" in seg)}
    if fields.get("blobendpoint"):
        return _host_of(fields["blobendpoint"])
    name = fields.get("accountname", "")
    if not name or fields.get("usedevelopmentstorage", "").lower() == "true":
        return ""
    return f"{name.lower()}.blob.{fields.get('endpointsuffix') or BLOB_SUFFIX}"


# Returns: (hosts, host patterns, {variable: value} of the accounts promptfoo reads them on)
#   its run reaches for the remote test data the config at ``config`` names, and for a Google
#   Sheet its outputPath names (``config`` None: none named; ``every``: whatever its viewer's
#   evals may name as they run, on the accounts the person connected): for a Google Sheet,
#   docs.google.com and the hosts its export answers from (way_out.INPUT_PATTERNS), and
#   Google's token and Sheets API hosts when the person's Google service account is connected
#   (a sheet shared with it, not public; one it writes); for a SharePoint file, the site's host
#   its account names and Microsoft's sign-in host; for an Azure blob, its account's Blob host
#   (by the SAS in its address or the account's connection string; with the Entra app's
#   secret, Microsoft's sign-in host too; ``every``: every account's, BLOB_PATTERN, the
#   storage account named only by the blob's address). A source whose account is not
#   connected is reached as upstream reaches it without one (a SAS, a public sheet) or not at
#   all (it then fails as upstream does).
def remote_hosts(ctx, config: Path | None, every: bool = False):
    import re
    from urllib.parse import parse_qs, urlsplit

    from harness.entries import accounts, way_out

    sources = remote_tests(config) if config is not None else []
    written = output_sheets(config) if config is not None else []
    if not (sources or written or every):
        return (), (), {}
    mine = accounts.env_for(ctx.entry.manifest)
    files = accounts.files_for(ctx.entry.manifest)
    signed = "GOOGLE_APPLICATION_CREDENTIALS" in files
    hosts: list[str] = []
    patterns: list[str] = []
    keys: dict[str, str] = {}

    def give(account: str) -> None:
        keys.update({k: mine[k] for k in TEST_DATA_KEYS[account] if mine.get(k)})

    if every or any(s.startswith(SHEETS) for s in sources):
        hosts.append(SHEETS_HOST)
        patterns += way_out.INPUT_PATTERNS[SHEETS_HOST]
    if signed and (every or written or any(s.startswith(SHEETS) for s in sources)):
        hosts += SHEETS_API
    site = _host_of(mine.get("SHAREPOINT_BASE_URL", ""))
    if site and "SHAREPOINT_CERT_PATH" in files and (every or any(
            re.match(SHAREPOINT, s, re.IGNORECASE) for s in sources)):
        hosts += [site, MICROSOFT_LOGIN]
        give("sharepoint")
    conn = mine.get("AZURE_STORAGE_CONNECTION_STRING", "")
    app = all(mine.get(k) for k in TEST_DATA_KEYS["azure-app"])
    if every and conn and _blob_host(conn):
        hosts.append(_blob_host(conn))
        give("azure-storage")
    if every:
        # A blob whose storage account only its az:// address names, as an eval names it: by
        # the SAS in it, or as the person's Entra app (with Microsoft's sign-in host), at
        # <account>.blob.core.windows.net (its manifest's network.on_request, by its pattern).
        patterns.append(BLOB_PATTERN)
        if app:
            hosts.append(MICROSOFT_LOGIN)
            give("azure-app")
    for s in (s for s in sources if s.startswith(AZURE_BLOB)):
        try:
            parts = urlsplit(s)
        except ValueError:
            continue
        account = (parts.hostname or "").lower()
        if not account:
            continue
        if "sig" in parse_qs(parts.query):
            hosts.append(f"{account}.blob.{BLOB_SUFFIX}")
        elif conn:
            if _blob_host(conn):
                hosts.append(_blob_host(conn))
            give("azure-storage")
        elif app:
            hosts += [MICROSOFT_LOGIN, f"{account}.blob.{BLOB_SUFFIX}"]
            give("azure-app")
    return tuple(dict.fromkeys(hosts)), tuple(dict.fromkeys(patterns)), keys


# Returns: Whether the task asks for remote test data in a run whose sources are named only as
#   it runs (REMOTE_ASKED: its viewer).
def remote_asked(ctx) -> bool:
    import re

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    return bool(re.search(REMOTE_ASKED, text, re.MULTILINE | re.IGNORECASE))


# Returns: The config an eval is of: the one given, else the working copy's; None for none.
def config_of(ctx) -> Path | None:
    given = ctx.inputs.get("config")
    return Path(given) if given is not None else next(
        (ctx.workspace / c for c in CONFIGS if (ctx.workspace / c).is_file()), None)


# Returns: What the person is told (sayings) where code of the project's is part of the eval, as far as it can be told:
#   it runs in promptfoo's own process, which writes the result.
def _own_code(ctx) -> tuple[dict, ...]:
    from adapters.promptfoo_adapter import own_code
    from harness.ui.words import saying

    kind, where = own_code.part(config_of(ctx), scanner.task_options(ctx, "promptfoo"),
                                ctx.entry_point.id == "eval" and replaces(ctx))
    if kind == own_code.CODE:
        return (saying("Code of your project is part of this eval ({what}) and runs inside promptfoo, so it could have "
                       "changed this result.", what=where),)
    if kind == own_code.UNSURE:
        return (saying("Haskap cannot tell whether code of your project is part of this eval ({what}). Such code could "
                       "change this result.", what=where),)
    if kind == own_code.KEPT_MODEL and (ctx.scratch / MODELS_BEFORE).exists():
        return (saying("The model this eval asks ({what}) may be one that an earlier run of this project downloaded. Code of "
                       "such a run could have changed the model, and with it this result.", what=where),)
    return ()


class _Runner:

    # Returns: The launch of the program in its mode.
    # Errors: ValueError for a missing rubric, nothing to judge, or no config.
    def prepare(self, ctx):
        for rel, what in ((NODE, "Node"), (PROMPTFOO, "promptfoo")):
            if not (ctx.install_dir / rel).is_file():
                raise ValueError(f"its pinned {what} is not in its installation")
        mode = ctx.entry_point.id
        if mode == "view":
            return self._view(ctx)
        argv = [PYTHON, "-I", str(SHIM), "--node", str(ctx.install_dir / NODE),
                "--promptfoo", str(ctx.install_dir / PROMPTFOO), "--mode", mode,
                *(("--cloud",) if cloud_key(ctx) else ()),
                *(("--clean",) if mode == "judge" or ctx.as_check else ()),
                "--provider", provider_of(ctx) if mode not in MODEL_FREE else "",
                "--work", str(ctx.scratch / "promptfoo"), "--out", str(ctx.outputs_dir),
                "--preload", str(PRELOAD),
                "--timeout", str(max(60, ctx.entry_point.timeout_s - 120))]
        extra_ro: list[Path] = []
        more_env: dict[str, str] = {}
        hosts: tuple[str, ...] = ()
        patterns: tuple[str, ...] = ()
        if mode == "scan-model":
            argv += _scan_models(ctx, extra_ro, more_env)
        elif mode == "command":
            argv += _command(ctx, extra_ro)
        elif mode == "judge":
            task = ctx.inputs.get("task")
            if task is None or not Path(task).read_text(encoding="utf-8").strip():
                raise ValueError("promptfoo's judge needs a rubric (the task)")
            given = ctx.inputs.get("files")
            root = Path(given) if given is not None else ctx.workspace
            if not root.is_dir():
                raise ValueError(f"its files must be a folder: {root}")
            argv += ["--root", str(root), "--rubric", str(task)]
            extra_ro += [Path(task), *((root,) if root != ctx.workspace else ())]
        else:
            config = config_of(ctx)
            if config is None or not config.is_file():
                raise ValueError("there is no promptfooconfig.yaml to evaluate")
            argv += ["--root", str(config.parent), "--config", str(config),
                     *(("--top", str(ctx.workspace)) if config.is_relative_to(ctx.workspace) else ())]
            extra_ro += [config.parent] if config.parent != ctx.workspace else []
            # The remote test data its config names, reached through its way out, on the
            # accounts promptfoo reads it on; and a Google Sheet its outputPath names, written
            # too on the person's Google service account (beside Haskap's own results).
            hosts, patterns, keys = remote_hosts(ctx, config)
            more_env.update(keys)
            sheets = output_sheets(config) if mode == "eval" else []
            if sheets:
                import json as json_mod

                from harness.entries import accounts

                argv += ["--sheets", json_mod.dumps(sheets),
                         *(("--sheets-signed",) if "GOOGLE_APPLICATION_CREDENTIALS"
                           in accounts.files_for(ctx.entry.manifest) else ())]
        # The run's model: the judge's grader, and in "providers: run" the eval's every
        # provider and grader. Otherwise the eval's providers are the config's own, each on its
        # tool route (the manifest's tool_routes, set by harness.entries.run).
        on_run = mode == "judge" or (mode in ("eval", "dataset", "assertions", "redteam")
                                     and replaces(ctx))
        if mode in ("eval", "dataset", "assertions", "redteam") and on_run:
            argv += ["--replace"]
        if ctx.as_check and any((_home(ctx) / kept_by_project.MODELS).glob("*")):
            ctx.scratch.mkdir(parents=True, exist_ok=True)
            (ctx.scratch / MODELS_BEFORE).touch()
        if mode in ("eval", "redteam"):
            import json as json_mod

            argv += ["--options", json_mod.dumps(scanner.task_options(ctx, "promptfoo", REFUSED)),
                     "--formats", ",".join(formats_of(ctx))]
        if mode in ("dataset", "assertions") and ctx.inputs.get("task") is not None:
            # Its words: the dataset's instructions.
            argv += ["--rubric", str(ctx.inputs["task"])]
            extra_ro.append(Path(ctx.inputs["task"]))
        env = {**_env(ctx), **more_env,
               # The run's model at the proxy (provider_of), with the grant token (never a
               # key), where it is the one asked.
               **({"LITELLM_API_BASE": model_env.base_url(ctx),
                   "LITELLM_API_KEY": ctx.proxy_token} if on_run else {})}
        plan = scanner.plan(ctx, argv, env, ro=[SHIM.parent, INJAIL, *extra_ro],
                            chdir=ctx.scratch)
        return LaunchPlan(argv=plan.argv, env=plan.env, chdir=plan.chdir, ro=plan.ro,
                          rw=(*plan.rw, *_kept(ctx)), kept_databases=_databases(ctx),
                          hosts=hosts, host_patterns=patterns)

    # Returns: The launch of its web viewer on VIEW_PORT, on the evals kept in its home; an eval
    #   made there runs its providers on their tool routes, as an eval's do.
    def _view(self, ctx):
        argv = [PYTHON, "-I", str(SHIM), "--node", str(ctx.install_dir / NODE),
                "--promptfoo", str(ctx.install_dir / PROMPTFOO), "--mode", "view",
                "--port", str(VIEW_PORT), "--work", str(ctx.scratch / "promptfoo"),
                "--out", str(ctx.outputs_dir), "--preload", str(PRELOAD)]
        # The remote test data its evals name only as they run, when the task asks for it
        # ("remote tests: on"): the hosts of Google Sheets (public ones, and through Google's
        # Sheets API on the person's Google service account) and of their SharePoint site and
        # Azure Storage account where connected, for this run alone (recorded by the run).
        hosts, patterns, keys = remote_hosts(ctx, None, every=True) if remote_asked(ctx) \
            else ((), (), {})
        plan = scanner.plan(ctx, argv, {**_env(ctx), **keys}, ro=[SHIM.parent, INJAIL],
                            chdir=ctx.scratch)
        from adapters._shared.injail import ollama_api

        return LaunchPlan(argv=plan.argv, env=plan.env, chdir=plan.chdir, ro=plan.ro,
                          rw=(*plan.rw, *_kept(ctx)), kept_databases=_databases(ctx),
                          hosts=hosts, host_patterns=patterns,
                          # Haskap's Ollama API in its jail is not a page for the person.
                          preview_exclude=(ollama_api.PORT,))

    # Returns: Completed when it evaluated and its findings are SARIF; failed otherwise.
    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id == "view":
            from harness.entries.contract import Outcome

            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="promptfoo's viewer was served.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"promptfoo's viewer ended with status {returncode}.")
        if ctx.entry_point.id in ("dataset", "assertions"):
            from harness.entries.contract import Outcome

            made = ("new test cases (tests.yaml)" if ctx.entry_point.id == "dataset"
                    else "new assertions (assertions.yaml)")
            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail=f"promptfoo wrote {made}.")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"promptfoo's dataset generation exited with status "
                                  f"{returncode}.")
        if ctx.entry_point.id == "command":
            from harness.entries.contract import Outcome

            if returncode == 0 and not problems:
                return Outcome(status="completed", outputs=outputs,
                               detail="promptfoo's command ran (its output is output.txt).")
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail=f"promptfoo's command exited with status {returncode}.")
        if ctx.entry_point.id == "scan-model":
            return scanner.interpret(ctx, returncode, outputs, problems, name="ModelAudit",
                                     noun="issues",
                                     failed_why={NONE: "ModelAudit could not scan"})
        got = scanner.interpret(ctx, returncode, outputs, problems, name="promptfoo",
                                noun="failed tests",
                                failed_why={NONE: "promptfoo could not evaluate",
                                            NOTHING: "there was nothing to judge"})
        if ctx.as_check and ctx.entry_point.id in ("eval", "redteam") and got.status == "completed":
            got = dataclasses.replace(got, told=_own_code(ctx))
        return got


RUNNER = _Runner()
