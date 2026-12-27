# adapters/osv_scanner_adapter/registries.py
# Purpose: Gives OSV-Scanner the person's private registries, as its programs read them: a Maven
#   repository (its --data-source native and --maven-registry, its login in the .m2/settings.xml
#   osv-scanner reads for itself: osv-scalibr clients/datasource/maven_settings.go), private Go
#   modules and git dependencies on their code hosts (GOPRIVATE, git's own https sign-in, cargo's
#   git), and a Go module proxy (GOPROXY).
#   Each login is one of the entry's connected accounts, its key outside the sandbox and put in
#   requests that only read (LaunchPlan.keys_outside "read"): what is written here is each variable's name, or in the sandbox the
#   placeholder it holds there, which works at that account's own host alone.
#   Task lines: "hosts:" names other hosts of the person's to reach (a repository a pom.xml names,
#   a git server with no login), "go-private:" the modules Go takes straight from their own
#   repositories (GOPRIVATE's patterns: github.com/acme/*).
# Used by: adapters/osv_scanner_adapter/runner.py.

from __future__ import annotations

import dataclasses
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

# The hosts anyone's code is on, whose modules Go's public proxy serves: only the person's own
# there are private.
PUBLIC = ("github.com", "gitlab.com", "bitbucket.org", "gitea.com", "codeberg.org")
# Each code host's account: the variable naming its host or address, its host when that is not
# given, the user name git signs in with beside its token (each host's own documentation), and
# the token's variable.
GIT_HOSTS = {"github": ("", "github.com", "x-access-token", "GH_TOKEN"),
             "github-enterprise": ("GH_HOST", "", "x-access-token", "GH_ENTERPRISE_TOKEN"),
             "gitlab": ("GITLAB_HOST", "gitlab.com", "oauth2", "GITLAB_TOKEN"),
             "bitbucket": ("BITBUCKET_HOST", "bitbucket.org", "x-token-auth", "BITBUCKET_TOKEN"),
             "gitea": ("GITEA_URL", "", "oauth2", "GITEA_TOKEN"),
             "azure-devops": ("AZURE_DEVOPS_ORG_URL", "", "azure", "AZURE_DEVOPS_PAT")}
# Writes, in the sandbox, the .netrc git and Go sign in with (its arguments before "--": a host, a
# user name and the variable that holds what the sandbox has of the password, each three), then
# runs the rest.
NETRC = ('was=$(umask); umask 077; while [ "$1" != -- ]; do eval "key=\\$$3"; '
         'printf "machine %s login %s password %s\\n" "$1" "$2" "$key"; shift 3; '
         'done > "$HOME/.netrc"; umask "$was"; shift; exec "$@"')
HOST = re.compile(r"(?=.{1,253}$)[a-z0-9-]+(\.[a-z0-9-]+)+")
MODULES = re.compile(r"[A-Za-z0-9._~/*?\[\]-]+")


# What a run is given of the person's registries: options for osv-scanner, its environment, the
# hosts its task names, and what its command is started by ([] for nothing).
@dataclasses.dataclass
class Registries:
    options: list[str] = dataclasses.field(default_factory=list)
    env: dict[str, str] = dataclasses.field(default_factory=dict)
    hosts: tuple[str, ...] = ()
    before: list[str] = dataclasses.field(default_factory=list)

    # Returns: The launch ``plan`` with them: its keys outside its sandbox, its hosts reached.
    def on(self, plan):
        return dataclasses.replace(plan, env={**self.env, **plan.env}, keys_outside="read",
                                   hosts=tuple(dict.fromkeys((*plan.hosts, *self.hosts))))


# Returns: Every value of the task text's "<key>:" lines, each split at commas and spaces.
def _lines(text: str, key: str) -> list[str]:
    found = re.findall(rf"^[ \t]*{key}:[ \t]*(\S.*?)[ \t]*$", text, re.MULTILINE | re.IGNORECASE)
    return [v for line in found for v in re.split(r"[,\s]+", line) if v]


