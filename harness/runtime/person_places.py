# harness/runtime/person_places.py
# Purpose: The places of a person's home that hold their sign-ins and their history, and which programs in those places stay
#   usable: what a project's tests and installs may not read.
# Used by: harness.entries.run, harness.host.graph (where agents write), harness.runtime.untrusted (read_scope).
#
# A project's test suite and what it installs run code that an agent wrote or chose. They have an empty home of their own, but
# the rest of the computer stays readable to them, for the toolchains there; and what a test prints is given to the agent and
# its model. So these are closed to them: the folders of the agents and accounts Haskap knows (each named by its adapter:
# adapters/_shared/person_places.py; the vendors' own account folders, by its manifest; the browsers, by gstack's), those of
# other command-line accounts, browsers, password managers, and the histories of shells. Beside the usual place also the one
# a variable of the person's names. (Haskap's own folders and harness.runtime.sandbox.secret_paths are closed besides.)
#
# What a link in one of them leads to elsewhere is closed as well (linked). A program that lies in one (~/.claude/local/claude,
# ~/.codex/bin) and is on PATH, or is led to by a link or a "#!" line there, or is the Python of the project's environment,
# stays readable: its own folder, never the place itself.
# Not covered: a place this list does not name; a hard link elsewhere to a file in one; a folder that a link in an agent's
# place leads to. Maven's and Gradle's settings (~/.m2/settings.xml, ~/.gradle/gradle.properties) stay readable, as a build by
# them needs them: Java finds the person's real home by itself.

from __future__ import annotations

import fnmatch
import functools
import os
import re
import stat
import sys
from pathlib import Path

