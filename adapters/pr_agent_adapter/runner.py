# adapters/pr_agent_adapter/runner.py
# Purpose: How Haskap starts pr-agent (unmodified, from its pinned source with its own locked
#   dependencies) and reads how it ended. Everything is set through its documented
#   configuration: plain-diff mode on the run's change (shim/haskap_pr_agent.py), its model
#   through LiteLLM at Haskap's proxy with the run's grant token (never a key), no fallback
#   model, its own limits on a model's size (custom_model_max_tokens) for a model its table
#   does not list, LiteLLM's model map local, nothing published (it has no code host here).
#   Its update_changelog, add_docs and generate_labels tools, which its plain-diff mode does
#   not run, run on its local git provider: the working copy's committed branch against its
#   base, read from a clone of it in the run's scratch, each writing its result to the
#   outputs folder.
#   Its GitHub mode (the github entry point) runs its own CLI on the person's GitHub pull
#   request or issue (pr-agent --pr_url <url> <command>, --issue_url <url> similar_issue: the
#   task's "command:" line) on their GitHub account's token, reaching api.github.com alone
#   beside Haskap's proxy (and their Jira Cloud site, for its Jira ticket context, when they
#   connected their Jira account), through the run's one way out. Each write it makes to
#   GitHub is shown to the person first and sent only on their yes
#   (shim/haskap_pr_agent_github.py); "post: no" in the task is a dry run that posts nothing.
#   Its similar_issue tool keeps its LanceDB index of the repository's issues in the entry's
#   home, as upstream keeps it in ./lancedb, and makes its embeddings through Haskap's proxy;
#   or, by its pr_similar_issue.vectordb setting, its index in the person's Pinecone project
#   (their Pinecone account: api.pinecone.io and their index's own host) or Qdrant (their
#   Qdrant server's account, or a Qdrant Cloud cluster a "qdrant:" line names).
#   On their GitHub Enterprise Server (its github-enterprise account) in place of github.com:
#   its github.base_url https://<host>/api/v3, the server reached on its own port through the
#   run's way out (manifest network.account_ports). Its Linear and Asana ticket context on
#   their Linear and Asana accounts (api.linear.app, app.asana.com). Its progress comments
#   (its publish_output_progress, on as upstream has it) are writes like any other: each is
#   shown first, and one the person keeps back is left out as upstream leaves it out when
#   they are off.
#   Its pull-request mode (the pull-request entry point) does the same on the person's other code
#   hosts, the one the URL names among those they connected: a GitLab merge request (gitlab.com or
#   their own server), a Bitbucket Cloud or Data Center, Gitea or Forgejo, Azure DevOps (or its
#   server) or AWS CodeCommit pull request, or a Gerrit change, each on their account there and each
#   write asked first (shim/haskap_pr_agent_hosts.py).
# Used by: harness.entries.run (loaded from this file as RUNNER).

from __future__ import annotations

import re
import sys
from pathlib import Path

from adapters._shared import model_env
from harness.entries.contract import LaunchPlan, Outcome

HERE = Path(__file__).resolve().parent
# The context a model is taken to have when pr-agent's own table does not list it.
CONTEXT_TOKENS = 128000


def _protocol(model: str) -> str:
    from harness import providers
    from harness.providers import wire

    a = providers.adapter_of(model)
    return wire.protocol_of(a.id) if a is not None else wire.OPENAI_CHAT


# Its tools, by entry point: what each does to the change, in words.
TOOLS = {"review": "reviewed", "describe": "described", "improve": "suggested improvements to",
         "ask": "answered a question about",
         # Its tools on its local git provider (the working copy's branch against its base).
         "changelog": "wrote the changelog entry of", "docs": "wrote documentation for",
         "labels": "suggested labels for"}


# Its settings sections a task's "pr-agent:" line may not set: its provider, keys and models
# (the run's), where it would publish, and where its similar_issue tool keeps its index.
REFUSED_SECTIONS = ("config", "openai", "anthropic", "litellm", "azure", "aws", "google",
                    "github", "gitlab", "bitbucket", "gitea", "gerrit", "azure_devops",
                    "codecommit", "local", "pr_help", "jira", "linear", "secrets", "ollama",
                    "groq", "xai", "deepseek", "huggingface", "vertexai", "openrouter",
                    "lancedb", "pinecone", "qdrant", "plain_diff", "github_app",
                    "github_action_config", "asana")


# Returns: (the branch the task's "base:" line names, or "", its settings from "pr-agent:"
#   lines, each --section.key=value).
# Errors: ValueError for a setting that is not --section.key=value, or one of a section the
#   run sets.
def task_settings(ctx) -> tuple[str, list[str]]:
    import re

    from adapters._shared import scanner

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*base:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
    base = m.group(1) if m else ""
    if base.startswith("-"):
        raise ValueError(f"{base!r} is not a branch")
    settings = scanner.task_options(ctx, "pr-agent")
    for a in settings:
        got = re.fullmatch(r"--([a-z_]+)\.([a-z_]+)=(.*)", a, re.DOTALL)
        if not got:
            raise ValueError(f"a pr-agent: line gives its settings as --section.key=value, not "
                             f"{a!r}")
        if got.group(1) in REFUSED_SECTIONS:
            raise ValueError(f"its {got.group(1)} settings are the run's")
    return base, settings


# Its GitHub mode (the github entry point): the one host it reaches beside Haskap's proxy.
GITHUB_API = "api.github.com"
GITHUB_POINT = "github"
# Its mode on the person's other code hosts (the pull-request entry point).
HOSTS_POINT = "pull-request"
# What it runs on: a pull request or an issue on github.com, or on the person's GitHub
# Enterprise Server (its URL as pr-agent takes it): its host (and port), and its kind.
TARGET_URL = re.compile(r"https://([A-Za-z0-9.-]+(?::\d{1,5})?)/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
                        r"/(pull|issues)/\d+/?")
