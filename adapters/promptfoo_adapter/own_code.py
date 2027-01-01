# adapters/promptfoo_adapter/own_code.py
# Purpose: Whether an eval of a config runs code of the project's own. promptfoo runs such code in its own process, or
#   beside it as the same user, so it can change the result Haskap reads; a check of a result says so (runner.py). It is
#   read from the config and the files it names, outside the jail, and nothing of them is run. What is not known here to
#   be harmless is "it cannot be told", never "no".
# Used by: adapters/promptfoo_adapter/runner.py, tests/entries/test_promptfoo_own_code.py.

from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import yaml

from adapters._shared.injail import plain_file

CODE, UNSURE, NONE = "code", "unsure", ""
# No code of the project's, but a model that promptfoo downloads and keeps (kept_by_project.py), which an earlier run of
# the project could have changed.
KEPT_MODEL = "kept-model"
# How much is read: values of all files together, and the bytes of one file.
MOST, ONE = 50_000, 4 << 20

# What a value that is code starts with (providers, prompts, and the assertions in a CSV file's cells).
_STARTS = re.compile(r"(?:exec|python|ruby|golang|package|javascript|fn|eval):")
# A file promptfoo runs, with the function in it or not.
_RUNS = re.compile(r"(?:file://)?[^\n{}]+\.(?:[cm]?[jt]sx?|py|rb|go|sh|bash|exe|bat|cmd|ps1|pl)(?::\w[\w.]*)?", re.IGNORECASE)
_DATA = (".yaml", ".yml", ".json", ".jsonl", ".csv", ".txt", ".md", ".j2")
# The simple places of a template: a name, and filters with no or plain arguments. (Another can reach a program.)
_PLAIN = re.compile(r"\{\{-?\s*\w+(?:\.\w+|\[\d+\])*(?:\s*\|\s*\w+(?:\(\s*(?:\d+|'[^'\\]*'|\"[^\"\\]*\")?\s*\))?)*\s*-?\}\}")
# The settings whose value is JavaScript in the config itself, or a file with some.
_IS_CODE = frozenset({
    "transform", "transformvars", "transformrequest", "transformresponse", "requesttransform", "responsetransform",
    "contexttransform", "responseparser", "streamresponse", "sessionparser", "validatestatus", "postprocess",
    "functiontoolcallbacks", "extensions", "nunjucksfilters", "assertscoringfunction"})
# Those that hold no code, as far as their values (looked at too) hold none; and those whose names are the person's own.
_KNOWN = frozenset({
    "$schema", "description", "prompts", "providers", "targets", "provider", "tests", "defaulttest", "scenarios",
    "config", "assert", "type", "threshold", "weight", "metric", "label", "id", "raw", "options", "evaluateoptions",
    "maxconcurrency", "repeat", "delay", "cache", "showprogressbar", "outputpath", "sharing", "prefix", "suffix",
    "rubricprompt", "temperature", "max_tokens", "maxtokens", "max_completion_tokens", "top_p", "topp", "top_k", "seed",
    "stop", "reasoning_effort", "apibaseurl", "apihost", "apikeyenvar", "method", "url", "redteam", "purpose", "plugins",
    "strategies", "policy", "intent", "numtests", "injectvar", "language", "severity", "basepath"})
_OWN_NAMES = frozenset({"vars", "value", "body", "headers", "queryparams", "metadata", "tags", "response_format", "schema"})
_ASSERT_CODE = frozenset({"javascript", "python", "ruby"})
# The providers that only ask a model, or the app at an address; another may be an agent with the project's commands.
_ASKS = re.compile(r"(?:echo$|https?(?:$|://)|(?:litellm|openrouter|mistral|groq|deepseek|ollama|google|vertex|xai):"
                   r"|openai:(?:chat|responses|completion|embeddings?|moderation|image):|openai:[\w.-]+$"
                   r"|anthropic:(?:messages|completion):|promptfoo:(?:redteam|model)\b)")
_PROVIDERS = ("providers", "targets", "provider")
# Tests read from somewhere else as it runs (their assertions may be code).
_ELSEWHERE = re.compile(r"(?:huggingface|az|s3)://|https://docs\.google\.com/|https://[^/]+\.sharepoint\.com/")
# The options of its eval that bring nothing of the project in.
_OPTIONS = frozenset({
    "-j", "--max-concurrency", "--repeat", "--delay", "--no-cache", "-n", "--filter-first-n", "--filter-pattern",
    "--filter-range", "--filter-prompts", "--filter-providers", "--filter-targets", "--filter-sample",
    "--filter-sample-seed", "--filter-metadata", "--filter-failing", "--filter-failing-only", "--filter-errors-only",
    "--resume", "--retry-errors", "--description", "--tag", "--verbose", "--safe-mode", "--table-cell-max-length"})


class _Found(Exception):

    def __init__(self, kind: str, what: str):
        super().__init__(kind)
        self.kind, self.what = kind, " ".join(str(what).split())[:120]