# Command-line accounts, by their place under a home.
ACCOUNTS = (
    ".aws", ".azure", ".kube", ".config/gcloud", ".gsutil", ".boto", ".s3cfg", ".oci", ".fly", ".vercel", ".netlify",
    ".config/netlify", ".local/share/com.vercel.cli", ".config/stripe", ".config/doctl", ".config/hcloud", ".config/rclone",
    ".config/.wrangler", ".wrangler", ".cloudflared", ".ngrok2", ".config/ngrok", ".config/heroku", ".databrickscfg",
    ".databricks", ".snowflake", ".snowsql", ".kaggle", ".config/wandb", ".config/colab-cli", ".terraformrc", ".terraform.d",
    ".vault-token", ".pulumi/credentials.json", ".circleci", ".config/configstore",
    ".npmrc", ".pypirc", ".netrc", "_netrc", ".git-credentials", ".config/gh", ".config/git/credentials", ".config/glab-cli",
    ".config/hub", ".cargo/credentials", ".cargo/credentials.toml", ".gem/credentials", ".local/share/gem/credentials",
    ".yarnrc", ".yarnrc.yml", ".config/pypoetry/auth.toml", ".local/share/uv/credentials", ".config/pip/pip.conf",
    ".pip/pip.conf", ".composer/auth.json", ".config/composer/auth.json", ".docker/config.json",
    ".config/containers/auth.json", ".huggingface", ".cache/huggingface/token", ".cache/huggingface/stored_tokens",
    ".pgpass", ".my.cnf", ".mylogin.cnf", ".ansible/galaxy_token", ".subversion/auth", ".ssh", ".gnupg", ".pki",
    ".Xauthority", ".ICEauthority", ".ollama/id_ed25519", ".ollama/history", ".config/Haskap*", ".haskap-vm-*",
    ".env", ".modal.toml", ".supabase", ".railway", ".config/neonctl", ".sentryclirc", ".config/openstack", ".aliyun", ".runpod",
    ".config/argocd", ".config/helm", ".continuum", ".anaconda/keyring", ".gitcookies", ".local/share/python_keyring",
    ".streamlit/secrets.toml", ".mc", ".smbcredentials", ".config/filezilla", ".config/remmina", ".local/share/remmina",
    ".local/share/DBeaverData", ".config/Postman", ".msmtprc", ".config/msmtp", ".mbsyncrc", ".config/isyncrc", ".authinfo*",
    ".purple", ".config/weechat", ".weechat", ".electrum", ".bitcoin", ".ethereum", ".config/solana", ".step", ".aws-vault",
    # Of these the sign-in alone: builds and tests need what is beside it.
    ".dbt/profiles.yml", ".dbt/dbt_cloud.yml", ".minikube/ca.key", ".minikube/proxy-client-ca.key", ".minikube/certs",
    ".minikube/profiles", ".minikube/machines", ".foundry/keystores", ".local/share/mkcert/rootCA-key.pem",
    ".nuget/NuGet/NuGet.Config", ".config/NuGet/NuGet.Config", ".sbt/.credentials", ".sbt/credentials", ".ivy2/.credentials",
    ".ivy2/credentials", ".config/pnpm/rc", ".config/pnpm/auth.ini", ".bunfig.toml",
)
# Agents and assistants no adapter of Haskap stands for.
AGENTS = (
    ".openclaw", ".cursor", ".continue", ".codeium", ".windsurf", ".config/crush", ".local/share/crush", ".config/amp", ".local/share/amp", ".factory", ".augment", ".kiro",
    ".local/share/kiro-cli", ".local/share/amazon-q", ".grok", ".vibe", ".config/manicode", ".local/share/zed", ".warp",
    ".local/state/warp-terminal", ".config/io.datasette.llm", ".config/shell_gpt", ".config/aichat", ".config/fabric",
    ".aider.chat.history.md", ".aider.input.history",
    # (Not ~/.local/share/JetBrains, where the Toolbox keeps its programs, nor the servers of VS Code and Cursor.)
    ".config/JetBrains", ".cache/JetBrains", ".vscode-server/data", ".cursor-server/data",
)
# Password managers and keyrings.
PASSWORDS = (
    ".local/share/keyrings", ".local/share/kwalletd", ".password-store", ".config/op", ".op", ".config/1Password", ".1password",
    ".config/Bitwarden", ".config/Bitwarden CLI", ".config/keepassxc", ".cache/keepassxc", ".config/KeePass", ".config/sops",
    ".config/age", ".config/rbw", ".config/gopass", ".local/share/gopass", ".config/Enpass", ".config/Proton Pass", ".config/lastpass", ".local/share/lpass", ".lpass",
    "Library/Keychains", "Library/Group Containers/2BUA8C4S2C.com.1password",
    "Library/Application Support/1Password", "Library/Application Support/Bitwarden", "Library/Application Support/KeePassXC",
)
# What was typed, and where.
HISTORIES = (
    ".*_history*", ".*-history*", ".*.history", ".histfile", ".zhistory", ".lesshst", ".wget-hsts", ".viminfo",
    ".bash_history", ".zsh_history", ".zsh_sessions", ".bash_sessions", ".python_history", ".node_repl_history",
    ".psql_history", ".mysql_history", ".sqlite_history", ".rediscli_history", ".irb_history", ".duckdb_history",
    ".local/share/fish/fish_history", ".local/share/fish/fish_history*", ".ipython", ".local/share/recently-used.xbel",
    ".local/share/atuin", ".local/share/mcfly", ".local/share/nushell", ".config/nushell", ".local/state/bash", ".local/state/zsh",
    ".local/state/python", ".local/state/less", ".cache/zsh",
)
# Desktop programs with an account or conversations of the person's, mail and messages, and editors with agents in them (their
# own history of the files edited too) and Claude. Under ~/.config and, for a Mac, ~/Library/Application Support.
APPS = ("Slack", "discord*", "Signal*", "Element*", "Microsoft/Teams", "teams-for-linux", "evolution", "geary")
EDITORS = ("Claude", "Code*", "VSCodium*", "Cursor*", "Windsurf*", "Antigravity*", "antigravity*", "Zed", "zed")
# Browsers beside those gstack's adapter names (BROWSERS there), under ~/.config, ~/.cache and, for a Mac,
# ~/Library/Application Support. A "*" for the vendor's other channels.
BROWSERS = ("google-chrome*", "chromium*", "BraveSoftware", "microsoft-edge*", "vivaldi*", "opera*", "mozilla", "thorium*",
            "ungoogled-chromium", "librewolf", "zen", "qutebrowser", "epiphany", "falkon", "yandex-browser*")
MAC_BROWSERS = ("Google/Chrome*", "Chromium*", "BraveSoftware", "Microsoft Edge*", "Vivaldi*", "com.operasoftware.Opera*",
                "Firefox", "Arc", "Comet", "librewolf", "zen")