PR_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/pull/\d+/?")
ISSUE_URL = re.compile(r"https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/\d+/?")
# Its Linear and Asana ticket context (pr_agent/tools/ticket_pr_compliance_check.py): the one
# host each reaches, LINEAR_API_URL and ASANA_TASK_API_URL's.
LINEAR_API = "api.linear.app"
ASANA_API = "app.asana.com"
# Its Pinecone backend's control plane (the SDK's default host); its index's data plane is
# the host Pinecone gives the index (the person's Pinecone account names it).
PINECONE_API = "api.pinecone.io"
PINECONE_HOST = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,200}[a-z0-9])?(?:\.[a-z0-9-]{1,63})*"
                           r"\.pinecone\.io")
# The index similar_issue keeps in Pinecone (pr_similar_issue.py: self.index_name).
PINECONE_INDEX = "codium-ai-pr-agent-issues"


# Returns: "<host>" or "<host>:<port>" of the person's GitHub Enterprise Server, from their
#   github-enterprise account ``saved`` (lower case), or "" when it is not connected.
# Errors: ValueError for a host or port that is not one.
def enterprise_host(saved: dict) -> str:
    host = saved.get("GH_HOST", "").strip().lower().rstrip("/")
    if not host or not saved.get("GH_ENTERPRISE_TOKEN", "").strip():
        return ""
    host = host.removeprefix("https://").rstrip(".")
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?", host) or host == "github.com":
        raise ValueError(f"your GitHub Enterprise account's host {host!r} is not a server's "
                         "host name (github.example.com)")
    port = saved.get("GH_PORT", "").strip()
    if port and (not port.isdigit() or not 1 <= int(port) <= 65535):
        raise ValueError(f"your GitHub Enterprise account's port {port!r} is not a port")
    return f"{host}:{int(port)}" if port and int(port) != 443 else host


# Returns: pr-agent's github.base_url for the server at ``where`` ("<host>[:<port>]"): GitHub
#   Enterprise Cloud's api.<subdomain>.ghe.com for a ghe.com host, else /api/v3 on the server
#   (pr-agent's _html_base_url reads its pages' address back from either).
def enterprise_api(where: str) -> str:
    if where.endswith(".ghe.com"):
        return f"https://api.{where}"
    return f"https://{where}/api/v3"
# Its commands on a pull request (pr_agent/agent/command_registry.py COMMAND_SPECS), and the one
# it runs on an issue.
PR_COMMANDS = ("review", "review_pr", "auto_review", "answer", "describe", "describe_pr",
               "improve", "improve_code", "ask", "ask_question", "ask_line", "update_changelog",
               "config", "settings", "help", "add_docs", "generate_labels")
ISSUE_COMMANDS = ("similar_issue",)
# Where each command takes the task's words as its extra instructions (ask takes them as its
# question when its command line gives none).
GITHUB_EXTRA = {"review": "pr_reviewer", "review_pr": "pr_reviewer",
                "auto_review": "pr_reviewer", "describe": "pr_description",
                "describe_pr": "pr_description", "improve": "pr_code_suggestions",
                "improve_code": "pr_code_suggestions",
                "update_changelog": "pr_update_changelog", "add_docs": "pr_add_docs",
                "generate_labels": "pr_description"}
# Its own Jira Cloud ticket context (its [jira] settings, from the person's Jira account): a
# site name as its _jira_cloud_base_url accepts one, and a scoped token's cloud ID.
JIRA_SITE = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.IGNORECASE)
JIRA_CLOUD_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                           re.IGNORECASE)
JIRA_KEYS = ("JIRA__JIRA_SITE", "JIRA__JIRA_API_EMAIL", "JIRA__JIRA_API_TOKEN",
             "JIRA__CLOUD_ID", "JIRA__PROJECT_KEYS", "JIRA__JIRA_REQUIREMENTS_FIELD")


# Settings of a refused section its GitHub mode's task may still set: its progress comments
# (on, as upstream has them; each is shown first like its other posts).
GITHUB_SETTINGS = (("config", "publish_output_progress"),)
# Its similar_issue tool's vector databases (pr_similar_issue.vectordb).
VECTORDBS = ("lancedb", "pinecone", "qdrant")


# Returns: Its settings arguments ``args`` checked: each --section.key=value (or its own
#   --extended), none of a section the run sets (but GITHUB_SETTINGS), its vectordb one it
#   has; other words (a question) as they are.
# Errors: ValueError naming the first that is not.
def checked_settings(args: list[str]) -> list[str]:
    for a in args:
        if not a.startswith("-") or a == "--extended":
            continue
        got = re.fullmatch(r"--([a-z_]+)\.([a-z_]+)=(.*)", a, re.DOTALL)
        if not got:
            raise ValueError(f"pr-agent's settings are given as --section.key=value, not {a!r}")
        if got.group(1) in REFUSED_SECTIONS and (got.group(1), got.group(2)) \
                not in GITHUB_SETTINGS:
            raise ValueError(f"its {got.group(1)} settings are the run's")
        if (got.group(1), got.group(2)) == ("pr_similar_issue", "vectordb") \
                and got.group(3).strip().strip("'\"").lower() not in VECTORDBS:
            raise ValueError("its pr_similar_issue.vectordb is lancedb, pinecone or qdrant")
    return args


# Returns: The vector database its settings ``args`` name for similar_issue (the last
#   --pr_similar_issue.vectordb=, else its own default, lancedb).
def vectordb(args: list[str]) -> str:
    got = [a.split("=", 1)[1].strip().strip("'\"").lower() for a in args
           if a.startswith("--pr_similar_issue.vectordb=")]
    return got[-1] if got else "lancedb"


