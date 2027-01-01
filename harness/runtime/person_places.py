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
# What a link in one of them leads to elsewhere is closed as well (scope). A program that lies in one (~/.claude/local/claude,
# ~/.codex/bin) and is on PATH, or is led to by a link or a "#!" line there, or is the Python of the project's environment,
# stays readable: its own folder, never the place itself.
# Not covered: a place this list does not name; a hard link elsewhere to a file in one; a folder that a link in an agent's
# place leads to. Maven's and Gradle's settings (~/.m2/settings.xml, ~/.gradle/gradle.properties) stay readable, as a build by
# them needs them: Java finds the person's real home by itself.

from __future__ import annotations

import functools
import os
from pathlib import Path

from harness.platform import native

# (harness/platform/shared/native/src/runtime/person_places.rs)
_native = native.part("person_places")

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


# Returns: The same, as the library asks for them.
@functools.cache
def _places() -> object:
    places, moved = named()
    alone = set(accounts())
    return _native.Places([(p, p in alone) for p in places], list(XDG.items()), [(v, list(f)) for v, f in MOVED_IN.items()],
                          list(moved.items()), list(MOVED))


# Returns: The places a project's code may not read, whether they are there or not, in the homes of
#   harness.runtime.sandbox.homes and where the person's variables put them: {place: whether it is one of accounts()}.
#   (A variable that names the whole home, a device or a folder at the top of the disk closes none of these.)
def closed(environ=None) -> dict[str, bool]:
    from harness.runtime import sandbox

    return _places().closed(os.environ if environ is None else environ, sandbox.homes(), os.path.expanduser("~"))


# The folders agents may write in, as this process was told (agents_write), links resolved.
_WRITTEN: set[str] = set()


# Keeps that an agent may write in ``folders`` (a run's working copy, the person's project) and in the project each is in: a
#   folder of PATH there counts for nothing from now on, whatever the agent takes away of what shows a project (.git, an
#   environment's pyvenv.cfg). Said before an agent works there.
def agents_write(*folders: Path | None) -> None:
    from harness.runtime import sandbox

    _WRITTEN.update(_native.written([f for f in folders if f is not None], sandbox.homes(), _WRITTEN))


# Returns: (what is closed to a project's code with the working folder ``cwd``: closed(), and what links in these places lead
#   to; what of that stays readable: the programs there that the PATH ``path`` leads to, and the Python of the environment in
#   cwd). The project itself may be such a place (~/.claude as a repository): its own code reads it.
def scope(cwd: Path, path: str) -> tuple[list[str], list[str]]:
    from harness import paths
    from harness.runtime import confined_driver, sandbox

    private = [paths.data_dir(), paths.state_dir(), paths.cache_dir(), *confined_driver.temp_places()]
    return _native.scope(closed(), sandbox.homes(), cwd, path, _WRITTEN, private)