WINDOWS_BROWSERS = ("Local/Google/Chrome*", "Local/Chromium", "Local/BraveSoftware", "Local/Microsoft/Edge*", "Local/Vivaldi",
                    "Roaming/Opera Software", "Roaming/Mozilla", "Local/Mozilla", "Local/Arc", "Local/Microsoft/Credentials",
                    "Roaming/Microsoft/Credentials", "Roaming/Microsoft/Protect", "Roaming/gcloud", "Roaming/npm-cache/_logs",
                    "Roaming/GitHub CLI", "Roaming/Claude", "Roaming/Microsoft/Windows/PowerShell/PSReadLine")
OTHER_BROWSERS = (".mozilla", ".firefox", ".librewolf", ".zen", ".waterfox", ".thunderbird", ".local/share/epiphany",
                  ".local/share/qutebrowser", ".local/share/falkon", ".local/share/TelegramDesktop", ".local/share/evolution", "Library/Cookies", "Library/Safari", "Library/Mail",
                  "Library/Containers/com.apple.Safari")
# Those packed as a snap (~/snap/<name>) or by flatpak (~/.var/app/<id>), password managers too.
SNAPS = ("firefox", "chromium", "brave", "opera*", "vivaldi", "microsoft-edge*", "thunderbird", "bitwarden", "bw", "1password",
         "keepassxc", "aws-cli", "google-cloud-*", "gh", "doctl")
FLATPAKS = ("org.mozilla.*", "com.google.Chrome*", "org.chromium.*", "io.github.ungoogled_software.*", "com.brave.*",
            "com.microsoft.Edge*", "com.vivaldi.*", "com.opera.*", "io.gitlab.librewolf-community", "app.zen_browser.*",
            "org.gnome.Epiphany", "org.kde.falkon", "org.qutebrowser.*", "com.bitwarden.*", "org.keepassxc.*",
            "com.onepassword.*", "me.proton.Pass")

# The variables that name a file or folder of an account elsewhere, each a path or several (KUBECONFIG).
MOVED = ("KUBECONFIG", "AWS_SHARED_CREDENTIALS_FILE", "AWS_CONFIG_FILE", "CLOUDSDK_CONFIG", "GOOGLE_APPLICATION_CREDENTIALS",
         "BOTO_CONFIG", "AZURE_CONFIG_DIR", "NPM_CONFIG_USERCONFIG", "npm_config_userconfig", "NETRC", "GH_CONFIG_DIR",
         "GLAB_CONFIG_DIR", "GNUPGHOME", "PASSWORD_STORE_DIR", "PIP_CONFIG_FILE", "HF_TOKEN_PATH", "PGPASSFILE",
         "UV_CREDENTIALS_DIR", "TF_CLI_CONFIG_FILE", "REGISTRY_AUTH_FILE", "XAUTHORITY", "RCLONE_CONFIG", "SOPS_AGE_KEY_FILE",
         "SNOWFLAKE_HOME", "KAGGLE_CONFIG_DIR", "HISTFILE", "PYTHON_HISTORY", "NODE_REPL_HISTORY", "PSQL_HISTORY",
         "MYSQL_HISTFILE", "SQLITE_HISTORY", "REDISCLI_HISTFILE", "LESSHISTFILE", "IPYTHONDIR", "IPYTHON_DIR")
# Those that name a folder in which only some files are an account's.
MOVED_IN = {"CARGO_HOME": ("credentials", "credentials.toml"), "DOCKER_CONFIG": ("config.json",),
            "HF_HOME": ("token", "stored_tokens"), "XDG_RUNTIME_DIR": ("containers/auth.json",)}
# The folders a person may have moved, with where they are under a home.
XDG = {"XDG_CONFIG_HOME": ".config/", "XDG_DATA_HOME": ".local/share/", "XDG_STATE_HOME": ".local/state/",
       "XDG_CACHE_HOME": ".cache/"}

# What makes a folder one of a program: with one of these in it.
_INSTALLED = ("pyvenv.cfg", "package.json", "pyproject.toml", "node_modules")
# What a program in a "bin" needs beside it.
_BESIDE = ("lib", "lib64", "libexec", "share", "resources", "codex-resources", "codex-path")
_BINS = ("bin", ".bin", "Scripts")
# Folders of the system's own programs: nothing there leads into a home.
_SYSTEM_BINS = ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/usr/games")