# Returns: (the task's text; the URL its "command:" line names; the flag naming it, --pr_url or
#   --issue_url, "" for none; its --config-branch, or ""; the words after them, the command first).
#   ``example`` is a command: line of the entry point, shown when the task has none.
# Errors: ValueError for a task with no command: line, or one that gives an option the run sets.
def command_line(ctx, example: str) -> tuple[str, str, str, str, list[str]]:
    import shlex

    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*command:\s*(.+?)\s*$", text, re.MULTILINE | re.IGNORECASE)
    if not m:
        raise ValueError(f"its {ctx.entry_point.id} entry point needs a command: line (command: "
                         f"{example})")
    try:
        words = shlex.split(m.group(1))
    except ValueError as exc:
        raise ValueError(f"the task's command: line cannot be read: {exc}") from None
    if words[:1] in (["pr-agent"], ["pr_agent"]):
        words = words[1:]
    url, kind, branch = "", "", ""
    while words and words[0].startswith("-"):
        flag, eq, value = words[0].partition("=")
        if flag not in ("--pr_url", "--issue_url", "--config-branch"):
            raise ValueError(f"its command: line gives {flag}, which is not offered here (only "
                             "--pr_url, --issue_url and --config-branch)")
        words.pop(0)
        if not eq:
            if not words:
                raise ValueError(f"{flag} needs a value")
            value = words.pop(0)
        if flag == "--config-branch":
            branch = value
        else:
            url, kind = value, flag
    if not words:
        raise ValueError("its command: line names no pr-agent command (review, describe, "
                         "improve, ask, update_changelog, similar_issue...)")
    return text, url, kind, branch, [words[0].lstrip("/").lower(), *words[1:]]


# Returns: ``rest`` (the command's own arguments) with the task's "pr-agent:" settings, each checked,
#   and its words as the command's extra instructions, or as ask's question when it has none.
# Errors: ValueError (checked_settings).
def with_words(ctx, text: str, command: str, rest: list[str]) -> list[str]:
    from adapters._shared import scanner

    rest = checked_settings([*rest, *checked_settings(scanner.task_options(ctx, "pr-agent"))])
    words_of_task = "\n".join(
        line for line in text.splitlines()
        if not re.match(r"\s*(command|post|pr-agent|base|qdrant)\s*:", line,
                        re.IGNORECASE)).strip()
    if words_of_task:
        if command in ("ask", "ask_question") and not any(not a.startswith("-") for a in rest):
            rest.append(words_of_task[:4000])
        elif command in GITHUB_EXTRA:
            rest.append(f"--{GITHUB_EXTRA[command]}.extra_instructions={words_of_task[:4000]}")
    return rest


# Returns: Whether the task asks for a dry run ("post: no": nothing is posted, nothing asked).
def dry_run(text: str) -> bool:
    return bool(re.search(r"^\s*post:\s*(no|false|off)\s*$", text, re.MULTILINE | re.IGNORECASE))


# Returns: (pr-agent's arguments for the task's "command:" line: --pr_url=<url> or
#   --issue_url=<url>, its --config-branch if given, its command and the command's own
#   arguments, with the task's "pr-agent:" settings and its words as the command's extra
#   instructions or question; whether the task asks for a dry run, "post: no").
#   ``enterprise`` is the person's GitHub Enterprise Server ("<host>[:<port>]", or ""): a
#   pull request or issue there is taken as on github.com.
# Errors: ValueError for a task with no command: line, a URL that is not a github.com (or
#   their server's) pull request or issue, a command pr-agent does not run on it, or an
#   option the run sets.
def github_command(ctx, enterprise: str = "") -> tuple[list[str], bool]:
    text, url, kind, branch, (command, *rest) = command_line(
        ctx, "--pr_url=https://github.com/<owner>/<repo>/pull/<n> review")
    got = TARGET_URL.fullmatch(url) if kind else None
    on = (got.group(1).lower() if got else "").removesuffix(":443")
    where = "github.com" + (f" or {enterprise}" if enterprise else "")
    if kind == "--pr_url":
        if not got or got.group(2) != "pull" or on not in ("github.com", enterprise or "-"):
            raise ValueError(f"{url!r} is not a {where} pull request "
                             "(https://github.com/<owner>/<repo>/pull/<n>)")
        if command not in PR_COMMANDS:
            raise ValueError(f"pr-agent does not run {command!r} on a pull request")
    elif kind == "--issue_url":
        if not got or got.group(2) != "issues" or on not in ("github.com", enterprise or "-"):
            raise ValueError(f"{url!r} is not a {where} issue "
                             "(https://github.com/<owner>/<repo>/issues/<n>)")
        if command not in ISSUE_COMMANDS:
            raise ValueError(f"pr-agent runs only similar_issue on an issue, not {command!r}")
    else:
        raise ValueError("its command: line names no pull request or issue (--pr_url=<url> "
                         "or --issue_url=<url>)")
    rest = with_words(ctx, text, command, rest)
    # A "qdrant:" line picks its Qdrant backend for similar_issue when no setting names one.
    if command in ISSUE_COMMANDS and re.search(r"^\s*qdrant:", text, re.MULTILINE | re.IGNORECASE) \
            and not any(a.startswith("--pr_similar_issue.vectordb=") for a in rest):
        rest.append("--pr_similar_issue.vectordb=qdrant")
    return [f"{kind}={url.rstrip('/')}", *((f"--config-branch={branch}",) if branch else ()),
            command, *rest], dry_run(text)


# Returns: (the hosts its GitHub mode reaches beyond Haskap's proxy, the environment that
#   signs it in: the person's GitHub token under its account's own variable, which the shim
#   gives pr-agent as its github.user_token, and their Jira Cloud account's settings by
#   pr-agent's own names when they connected it; their Linear and Asana keys under their
#   accounts' own variables, which the shim gives pr-agent as its linear.api_token and
#   asana.api_token). On their GitHub Enterprise Server (``args``' URL there): their token
#   on it and pr-agent's github.base_url for it, the server reached through the account's
#   service host (network.account_ports), not a host here.
# Errors: ValueError when the account its URL needs is not connected, or their Jira site is
#   not a Jira Cloud site name.
def github_account(ctx, args: list[str] | None = None) -> tuple[tuple[str, ...], dict[str, str]]:
    from harness.entries import accounts

    saved = accounts.env_for(ctx.entry.manifest)
    enterprise = enterprise_host(saved)
    url = next((a.split("=", 1)[1] for a in args or () if a.startswith(("--pr_url=",
                                                                          "--issue_url="))), "")
    got = TARGET_URL.fullmatch(url)
    on = (got.group(1).lower() if got else "").removesuffix(":443")
    if enterprise and on == enterprise:
        hosts: list[str] = []
        env = {"GH_ENTERPRISE_TOKEN": saved["GH_ENTERPRISE_TOKEN"],
               "GITHUB__BASE_URL": enterprise_api(enterprise)}
        if enterprise.endswith(".ghe.com"):
            # GitHub Enterprise Cloud's API host, beside its own (its account's service host).
            hosts.append(f"api.{enterprise}")
    else:
        if not saved.get("GH_TOKEN"):
            raise ValueError("pr-agent's GitHub mode needs your GitHub account: connect it on "
                             "pr-agent's page")
        hosts, env = [GITHUB_API], {"GH_TOKEN": saved["GH_TOKEN"],
                                    "GITHUB__BASE_URL": f"https://{GITHUB_API}"}
    more, keys = tickets(saved)
    return (*hosts, *more), {**env, **keys}


