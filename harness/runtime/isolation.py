# harness/runtime/isolation.py
# Purpose: Isolates a process (demo, development, tests) from the person's credentials, sign-ins and providers.
# Used by: scripts.dev_ui, scripts.live_check, scripts.plan_check,
#   scripts.plan_probe; tests.support.standin, tests.conftest (npm_registry_host),
#   tests.infra.test_rename_compat.
# isolate_process(root) changes this process's environment, and so what it starts:
# credential variables are removed; configuration, state, data and cache are under
# root, so saved keys, the GitHub token, sign-ins and browser sessions are the empty
# isolated ones; HASKAP_LOCAL_ONLY is set (the mailer then writes to a local outbox
# or a loopback server, harness.access.mailer). The socket guard
# (egress_guard.install_socket_guard) patches socket.socket.connect in this Python
# process only: a connect beyond loopback and the npm registry host is refused.
# Child processes inherit the environment, not the guard, and sockets made outside
# Python's socket class (native libraries) are not checked. Nothing here is undone.

from __future__ import annotations

import os
from pathlib import Path

# Names removed in isolated state when their value starts with "http" and its host is
# not loopback. HASKAP_PROVIDER_ENDPOINTS holds JSON, not a URL, so this check never
# removes it; harness.runtime.provider_keys accepts only loopback URLs from it.
URL_OVERRIDES = ("HASKAP_OPENAI_AUTH_BASE", "HASKAP_OPENAI_API_BASE", "HASKAP_PROVIDER_ENDPOINTS")


# Returns the person's own configuration directories: ~/.config/haskap, its legacy-named
# sibling (legacy_names.LEGACY), and <checkout>/haskap-data when there is a checkout.
def _real_config_dirs() -> list[Path]:
    from harness.paths import default_home
    from harness.runtime.legacy_names import LEGACY, NEW

    out = [Path.home() / ".config" / NEW, Path.home() / ".config" / LEGACY]
    home = default_home()
    return out + ([home] if home is not None else [])


# Isolates this process under root. Irreversible.
# Returns: The dict of variables it set in os.environ (the XDG layout under root,
#   HASKAP_LOCAL_ONLY, HASKAP_NETWORK_ALLOW naming the npm registry host, and others).
# Errors: harness.paths.RealDataRefused when root is, or holds, the person's own data.
# Side effects: Creates root and marks it a scratch root (harness.paths.mark_scratch_root:
#   under a test, the storage writers accept it). Deletes from os.environ every credential name
#   (credentials.credential_names, PROVIDER_NAMES, GITHUB_TOKEN, GH_TOKEN), any name
#   ending in _API_KEY, a non-loopback http URL_OVERRIDES value, every name under the legacy prefix,
#   HASKAP_DATA_HOME, and HASKAP_SUBSCRIPTIONS when it lies under _real_config_dirs;
#   then sets the returned variables and installs the in-process socket guard.
# Credentials under other variable names are not removed. No file is hidden: only
# the default locations move, and the person's files stay readable by path.
def isolate_process(root: Path) -> dict[str, str]:
    from harness.paths import LOCAL_ONLY_ENV, is_loopback, mark_scratch_root
    from harness.runtime import egress_guard
    from harness.runtime.credentials import PROVIDER_NAMES, credential_names

    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    mark_scratch_root(root)
    cut = set(credential_names()) | set(PROVIDER_NAMES) | {"GITHUB_TOKEN", "GH_TOKEN"}
    for name in list(os.environ):
        if name in cut or name.upper().endswith("_API_KEY"):
            del os.environ[name]
    for name in URL_OVERRIDES:
        value = os.environ.get(name, "")
        if value and value.startswith("http") and not is_loopback(value):
            del os.environ[name]
    # Nor any variable under the legacy prefix: an isolated process sets its own.
    from harness.runtime.legacy_names import LEGACY_ENV_PREFIX

    for name in [n for n in os.environ if n.startswith(LEGACY_ENV_PREFIX)]:
        del os.environ[name]
    # Its data root is the isolated XDG one set below, never a person's own
    # (harness.paths.data_dir reads $HASKAP_DATA_HOME first).
    os.environ.pop("HASKAP_DATA_HOME", None)
    subs = os.environ.get("HASKAP_SUBSCRIPTIONS", "")
    if subs and any(Path(subs).resolve().is_relative_to(d.resolve())
                    for d in _real_config_dirs()):
        del os.environ["HASKAP_SUBSCRIPTIONS"]
    values = {
        # The isolation layout, under the directories below: never the
        # checkout's own haskap-data (harness.paths). A child that keeps
        # HASKAP_HOME but not the layout lands in the isolated root too.
        "HASKAP_LAYOUT": "xdg",
        "HASKAP_HOME": str(root / "haskap_home"),
        "XDG_CONFIG_HOME": str(root / "xdg_config_home"),
        "XDG_DATA_HOME": str(root / "xdg_data_home"),
        "XDG_STATE_HOME": str(root / "xdg_state_home"),
        "XDG_CACHE_HOME": str(root / "xdg_cache_home"),
        LOCAL_ONLY_ENV: "1",
        # Its own run archive, never the person's (config.resolved_archive_root).
        "HASKAP_ARCHIVE_ROOT": str(root / "archive"),
        "HASKAP_ROOTS_HOME": str(root / "home"),
        "LITELLM_LOCAL_MODEL_COST_MAP": "True",
        "OPENHANDS_SUPPRESS_BANNER": "1",
        # The one named host still reachable: the npm registry the web-app
        # checks' package cache fetches from. Not a provider; no credential.
        "HASKAP_NETWORK_ALLOW": npm_registry_host(),
    }
    os.environ.update(values)
    egress_guard.install_socket_guard()
    return values


# Returns the host name of harness.specialists.deps.UPSTREAM (the npm registry the
# web-app checks install from), or "" when the URL has none.
def npm_registry_host() -> str:
    from urllib.parse import urlsplit

    from harness.specialists.deps import UPSTREAM

    return urlsplit(UPSTREAM).hostname or ""


# Writes a copy of the pipeline configuration whose roots (runs_root, copy_root,
# archive_root, snapshot_root, project_root) are absolute paths under root: a relative
# root would otherwise resolve under the real home.
# Inputs: source defaults to <harness root>/config/pipeline.yaml.
# Returns: The path of the written <root>/config/pipeline.yaml.
# Errors: OSError through the file operations (for example a missing source).
# Side effects: Creates <root>/config; copies agents.yaml and the modes folder from
#   beside source when present. Text edit, not YAML parsing: every line whose key is
#   one of the roots is dropped (at any indentation), and the roots are appended.
def isolated_config(root: Path, source: Path | None = None) -> Path:
    import shutil

    from harness.paths import harness_root

    src = Path(source) if source else harness_root() / "config" / "pipeline.yaml"
    cfg = Path(root) / "config"
    cfg.mkdir(parents=True, exist_ok=True)
    for name in ("agents.yaml",):
        if (src.parent / name).exists():
            shutil.copyfile(src.parent / name, cfg / name)
    if (src.parent / "modes").is_dir():
        shutil.copytree(src.parent / "modes", cfg / "modes", dirs_exist_ok=True)
    roots = {"runs_root": "runs", "copy_root": "copies", "archive_root": "archive",
             "snapshot_root": "snapshots", "project_root": "projects"}
    lines = [ln for ln in src.read_text().splitlines()
             if ln.split(":", 1)[0].strip() not in roots]
    lines += [f'{k}: "{Path(root) / v}"' for k, v in roots.items()]
    out = cfg / "pipeline.yaml"
    out.write_text("\n".join(lines) + "\n")
    return out
