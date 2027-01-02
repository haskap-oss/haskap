# adapters/_shared/injail/program_yaml.py
# Purpose: The YAML of another program's files as that program reads it, for what Haskap reads of them or writes again.
#   The library here keeps to YAML's first rules, by which a word without quotes is often another value than it is to
#   programs of today: "no" and "on" a switch, 2027-01-02 a day, 12:30 the number 750, 010 the number 8. Here:
#   * ``load`` and ``dump``: by YAML's later rules (1.2's core schema), as Bun (Claude Code, OpenCode) keeps to them; what is
#     written is the same value by both, in quotes where it would not be;
#   * ``claude_head``: the front matter of a Claude Code agent, command or skill, where Claude Code finds its end and with
#     the second try it gives one that is no YAML ("description: Use this when: ..."): its text in quotes; and
#     ``claude_text``, such a file written again.
#   It reads by the library's C code where that is there: the Python one takes hours for a file of brackets alone.
# Used by: adapters/_shared/claude_project.py, adapters/claude_code_adapter/own_runs.py; tests/entries/test_program_yaml.py.
#   Standard library, and PyYAML where a YAML text is read.

from __future__ import annotations

import json
import re
from functools import lru_cache

# What is a value and no text: its tag, how it is written, and what it can begin with.
_VALUES = (
    ("null", r"~|null|Null|NULL|", ("~", "n", "N", "")),
    ("bool", r"true|True|TRUE|false|False|FALSE", tuple("tTfF")),
    ("int", r"[-+]?(?:[0-9]+|0x[0-9a-fA-F]+|0o[0-7]+)", tuple("-+0123456789")),
    ("float", r"[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?|[-+]?\.(?:inf|Inf|INF)|\.(?:nan|NaN|NAN)",
     tuple("-+.0123456789")),
    ("merge", r"<<", ("<",)),
)
# How many values a text may come to, one that is named again counted each time: a few lines whose parts name one another
# again and again fill any memory as they are written.
_MOST = 1 << 20


def _int(loader, node) -> int:
    text = loader.construct_scalar(node)
    return int(text, {"0x": 16, "0o": 8}.get(text.lstrip("-+")[:2], 10))


# (A tag a file gives a value is nothing to Bun: it is the text, the list or the table it is without.)
def _untagged(loader, _tag: str, node):
    import yaml

    if isinstance(node, yaml.ScalarNode):
        return None if node.value == "" and node.style not in ("'", '"') else node.value
    return loader.construct_sequence(node, True) if isinstance(node, yaml.SequenceNode) else loader.construct_mapping(node, True)


@lru_cache(maxsize=1)
def _classes():
    import yaml

    class Loader(getattr(yaml, "CSafeLoader", yaml.SafeLoader)):
        yaml_implicit_resolvers = {}    # noqa: RUF012 - (the library's own way)
        signs: dict = {}                # noqa: RUF012 - (one's own: load)

        def construct_scalar(self, node):
            text = super().construct_scalar(node)
            return text.translate(self.signs) if self.signs and isinstance(text, str) else text

    class Dumper(getattr(yaml, "CSafeDumper", yaml.SafeDumper)):
        pass

    Loader.yaml_constructors = {tag: made for tag, made in yaml.SafeLoader.yaml_constructors.items()
                                if tag and tag.rpartition(":")[2] in ("null", "bool", "float", "str", "seq", "map")}
    Loader.yaml_multi_constructors = {"": _untagged}
    Loader.add_constructor("tag:yaml.org,2002:int", _int)
    # (The sign for a merge is that before a table alone.)
    Loader.add_constructor("tag:yaml.org,2002:merge", Loader.construct_scalar)
    for name, written, first in _VALUES:
        for kind in (Loader, Dumper):
            kind.add_implicit_resolver(f"tag:yaml.org,2002:{name}", re.compile(f"(?:{written})$"), list(first))
    return Loader, Dumper


# Returns: How many values ``doc`` comes to as it is written. Errors: ValueError for one without an end.
def _count(doc, counted: dict, within: set) -> int:
    if not isinstance(doc, (dict, list, set, tuple)):
        return 1
    if id(doc) in within:
        raise ValueError("a part of it is in itself")
    if id(doc) not in counted:
        within.add(id(doc))
        parts = (*doc, *doc.values()) if isinstance(doc, dict) else doc
        counted[id(doc)] = 1 + sum(_count(part, counted, within) for part in parts)
        within.discard(id(doc))
    return counted[id(doc)]


