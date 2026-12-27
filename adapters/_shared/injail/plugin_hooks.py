# adapters/_shared/injail/plugin_hooks.py
# Purpose: Runs a skill pack's Claude Code plugin hooks on a host that is not Claude Code (Codex,
#   OpenCode): `plugin_hooks.py <host> <spec>` with one event of the host's on stdin. The event is
#   put in the words Claude Code uses (its Write, Edit, Read, Bash and Agent tools and their
#   arguments; a patch of several files is one call a file), the hooks whose matcher it meets run
#   as Claude Code runs them, and their answers are joined into one, printed as JSON in the form
#   Codex and Claude Code share, which OpenCode's Haskap plugin reads too. A hook can refuse a call,
#   ask for more work or add words for the model; it can never allow what Haskap refused, nor
#   change a call that Haskap has checked.
# Used by: adapters/codex_adapter/runner.py (each event's one hook command),
#   adapters/opencode_adapter/plugin/index.js, tests/entries/test_plugin_hooks.py. Run in the jail
#   with the system python and -I; standard library only.
#
# The spec is base64 of {"plugins": [{"root", "hooks": {event: [{"matcher", "hooks": [{"command",
# "timeout", "shell"}]}]}}]} (adapters/_shared/skills.plugin_hooks), each command already going
# through Haskap's check first (hook_check.py).

import base64
import json
import os
import re
import signal
import subprocess
import sys

# Claude Code's own limit on a command hook that names none, in seconds.
DEFAULT_TIMEOUT = 600
# What each event's matcher is matched with, other than a tool's name.
MATCHED = {"SessionStart": "source", "SessionEnd": "reason", "PreCompact": "trigger",
           "PostCompact": "trigger", "SubagentStart": "agent_type", "SubagentStop": "agent_type",
           "Notification": "notification_type"}
TOOL_EVENTS = ("PreToolUse", "PostToolUse", "PermissionRequest")
# The events whose plain printed text Claude Code gives the model.
SAID = ("SessionStart", "UserPromptSubmit")
# Other names of a tool a matcher may use.
ALSO = {"Agent": ("Task",), "Edit": ("MultiEdit",)}


# Returns: [(Claude Code's tool, its arguments)] for each file of patch ``text`` (Codex's and
#   OpenCode's patch format), paths from folder ``cwd``: a new file is a Write, a changed or
#   deleted one an Edit, a moved one both.
def patch_calls(text, cwd):
    calls, now = [], None

    def full(p):
        return os.path.normpath(os.path.join(cwd, p.strip()))

    for line in text.splitlines():
        m = re.match(r"\*\*\* (Add|Update|Delete) File: (.+)$", line)
        if m:
            now = {"kind": m.group(1), "path": full(m.group(2)), "old": [], "new": [], "to": ""}
            calls.append(now)
        elif line.startswith("*** Move to: ") and now:
            now["to"] = full(line[len("*** Move to: "):])
        elif line.startswith(("***", "@@")) or now is None:
            continue
        elif line.startswith("+"):
            now["new"].append(line[1:])
        elif line.startswith("-"):
            now["old"].append(line[1:])
        else:
            now["old"].append(line[1:])
            now["new"].append(line[1:])
    out = []
    for c in calls:
        old, new = "\n".join(c["old"]), "\n".join(c["new"])
        if c["kind"] == "Add":
            out.append(("Write", {"file_path": c["path"], "content": new + "\n" if new else ""}))
            continue
        out.append(("Edit", {"file_path": c["path"], "old_string": old, "new_string": new}))
        if c["to"]:
            out.append(("Edit", {"file_path": c["to"], "old_string": old, "new_string": new}))
    return out


# Returns: [(Claude Code's tool, its arguments)] for one call of ``host``'s tool ``name`` with
#   ``given``, paths from folder ``cwd``. A tool Claude Code has no like of keeps its name.
def calls_of(host, name, given, cwd):
    if isinstance(given, str):
        try:
            given = json.loads(given)
        except ValueError:
            given = {"command": given}
    given = given if isinstance(given, dict) else {}
    if name == "apply_patch" or (host == "opencode" and name == "patch"):
        text = given.get("command") or given.get("input") or given.get("patchText") or ""
        return patch_calls(str(text), cwd) or [(name, given)]
    if name in ("spawn_agent", "Agent"):
        return [("Agent", given)]
    if host != "opencode":
        return [(name, given)]
    at = given.get("path") or given.get("filePath")
    file = {"file_path": os.path.normpath(os.path.join(cwd, str(at)))} if at else {}
    if name in ("shell", "bash"):
        return [("Bash", {k: v for k, v in given.items() if k in ("command", "timeout")})]
    if name == "write":
        return [("Write", {**file, "content": given.get("content", "")})]
    if name == "edit":
        return [("Edit", {**file, "old_string": given.get("oldString", ""),
                          "new_string": given.get("newString", ""),
                          "replace_all": bool(given.get("replaceAll"))})]
    if name == "read":
        return [("Read", {**file, **{k: given[k] for k in ("offset", "limit") if k in given}})]
    if name == "subagent":
        return [("Agent", {**given, "subagent_type": given.get("agent", "")})]
    return [({"grep": "Grep", "glob": "Glob", "webfetch": "WebFetch", "websearch": "WebSearch",
              "skill": "Skill"}.get(name, name), given)]