# Returns: The host an account's ``value`` (a host name, or an address) names, "" for none.
def _host(value: str) -> str:
    value = value.strip()
    try:
        return (urlsplit(value if "://" in value else f"//{value}").hostname or "").lower()
    except ValueError:
        return ""


# Returns: The port an account's address ``value`` names, "" for none.
def _port(value: str) -> str:
    try:
        return str(urlsplit(value.strip()).port or "")
    except ValueError:
        return ""


# Returns: (whether ``root`` has a pom.xml, [(repository id, its address)] each one names).
def pom_repositories(root: Path) -> tuple[bool, list[tuple[str, str]]]:
    found, any_pom = [], False
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules")]
        if "pom.xml" not in files:
            continue
        any_pom = True
        text = (Path(here) / "pom.xml").read_text(encoding="utf-8", errors="replace")
        text = re.sub(r"<!--.*?-->", "", text, flags=re.DOTALL)
        for block in re.findall(r"<repository>(.*?)</repository>", text, re.DOTALL):
            one = [re.search(rf"<{tag}>\s*([^<]*?)\s*</{tag}>", block) for tag in ("id", "url")]
            if all(one):
                found.append((one[0].group(1), one[1].group(1)))
    return any_pom, found


# Returns: osv-scanner's options for the person's Maven repository, its login written into the
#   sandbox home ``home`` for each repository id on that host (Maven's own rule), or [] when
#   ``root`` has no pom.xml. The project's own pom.xml naming the repository keeps Maven Central
#   as the one for the rest; else the person's repository is the one for all, as a mirror is.
def _maven(saved: dict[str, str], root: Path, home: Path, options: list[str]) -> list[str]:
    from xml.sax.saxutils import escape

    address = saved["MAVEN_REGISTRY_URL"].strip()
    if urlsplit(address).scheme not in ("http", "https") or not _host(address):
        raise ValueError("your Maven registry's address is not one (https://host/path)")
    any_pom, named = pom_repositories(root)
    if not any_pom:
        return []
    own = [i for i, url in named if _host(url) == _host(address)]
    if saved.get("MAVEN_REGISTRY_PASSWORD"):
        servers = "".join(
            f"<server><id>{escape(i)}</id><username>${{env.MAVEN_REGISTRY_USERNAME}}</username>"
            "<password>${env.MAVEN_REGISTRY_PASSWORD}</password></server>"
            for i in dict.fromkeys(["default", *own]))
        (home / ".m2").mkdir(parents=True, exist_ok=True)
        (home / ".m2" / "settings.xml").write_text(
            f"<settings><servers>{servers}</servers></settings>\n", encoding="utf-8")
    given = {o.split("=", 1)[0] for o in options}
    return [*(() if "--data-source" in given else ("--data-source", "native")),
            *(() if own or "--maven-registry" in given else ("--maven-registry", address))]


# Returns: The modules Go takes from their own repositories when the task names none: all on the
#   person's own servers ``hosts``, and on a public host of theirs those of the owner of a
#   module of ``root`` (its go.mod's own name).
def _go_private(root: Path, hosts: list[str]) -> list[str]:
    out = [h for h in hosts if h not in PUBLIC]
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "vendor")]
        if "go.mod" in files:
            text = (Path(here) / "go.mod").read_text(encoding="utf-8", errors="replace")
            m = re.search(r'^\s*module\s+"?([^\s"]+)', text, re.MULTILINE)
            parts = m.group(1).split("/") if m else []
            if len(parts) > 1 and parts[0] in hosts and parts[0] in PUBLIC:
                out.append(f"{parts[0]}/{parts[1]}")
    return list(dict.fromkeys(out))


