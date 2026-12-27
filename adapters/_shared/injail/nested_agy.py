#!/usr/bin/python3 -I
# adapters/_shared/injail/nested_agy.py
# Purpose: The `agy` command a skill pack's scripts start inside its host's jail (second-opinion's
#   `agy --model M --output-format text --disable-slash-commands -p="PROMPT"`): Google's
#   Antigravity, asked without its program or its sign-in being in the jail. Its prompt goes to
#   Haskap's proxy on a grant of the run (the pack's "antigravity" tool route: its address and
#   token in the variables HASKAP_NESTED_AGY_ROUTE names), where each request is answered by a turn
#   of the pinned, unmodified Antigravity CLI in a sandbox of its own outside this jail, on the
#   sign-in the person made in Settings, Models (harness.entries.rehost, harness.subscription
#   .antigravity_runtime). It is given three tools, run here: read a file, list files and search
#   them, in the folder it was started in alone; it changes nothing and runs no command, as headless
#   Antigravity, which refuses a tool nobody is there to allow.
#   Only what a headless prompt needs is taken (-p/--print/--prompt, or standard input; --model,
#   --output-format text|json, --disable-slash-commands, --print-timeout, the `models` command,
#   --version, --help); any other argument is refused.
# Used by: harness.entries.broker (a link to this file named `agy`, first on the host's PATH, for a
#   pack with pack.clients ["antigravity"]). Standard library only.

import fnmatch
import json
import os
import re
import sys
import urllib.error
import urllib.request

FLAGS = {"--disable-slash-commands", "--version", "--help", "-h"}
VALUED = {"-p", "--print", "--prompt", "--model", "-m", "--output-format", "--print-timeout"}
FORMATS = ("text", "json")
DEFAULT_MODEL = "gemini-3.1-pro-high"
# The most characters one tool call answers with; it says where to go on from.
SHOWN = 60_000
INSTRUCTIONS = (
    "You are Antigravity, asked by another coding agent for one answer without a person there. Do "
    "what the prompt asks and give the whole answer as your final message. You may read the "
    "project the prompt is about with your tools. You can change nothing and run no command: if "
    "the prompt needs something you cannot see, say what is missing in your answer.")
TOOLS = [
    ("read_file", "Reads a text file of the project, with its line numbers.",
     {"path": {"type": "string", "description": "Its path in the project."},
      "from_line": {"type": "integer", "description": "The line to start at (1 by default)."}},
     ["path"]),
    ("list_files", "Lists the project's files whose path matches a pattern (*.py, src/*).",
     {"pattern": {"type": "string", "description": "A shell-style pattern; * for every file."}},
     []),
    ("search", "Finds the lines of the project's files that match a regular expression.",
     {"expression": {"type": "string"},
      "pattern": {"type": "string", "description": "Only in files whose path matches this."}},
     ["expression"])]


# Returns: ({option: value}, the words that are none, why they are refused or "").
def args_of(argv):
    out, words, i = {}, [], 0
    while i < len(argv):
        a = argv[i]
        key, eq, val = a.partition("=")
        if key in VALUED:
            if not eq:
                if i + 1 >= len(argv):
                    return {}, [], f"{a} needs a value"
                i += 1
                val = argv[i]
            out[{"--print": "-p", "--prompt": "-p", "-m": "--model"}.get(key, key)] = val
        elif a in FLAGS:
            out[a] = "1"
        elif a.startswith("-") and a != "-":
            return {}, [], (f"{a} is not one Haskap's Antigravity takes (it only reads the project "
                            "and answers)")
        else:
            words.append(a)
        i += 1
    if out.get("--output-format", "text") not in FORMATS:
        return {}, [], "--output-format is text or json"
    return out, words, ""


# Yields: The path of each file of the project ``root`` whose path matches ``pattern``, .git left out.
def files(root, pattern):
    for here, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d != ".git")
        for n in sorted(names):
            path = os.path.relpath(os.path.join(here, n), root)
            if fnmatch.fnmatch(path, pattern or "*"):
                yield path


# Returns: ``path`` in the project ``root``, links followed. Errors: ValueError when it is not there.
def inside(root, path):
    full = os.path.realpath(os.path.join(root, path))
    if os.path.commonpath([full, root]) != root:
        raise ValueError(f"{path} is not in the project")
    return full