# Returns: (the hosts, the environment) of its ticket context on the person's connected accounts: their
#   Jira Cloud site, Linear and Asana.
# Errors: ValueError when their Jira account's site or cloud ID is not one.
def tickets(saved: dict) -> tuple[tuple[str, ...], dict[str, str]]:
    hosts: list[str] = []
    env: dict[str, str] = {}
    jira = {k: saved[k].strip() for k in JIRA_KEYS if saved.get(k, "").strip()}
    if {"JIRA__JIRA_SITE", "JIRA__JIRA_API_EMAIL", "JIRA__JIRA_API_TOKEN"} <= set(jira):
        site, cloud = jira["JIRA__JIRA_SITE"], jira.get("JIRA__CLOUD_ID", "")
        if not JIRA_SITE.fullmatch(site):
            raise ValueError(f"your Jira account's site {site!r} is not a Jira Cloud site "
                             "name (the <site> in https://<site>.atlassian.net)")
        if cloud and not JIRA_CLOUD_ID.fullmatch(cloud):
            raise ValueError("your Jira account's cloud ID is not a UUID")
        # With a cloud ID its requests go to Atlassian's API gateway; else to the site.
        hosts.append("api.atlassian.com" if cloud else f"{site.lower()}.atlassian.net")
        env.update(jira)
    # Its Linear ticket context: the person's Linear personal API key (their linear account,
    # which Codex Security reads under its own variable), sent as upstream sends it.
    if saved.get("CODEX_SECURITY_LINEAR_API_KEY", "").strip():
        hosts.append(LINEAR_API)
        env["CODEX_SECURITY_LINEAR_API_KEY"] = saved["CODEX_SECURITY_LINEAR_API_KEY"]
    # Its Asana ticket context: their Asana personal access token, as its asana.api_token.
    if saved.get("ASANA__API_TOKEN", "").strip():
        hosts.append(ASANA_API)
        env["ASANA__API_TOKEN"] = saved["ASANA__API_TOKEN"]
    return tuple(hosts), env


# Returns: (the hosts its similar_issue's vector database ``db`` reaches, the environment that
#   points pr-agent at it): Pinecone on the person's Pinecone account (its API
#   key under the account's own variable, its cloud and region, api.pinecone.io and the host
#   their index has, once Pinecone made it); Qdrant on their Qdrant server's account (its
#   address as pr-agent's qdrant.url, reached as the account's service host) or on the Qdrant
#   Cloud cluster a "qdrant: https://<cluster>" line names (443, their Qdrant key); LanceDB
#   in the entry's home (nothing).
# Errors: ValueError when the account it needs is not connected, or an address is not one.
def vector_store(ctx, db: str) -> tuple[tuple[str, ...], dict[str, str]]:
    from urllib.parse import urlsplit

    from harness.entries import accounts

    if db == "lancedb":
        return (), {}
    saved = accounts.env_for(ctx.entry.manifest)
    if db == "pinecone":
        key = saved.get("PINECONE_API_KEY", "").strip()
        if not key:
            raise ValueError("its Pinecone index needs your Pinecone account: connect it on "
                             "pr-agent's page")
        env = {"PINECONE_API_KEY": key}
        for var, name in (("PINECONE_CLOUD", "PINECONE__CLOUD"),
                          ("PINECONE_REGION", "PINECONE__REGION")):
            value = saved.get(var, "").strip()
            if value:
                if not re.fullmatch(r"[a-z0-9-]{1,40}", value):
                    raise ValueError(f"your Pinecone account's {var.split('_')[1].lower()} "
                                     f"{value!r} is not one")
                env[name] = value
        hosts = [PINECONE_API]
        index = saved.get("PINECONE_INDEX_HOST", "").strip().lower()
        index = index.removeprefix("https://").rstrip("/")
        if index:
            if not PINECONE_HOST.fullmatch(index):
                raise ValueError(f"your Pinecone account's index host {index!r} is not a "
                                 "Pinecone index's host (<index>-<id>.svc.<region>.pinecone.io)")
            hosts.append(index)
            env["HASKAP_PINECONE_INDEX_HOST"] = index
        return tuple(hosts), env
    # Qdrant: the "qdrant:" line, else the person's Qdrant server's account.
    task = ctx.inputs.get("task")
    text = Path(task).read_text(encoding="utf-8") if task is not None else ""
    m = re.search(r"^\s*qdrant:\s*(\S+)\s*$", text, re.MULTILINE | re.IGNORECASE)
    where = m.group(1) if m else "server"
    if where.lower() == "server":
        url = saved.get("QDRANT_SERVER_URL", "").strip().rstrip("/")
        if not url:
            raise ValueError("its Qdrant index needs your Qdrant server's account (or a "
                             "qdrant: https://<cluster> line for a Qdrant Cloud cluster)")
        try:
            u = urlsplit(url)
            port = u.port
        except ValueError:
            u, port = None, None
        if u is None or u.scheme not in ("http", "https") or not u.hostname \
                or u.path not in ("", "/"):
            raise ValueError(f"your Qdrant server's address {url!r} is not an http(s) address")
        if port is None:
            # (qdrant-client would take 6333 for an address without one; Haskap reaches the
            # port the address names, so it names it.)
            raise ValueError("your Qdrant server account's address needs its port "
                             "(http://localhost:6333, or https://<cluster>:6333)")
        env = {"QDRANT__URL": url}
        if saved.get("QDRANT_SERVER_API_KEY", "").strip():
            env["QDRANT_SERVER_API_KEY"] = saved["QDRANT_SERVER_API_KEY"]
        return (), env
    try:
        u = urlsplit(where)
        port = u.port
    except ValueError:
        u, port = None, -1
    if u is None or u.scheme != "https" or port not in (None, 443) or not u.hostname \
            or u.path not in ("", "/"):
        raise ValueError("a qdrant: line is server (your Qdrant server's account) or a Qdrant "
                         f"Cloud cluster's https address on port 443, not {where!r}")
    host = u.hostname.lower()
    env = {"QDRANT__URL": f"https://{host}:443"}
    if saved.get("QDRANT_API_KEY", "").strip():
        env["QDRANT_API_KEY"] = saved["QDRANT_API_KEY"]
    return (host,), env