# Returns: Whether matcher ``matcher`` of a hooks.json meets one of ``names``, as Claude Code
#   reads it: nothing or "*" is all, plain names (split by "|" or ",") are exact, else a regex.
def meets(matcher, names):
    if not matcher or matcher == "*":
        return True
    if re.fullmatch(r"[A-Za-z0-9_|, -]+", matcher):
        return bool({w.strip() for w in re.split(r"[|,]", matcher)} & set(names))
    try:
        return any(re.search(matcher, n) for n in names)
    except re.error:
        return False


# Runs hook ``h`` of the plugin in folder ``root`` with ``event`` on its stdin.
# Returns: (its exit code, its output, its errors); a hook past its limit is stopped: (1, "", "").
def run(h, root, event):
    line, windows = str(h.get("command") or ""), sys.platform == "win32"
    argv = (["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", line]
            if windows and h.get("shell") == "powershell" else ["/bin/sh", "-c", line])
    env = {**os.environ, "CLAUDE_PLUGIN_ROOT": root,
           "CLAUDE_PROJECT_DIR": event.get("cwd") or os.getcwd()}
    try:
        p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, env=env,
                             cwd=event.get("cwd") or None,
                             **({} if windows else {"start_new_session": True}))
    except OSError as exc:
        return 1, "", str(exc)
    try:
        out, err = p.communicate(json.dumps(event).encode(),
                                 timeout=float(h.get("timeout") or DEFAULT_TIMEOUT))
    except subprocess.TimeoutExpired:
        if windows:
            p.kill()
        else:
            os.killpg(p.pid, signal.SIGKILL)
        p.communicate()
        return 1, "", ""
    return p.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


# Reads one hook's answer for event ``name`` as Claude Code does, into ``got`` ({"refused",
# "said", "shown"}): what it refuses or asks for, its words for the model, and for the person.
def read(name, code, out, err, got):
    if code == 2:
        if name in ("SessionStart", "SessionEnd", "PreCompact", "PostCompact", "SubagentStart"):
            got["shown"].append(err.strip())
        else:
            got["refused"].append(err.strip() or "a hook of the skill pack refused it")
        return
    if code != 0:
        return
    text = out.strip()
    try:
        d = json.loads(text) if text.startswith("{") else None
    except ValueError:
        d = None
    if not isinstance(d, dict):
        if text and name in SAID:
            got["said"].append(text)
        return
    more = d.get("hookSpecificOutput")
    more = more if isinstance(more, dict) else {}
    asked = more.get("permissionDecision")
    if asked in ("deny", "ask") or d.get("decision") == "block":
        # (Headless, nobody answers a hook's "ask" there: Claude Code refuses the call too.)
        got["refused"].append(str(more.get("permissionDecisionReason") or d.get("reason")
                                  or "a hook of the skill pack refused it"))
    if d.get("continue") is False:
        got["stop"] = str(d.get("stopReason") or "a hook of the skill pack ended the run")
    if more.get("additionalContext"):
        got["said"].append(str(more["additionalContext"]))
    if d.get("systemMessage"):
        got["shown"].append(str(d["systemMessage"]))


# Returns: The one answer to event ``name`` in ``got``, as Codex reads a hook's ({} for none).
def answer(name, got):
    out, more = {}, {}
    if got.get("stop") and name == "PreToolUse":
        # (Codex has no end of a run from a tool call's hook: the call is refused with why.)
        got["refused"].append(got.pop("stop"))
    why = "\n".join(dict.fromkeys(got["refused"]))
    if why and name == "PreToolUse":
        more.update(permissionDecision="deny", permissionDecisionReason=why)
    elif why:
        out.update(decision="block", reason=why)
    said = "\n\n".join(dict.fromkeys(x for x in got["said"] if x))
    if said and name not in ("Stop", "SubagentStop", "PreCompact", "PostCompact", "SessionEnd"):
        more["additionalContext"] = said
    if more:
        out["hookSpecificOutput"] = {"hookEventName": name, **more}
    shown = "\n".join(dict.fromkeys(x for x in got["shown"] if x))
    if shown:
        out["systemMessage"] = shown
    if got.get("stop"):
        out.update({"continue": False, "stopReason": got["stop"]})
    return out


# Runs every hook of ``spec`` that ``event`` (the host's) meets, one after another.
# Returns: Their one answer (answer).
def handle(host, spec, event):
    name = str(event.get("hook_event_name") or "")
    cwd = str(event.get("cwd") or os.getcwd())
    base = {**event, "cwd": cwd, "transcript_path": event.get("transcript_path") or ""}
    if name in TOOL_EVENTS:
        turns = [({**base, "tool_name": t, "tool_input": a}, (t, *ALSO.get(t, ())))
                 for t, a in calls_of(host, str(event.get("tool_name") or ""),
                                      event.get("tool_input"), cwd)]
    else:
        turns = [(base, (str(event.get(MATCHED[name]) or ""),) if name in MATCHED else ("",))]
    got = {"refused": [], "said": [], "shown": []}
    for one, names in turns:
        for plugin in spec.get("plugins") or []:
            for group in (plugin.get("hooks") or {}).get(name) or []:
                if name not in ("UserPromptSubmit", "Stop") \
                        and not meets(group.get("matcher"), names):
                    continue
                for h in group.get("hooks") or []:
                    if h.get("type", "command") == "command":
                        read(name, *run(h, plugin["root"], one), got)
    return answer(name, got)


def main(argv):
    if len(argv) != 2:
        sys.stderr.write("plugin_hooks: usage: plugin_hooks.py <host> <spec>\n")
        return 1
    spec = json.loads(base64.b64decode(argv[1]))
    said = handle(argv[0], spec, json.loads(sys.stdin.read() or "{}"))
    if said:
        print(json.dumps(said))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
