# adapters/hermes_agent_adapter/choices.py
# Purpose: What a task's first lines ask of Hermes Agent beyond the work itself:
#   * "options: --resume latest --skills review": options of its own `hermes chat`;
#   * "environment: docker IMAGE" (modal, daytona): where its terminal, files and code work (its own
#     terminal backends): the working copy by default, a container of Haskap's container daemon, or
#     a sandbox in the person's own Modal or Daytona account;
#   * "command: sessions list": in its terminal, the `hermes` command it starts with;
#   * "advisors: MODEL, MODEL": its Mixture of Agents: other models of the run's connection that
#     advise the run's model, once for each thing asked, or as "advice: every step" or "advice: every 3
#     steps" says;
#   * "prompts: FILE": in its batch, the prompts it answers side by side, each in a session of its
#     own (without it, each line below the lines is a prompt), its options those of its own batch runner.
# Used by: adapters/hermes_agent_adapter/runner.py, adapters/hermes_agent_adapter/commands.py,
#   tests/entries/test_hermes_agent_terminal.py.

from __future__ import annotations

import re
import shlex
import sys

LOCAL, DOCKER, MODAL, DAYTONA = "local", "docker", "modal", "daytona"
# The services a sandbox elsewhere is started with: (their name, their account's id, what its Python
# needs from its own uv.lock: the extra, and for Modal what lets its client use the run's way out).
SERVICES = {MODAL: ("Modal", "modal", ("hermes-agent[modal]", "aiohttp-socks")),
            DAYTONA: ("Daytona", "daytona", ("hermes-agent[daytona]",))}
# Its own default image of every container backend (hermes_cli/config_defaults.py).
IMAGE = "nousresearch/hermes-sandbox:desktop"
# The folder a container or sandbox has the working copy in.
FOLDER = "/workspace"

_LINE = re.compile(r"^\s*(options|environment|command|advisors|advice)\s*:\s*(\S.*?)\s*$", re.IGNORECASE)
_ADVICE = re.compile(r"^(?:(once)|(every step)|every (\d+) steps)$", re.IGNORECASE)
_NAME = re.compile(r"^[\w.:/-]{1,120}$")
_IMAGE = re.compile(r"^[a-z0-9][A-Za-z0-9._/:@-]{0,254}$")

_MODEL = "the run's model and connection are chosen in Haskap"
_TASK = "the task is the text below the lines"
_CHECK = "Haskap's safety check of each command and its settings of the run stay"
# Its chat options a line may not give, each with why.
REFUSED = {
    "-m": _MODEL, "--model": _MODEL, "--provider": _MODEL, "--base-url": _MODEL,
    "--api-key": _MODEL, "-q": _TASK, "--query": _TASK, "--query-file": _TASK,
    "--yolo": _CHECK, "--accept-hooks": _CHECK, "--ignore-user-config": _CHECK,
    "--safe-mode": _CHECK, "--dev": "it runs its TUI from its sources, which are read-only here",
}
# Those of a run that opens no terminal: how it answers is what Haskap reads.
_READ = "Haskap reads this run's answer; use its terminal for a session"
REFUSED_ALONE = {"--oneshot": _READ, "-Q": _READ, "--quiet": _READ, "--format": _READ,
                 "--source": _READ, "--tui": _READ, "--cli": _READ, "--native": _READ,
                 "--tui-native": _READ}


# Returns: Why the `hermes` command ``words`` is not run in its terminal, or "".
def refused(words: list[str]) -> str:
    # (Options before a command, and without one, are its chat's.)
    if words and (words[0] == "chat" or words[0].startswith("-")):
        for word in words:
            if (name := _name(word)) in REFUSED:
                return f"{name} is not given here: {REFUSED[name]}"
    return ""