# How each code host's URLs name what pr-agent runs on (the entry point pull-request).
CODECOMMIT = re.compile(r"([a-z]{2}-(?:gov-)?[a-z]+-\d)\.console\.aws\.amazon\.com")
GERRIT_REF = re.compile(r"([A-Za-z0-9][A-Za-z0-9._/-]*):(refs/changes/\d{2}/\d+/\d+)")
GERRIT_PAGE = re.compile(r"/c/([A-Za-z0-9][A-Za-z0-9._/-]*)/\+/(\d+)/(\d+)/?")
# Its commands that work on any code host (help and similar_issue read GitHub's own).
HOST_COMMANDS = tuple(c for c in PR_COMMANDS if c != "help")


# Returns: "<host>" or "<host>:<port>" of the server an account's address ``given`` names (a bare
#   host too, with the account's ``port``), lower case, without a scheme's own port.
# Errors: ValueError for one that is no address, saying ``whose`` it is.
def server_of(given: str, whose: str, port: str = "") -> str:
    from urllib.parse import urlsplit

    try:
        u = urlsplit(given if "://" in given else f"https://{given}")
        at = u.port or (int(port) if port else None)
    except ValueError:
        u, at = None, None
    if u is None or not u.hostname or u.username or not re.fullmatch(r"[a-z0-9.:-]+", u.hostname):
        raise ValueError(f"your {whose} account's address {given!r} is not a server's address")
    own = {"https": 443, "http": 80, "ssh": 22}.get(u.scheme)
    return u.hostname if at in (None, own) else f"{u.hostname}:{at}"


# Returns: (pr-agent's arguments, whether the task asks for a dry run, the hosts it reaches beside the
#   person's own servers, its environment) for the task's "command:" line on a merge or pull request
#   of one of the person's code hosts: the provider pr-agent runs with, that host's address and the
#   person's token on it, by pr-agent's own setting names.
# Errors: ValueError for a task with no command: line, a command pr-agent does not run there, a page
#   that is on none of the hosts they connected, or a setting the run sets.
def host_command(ctx) -> tuple[list[str], bool, tuple[str, ...], dict[str, str]]:
    from harness.entries import accounts

    text, url, kind, branch, (command, *rest) = command_line(
        ctx, "--pr_url=https://gitlab.com/<group>/<project>/-/merge_requests/<n> review")
    if kind != "--pr_url":
        raise ValueError("its command: line names the merge or pull request to run on "
                         "(--pr_url=<url>); similar_issue runs on GitHub issues, with the github "
                         "entry point")
    if command not in HOST_COMMANDS:
        raise ValueError(f"pr-agent does not run {command!r} on a pull request there")
    saved = {k: str(v).strip() for k, v in accounts.env_for(ctx.entry.manifest).items()}
    provider, url, hosts, env = code_host(url.rstrip("/"), saved)
    more = tickets(saved)
    hosts, env = (*hosts, *more[0]), {**env, **more[1]}
    rest = with_words(ctx, text, command, rest)
    env.update(HASKAP_CODE_HOST=provider, CONFIG__GIT_PROVIDER=provider)
    return [f"--pr_url={url}", *((f"--config-branch={branch}",) if branch else ()), command,
            *rest], dry_run(text), hosts, env


