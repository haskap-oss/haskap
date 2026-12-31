# adapters/osv_scanner_adapter/registries.py
# Purpose: Gives OSV-Scanner the person's private registries, as its programs read them: a Maven
#   repository (its --data-source native and --maven-registry, its login in the .m2/settings.xml
#   osv-scanner reads for itself: osv-scalibr clients/datasource/maven_settings.go), private Go
#   modules and git dependencies on their code hosts (GOPRIVATE, git's own https sign-in, cargo's
#   git), a Go module proxy (GOPROXY), an npm registry (its fix's --data-source native, which reads
#   the project's .npmrc and the home's: clients/datasource/npmrc.go) and a Cargo registry (its Rust
#   call analysis's cargo build: CARGO_REGISTRIES_<NAME>_INDEX and _TOKEN, or git's sign-in for one
#   whose index is a git repository).
#   Each login is one of the entry's connected accounts, its key outside the sandbox and put in
#   requests that only read (LaunchPlan.keys_outside "read"): what is written here is each
#   variable's name, or in the sandbox the placeholder it holds there, which works at that
#   account's own host alone.
#   Task lines: "hosts:" names other hosts of the person's to reach (a repository a pom.xml names,
#   a git server with no login), "go-private:" the modules Go takes straight from their own
#   repositories (GOPRIVATE's patterns: github.com/acme/*).
# Used by: adapters/osv_scanner_adapter/runner.py.

from __future__ import annotations

import dataclasses
import os
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from adapters._shared.injail import plain_file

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
# Gives the rest, in the sandbox, the base64 npm's settings keep a password in (each of its arguments
# before "--" NEW=VARIABLE, or NEW=USER:VARIABLE for a user name and password together), made there
# from what the sandbox has of it: made here it would hold the password itself.
BASE64 = ('while [ "$1" != -- ]; do eval "key=\\$${1##*[=:]}"; user=${1#*=}; case $user in '
          '*:*) key="${user%:*}:$key";; esac; '
          'export "${1%%=*}=$(printf %s "$key" | base64 | tr -d "\\n")"; shift; '
          'done; shift; exec "$@"')
# One setting of an .npmrc that names a variable: its registry's address without its scheme, what of
# its login it is, and the variable.
NPM_LOGIN = re.compile(r"^\s*(//[^\s=]+?):(_authToken|_auth|_password|username)\s*=\s*[\"']?\$\{(\w+)\??\}",
                       re.MULTILINE)
SCOPE = re.compile(r"@[A-Za-z0-9._~-]+")
CARGO_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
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


# Returns: The text of the project's file at ``path``, "" when it cannot be read, or is no file in ``root``.
def _text(path: Path, root: Path) -> str:
    try:
        return plain_file.read_text(path, errors="replace", within=root)
    except OSError:
        return ""


# Returns: (whether ``root`` has a pom.xml, [(repository id, its address)] each one names).
def pom_repositories(root: Path) -> tuple[bool, list[tuple[str, str]]]:
    found, any_pom = [], False
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules")]
        if "pom.xml" not in files:
            continue
        any_pom = True
        text = re.sub(r"<!--.*?-->", "", _text(Path(here) / "pom.xml", root), flags=re.DOTALL)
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


# Returns: The address an account's ``value`` gives (the "sparse+" cargo's settings write before one
#   left out), its host's name checked.
# Errors: ValueError, naming ``what``, for one that is not an http(s) address.
def _address(value: str, what: str) -> str:
    address = value.strip().removeprefix("sparse+")
    try:
        ok = urlsplit(address).scheme in ("http", "https") and _host(address)
    except ValueError:
        ok = False
    if not ok or re.search(r"[\s\"'\\]", address) or "@" in urlsplit(address).netloc:
        raise ValueError(f"your {what}'s address is not one (https://host/path)")
    return address


