# harness/cad/api_dump.py
# Purpose: Lists the public API of the installed build123d (names, kinds, signatures, docstrings, enum members) as JSON, for the CAD reference.
# Used by: harness.cad.reference (build: run on the CAD tools' Python as [python, -I, api_dump.py]).
#
# Runs on the CAD tools' Python, never on Haskap's: it imports nothing of Haskap. It imports
# build123d (the installed, pinned package) and prints one JSON document on stdout:
#   {"version", "package_dir", "names": [{"name", "kind": "class"|"enum"|"function"|
#    "constant"|"exception", "module", "signature", "doc", "members": [{"name", "kind":
#    "method"|"property"|"classmethod"|"staticmethod", "signature", "doc", "owner"}],
#    "values": [enum member or constant repr]}]}
# Only names build123d exports (__all__, else its public names). Members come from the class and
# its build123d base classes, never from object or other packages.

from __future__ import annotations

import enum
import inspect
import json
import sys

MAX_DOC = 6000


# Returns: The signature of obj as text ("" when it has none).
def _signature(obj) -> str:
    try:
        return str(inspect.signature(obj))
    except (TypeError, ValueError):
        return ""


# Returns: The cleaned docstring of obj, at most MAX_DOC characters.
def _doc(obj) -> str:
    return (inspect.getdoc(obj) or "")[:MAX_DOC]


# Returns: The public members of a class defined by build123d (its own and its build123d bases').
def _members(cls) -> list[dict]:
    out, seen = [], set()
    for owner in cls.__mro__:
        if not str(getattr(owner, "__module__", "")).startswith("build123d"):
            continue
        for name, raw in vars(owner).items():
            if name.startswith("_") or name in seen:
                continue
            seen.add(name)
            if isinstance(raw, property):
                kind, fn = "property", raw.fget
            elif isinstance(raw, classmethod):
                kind, fn = "classmethod", raw.__func__
            elif isinstance(raw, staticmethod):
                kind, fn = "staticmethod", raw.__func__
            elif inspect.isfunction(raw):
                kind, fn = "method", raw
            else:
                continue
            out.append({"name": name, "kind": kind, "owner": owner.__name__,
                        "signature": "" if kind == "property" else _signature(fn),
                        "doc": _doc(raw if kind == "property" else fn)})
    return out


# Returns: The entry of one exported name.
def _entry(name: str, obj) -> dict:
    module = str(getattr(obj, "__module__", "") or "")
    if inspect.isclass(obj) and issubclass(obj, enum.Enum):
        return {"name": name, "kind": "enum", "module": module, "signature": "",
                "doc": _doc(obj), "members": [],
                "values": [f"{name}.{m.name} = {m.value!r}" for m in obj]}
    if inspect.isclass(obj) and issubclass(obj, BaseException):
        return {"name": name, "kind": "exception", "module": module, "signature": "",
                "doc": _doc(obj), "members": [], "values": []}
    if inspect.isclass(obj):
        return {"name": name, "kind": "class", "module": module, "signature": _signature(obj),
                "doc": _doc(obj), "members": _members(obj), "values": []}
    if callable(obj):
        return {"name": name, "kind": "function", "module": module,
                "signature": _signature(obj), "doc": _doc(obj), "members": [], "values": []}
    return {"name": name, "kind": "constant", "module": "build123d", "signature": "",
            "doc": "", "members": [], "values": [f"{name} = {obj!r}"[:300]]}


# Prints the API of the installed build123d as JSON.
# Returns: 0.
def main() -> int:
    import os

    import build123d

    names = list(getattr(build123d, "__all__", None) or
                 [n for n in dir(build123d) if not n.startswith("_")])
    entries = [_entry(n, getattr(build123d, n)) for n in sorted(set(names))
               if hasattr(build123d, n) and not inspect.ismodule(getattr(build123d, n))]
    print(json.dumps({"version": str(getattr(build123d, "__version__", "")),
                      "package_dir": os.path.dirname(os.path.abspath(build123d.__file__)),
                      "names": entries}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
