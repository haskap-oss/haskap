# adapters/goose_adapter/container.py
# Purpose: goose's --container (its extensions run in a container, by `docker exec`) on Haskap's own
#   container daemon, for a "goose: --container IMAGE" line of a task, on Linux: the person's own
#   Docker is out of a run's reach, so what the line names is an image. shim/start_container.py
#   starts a container of it before goose, with the working copy at its own path and the pinned
#   goose in it (which goose's built-in extensions need there), and goose is given that container's
#   name. shim/bin/docker is the `docker` goose then runs: Haskap's own tools stay in the run's
#   sandbox, everything else goes on to the container.
# Used by: adapters/goose_adapter/runner.py; tests/entries/test_goose_container.py.

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SHIM = HERE / "shim"
START = SHIM / "start_container.py"
BIN = SHIM / "bin"
OPTION = "--container"
# The container goose is given, and the variable the start reads what to start from.
NAME = "haskap-goose"
SPEC_ENV = "HASKAP_GOOSE_CONTAINER"
_IMAGE = re.compile(r"(?!-)[\w.:-]+(?:/[\w.-]+)*(?::[\w.-]{1,128})?(?:@sha256:[0-9a-f]{64})?")
# Where a registry sends whoever pulls from it (its token service, its files), by its host.
_HUB = "docker.io"
PULLS = {
    _HUB: ("registry-1.docker.io", "auth.docker.io", "production.cloudflare.docker.com",
           "production.cloudfront.docker.com"),
    "ghcr.io": ("ghcr.io", "pkg-containers.githubusercontent.com"),
    "quay.io": ("quay.io", "cdn.quay.io", "cdn01.quay.io", "cdn02.quay.io", "cdn03.quay.io"),
    "registry.gitlab.com": ("registry.gitlab.com", "gitlab.com", "cdn.registry.gitlab-static.net"),
}


# Returns: (the image its --container option among ``options`` names, or "", the other options).
# Errors: ValueError for one that is not an image's name, or where there is no such daemon.
def asked(options: list[str]) -> tuple[str, list[str]]:
    image, rest, i = "", [], 0
    while i < len(options):
        name, eq, value = options[i].partition("=")
        if name != OPTION:
            rest.append(options[i])
        elif eq:
            image = value
        else:
            i += 1
            image = options[i] if i < len(options) else ""
        if name == OPTION and not _IMAGE.fullmatch(image):
            raise ValueError("goose: --container names an image (python:3.12): its extensions run "
                             "in a container of it on Haskap's own container daemon")
        i += 1
    if image and not sys.platform.startswith("linux"):
        raise ValueError("goose: --container works on Linux only: Haskap's container daemon runs "
                         "there")
    return image, rest


_LINE = re.compile(r"^[ \t]*goose\s*:[ \t]*(--container(?:=|[ \t]+)\S+)[ \t]*\n?", re.MULTILINE)


# Returns: (the image a line of its own, "goose: --container IMAGE", names in ``text``, or "",
#   ``text`` without it). Errors: as ``asked``.
def line(text: str) -> tuple[str, str]:
    m = _LINE.search(text)
    if m is None:
        return "", text
    return asked(m.group(1).split())[0], _LINE.sub("", text)


# Returns: What goose's jail reads for it (nothing with no ``image``).
def reads(image: str) -> tuple[Path, ...]:
    return (SHIM,) if image else ()


# Returns: ``image`` with its registry and tag, as Docker reads a short name.
def full(image: str) -> str:
    first, slash, rest = image.partition("/")
    if not slash:
        image = f"{_HUB}/library/{image}"
    elif not ("." in first or ":" in first or first == "localhost"):
        image = f"{_HUB}/{image}"
    elif first == "index.docker.io":
        image = f"{_HUB}/{rest}"
    return image if "@" in image or ":" in image.rsplit("/", 1)[1] else image + ":latest"


# Returns: The hosts a pull of ``image`` reaches (443, through the run's way out).
def hosts(image: str) -> tuple[str, ...]:
    registry = full(image).split("/", 1)[0]
    if registry == "localhost" or ":" in registry:
        return ()
    return PULLS.get(registry, (registry,))


# Returns: ``argv`` (goose's launch) started with a container of ``image`` running: ``program`` the
#   pinned goose. The variables it needs are put in ``env``.
def around(ctx, image: str, argv, program: Path, env: dict) -> tuple[str, ...]:
    library = ctx.inputs.get("library")
    binds = [f"{ctx.workspace}:{ctx.workspace}", f"{program}:/usr/local/bin/goose:ro",
             *([f"{library}:{library}:ro"] if library is not None else [])]
    env[SPEC_ENV] = json.dumps({"name": NAME, "image": full(image), "binds": binds,
                                "folder": str(ctx.workspace)})
    # (The folder goose looks for an extension's program in first.)
    env["GOOSE_SEARCH_PATHS"] = json.dumps([str(BIN)])
    return ("/usr/bin/python3", str(START), "--", *(str(a) for a in argv))