# Returns: {"task": the text below the lines, "options": [its chat options], "command": [its
#   terminal's first `hermes` command], "place": (LOCAL, DOCKER, MODAL or DAYTONA, the image),
#   "advisors": [the models that advise the run's], "advice": when they do, in its own words} of
#   ``text``; ``opened`` when the run opens its terminal.
# Errors: ValueError for a line it cannot take, saying why.
def choices(text: str, opened: bool) -> dict:
    out = {"task": "", "options": [], "command": [], "place": (LOCAL, ""), "advisors": [],
           "advice": "user_turn"}
    lines = text.strip().splitlines()
    while lines and (m := _LINE.match(lines[0])):
        key, value = m.group(1).lower(), m.group(2)
        lines = lines[1:]
        if key == "environment":
            out["place"] = _place(value)
            continue
        if key == "advisors":
            out["advisors"] = list(dict.fromkeys(n for n in re.split(r"[,\s]+", value) if n))
            if bad := next((n for n in out["advisors"] if not _NAME.match(n)), ""):
                raise ValueError(f"advisors: {bad!r} is not a model's name")
            continue
        if key == "advice":
            when = _ADVICE.match(value)
            if when is None or when.group(3) and int(when.group(3)) < 1:
                raise ValueError("advice: is once, every step, or every 3 steps")
            out["advice"] = ("user_turn" if when.group(1) else f"every_n:{when.group(3)}"
                             if when.group(3) else "per_iteration")
            continue
        try:
            words = shlex.split(value)
        except ValueError as exc:
            raise ValueError(f"the {key}: line cannot be read: {exc}") from None
        if key == "command":
            if not opened:
                raise ValueError("command: is for Hermes Agent's terminal, where you use its "
                                 "commands")
            out["command"] = words[1:] if words[0] == "hermes" else words
        else:
            out["options"] += words
    not_here = REFUSED if opened else {**REFUSED, **REFUSED_ALONE}
    for word in out["options"]:
        name = _name(word)
        if name in not_here:
            raise ValueError(f"options: {name} is not given here: {not_here[name]}")
    if why := refused(out["command"]):
        raise ValueError(f"command: {why}")
    out["task"] = "\n".join(lines).strip()
    if out["command"] and (out["options"] or out["task"]):
        raise ValueError("a command: line starts that command alone: give its options in it, and "
                         "no task")
    return out


_BATCH_LINE = re.compile(r"^\s*(options|environment|prompts)\s*:\s*(\S.*?)\s*$", re.IGNORECASE)
_FILE = "the prompts are the text below the lines, or a prompts: line's file"
# Its batch runner's own options (batch_runner.py main): {name: whether it takes a value}.
BATCH = {"--batch_size": True, "--run_name": True, "--distribution": True, "--max_turns": True,
         "--num_workers": True, "--resume": False, "--verbose": False,
         "--ephemeral_system_prompt": True, "--log_prefix_chars": True,
         "--providers_allowed": True, "--providers_ignored": True, "--providers_order": True,
         "--provider_sort": True, "--reasoning_effort": True, "--reasoning_disabled": False,
         "--prefill_messages_file": True, "--max_samples": True}
BATCH_REFUSED = {"--model": _MODEL, "--base_url": _MODEL, "--api_key": _MODEL,
                 "--dataset_file": _FILE,
                 "--list_distributions": (
                     "they are default, image_gen, research, science, development, safe, balanced, "
                     "minimal, terminal_only, terminal_web, creative, reasoning, browser_use, "
                     "browser_only, browser_tasks, terminal_tasks and mixed_tasks")}
_NUMBERS = ("--batch_size", "--max_turns", "--num_workers", "--log_prefix_chars", "--max_samples")