# Returns: What ``text`` says. Errors: ValueError for one that is not YAML, or that no memory holds.
def load(text: str):
    import yaml

    # (Three signs that end a line by the first rules alone: they are read as others that the text has not.)
    ends = [c for c in "\x85\u2028\u2029" if c in text]
    free = (c for c in map(chr, range(0xE000, 0xF900)) if c not in text) if ends else ()
    signs = dict(zip(ends, free, strict=False))
    for c, other in signs.items():
        text = text.replace(c, other)
    try:
        loader = _classes()[0](text)
        loader.signs = {ord(other): c for c, other in signs.items()}
        try:
            doc = loader.get_single_data()
        finally:
            loader.dispose()
        if _count(doc, {}, set()) > _MOST:
            raise ValueError("its parts name one another again and again")
    except yaml.YAMLError as exc:
        raise ValueError(str(exc)) from exc
    except RecursionError as exc:
        raise ValueError("it is too deep") from exc
    return doc


# Returns: ``doc`` as YAML, its keys in their order, no line broken.
def dump(doc) -> str:
    import yaml

    return yaml.dump(doc, Dumper=_classes()[1], sort_keys=False, allow_unicode=True, width=1 << 20)


# ---- Claude Code (2.1.332: what it does with the front matter of a file is the same for an agent, a command and a skill)

# What its language calls white space.
_S = "[\\t\\n\\v\\f\\r \\u00a0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000\\ufeff]"
_HEAD = re.compile(rf"---{_S}*\n(.*?)---{_S}*\n?", re.DOTALL)
_LINE = re.compile(rf"([a-zA-Z_-]+):{_S}+((?!{_S})[^\n\r\u2028\u2029]+)")
_SPECIAL = re.compile(r"[{}\[\]*&#!|>%@`]|: ")
# A letter written by its number, and a line that goes on after a backslash.
_ESCAPED = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u([0-9a-fA-F]{4})|U(0010[0-9a-fA-F]{4}|000[0-9a-fA-F]{5}))")


# Returns: Whether the word "hooks" is anywhere in ``head``, as it stands or in signs that a reader may take for it or
#   leave out.
def _says_hooks(head: str) -> bool:
    text = _ESCAPED.sub(lambda m: chr(int(m[1] or m[2] or m[3], 16)), head)
    return "hooks" in re.sub(r"\\\s*|[^ -~\n]", "", text).lower()


# Returns: ``head`` with the text of each line in quotes that holds what is a sign to YAML: Claude Code's second try.
def _quoted(head: str) -> str:
    out = []
    for line in head.split("\n"):
        key, text = got.groups() if (got := _LINE.fullmatch(line)) else ("", "")
        is_list = False
        if text[:1] == "[" and text[-1:] == "]":
            try:
                is_list = isinstance(load(text), list)
            except ValueError:
                pass
        if key and not is_list and not (text[0] in "\"'" and text[-1] == text[0]) and _SPECIAL.search(text):
            escaped = text.replace("\\", "\\\\").replace('"', '\\"')
            line = f'{key}: "{escaped}"'
        out.append(line)
    return re.sub(r"^\t+", lambda m: "  " * len(m[0]), "\n".join(out), flags=re.MULTILINE)


# One that may bring hooks which Haskap cannot see: ``body`` is the text after it.
class Unsure(ValueError):
    def __init__(self, why: str, body: str) -> None:
        super().__init__(f"Haskap cannot tell which hooks it brings: {why}")
        self.body = body


# Returns: (the front matter of ``text``, a Claude Code agent's, command's or skill's file; the text after it; whether
#   the file may be given as it is, or, where the word "hooks" stands in its head, only as ``claude_text`` writes it from
#   these two, so that Claude Code finds no other hooks in it than Haskap): {} for a file with none, and for one that
#   neither can read, which Claude Code takes without.
# Errors: Unsure for a head that cannot be read and has that word.
def claude_head(text: str) -> tuple[dict, str, bool]:
    text = text.removeprefix("\ufeff")
    got = _HEAD.match(text) if "---" in text[3:] else None
    if got is None:
        return {}, text, True
    head, body = got[1], text[got.end():]
    says = _says_hooks(head)
    try:
        data = load(head)
    except ValueError as exc:
        try:
            data = load(_quoted(head))
        except ValueError:
            if says:
                raise Unsure(str(exc), body) from exc
            data = None
    data = data if isinstance(data, dict) else {}
    return data, body, not says


# Returns: The text of such a file with the front matter ``data`` and after it ``body``.
def claude_text(data: dict, body: str) -> str:
    head = dump(data)
    if "---" in head:
        # (Three dashes are its end, in a text too.)
        head = json.dumps(data, ensure_ascii=False).replace("---", "\\u002d--") + "\n"
    return f"---\n{head}---\n{body}"