# Returns: (pr-agent's provider, the address as pr-agent takes it, the hosts of the service itself,
#   the environment that signs it in) for ``url`` on one of the hosts in the person's accounts
#   ``saved``. Their own servers are reached as their accounts' service hosts (network.account_ports).
#   (Their files, a server's own certificate authority and the Gerrit key, are given to the run by
#   Haskap itself, under their fields' names.)
# Errors: ValueError when it is on none of them.
def code_host(url: str, saved: dict) -> tuple[str, str, tuple[str, ...], dict[str, str]]:
    from urllib.parse import urlsplit

    ref = GERRIT_REF.fullmatch(url)
    try:
        u = urlsplit("" if ref else url)
        on = server_of(f"{u.scheme}://{u.netloc}", "") if u.netloc else ""
    except ValueError:
        u, on = urlsplit(""), ""
    if not ref and (u.scheme not in ("http", "https") or not on):
        raise ValueError(f"{url!r} is not the address of a merge or pull request")
    gerrit = saved.get("GERRIT_URL", "")
    page = GERRIT_PAGE.fullmatch(u.path)
    if ref or page:
        if not gerrit or not saved.get("GERRIT_USER"):
            raise ValueError("a Gerrit change needs your Gerrit account: connect it on pr-agent's page")
        at = urlsplit(gerrit if "://" in gerrit else f"ssh://{gerrit}")
        server_of(at.geturl(), "Gerrit")
        if at.scheme != "ssh" or not at.port:
            raise ValueError("your Gerrit account's address is its ssh one, with its port "
                             "(ssh://gerrit.example.com:29418)")
        if page and u.hostname != at.hostname:
            raise ValueError(f"{url!r} is not on your Gerrit server ({at.hostname})")
        if page:
            project, change, patchset = page.groups()
            url = f"{project}:refs/changes/{int(change) % 100:02d}/{change}/{patchset}"
        env = {"GERRIT__URL": f"ssh://{at.hostname}:{at.port}",
               "GERRIT__USER": saved["GERRIT_USER"],
               **({"GERRIT_HOST_KEY": saved["GERRIT_HOST_KEY"]} if saved.get("GERRIT_HOST_KEY")
                  else {})}
        if saved.get("GERRIT_PATCH_SERVER_URL"):
            env["GERRIT__PATCH_SERVER_ENDPOINT"] = saved["GERRIT_PATCH_SERVER_URL"]
            env["GERRIT__PATCH_SERVER_TOKEN"] = saved.get("GERRIT_PATCH_SERVER_TOKEN", "")
        return "gerrit", url, (), env
    region = CODECOMMIT.fullmatch(on)
    if region and "/codecommit/" in u.path:
        if not saved.get("AWS_ACCESS_KEY_ID"):
            raise ValueError("a CodeCommit pull request needs your AWS account: connect it on "
                             "pr-agent's page")
        return "codecommit", url, (f"codecommit.{region.group(1)}.amazonaws.com",), {
            **{k: saved[k] for k in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                                     "AWS_SESSION_TOKEN") if saved.get(k)},
            "AWS_DEFAULT_REGION": region.group(1)}
    if "/merge_requests/" in u.path:
        where = server_of(saved.get("GITLAB_HOST") or "gitlab.com", "GitLab",
                          saved.get("GITLAB_PORT", ""))
        if saved.get("GITLAB_TOKEN") and on == where:
            return ("gitlab", url, ("gitlab.com",) if where == "gitlab.com" else (),
                    {"GITLAB__URL": f"{u.scheme}://{u.netloc}",
                     "GITLAB__PERSONAL_ACCESS_TOKEN": saved["GITLAB_TOKEN"]})
        raise ValueError(f"{url!r} is not on the GitLab you connected" if saved.get("GITLAB_TOKEN")
                         else "a merge request needs your GitLab account: connect it on "
                              "pr-agent's page")
    if "/pullrequest/" in u.path:
        org = saved.get("AZURE_DEVOPS_ORG_URL", "").rstrip("/")
        if saved.get("AZURE_DEVOPS_PAT") and org and f"{url}/".lower().startswith(f"{org}/".lower()):
            # (An organisation's services may answer from its older address.)
            name = urlsplit(org).path.strip("/") if on == "dev.azure.com" else ""
            older = (f"{name.lower()}.visualstudio.com",) if re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9-]{0,61}", name) else ()
            return "azure", url, older, {"AZURE_DEVOPS__ORG": org,
                                         "AZURE_DEVOPS__PAT": saved["AZURE_DEVOPS_PAT"]}
        raise ValueError(f"{url!r} is not in the Azure DevOps organisation you connected" if org
                         else "an Azure DevOps pull request needs your Azure DevOps account: "
                              "connect it on pr-agent's page")
    if "/pull-requests/" in u.path:
        where = server_of(saved.get("BITBUCKET_HOST") or "bitbucket.org", "Bitbucket",
                          saved.get("BITBUCKET_PORT", ""))
        token, email = saved.get("BITBUCKET_TOKEN", ""), saved.get("BITBUCKET_USERNAME", "")
        if token and on == where == "bitbucket.org":
            import base64

            basic = base64.b64encode(f"{email}:{token}".encode()).decode()
            return "bitbucket", url, ("api.bitbucket.org", "bitbucket.org"), (
                {"BITBUCKET__AUTH_TYPE": "basic", "BITBUCKET__BASIC_TOKEN": basic} if email
                else {"BITBUCKET__AUTH_TYPE": "bearer", "BITBUCKET__BEARER_TOKEN": token})
        if token and on == where:
            return "bitbucket_server", url, (), {
                "BITBUCKET_SERVER__URL": f"{u.scheme}://{u.netloc}",
                "BITBUCKET_SERVER__BEARER_TOKEN": token}
        raise ValueError(f"{url!r} is not on the Bitbucket you connected" if token
                         else "a Bitbucket pull request needs your Bitbucket account: connect it "
                              "on pr-agent's page")
    if "/pulls/" in u.path:
        base = saved.get("GITEA_URL", "").rstrip("/")
        if saved.get("GITEA_TOKEN") and base and f"{url}/".lower().startswith(f"{base}/".lower()):
            return "gitea", url, (), {"GITEA__URL": base,
                                      "GITEA__PERSONAL_ACCESS_TOKEN": saved["GITEA_TOKEN"]}
        raise ValueError(f"{url!r} is not on the Gitea server you connected" if base
                         else "a Gitea pull request needs your Gitea account: connect it on "
                              "pr-agent's page")
    raise ValueError(f"{url!r} is not a GitLab merge request, a Bitbucket, Gitea, Azure DevOps or "
                     "CodeCommit pull request, or a Gerrit change (a GitHub one runs with the github "
                     "entry point)")


# Returns: What it needs on Windows: this computer's git (host_git.git_binary) named to its
#   shim (HASKAP_GIT) and to GitPython, which its local git provider reads the clone with; and
#   Python's UTF-8 mode, as its output (emoji among it) is written to the jail's pipe, which
#   Python would otherwise write in the ANSI code page (pr-agent then fails its review); and
#   its tokenizer files (windows_tiktoken).
def _windows_env(ctx) -> dict[str, str]:
    from harness.runtime import host_git

    git = host_git.git_binary()
    return {"HASKAP_GIT": git, "GIT_PYTHON_GIT_EXECUTABLE": git, "PYTHONUTF8": "1",
            **windows_tiktoken(ctx.install_dir, ctx.scratch)}


