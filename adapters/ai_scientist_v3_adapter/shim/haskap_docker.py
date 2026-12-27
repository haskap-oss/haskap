# adapters/ai_scientist_v3_adapter/shim/haskap_docker.py
# Purpose: The `docker` AI-Scientist-v3 runs in its jail (first on its PATH, as a program Haskap
#   writes for the run: adapters/ai_scientist_v3_adapter/runner.py), in front of Haskap's docker
#   shim and the pinned Docker CLI on Haskap's container daemon. Every command passes unchanged
#   except a `docker run` / `docker create` (`docker container run|create`) of the run's agent
#   image (the image Haskap built from container/Containerfile: by image id, so its lease tags
#   and digests count) on a network: that container is where it starts its agents (its
#   `docker run ... sleep infinity` sessions and one-shot agent runs), and it is given, at their
#   own paths, what its agents are given in the jail:
#   * Haskap's programs for the run read-only (the wrapped `claude`, `codex`, `opencode`, the
#     pinned Headless and Node), the agents' pinned installations and in-jail helpers, the
#     checked skills' folder, and each agent's own writable folders; what the jail hides in
#     them hidden again, what it seals read-only again;
#   * the pinned Headless as the image's /usr/local/bin/headless, where its scripts start it in
#     a container;
#   * the run's service sockets at the jail's paths (each command checked, each call's skills
#     checked: sent, since its call folder is the container's /workspace; the plan's sign-in;
#     the meter; questions to the person);
#   * PATH with Haskap's programs first, the variables the wrappers read (the run's grant token
#     from the environment, never on a command line), Headless's Claude Code;
#   * the run's way out at the address its agents reach it at in the jail (127.0.0.1:<port>):
#     the container's first program is Haskap's relay (adapters/_shared/injail/way_out_relay.py)
#     to the daemon's way out, then its own command. On --network host the daemon's namespace
#     serves that port itself.
#   A container of that image started without --user is started as the daemon's root (this
#   account: its image's own user is an id the daemon does not have). Its evaluators' containers
#   (--network none) get nothing else added, except that the one whose command is its evaluator
#   runner (src/variants_pipeline/sandbox_runner.py), which becomes this account's user before it
#   runs a variant's code, is started through haskap_evaluator.py beside this file (bound
#   read-only at EVALUATOR), since that user is no id the daemon has either. Every other image
#   gets nothing at all.
#   Standard library only (run with -I).
# Used by: the program `docker` the runner writes (exec <python> -I haskap_docker.py "$@"),
#   tests/entries/test_ai_scientist_containers.py.

from __future__ import annotations

import json
import os
import subprocess
import sys

# The Docker CLI's options before its subcommand that take a value.
_GLOBAL_VALUED = {"-H", "--host", "--config", "--context", "-c", "-l", "--log-level",
                  "--tlscacert", "--tlscert", "--tlskey"}
# `docker run` / `create` options that take no value (the rest take one).
_BOOL_LONG = {"--detach", "--rm", "--init", "--interactive", "--tty", "--read-only",
              "--privileged", "--publish-all", "--no-healthcheck", "--oom-kill-disable",
              "--sig-proxy", "--quiet", "--help", "--disable-content-trust", "--use-api-socket"}
_BOOL_SHORT = set("ditPq")


# Returns: (the index of the image in ``args``, or -1; {option: [(its index, its value)]}) of a
#   run's or create's arguments ``args`` (what follows the subcommand).
def parse(args: list[str]) -> tuple[int, dict[str, list[tuple[int, str]]]]:
    seen: dict[str, list[tuple[int, str]]] = {}
    k = 0
    while k < len(args):
        a = args[k]
        if a == "--":
            return (k + 1 if k + 1 < len(args) else -1), seen
        if not a.startswith("-") or a == "-":
            return k, seen
        if a.startswith("--"):
            name, eq, val = a.partition("=")
            if eq or name in _BOOL_LONG:
                seen.setdefault(name, []).append((k, val))
                k += 1
                continue
            seen.setdefault(name, []).append((k, args[k + 1] if k + 1 < len(args) else ""))
            k += 2
            continue
        letters, j = a[1:], 0
        took_next = False
        while j < len(letters):
            c = letters[j]
            if c in _BOOL_SHORT:
                seen.setdefault("-" + c, []).append((k, ""))
                j += 1
                continue
            rest = letters[j + 1:]
            if rest:
                seen.setdefault("-" + c, []).append((k, rest.removeprefix("=")))
            else:
                seen.setdefault("-" + c, []).append((k, args[k + 1] if k + 1 < len(args) else ""))
                took_next = True
            break
        k += 2 if took_next else 1
    return -1, seen