# Gives ``out`` what osv-scanner's fix needs to read the person's npm registry for the packages of the
# ``projects`` (the folders of ``root`` with the manifest and lockfile it fixes): its login in the sandbox home
# ``home``'s .npmrc, by the variables' names; and, unless a project's own .npmrc says which packages
# are that registry's, the scopes the account names, else every package. A variable the project's own
# .npmrc takes that registry's login from (//host/:_authToken=${NPM_TOKEN}) is given it too: the
# project's file comes before the home's.
# Errors: ValueError for an address or scope it cannot use.
def _npm(saved: dict[str, str], root: Path, projects: list[Path], home: Path, options: list[str],
         out: Registries) -> None:
    address = _address(saved["NPM_REGISTRY_URL"], "npm registry").rstrip("/") + "/"
    host = urlsplit(address).netloc.lower()
    scopes = [s for s in re.split(r"[,\s]+", saved.get("NPM_REGISTRY_SCOPES", "")) if s]
    if bad := [s for s in scopes if not SCOPE.fullmatch(s)]:
        raise ValueError(f"your npm registry's scopes are written @acme, not {bad[0]!r}")
    token, user = saved.get("NPM_REGISTRY_TOKEN"), saved.get("NPM_REGISTRY_USERNAME", "")
    password = saved.get("NPM_REGISTRY_PASSWORD")
    if user and not re.fullmatch(r"[^\s\"'$\\;#:]+", user):
        raise ValueError("your npm registry's username has a character an .npmrc cannot hold")
    own = "\n".join(_text(p / ".npmrc", root) for p in dict.fromkeys(projects))
    own = re.sub(r"^\s*[#;].*$", "", own, flags=re.MULTILINE)
    lines = []
    if not re.search(rf"^\s*(@[^\s=:]+:)?registry\s*=\s*[\"']?https?://{re.escape(host)}(/|[\"'\s]|$)",
                     own, re.MULTILINE | re.IGNORECASE):
        lines += [f"{s}:registry={address}" for s in scopes] or [f"registry={address}"]
    where = "//" + address.split("://", 1)[1]
    encoded = []
    if token:
        lines.append(f"{where}:_authToken=${{NPM_REGISTRY_TOKEN}}")
        out.env["NPM_REGISTRY_TOKEN"] = token
    elif password and user:
        lines += [f"{where}:username={user}", f"{where}:_password=${{HASKAP_NPM_PASSWORD}}"]
        out.env["NPM_REGISTRY_PASSWORD"] = password
        encoded.append("HASKAP_NPM_PASSWORD=NPM_REGISTRY_PASSWORD")
    for at, what, var in NPM_LOGIN.findall(own):
        if at[2:].split("/")[0].lower() != host or var in ("HOME", "PATH", "TMPDIR"):
            continue
        if what == "_authToken" and token:
            out.env[var] = token
        elif what == "username" and user:
            out.env[var] = user
        elif what in ("_password", "_auth") and password and user:
            encoded.append(f"{var}={user + ':' if what == '_auth' else ''}NPM_REGISTRY_PASSWORD")
            out.env["NPM_REGISTRY_PASSWORD"] = password
    home.mkdir(parents=True, exist_ok=True)
    (home / ".npmrc").write_text("\n".join(lines) + "\n", encoding="utf-8")
    if encoded:
        out.before += ["/bin/sh", "-c", BASE64, "sh", *dict.fromkeys(encoded), "--"]
    if not any(o.split("=", 1)[0] == "--data-source" for o in [*options, *out.options]):
        out.options += ["--data-source", "native"]


# Returns: What the cargo settings files of ``root`` name, {a name: its index}, by their [registries]
#   tables and by their [source] ones, and the names its Cargo.toml files take a package from.
def cargo_registries(root: Path) -> tuple[dict[str, str], dict[str, str], set[str]]:
    given: dict[str, dict[str, str]] = {"registries": {}, "source": {}}
    used: set[str] = set()
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "target")]
        settings = ([n for n in ("config", "config.toml") if n in files]
                    if Path(here).name == ".cargo" else [])
        for name in settings[:1]:
            try:
                doc = tomllib.loads(plain_file.read_text(Path(here) / name, within=root))
            except (ValueError, OSError):
                continue
            for table, key in (("registries", "index"), ("source", "registry")):
                rows = doc.get(table)
                for n, one in (rows.items() if isinstance(rows, dict) else ()):
                    if isinstance(one, dict) and isinstance(one.get(key), str):
                        given[table].setdefault(n, one[key])
        if "Cargo.toml" in files:
            used.update(re.findall(r"\bregistry\s*=\s*[\"']([A-Za-z][A-Za-z0-9_-]*)[\"']",
                                   _text(Path(here) / "Cargo.toml", root)))
    return given["registries"], given["source"], used