# Returns: The places that are an account's, a browser's or a password manager's alone, by their path under a home. (Those of
#   agents and editors also hold skills, projects and programs, as folders or as links to them.)
@functools.cache
def accounts() -> tuple[str, ...]:
    from adapters.gstack_adapter.browser_signins import BROWSERS as THEIRS

    out = [*ACCOUNTS, *PASSWORDS, *OTHER_BROWSERS, *(".config/" + a for a in APPS)]
    out += [top + b for b in (*BROWSERS, *(b[3] for b in THEIRS if b[3])) for top in (".config/", ".cache/")]
    out += ["Library/Application Support/" + b for b in (*APPS, *MAC_BROWSERS, *(b[1] for b in THEIRS if b[1]))]
    out += ["AppData/" + b for b in WINDOWS_BROWSERS]
    return (*out, *("snap/" + s for s in SNAPS), *(".var/app/" + f for f in FLATPAKS))


# Returns: Every place under a home, by its path there ("*" for all names that start so), with the variables that move the
#   folder of an adapter's ({variable: what is under the folder it names}).
@functools.cache
def named() -> tuple[tuple[str, ...], dict[str, str]]:
    from adapters._shared.person_places import KEPT
    from harness.entries import registry

    out = [*accounts(), *AGENTS, *HISTORIES, "snap/code*"]
    out += [top + e for e in EDITORS for top in (".config/", "Library/Application Support/")]
    moved: dict[str, str] = {}
    for kept in KEPT.values():
        out += kept.places
        moved.update(kept.moved)
    for entry in registry.entries().values():
        pack = entry.manifest.pack
        account = pack.account if pack else None
        if account is not None:
            out += [*account.home, *(p for each in account.platform_home.values() for p in each)]
    return tuple(dict.fromkeys(out)), moved


# Returns: The places ``pattern`` names under ``top``: one that is not there too (what is made there later is closed as
#   well), with "*" those that are there, and the name without it.
def _under(top: Path, pattern: str) -> list[str]:
    path = top / pattern
    if "*" not in path.name:
        return [str(path)]
    try:
        there = [str(path.parent / n) for n in os.listdir(path.parent) if fnmatch.fnmatchcase(n, path.name)]
    except OSError:
        there = []
    plain = path.name.rstrip("*")
    return there + ([str(path.parent / plain)] if "*" not in plain and plain.strip(".-_") else [])


# Returns: ``path`` with a "~" at its start as the home it stands for, as the programs that read such a variable have it.
def _at_home(path: str, home: str | None) -> str:
    return (home or os.path.expanduser("~")) + path[1:] if path == "~" or path.startswith("~/") else path


# Returns: Whether closing ``path``, which a variable names, would close more than an account's own: the home itself or a
#   folder above it, a folder at the top of the disk, a device ($HISTFILE may be /dev/null), or a path that is not a full one.
def _too_wide(path: str, homes: list[str]) -> bool:
    real = os.path.realpath(path)
    return (not os.path.isabs(path) or real.startswith("/dev/") or len(Path(real).parts) < 3
            or any(h == real or h.startswith(real + os.sep) for h in homes))


# Returns: The places a project's code may not read, whether they are there or not, in the homes of
#   harness.runtime.sandbox.homes and where the person's variables put them: {place: whether it is one of accounts()}.
def closed(environ=None) -> dict[str, bool]:
    from harness.runtime import sandbox

    env = os.environ if environ is None else environ
    env = {k: _at_home(v, env.get("HOME")) for k, v in env.items()}
    homes = [Path(h) for h in sandbox.homes()]
    if env.get("HOME") and Path(env["HOME"]) not in homes:
        homes.append(Path(env["HOME"]))
    real_homes = [os.path.realpath(h) for h in homes]
    places, moved = named()
    alone = set(accounts())
    out: dict[str, bool] = {}

    def add(paths, account: bool) -> None:
        for p in paths:
            out[p] = out.get(p, False) or account

    for h in homes:
        for pattern in places:
            add(_under(h, pattern), pattern in alone)
    # (A variable that names the whole home, or more, says nothing of an account.)
    tops = {name: env[name] for name in (*XDG, *MOVED_IN, *moved) if os.path.isabs(env.get(name) or "")}
    for name, under in XDG.items():
        if name in tops:
            for pattern in places:
                if pattern.startswith(under):
                    add(_under(Path(tops[name]), pattern[len(under):]), pattern in alone)
    for name, files in MOVED_IN.items():
        if name in tops:
            add([os.path.join(tops[name], f) for f in files], True)
    lead = [os.path.join(tops[name], under) if under else tops[name] for name, under in moved.items() if name in tops]
    add([p for p in lead if not _too_wide(p, real_homes)], False)
    lead = [_at_home(p, env.get("HOME")) for name in MOVED
            for p in (env.get(name) or "").split(os.pathsep if name == "KUBECONFIG" else "\0") if p]
    add([p for p in lead if not _too_wide(p, real_homes)], True)
    return out