# Returns: What tool ``name`` answers for its arguments ``given``.
def use(root, name, given):
    try:
        if name == "read_file":
            with open(inside(root, str(given.get("path") or "")), encoding="utf-8",
                      errors="replace") as fh:
                lines = fh.read().split("\n")
            first = max(1, int(given.get("from_line") or 1))
            out = [f"{n}\t{text}" for n, text in enumerate(lines[first - 1:], first)]
        elif name == "list_files":
            out = list(files(root, str(given.get("pattern") or "*")))
        elif name == "search":
            wanted, out = re.compile(str(given.get("expression") or "")), []
            for path in files(root, str(given.get("pattern") or "*")):
                try:
                    with open(inside(root, path), encoding="utf-8") as fh:
                        out += [f"{path}:{n}: {line.rstrip()}" for n, line in enumerate(fh, 1)
                                if wanted.search(line)]
                except (OSError, UnicodeDecodeError, ValueError):
                    continue
        else:
            return f"there is no tool {name}"
    except (OSError, ValueError, TypeError, re.error) as exc:
        return f"error: {exc}"
    text = "\n".join(out) or "(nothing)"
    if len(text) > SHOWN:
        cut = text[:SHOWN].rsplit("\n", 1)[0]
        text = f"{cut}\n(cut here: {cut.count(chr(10)) + 1} of {len(out)} lines shown)"
    return text


# Returns: The answer of the model ``model`` to ``prompt`` about the project ``root``, asked of the
#   proxy at ``base`` with the grant ``key``, its tools run here until it calls none.
# Errors: RuntimeError, in plain words, when it is refused or fails.
def ask(base, key, model, prompt, root):
    messages = [{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": prompt}]
    tools = [{"type": "function", "function": {
        "name": n, "description": d,
        "parameters": {"type": "object", "properties": p, "required": r}}} for n, d, p, r in TOOLS]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    while True:
        body = json.dumps({"model": model, "messages": messages, "tools": tools}).encode()
        req = urllib.request.Request(base.rstrip("/") + "/chat/completions", data=body, headers={
            "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
        try:
            with opener.open(req) as got:
                said = json.load(got)["choices"][0]["message"]
        except urllib.error.HTTPError as exc:
            text = exc.read().decode("utf-8", "replace")
            try:
                text = json.loads(text)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                pass
            raise RuntimeError(f"{exc.code}: {text[:2000]}") from exc
        except (OSError, ValueError, KeyError, IndexError) as exc:
            raise RuntimeError(f"no answer: {exc}") from exc
        calls = said.get("tool_calls") or []
        if not calls:
            return said.get("content") or ""
        messages.append({"role": "assistant", "content": said.get("content") or "",
                         "tool_calls": calls})
        for c in calls:
            f = c.get("function") or {}
            try:
                given = json.loads(f.get("arguments") or "{}")
            except ValueError:
                given = {}
            print(f"agy: {f.get('name')} {json.dumps(given)[:200]}", file=sys.stderr, flush=True)
            messages.append({"role": "tool", "tool_call_id": c.get("id") or "",
                             "content": use(root, f.get("name"), given
                                            if isinstance(given, dict) else {})})


def main(argv):
    if os.environ.get("HASKAP_NESTED_DEPTH"):
        print("agy: a nested client may not start another", file=sys.stderr)
        return 2
    options, words, why = args_of(argv)
    if why:
        print(f"agy: {why}", file=sys.stderr)
        return 2
    if "--version" in options:
        print("Antigravity CLI " + (os.environ.get("HASKAP_NESTED_AGY_VERSION") or "(Haskap)"))
        return 0
    if "--help" in options or "-h" in options:
        print('Usage: agy [--model M] [--output-format text|json] -p "PROMPT"\n       agy models')
        return 0
    try:
        base_var, key_var = json.loads(os.environ.get("HASKAP_NESTED_AGY_ROUTE") or "[]")
    except ValueError:
        base_var, key_var = "", ""
    base, key = os.environ.get(base_var or "-", ""), os.environ.get(key_var or "-", "")
    if not base or not key:
        print("agy: not signed in: Antigravity is not connected in Haskap (Settings, Models, "
              "Antigravity)", file=sys.stderr)
        return 1
    models = json.loads(os.environ.get("HASKAP_NESTED_AGY_MODELS") or "[]")
    if words == ["models"]:
        print("\n".join(models))
        return 0
    prompt = options.get("-p", "")
    if words or not (prompt or "-p" in options or not sys.stdin.isatty()):
        print("agy: Haskap's Antigravity takes one headless prompt (-p)", file=sys.stderr)
        return 2
    prompt = prompt or sys.stdin.read()
    if not prompt.strip():
        print("agy: the prompt is empty", file=sys.stderr)
        return 2
    try:
        text = ask(base, key, options.get("--model") or DEFAULT_MODEL, prompt,
                   os.path.realpath(os.getcwd()))
    except RuntimeError as exc:
        print(f"agy: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"response": text}) if options.get("--output-format") == "json" else text)
    return 0 if text.strip() else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