# Returns: {"prompts": [the prompts below the lines, one a line], "file": the file a prompts: line
#   names ("" for none), "options": {its batch runner's options, without their dashes: the value, or
#   True}, "place": as choices()} of ``text``, a batch's task.
# Errors: ValueError for a line it cannot take, saying why.
def batch(text: str) -> dict:
    out = {"prompts": [], "file": "", "options": {}, "place": (LOCAL, "")}
    lines, words = text.strip().splitlines(), []
    while lines and (m := _BATCH_LINE.match(lines[0])):
        key, value = m.group(1).lower(), m.group(2)
        lines = lines[1:]
        if key == "environment":
            out["place"] = _place(value)
        elif key == "prompts":
            out["file"] = value
        else:
            try:
                words += shlex.split(value)
            except ValueError as exc:
                raise ValueError(f"the options: line cannot be read: {exc}") from None
    while words:
        given, sign, value = words.pop(0).partition("=")
        name = given.replace("-", "_").replace("__", "--", 1)
        if name in BATCH_REFUSED:
            raise ValueError(f"options: {given} is not given here: {BATCH_REFUSED[name]}")
        if name not in BATCH:
            raise ValueError(f"options: {given} is not an option of its batch: {', '.join(BATCH)}")
        if BATCH[name] and not sign:
            if not words:
                raise ValueError(f"options: {given} needs a value")
            value = words.pop(0)
        if name in _NUMBERS and not (value.isdigit() and int(value)):
            raise ValueError(f"options: {given} takes a number, 1 or more")
        if not BATCH[name] and sign and value.lower() not in ("true", "false"):
            raise ValueError(f"options: {given} takes no value")
        out["options"][name[2:]] = (int(value) if name in _NUMBERS else value) if BATCH[name] \
            else value.lower() != "false"
    # (Upstream asks for both; its own examples have ten prompts to a worker's batch.)
    out["options"] = {"batch_size": 10, "run_name": "hermes", **out["options"]}
    if not re.fullmatch(r"\w[\w.-]{0,80}", out["options"]["run_name"]):
        raise ValueError("options: --run_name names a folder: letters, digits, _, - and .")
    out["prompts"] = [ln.strip() for ln in lines if ln.strip()]
    if bool(out["prompts"]) == bool(out["file"]):
        raise ValueError("its batch needs prompts: one a line below the lines, or a file of your "
                         "project named by a prompts: line, and not both")
    return out


# Returns: The option ``word`` gives, without its value ("--model=x", "-mx").
def _name(word: str) -> str:
    if word.startswith("--"):
        return word.split("=", 1)[0]
    return word[:2] if word.startswith("-") else word


# Returns: (where, the image) an "environment:" line names.
def _place(value: str) -> tuple[str, str]:
    kind, _, image = value.partition(" ")
    kind, image = kind.lower(), image.strip()
    if kind not in (LOCAL, DOCKER, MODAL, DAYTONA) or (kind == LOCAL and image) \
            or (image and not _IMAGE.match(image)):
        raise ValueError("environment: is local (your working copy), docker, modal or daytona, each "
                         f"with an image if you like (its own is {IMAGE})")
    if kind == DOCKER and not sys.platform.startswith("linux"):
        raise ValueError("environment: docker works on Linux only: Haskap's container daemon runs "
                         "there")
    return kind, "" if kind == LOCAL else image or IMAGE


# Returns: Its configuration's "terminal" section for work at ``place``, for a run of at most
#   ``life`` seconds ({} for the working copy itself); ``each`` for a batch, whose every prompt has a
#   container or sandbox of its own, without the working copy.
def terminal_config(place: tuple[str, str], life: int, each: bool = False) -> dict:
    kind, image = place
    if kind == LOCAL:
        return {}
    # One container or sandbox for the whole run, ended with it.
    own = {"backend": kind, f"{kind}_image": image, "container_persistent": False,
           "lifetime_seconds": life}
    if kind == DOCKER:
        return {**own, "docker_mount_cwd_to_workspace": not each,
                "docker_persist_across_processes": False}
    return {**own, "cwd": FOLDER, **({"modal_mode": "direct"} if kind == MODAL else {})}