# At how many names of a closed place links are looked for, those at its top first and then folder by folder down: an agent's
# old conversations are thousands of files, and this is done before every start.
_LINKS_AT_MOST = 600
# Where a link of a closed place leads to nothing of the person's alone.
_SYSTEM = ("/usr/", "/bin/", "/sbin/", "/lib", "/etc/", "/opt/", "/nix/", "/snap/", "/dev/", "/proc/", "/sys/")
# Folders of installed packages: their links lead to a store that a project's own environment shares (uv's --link-mode symlink).
_PACKAGES = ("site-packages", "node_modules")


# Returns: What links in ``closed`` places lead to (a sign-in kept in a folder of dotfiles, a browser's folder on another
#   disk): closed too, since it can be read where it is. A folder only from an account's place (accounts()): what an agent's
#   leads to is a skill or a project; and what is linked in it as well.
# Left out: what is the system's, or in ``project`` (the whole one: closing a file keeps the folders above it from being
#   listed); texts (*.md), which are an agent's instructions and often a file of another project; what is linked in installed
#   packages and environments; and programs. In an account's place a file is a program only when it is one of ``started``
#   (what PATH leads to): a script that sets keys looks like one too.
def linked(closed: dict[str, bool], project: str, started=frozenset()) -> list[str]:
    from harness.runtime import sandbox

    homes = [os.path.realpath(h) for h in sandbox.homes()]
    tops: dict[str, bool] = {}
    for place, account in closed.items():
        real = os.path.realpath(place)
        tops[real] = tops.get(real, False) or account
    out: list[str] = []
    for top, account in tops.items():
        inside, folders, seen = [top + os.sep], [top], 0
        while folders and seen < _LINKS_AT_MOST:
            folder = folders.pop(0)
            try:
                entries = list(os.scandir(folder))
            except OSError:
                continue
            seen += len(entries)
            if any(e.name == "pyvenv.cfg" for e in entries):
                continue
            for e in entries:
                if e.name in _PACKAGES:
                    continue
                if not e.is_symlink():
                    if e.is_dir(follow_symlinks=False):
                        folders.append(e.path)
                    continue
                real = os.path.realpath(e.path)
                if real.startswith((*_SYSTEM, project + os.sep, *inside)) or _shows_home(e.path, real, homes):
                    continue
                if os.path.isfile(real):
                    if not real.endswith(".md") and not (_is_program(real) and (not account or real in started)):
                        out.append(real)
                elif account and os.path.isdir(real) and not _too_wide(real, [*homes, project]):
                    out.append(real)
                    folders.append(real)
                    inside.append(real + os.sep)
    return list(dict.fromkeys(out))


# Returns: Whether the link ``path`` shows a place of the home by its own name there, as a program packed as a snap has it
#   (~/snap/<name>/current/Documents -> ~/Documents): no place of that program's.
def _shows_home(path: str, real: str, homes: list[str]) -> bool:
    try:
        to = os.path.join(os.path.dirname(path), os.readlink(path))
    except OSError:
        to = real
    return any(p.startswith(h + os.sep) and path.endswith(p[len(h):]) for p in (real, os.path.normpath(to)) for h in homes)


# Returns: Whether the file ``path`` can be started and is a program by its first bytes (a file of settings may have the
#   mode of one).
def _is_program(path: str) -> bool:
    try:
        if not os.access(path, os.X_OK):
            return False
        with open(path, "rb") as f:
            return f.read(4).startswith((b"#!", b"\x7fELF"))
    except OSError:
        return False