# Returns: {its tokenizer folder, named to tiktoken and to LiteLLM} on Windows, where LiteLLM's
#   wheel (win_amd64) bundles its tiktoken files (cl100k_base, o200k_base...) with CRLF line
#   endings: tiktoken finds them failing its hash and downloads them instead, which the jail
#   has no way to. Their LF copies in the run's scratch, which tiktoken's hash then matches
#   (LiteLLM sets TIKTOKEN_CACHE_DIR to its own folder unless CUSTOM_TIKTOKEN_CACHE_DIR names
#   another). {} without the folder.
def windows_tiktoken(install_dir: Path, scratch: Path) -> dict[str, str]:
    from harness.entries import install

    found = [p / "litellm" / "litellm_core_utils" / "tokenizers"
             for p in install.venv_site_packages(Path(install_dir) / "venv")]
    found = [p for p in found if p.is_dir()]
    if not found:
        return {}
    dest = Path(scratch) / "tiktoken"
    dest.mkdir(parents=True, exist_ok=True)
    for f in found[0].iterdir():
        # (tiktoken names each file by the SHA-1 of its URL.)
        if f.is_file() and len(f.name) == 40:
            (dest / f.name).write_bytes(f.read_bytes().replace(b"\r\n", b"\n"))
    return {"TIKTOKEN_CACHE_DIR": str(dest), "CUSTOM_TIKTOKEN_CACHE_DIR": str(dest)}


class _Runner:

    def prepare(self, ctx):
        if ctx.entry_point.id == GITHUB_POINT:
            return self._github(ctx)
        if ctx.entry_point.id == HOSTS_POINT:
            return self._pull_request(ctx)
        from harness.entries import install

        tool = ctx.entry_point.id if ctx.entry_point.id in TOOLS else "review"
        python = install.venv_python(ctx.install_dir / "venv")
        out, scratch = ctx.outputs_dir, ctx.scratch
        argv = [str(python), "-I", str(HERE / "shim" / "haskap_pr_agent.py"), tool,
                str(ctx.workspace), str(out), str(scratch)]
        diff, task = ctx.inputs.get("diff"), ctx.inputs.get("task")
        if diff is not None:
            argv += ["--diff", str(diff)]
        if task is not None:
            argv += ["--task", str(task)]
            base_branch, settings = task_settings(ctx)
            if base_branch:
                argv += ["--base", base_branch]
            argv += [f"--setting={x}" for x in settings]
        env = self._env(ctx)
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", ctx.workspace,
              *((Path(diff),) if diff is not None else ()),
              *((Path(task),) if task is not None else ())]
        interpreter = install.interpreter_root(ctx.install_dir)
        if interpreter is not None:
            ro.append(interpreter)
        return LaunchPlan(argv=tuple(argv), env=env, chdir=ctx.workspace, ro=tuple(ro),
                          rw=(out, scratch))

    # Returns: The environment every run of it has: its pinned source, its model through
    #   LiteLLM at Haskap's proxy on the run's grant (never a key), no fallback model, its
    #   limits for a model its table does not list, no progress comments.
    def _env(self, ctx) -> dict[str, str]:
        base = model_env.base_url(ctx)
        scratch = ctx.scratch
        return {
            "HOME": str(scratch), "TMPDIR": str(scratch), "LANG": "C.UTF-8", "TERM": "dumb",
            "NO_COLOR": "1", "PYTHONDONTWRITEBYTECODE": "1",
            # pr-agent itself from its pinned source, read-only (its shims are -I; they start
            # or load it with this path).
            "PYTHONPATH": str(ctx.entry.source_dir),
            "CONFIG__MODEL": model_env.litellm_model(ctx, _protocol(ctx.model)),
            "CONFIG__FALLBACK_MODELS": "[]",
            "CONFIG__CUSTOM_MODEL_MAX_TOKENS": str(CONTEXT_TOKENS),
            "CONFIG__PUBLISH_OUTPUT_PROGRESS": "false",
            # The grant token for whichever provider LiteLLM's route is (never a key), and
            # Haskap's proxy as the endpoint.
            "OPENAI__KEY": ctx.proxy_token, "OPENAI__API_BASE": base,
            "ANTHROPIC__KEY": ctx.proxy_token, "ANTHROPIC_API_BASE": base,
            "ANTHROPIC_BASE_URL": base,
            "LITELLM_LOCAL_MODEL_COST_MAP": "True",
            **(_windows_env(ctx) if sys.platform == "win32" else {}),
        }

    # Returns: The launch plan of its GitHub mode: its CLI on the task's pull request or issue
    #   through shim/haskap_pr_agent_github.py (each write held for the person's yes, its
    #   progress comments too), on their GitHub token, reaching api.github.com (or their
    #   GitHub Enterprise Server, and the Jira, Linear and Asana services of their accounts)
    #   through the run's way out, its similar_issue index in the entry's home (LanceDB) or in
    #   their Pinecone or Qdrant (vector_store).
    # Errors: ValueError (github_command, github_account, vector_store).
    def _github(self, ctx):
        from harness.entries import accounts, homes

        args, dry = github_command(ctx, enterprise_host(accounts.env_for(ctx.entry.manifest)))
        hosts, signed = github_account(ctx, args)
        db = vectordb(args)
        if args[0].startswith("--issue_url=") and db != "lancedb":
            more, store = vector_store(ctx, db)
            hosts, signed = (*hosts, *more), {**signed, **store}
        index = homes.home(ctx.entry.id) / "lancedb"
        index.mkdir(parents=True, exist_ok=True)
        env = {**signed, "CONFIG__GIT_PROVIDER": "github", "GITHUB__DEPLOYMENT_TYPE": "user",
               # Its similar_issue tool's embeddings (its OpenAI client) at Haskap's proxy, and
               # its LanceDB index kept across runs, as upstream keeps ./lancedb.
               "OPENAI_BASE_URL": model_env.base_url(ctx), "LANCEDB__URI": str(index)}
        # (Its index's folder in the entry's home, which the broker allows it to write.)
        return self._asked_first(ctx, "haskap_pr_agent_github.py", args, dry, hosts, env, (index,))

    # Returns: The launch plan of its mode on the person's other code hosts: the same, on the merge
    #   or pull request the task names, with their account on that host (host_command).
    # Errors: ValueError (host_command).
    def _pull_request(self, ctx):
        from harness.entries import homes

        args, dry, hosts, env = host_command(ctx)
        # (Where a Gerrit server's host key is kept from its first run on.)
        known = homes.home(ctx.entry.id) / "gerrit"
        known.mkdir(parents=True, exist_ok=True)
        env["HASKAP_KNOWN_HOSTS"] = str(known / "known_hosts")
        return self._asked_first(ctx, "haskap_pr_agent_hosts.py", args, dry, hosts, env, (known,))

    # Returns: The launch plan of pr-agent's own CLI with ``args`` through ``shim``, which holds each
    #   write for the person's yes (its progress comments too, on as upstream has them), reaching
    #   ``hosts`` (and their accounts' own servers) through the run's one way out, with ``env``, and
    #   ``kept`` (folders of the entry's home) to write.
    def _asked_first(self, ctx, shim: str, args, dry: bool, hosts, env: dict, kept) -> LaunchPlan:
        from harness.entries import ask_person, install

        out, scratch = ctx.outputs_dir, ctx.scratch
        proxy = f"http://127.0.0.1:{ctx.proxy_port}"
        shared = HERE.parent / "_shared" / "injail"
        env = {**self._env(ctx), **env,
               # Its progress comments, on as upstream has them (each shown first).
               "CONFIG__PUBLISH_OUTPUT_PROGRESS": "true",
               # A tool's failure ends the run with an error rather than nothing.
               "CONFIG__PROPAGATE_TOOL_ERRORS": "true",
               # Its code host (and Jira) through the run's one way out; its model on loopback.
               "HTTPS_PROXY": proxy, "https_proxy": proxy,
               "NO_PROXY": "127.0.0.1,localhost", "no_proxy": "127.0.0.1,localhost",
               # Haskap's ask tool, which each write waits on.
               "HASKAP_SHARED": str(shared),
               **({ask_person.SOCKET_ENV: ask_person.SOCKET_INSIDE}
                  if getattr(ctx, "asks", False) else {})}
        python = install.venv_python(ctx.install_dir / "venv")
        argv = (str(python), "-I", str(HERE / "shim" / shim), str(out),
                *(("--dry-run",) if dry else ()), "--", *args)
        task = ctx.inputs.get("task")
        ro = [ctx.install_dir, ctx.entry.source_dir, HERE / "shim", shared,
              *((Path(task),) if task is not None else ())]
        interpreter = install.interpreter_root(ctx.install_dir)
        if interpreter is not None:
            ro.append(interpreter)
        return LaunchPlan(argv=argv, env=env, chdir=scratch, ro=tuple(ro),
                          rw=(out, scratch, *kept), hosts=hosts)

    def interpret(self, ctx, returncode, outputs, problems):
        if ctx.entry_point.id in (GITHUB_POINT, HOSTS_POINT):
            return github_outcome(ctx, returncode, outputs, problems)
        if returncode == 3:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="pr-agent was given no change to review.")
        if returncode == 5:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="pr-agent could not compare the working copy's branch with "
                                  "its base: it needs its changes committed and its base "
                                  "branch (base: <branch>, else main or master).")
        if returncode == 4:
            return Outcome(status="failed", outputs=outputs, problems=problems,
                           detail="pr-agent was asked no question: the task holds it.")
        if returncode == 0 and not problems:
            what = TOOLS.get(ctx.entry_point.id, "reviewed")
            return Outcome(status="completed", outputs=outputs,
                           detail=f"pr-agent {what} the change.")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"pr-agent exited with status {returncode}.")