# Returns: What the run of ``ctx`` on ``root`` with osv-scanner ``options`` is given of the person's
#   registries (Registries), or None when no account or task line names one.
# Errors: ValueError, in plain words, for a line or an account it cannot use.
def plan(ctx, text: str, root: Path, home: Path, options: list[str]) -> Registries | None:
    from harness.entries import accounts

    saved = accounts.env_for(ctx.entry.manifest)
    out = Registries()
    named = [h.lower() for h in _lines(text, "hosts")]
    if bad := [h for h in named if not HOST.fullmatch(h)]:
        raise ValueError(f"a hosts: line takes host names (repo.example.com), not {bad[0]!r}")
    logins: list[tuple[str, str, str]] = []
    git: list[str] = []
    # {a host: it with the port its https is on, when not 443}
    ports: dict[str, str] = {}
    for account, (var, default, user, token) in GIT_HOSTS.items():
        host = _host(saved.get(var, "")) or default
        if not saved.get(token) or not host or account not in ctx.entry.manifest.accounts:
            continue
        if account == "bitbucket" and saved.get("BITBUCKET_USERNAME"):
            user = "x-bitbucket-api-token-auth"
        git.append(host)
        port = saved.get(var.replace("_HOST", "_PORT"), "") if var.endswith("_HOST") else _port(
            saved.get(var, ""))
        if port.isdigit() and port != "443":
            ports[host] = f"{host}:{port}"
        logins.append((host, user, token))
    private = _lines(text, "go-private")
    if bad := [m for m in private if not MODULES.fullmatch(m)]:
        raise ValueError(f"a go-private: line takes module paths (github.com/acme/*), not {bad[0]!r}")
    modules = private or _go_private(root, [*git, *named])
    proxy = saved.get("GO_PROXY_URL", "").strip()
    if not (named or git or proxy or private or saved.get("MAVEN_REGISTRY_URL")):
        return None
    out.hosts = tuple(dict.fromkeys((
        *named, *(h for h in git if h in PUBLIC or h == "dev.azure.com"),
        *(m.split("/")[0] for m in private if HOST.fullmatch(m.split("/")[0])))))
    if saved.get("MAVEN_REGISTRY_URL"):
        out.options = _maven(saved, root, home, options)
    if modules:
        out.env["GOPRIVATE"] = ",".join(modules)
    if proxy:
        if urlsplit(proxy).scheme not in ("http", "https") or not _host(proxy):
            raise ValueError("your Go module proxy's address is not one (https://host)")
        if saved.get("GO_PROXY_PASSWORD"):
            if not proxy.startswith("https://"):
                raise ValueError("Go signs in to a module proxy at an https:// address only")
            logins.append((_host(proxy), saved.get("GO_PROXY_USERNAME") or "go",
                           "GO_PROXY_PASSWORD"))
        out.env["GOPROXY"] = f"{proxy.rstrip('/')},https://proxy.golang.org,direct"
        if not private and modules:
            # Its private modules come from that proxy too; only their checksums are the person's.
            out.env.update(GONOPROXY="none", GONOSUMDB=",".join(modules))
    if git or named:
        # Each code host by https (whatever form a dependency's address has), by git itself.
        rules = [(f"url.https://{ports.get(h, h)}/.insteadOf", form.format(h))
                 for h in dict.fromkeys([*git, *named])
                 for form in ("ssh://git@{}/", "git@{}:", "git://{}/")]
        out.env.update(CARGO_NET_GIT_FETCH_WITH_CLI="true", GIT_TERMINAL_PROMPT="0",
                       GIT_CONFIG_COUNT=str(len(rules)))
        for i, (key, value) in enumerate(rules):
            out.env[f"GIT_CONFIG_KEY_{i}"], out.env[f"GIT_CONFIG_VALUE_{i}"] = key, value
    used = [t for _h, _u, t in logins] + (
        ["MAVEN_REGISTRY_USERNAME", "MAVEN_REGISTRY_PASSWORD"] if out.options else [])
    out.env.update({v: saved[v] for v in used if saved.get(v)})
    if logins:
        out.before = ["/bin/sh", "-c", NETRC, "sh", *(a for one in logins for a in one), "--"]
    return out