# What makes a folder a project's: with one of these in it.
_PROJECT = (".git", "pyproject.toml", "package.json", "Cargo.toml", "go.mod", "Makefile", "setup.py", "requirements.txt")


# The folders agents may write in, as this process was told (agents_write), links resolved.
_WRITTEN: set[str] = set()


# Keeps that an agent may write in ``folders`` (a run's working copy, the person's project) and in the project each is in: a
#   folder of PATH there counts for nothing from now on, whatever the agent takes away of what shows a project (_PROJECT).
#   Said before an agent works there.
def agents_write(*folders: Path | None) -> None:
    from harness.runtime import sandbox

    homes = {os.path.realpath(h) for h in sandbox.homes()}
    for real in (os.path.realpath(f) for f in folders if f is not None):
        if real not in _WRITTEN:
            _WRITTEN.update((real, _project_of(real, homes) or real))


# Returns: The topmost project ``folder`` is in or is, below every home ("" for none), by ``marks``: agents write in projects
#   and in their copies, so what a folder of PATH there holds counts for nothing.
def _project_of(folder: str, homes: set[str], marks: tuple[str, ...] = _PROJECT) -> str:
    found = ""
    while len(folder) > 1 and folder not in homes:
        if "node_modules" in os.path.basename(folder) or any(os.path.lexists(os.path.join(folder, m)) for m in marks):
            found = folder
        folder = os.path.dirname(folder)
    return found


# Returns: The folders of ``path`` (a PATH) that count, links resolved, each with what the names in it lead to (_led_to).
# An agent may write in ``cwd``, in the folders ``work``, in every project and its copies, and in the temporary folders, so a
#   folder of PATH there counts for nothing: not in Haskap's own folders either, nor in a project or an environment
#   (pyvenv.cfg), but for one in a closed place, where a tool is a project itself (~/.hermes/hermes-agent): _opens says what
#   that one opens.
def _on_path(path: str, cwd: Path, work: tuple[str, ...]) -> list[tuple[str, list[str]]]:
    from harness import paths
    from harness.runtime import confined_driver, sandbox

    here = os.path.realpath(cwd)
    theirs = [here, _project_of(here, {os.path.realpath(h) for h in sandbox.homes()}) or here, *work, *map(os.path.realpath, (
        paths.data_dir(), paths.state_dir(), paths.cache_dir(), *confined_driver.temp_places()))]
    out = []
    for d in dict.fromkeys(path.split(os.pathsep)):
        folder = os.path.realpath(d) if os.path.isabs(d) else ""
        if not folder or folder in _SYSTEM_BINS or any(folder == t or folder.startswith(t + os.sep) for t in theirs):
            continue
        try:
            entries = list(os.scandir(folder))
        except OSError:
            entries = []
        out.append((folder, [real for e in entries for real in _led_to(e)]))
    return out


# What of the closed folders ``hide`` the folders of PATH ``found`` (_on_path) open.
# Returns: (the folders of PATH that lie in one, the programs led to that count).
def _opens(hide: set[str], found: list[tuple[str, list[str]]]) -> tuple[list[str], list[str]]:
    from harness.runtime import sandbox

    homes = {os.path.realpath(h) for h in sandbox.homes()}
    folders, started = [], []
    for folder, led in found:
        inside, project = folder in hide or bool(_place(folder, hide)), _project_of(folder, homes | hide)
        if not project and os.path.exists(os.path.join(os.path.dirname(folder), "pyvenv.cfg")):
            project = os.path.dirname(folder)
        if project and not inside:
            continue
        if inside and folder not in hide:
            folders.append(folder)
        started += [real for real in led if not project or real.startswith(project + os.sep)]
    return folders, started


# Returns: The one of the closed folders ``hide`` that the resolved path ``real`` lies in ("" for none).
def _place(real: str, hide: set[str]) -> str:
    return max((h for h in hide if real.startswith(h + os.sep)), key=len, default="")


# Returns: Those of ``closed`` that are folders, links resolved.
def _folders(closed) -> set[str]:
    return {r for r in map(os.path.realpath, closed) if os.path.isdir(r)}