# Returns: How its GitHub mode ended, from its exit status and its record of each write
#   (github.json, or on another code host posts.json: what it posted, and what it did not, by the
#   person's no, no answer or the task's dry run).
def github_outcome(ctx, returncode, outputs, problems) -> Outcome:
    import json

    name, service = (("github", "GitHub") if ctx.entry_point.id == GITHUB_POINT
                     else ("posts", "your code host"))
    if returncode == 6:
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail="pr-agent's GitHub mode had no GitHub token.")
    if returncode == 7:
        try:
            made = json.loads((ctx.outputs_dir / "pinecone.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            made = {}
        host = str(made.get("host") or "its host (on the index's page in Pinecone)")
        return Outcome(status="failed", outputs=outputs, problems=problems,
                       detail=f"pr-agent's Pinecone index {PINECONE_INDEX} is in your "
                              f"project at {host}. Enter that host as the index host in your "
                              "Pinecone account on pr-agent's page and run it again: "
                              "nothing was sent to the index yet.")
    try:
        record = json.loads((ctx.outputs_dir / f"{name}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        record = {}
    writes = [w for w in record.get("writes") or [] if isinstance(w, dict)]
    target, command = record.get("target", "it"), record.get("command", "its command")
    posted = [w for w in writes if w.get("decision") == "posted"
              and isinstance(w.get("status"), int) and 200 <= w["status"] < 300]
    held = [w for w in writes if w.get("decision") != "posted"]
    said = ""
    if posted:
        said = "posted " + ", ".join(dict.fromkeys(str(w["what"]) for w in posted))
    if held:
        why = {"declined": "you said no", "stopped": "you said no",
               "unanswered": "no answer came",
               "dry-run": "a dry run"}.get(str(held[-1].get("decision")), "not confirmed")
        said += ("; " if said else "") + (f"held back {len(held)} ({why}): what it would "
                                          f"have posted is in {name}.md")
    said = said or f"posted nothing to {service}"
    # A refused write ends some of its tools with an error: the run did what the person said.
    if (returncode == 0 or held) and not problems:
        return Outcome(status="completed", outputs=outputs,
                       detail=f"pr-agent ran {command} on {target}: {said}.")
    return Outcome(status="failed", outputs=outputs, problems=problems,
                   detail=f"pr-agent exited with status {returncode} running {command} on "
                          f"{target} ({said}).")


RUNNER = _Runner()