# Returns: {"Id", "Env", "Entrypoint", "Cmd"} of image ``ref`` on the daemon, or None.
def inspect(real: str, ref: str) -> dict | None:
    # Its whole configuration: a daemon leaves an empty field out (Podman: Entrypoint).
    done = subprocess.run([real, "image", "inspect", "--format",
                           '{"Id":{{json .Id}},"Config":{{json .Config}}}', ref],
                          capture_output=True, text=True, timeout=60, check=False)
    if done.returncode != 0:
        return None
    try:
        got = json.loads(done.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        return None
    config = got.get("Config") or {}
    return {"Id": got.get("Id"), "Env": config.get("Env"),
            "Entrypoint": config.get("Entrypoint"), "Cmd": config.get("Cmd")}


def _bind(src: str, dst: str, ro: bool) -> list[str]:
    if "," in src or "," in dst:
        return ["-v", f"{src}:{dst}" + (":ro" if ro else "")]
    return ["--mount", f"type=bind,src={src},dst={dst}" + (",readonly" if ro else "")]


def _under(p: str, roots: list[str]) -> bool:
    return any(p == r or p.startswith(r.rstrip("/") + "/") for r in roots)


# Returns: The options that give an agent container of the run what its agents have in the jail
#   (the module header), from the run's settings ``cfg``, for an image whose own PATH is
#   ``image_path``.
def given(cfg: dict, image_path: str) -> list[str]:
    out: list[str] = []
    ro = [p for p in cfg.get("ro", ()) if os.path.exists(p)]
    rw = [p for p in cfg.get("rw", ()) if os.path.exists(p)]
    for p in ro:
        out += _bind(p, p, True)
    for p in rw:
        out += _bind(p, p, False)
    mounted = [*ro, *rw]
    for p in cfg.get("sealed", ()):
        if os.path.exists(p) and _under(p, rw) and p not in ro:
            out += _bind(p, p, True)
    for p in cfg.get("hidden", ()):
        if not _under(p, mounted):
            continue
        if os.path.isdir(p):
            out += ["--mount", f"type=tmpfs,dst={p},tmpfs-size=4096,tmpfs-mode=0555"]
        elif os.path.exists(p):
            out += _bind("/dev/null", p, True)
    for s in cfg.get("sockets", ()):
        if os.path.exists(s):
            out += _bind(s, s, False)
    if cfg.get("headless"):
        out += _bind(cfg["headless"], "/usr/local/bin/headless", True)
    path = ":".join([*cfg.get("path", ()), *([image_path] if image_path else [])])
    out += ["-e", f"PATH={path}"]
    for k, v in sorted((cfg.get("env") or {}).items()):
        out += ["-e", f"{k}={v}"]
    for k in cfg.get("pass", ()):
        if os.environ.get(k):
            # By name: the value from this program's environment, never on its command line.
            out += ["-e", k]
    return out


# Where haskap_evaluator.py is bound in an evaluator's container.
EVALUATOR = "/haskap-evaluator.py"
# The end of the path of its evaluator runner, as its command names it.
SANDBOX_RUNNER = "/variants_pipeline/sandbox_runner.py"


# Returns: The arguments ``args`` of an evaluator's container, its image at ``at``, with its
#   evaluator runner started through haskap_evaluator.py; unchanged for any other command.
def evaluated(args: list[str], at: int) -> list[str]:
    runner = next((i for i in range(at + 1, len(args)) if args[i].endswith(SANDBOX_RUNNER)), -1)
    # Its own form only: the image's Python and that Python's options before the runner.
    if runner < at + 2 or not all(a.startswith("-") for a in args[at + 2:runner]):
        return args
    here = os.path.join(os.path.dirname(os.path.abspath(__file__)), "haskap_evaluator.py")
    return [*args[:at], *_bind(here, EVALUATOR, True), *args[at:runner], EVALUATOR,
            *args[runner:]]


# Returns: The arguments ``args`` (after `run` / `create`) with what an agent container of the
#   run is given (``given``) and its way out's relay first, when the image is the run's agent
#   image on a network; else unchanged.
def rewrite(real: str, cfg: dict, args: list[str]) -> list[str]:
    at, seen = parse(args)
    if at < 0:
        return args
    ours = inspect(real, cfg["image"])
    theirs = inspect(real, args[at])
    if ours is None or theirs is None or ours.get("Id") != theirs.get("Id"):
        return args
    if not (seen.get("--user") or seen.get("-u")):
        # Its image's own user (agent, uid 1000) is an id the daemon does not have: a container
        # started without --user (its scripts' image checks) is started as the daemon's root,
        # this account, as its scripts start every other one.
        args = ["--user", "0:0", *args]
        at, seen = parse(args)
    network = (seen.get("--network") or seen.get("--net") or [(0, "")])[-1][1]
    if network == "none":
        return evaluated(args, at)
    image_path = next((e.split("=", 1)[1] for e in theirs.get("Env") or ()
                       if e.startswith("PATH=")), "/usr/local/bin:/usr/bin:/bin")
    opts, image, command = args[:at], args[at], args[at + 1:]
    added = given(cfg, image_path)
    if network != "host" and cfg.get("relay"):
        # Its command behind the relay: the entrypoint it named (or the image's), then its
        # command (or, with neither given, the image's).
        named = seen.get("--entrypoint")
        if named:
            entry = [named[-1][1]] if named[-1][1] else []
            drop = {i for i, _v in named}
            kept: list[str] = []
            i = 0
            while i < len(opts):
                if i in drop:
                    i += 1 if opts[i].startswith("--entrypoint=") else 2
                    continue
                kept.append(opts[i])
                i += 1
            opts = kept
        else:
            entry = list(theirs.get("Entrypoint") or [])
            if not command:
                command = list(theirs.get("Cmd") or [])
        if entry or command:
            way, port = cfg["way_out"]
            # (By its native form where the runner gave one and it is here, else the image's
            # Python: adapters/_shared/injail/helper_bin.py.)
            native = cfg.get("relay_native") or ""
            if native and os.path.exists(native):
                added += ["--entrypoint", native]
                command = [cfg["relay"], str(cfg["port"]), str(way), str(port), "--",
                           *entry, *command]
            else:
                added += ["--entrypoint", cfg["python"]]
                command = ["-I", cfg["relay"], str(cfg["port"]), str(way), str(port), "--",
                           *entry, *command]
    return [*opts, *added, image, *command]


def main(argv: list[str]) -> int:
    with open(os.environ["HASKAP_AGSCI_CONTAINERS"], encoding="utf-8") as fh:
        cfg = json.load(fh)
    real = cfg["docker"]
    for k in cfg.get("pass", ()):
        if not os.environ.get(k) and cfg.get("grant_helper") and k in cfg.get("grants", ()):
            # Where the orchestrator called docker with a filtered environment: from its own
            # process, as the agents' wrappers do (injail/host_grant.py).
            got = subprocess.run(["/usr/bin/python3", "-I", cfg["grant_helper"], k],
                                 capture_output=True, text=True, timeout=30, check=False)
            if got.returncode == 0 and got.stdout.strip():
                os.environ[k] = got.stdout.strip()
    args = list(argv)
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in _GLOBAL_VALUED else 1
    j = i + 1
    sub = args[i] if i < len(args) else ""
    if sub == "container" and j < len(args):
        sub, j = args[j], j + 1
    if sub in ("run", "create"):
        args = args[:j] + rewrite(real, cfg, args[j:])
    os.execv(real, [real, *args])
    return 127


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