# Returns: (CODE, UNSURE, KEPT_MODEL or NONE, where in the config at ``config`` it was seen), its ``options`` the eval's own.
#   ``replaced``: its providers are not asked, the run's model is.
def part(config: Path, options=(), replaced: bool = False) -> tuple[str, str]:
    look = _Look(config.parent)
    try:
        if _RUNS.fullmatch(config.name):
            return CODE, config.name
        doc = look.read(config)
        if not isinstance(doc, dict):
            return UNSURE, config.name
        for option in options:
            name = option.split("=", 1)[0]
            if name.startswith("-") and name not in _OPTIONS:
                look.unsure(name)
        look.at({k: v for k, v in doc.items() if not (replaced and k in ("providers", "targets"))})
    except _Found as found:
        return found.kind, found.what
    except (OSError, ValueError, yaml.YAMLError, csv.Error, RecursionError):
        return UNSURE, config.name
    return look.doubt or look.model or (NONE, "")


# What is looked at of one config. (The first code found ends it; a doubt is kept, as code may come after it.)
class _Look:

    def __init__(self, folder: Path):
        self.folder, self.seen, self.left, self.doubt, self.model = folder, set(), MOST, None, None

    def unsure(self, what: str) -> None:
        self.doubt = self.doubt or (UNSURE, _Found(UNSURE, what).what)

    def read(self, path: Path):
        self.seen.add(path.resolve())
        data = plain_file.read_bytes(path, within=self.folder, most=ONE + 1)
        if len(data) > ONE:
            raise ValueError("too large to look at")
        text, kind = data.decode("utf-8", errors="replace"), path.suffix.lower()
        if kind == ".csv":
            return [v for row in csv.reader(io.StringIO(text)) for v in row]
        if kind == ".jsonl":
            return [json.loads(line) for line in text.splitlines() if line.strip()]
        return (json.loads(text) if kind == ".json" else yaml.safe_load(text) if kind in (".yaml", ".yml") else text)

    # Looks at ``doc``, the value of setting ``name``; ``free``: within it names are the person's own.
    def at(self, doc, name: str = "", free: bool = False) -> None:
        self.left -= 1
        if self.left < 0:
            raise ValueError("too much to look at")
        if isinstance(doc, str):
            self.text(doc, name)
        elif isinstance(doc, list):
            for one in doc:
                self.at(one, name, free)
        elif isinstance(doc, dict):
            self.settings(doc, name, free)

    def settings(self, doc: dict, name: str, free: bool) -> None:
        for key, value in doc.items():
            key = str(key)
            low = key.lower()
            if free or low in _OWN_NAMES:
                self.at(value, key, True)
            elif low in _IS_CODE:
                if value not in (None, False, "", [], {}):
                    raise _Found(CODE, key)
            elif name in _PROVIDERS and ":" in key:
                # (A provider by its name, with its settings.)
                self.text(key, name)
                self.at(value, "config")
            else:
                if low not in _KNOWN:
                    self.unsure(key)
                kind = str(value).lower().removeprefix("not-")
                if low == "type" and kind in _ASSERT_CODE:
                    raise _Found(CODE, f"{key}: {value}")
                self.at(value, "provider" if low == "id" and name in _PROVIDERS else key)

    def text(self, text: str, name: str) -> None:
        v = text.strip()
        if v.startswith(("transformers:", "transformers.js:")):
            self.model = self.model or (KEPT_MODEL, _Found(KEPT_MODEL, v).what)
            return
        if start := _STARTS.match(v):
            if v[start.end():start.end() + 1].strip():
                raise _Found(CODE, v)
            self.unsure(v)
        # (Without file://, what names a file that is there: a prompt's or a provider's.)
        named = v.startswith("file://") or ("\n" not in v and len(v) < 300 and name not in ("description", "label")
                                            and (self.folder / v.split(":", 1)[0]).is_file())
        if named and _RUNS.fullmatch(v):
            raise _Found(CODE, v)
        if named:
            self.file(v, name)
        elif name == "tests" or _ELSEWHERE.match(v) or (name in _PROVIDERS and not _ASKS.match(v)):
            self.unsure(v)
        self.places(text)

    def places(self, text: str) -> None:
        rest = _PLAIN.sub("", text)
        for opens in ("{{", "{%"):
            if opens in rest:
                self.unsure(rest[rest.index(opens):])

    def file(self, v: str, name: str) -> None:
        path = self.folder / v.removeprefix("file://")
        if path.resolve() in self.seen:
            return
        if path.suffix.lower() not in _DATA or not path.is_file():
            self.unsure(v)
            return
        doc = self.read(path)
        # (In a text, a prompt's, only its places are filled in.)
        if isinstance(doc, str) and path.suffix.lower() not in (".yaml", ".yml", ".json"):
            self.places(doc)
        else:
            # (A table's cells are no names of files of tests.)
            self.at(doc, "" if path.suffix.lower() == ".csv" else name)