# Gives ``out`` what cargo, building ``root`` for osv-scanner's Rust call analysis, needs to read the
# person's Cargo registry: its token under each name the project's own cargo settings give that
# registry, with its index where only a [source] table does (cargo finds a token by a registry's);
# when they name it nowhere, its index and token under the account's name for it, else under the names
# the project's Cargo.toml files use that no settings explain. An index that is a git repository is
# read by git, signed in with the account's user name and token (``logins``), its host in ``git``.
# Errors: ValueError for an address or name it cannot use.
def _cargo(saved: dict[str, str], root: Path, out: Registries,
           logins: list[tuple[str, str, str]], git: list[str]) -> None:
    address = _address(saved["CARGO_REGISTRY_INDEX_URL"], "Cargo registry")
    name = saved.get("CARGO_REGISTRY_NAME", "").strip()
    if name and not CARGO_NAME.fullmatch(name):
        raise ValueError("your Cargo registry's name is one word, as Cargo.toml has it "
                         f"(registry = \"acme\"), not {name!r}")
    registries, sources, used = cargo_registries(root)
    by_git = bool(saved.get("CARGO_REGISTRY_USERNAME")) or urlsplit(
        address).path.rstrip("/").endswith(".git")
    mine = {n: index for n, index in {**sources, **registries}.items() if CARGO_NAME.fullmatch(n)
            and _host(index.removeprefix("sparse+")) == _host(address)}
    if not mine:
        index = address if by_git else "sparse+" + address.rstrip("/") + "/"
        mine = {n: index for n in ([name] if name else sorted(used - {*registries, *sources}))}
    token = saved.get("CARGO_REGISTRY_TOKEN")
    for n, index in mine.items():
        var = "CARGO_REGISTRIES_" + n.upper().replace("-", "_")
        if n not in registries:
            out.env[var + "_INDEX"] = index
        if token:
            # (cargo asks a registry that wants a token for every read only through a provider the
            # settings name; this one of its own reads the variable.)
            out.env.update({var + "_TOKEN": token, var + "_CREDENTIAL_PROVIDER": "cargo:token"})
    if by_git:
        git.append(_host(address))
        if token and saved.get("CARGO_REGISTRY_USERNAME"):
            logins.append((_host(address), saved["CARGO_REGISTRY_USERNAME"],
                           "CARGO_REGISTRY_TOKEN"))


# Returns: The modules Go takes from their own repositories when the task names none: all on the
#   person's own servers ``hosts``, and on a public host of theirs those of the owner of a
#   module of ``root`` (its go.mod's own name).
def _go_private(root: Path, hosts: list[str]) -> list[str]:
    out = [h for h in hosts if h not in PUBLIC]
    for here, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", "vendor")]
        if "go.mod" in files:
            m = re.search(r'^\s*module\s+"?([^\s"]+)', _text(Path(here) / "go.mod", root), re.MULTILINE)
            parts = m.group(1).split("/") if m else []
            if len(parts) > 1 and parts[0] in hosts and parts[0] in PUBLIC:
                out.append(f"{parts[0]}/{parts[1]}")
    return list(dict.fromkeys(out))


# Returns: What the run of ``ctx`` on ``root`` with osv-scanner ``options`` is given of the person's
#   registries (Registries), or None when no account or task line names one. ``npm`` the folders of
#   the npm files its fix changes; ``rust`` whether its Rust call analysis builds the project.
# Errors: ValueError, in plain words, for a line or an account it cannot use.
def plan(ctx, text: str, root: Path, home: Path, options: list[str], npm: list[Path] = (),
         rust: bool = False) -> Registries | None:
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
    npm = list(npm) if saved.get("NPM_REGISTRY_URL") else []
    rust = rust and bool(saved.get("CARGO_REGISTRY_INDEX_URL"))
    if not (named or git or proxy or private or npm or rust or saved.get("MAVEN_REGISTRY_URL")):
        return None
    out.hosts = tuple(dict.fromkeys((
        *named, *(h for h in git if h in PUBLIC or h == "dev.azure.com"),
        *(m.split("/")[0] for m in private if HOST.fullmatch(m.split("/")[0])))))
    if saved.get("MAVEN_REGISTRY_URL"):
        out.options = _maven(saved, root, home, options)
    maven = bool(out.options)
    by_git: list[str] = []
    if npm:
        _npm(saved, root, npm, home, options, out)
    if rust:
        _cargo(saved, root, out, logins, by_git)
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
    if git or named or by_git:
        # Each code host by https (whatever form a dependency's address has), by git itself.
        rules = [(f"url.https://{ports.get(h, h)}/.insteadOf", form.format(h))
                 for h in dict.fromkeys([*git, *named, *by_git])
                 for form in ("ssh://git@{}/", "git@{}:", "git://{}/")]
        out.env.update(CARGO_NET_GIT_FETCH_WITH_CLI="true", GIT_TERMINAL_PROMPT="0",
                       GIT_CONFIG_COUNT=str(len(rules)))
        for i, (key, value) in enumerate(rules):
            out.env[f"GIT_CONFIG_KEY_{i}"], out.env[f"GIT_CONFIG_VALUE_{i}"] = key, value
    used = [t for _h, _u, t in logins] + (
        ["MAVEN_REGISTRY_USERNAME", "MAVEN_REGISTRY_PASSWORD"] if maven else [])
    out.env.update({v: saved[v] for v in used if saved.get(v)})
    if logins:
        out.before += ["/bin/sh", "-c", NETRC, "sh", *(a for one in logins for a in one), "--"]
    return out