# Returns: What of ``closed`` places stays readable, so that the programs in them go on working: for each program on
#   ``path`` (a PATH), what a link or a "#!" line there leads to, and the Python of the environment in ``cwd``. Paths with
#   their links resolved, none of them a closed place itself. ``work``: the folders an agent may write beside ``cwd``.
#   ``found``: _on_path of these, where it was read already.
# A link of the environment in ``cwd`` counts only when it leads to a Python that is installed.
def programs(closed, path: str, cwd: Path, *, work: tuple[str, ...] = (), found=None) -> list[str]:
    hide = _folders(closed)
    if not hide:
        return []
    out, started = _opens(hide, _on_path(path, cwd, work) if found is None else found)
    for real in dict.fromkeys(started):
        at = _place(real, hide)
        if at and _is_program(real):
            out += _folder_of(real, at)
    for name in (".venv", "venv"):
        real = os.path.realpath(os.path.join(cwd, name, "bin", "python"))
        at, top = _place(real, hide), os.path.dirname(os.path.dirname(real))
        if at and os.path.dirname(real) == os.path.join(top, "bin") and top != at and _is_program(real) \
                and re.fullmatch(r"python(3(\.\d+)?)?", os.path.basename(real)) \
                and any(fnmatch.fnmatchcase(n, "python3*") for n in _names(os.path.join(top, "lib"))):
            out += [p for p in (os.path.join(top, n) for n in ("bin", "lib", "pyvenv.cfg")) if os.path.exists(p)]
    return [p for p in dict.fromkeys(out) if p not in hide]


def _names(folder: str) -> list[str]:
    try:
        return os.listdir(folder)
    except OSError:
        return []


def _runs(entry: os.DirEntry) -> bool:
    try:
        return entry.is_file() and bool(entry.stat().st_mode & stat.S_IXUSR)
    except OSError:
        return False


# Returns: What a name on PATH leads to, links resolved: itself, and the program its "#!" line names (that as it is written
#   and as it resolves: an environment's python is a link out of it).
def _led_to(entry: os.DirEntry) -> list[str]:
    real = os.path.realpath(entry.path) if entry.is_symlink() else entry.path
    out = [real]
    if _runs(entry):
        try:
            with open(real, "rb") as f:
                first = f.read(512).split(b"\n", 1)[0]
        except OSError:
            return out
        words = first[2:].split() if first.startswith(b"#!") else []
        if words and words[0].startswith(b"/") and not words[0].startswith((b"/usr/", b"/bin/")):
            named = os.fsdecode(words[0])
            out += [os.path.join(os.path.realpath(os.path.dirname(named)), os.path.basename(named)), os.path.realpath(named)]
    return out


# Returns: What the program ``real`` in the closed place ``at`` needs: the topmost folder on the way to it that is an
#   installation (_INSTALLED); else its "bin" with what is beside that; else the file alone.
def _folder_of(real: str, at: str) -> list[str]:
    parent, way = os.path.dirname(real), []
    folder = parent
    while folder != at:
        way.append(folder)
        folder = os.path.dirname(folder)
    for one in reversed(way):
        if any(os.path.exists(os.path.join(one, mark)) for mark in _INSTALLED):
            return [one]
    if way and os.path.basename(parent) in _BINS:
        above = os.path.dirname(parent)
        return [parent, *(p for p in (os.path.join(above, n) for n in _BESIDE) if os.path.isdir(p))]
    return [real]


# Returns: (what is closed to a project's code with the working folder ``cwd``, what of that stays readable), for a program
#   that is started with the PATH ``path``.
def scope(cwd: Path, path: str) -> tuple[list[str], list[str]]:
    from harness.runtime import sandbox

    here = os.path.realpath(cwd)
    # (The project itself may be such a place, ~/.claude as a repository: its own code reads it.)
    shut = {p: account for p, account in closed().items() if os.path.realpath(p) != here}
    if sys.platform in ("win32", "darwin"):
        # (A sandbox there reads only what it is given, and none of these is.)
        return list(shut), []
    homes = {os.path.realpath(h) for h in sandbox.homes()}
    found = _on_path(path, cwd, tuple(_WRITTEN))
    more = linked(shut, _project_of(here, homes, (".git",)) or _project_of(here, homes) or here,
                  set(_opens(_folders(shut), found)[1]))
    every = [*shut, *more]
    return every, programs(every, path, cwd, found=found)
