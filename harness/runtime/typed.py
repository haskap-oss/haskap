# harness/runtime/typed.py
# Purpose: Records with checked fields, declared as pydantic's models are and used as they are: a class
#   names its fields and their types, a document or keywords are read into one with every problem found
#   in it, and one is written out as plain data. What reads and writes them is Rust (harness/platform/
#   shared/native/src/model/typed.rs), so that a Haskap at rest, and one that starts, need not load
#   pydantic: it is most of what starting took on a weak computer, and tens of megabytes.
# Used by: harness.config, harness.models, harness.record.events, harness.catalog, harness.catalog.custom,
#   harness.host.workflow, harness.host.modifiers, harness.custom_entries.{accounts,kit,manifest}, harness.cli.
#
# A document that is refused raises pydantic's own ValidationError, in its words: pydantic_core is loaded
# then, and only then. ``except refusals()`` catches one without loading it.
#
# What there is of pydantic here is what Haskap's records use, by the same names: ConfigDict (frozen,
# extra "forbid", populate_by_name), Field, PrivateAttr, the Strict types, field_validator and
# model_validator (after what is built in), field_serializer, model_validate, model_dump, model_copy and
# model_fields. A type a field may not have here is refused when its class is first used.

from __future__ import annotations

import copy
import sys
import types
import typing
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, ClassVar, Literal, Union

from harness.platform import native

_NEEDED = object()
_LIMITS = ("gt", "ge", "lt", "le", "min_length", "max_length", "pattern")


# Returns: The exceptions that say a document was refused, for an ``except``: pydantic's, once it is loaded
#   (nothing can have raised one before).
def refusals() -> tuple[type[BaseException], ...]:
    core = sys.modules.get("pydantic_core")
    return (core.ValidationError,) if core is not None else ()


# Returns: How the records of a class are (its model_config): frozen, extra ("forbid" refuses a name that is
#   no field; else it is left out), populate_by_name (a field with an alias is read by its own name too).
def ConfigDict(*, frozen: bool = False, extra: str = "ignore", populate_by_name: bool = False) -> dict:
    return {"frozen": frozen, "extra": extra, "populate_by_name": populate_by_name}


# One limit of a field (min_length 2), as its model_fields say it.
class Limit:
    def __init__(self, name: str, value):
        self.name = name
        setattr(self, name, value)

    def __repr__(self) -> str:
        return f"{self.name}={getattr(self, self.name)!r}"


# What a field is: its type (``annotation``), what it starts as when it is left out, its name in a document
# (``alias``) and its limits (``metadata``).
class FieldInfo:
    def __init__(self, default, default_factory, alias, exclude, shown, limits: dict):
        self.default = default
        self.default_factory = default_factory
        self.alias = alias
        self.exclude = exclude
        self.repr = shown
        self.metadata = [Limit(k, v) for k, v in limits.items()]
        self.annotation: Any = None

    # Returns: Whether a document must give it.
    def is_required(self) -> bool:
        return self.default is _NEEDED and self.default_factory is None


# Returns: What a field is beside its type: what it starts as, its limits, its name in a document, whether
#   it is left out of what is written (``exclude``) and of what is shown of a record (``repr``).
def Field(default=_NEEDED, *, default_factory=None, alias: str | None = None, exclude: bool = False,
          repr: bool = True, **limits):
    if unknown := set(limits) - set(_LIMITS):
        raise TypeError(f"a field has no {', '.join(sorted(unknown))}")
    return FieldInfo(default, default_factory, alias, exclude, repr, limits)


# What a record has beside its fields, made for each: never read from a document nor written.
class PrivateAttr:
    def __init__(self, *, default_factory):
        self.make = default_factory


class _Strict:
    pass


# A type that is taken only as it is: no number from text, no yes or no from a number.
_STRICT = _Strict()
StrictStr = Annotated[str, _STRICT]
StrictInt = Annotated[int, _STRICT]
StrictFloat = Annotated[float, _STRICT]
StrictBool = Annotated[bool, _STRICT]


# Which of several records a document is: each with its Tag, and the function that says a document's.
class Tag:
    def __init__(self, tag: str):
        self.tag = tag


class Discriminator:
    def __init__(self, says):
        self.says = says


# Marks a method as what checks fields ``names`` once they are read (``fields``), a whole record
# (``whole``), or what writes fields ``names`` out (``writes``).
class _Marked:
    def __init__(self, what: str, names: tuple[str, ...], call):
        self.what, self.names = what, names
        self.call = call.__func__ if isinstance(call, classmethod) else call


# The method below it checks each of ``names`` once it is read: called with the class and the value (and,
#   when it asks for one more, what tells which field it is: ``info.field_name``). Returns the value to
#   keep. Errors: its ValueError refuses the document, in its words.
def field_validator(*names: str):
    return lambda call: _Marked("fields", names, call)


# The method below it checks the whole record once every field is sound, and returns it. Errors: as above.
def model_validator(*, mode: Literal["after"]):
    return lambda call: _Marked("whole", (), call)


# The method below it writes ``names`` out: called with the record, the value and ``info`` (field_name, mode).
def field_serializer(*names: str):
    return lambda call: _Marked("writes", names, call)


# Returns: The core schema of a field of type ``t`` with ``limits``. Errors: TypeError for a type no record
#   here has.
def _schema(t, limits: dict) -> dict:
    strict: dict = {}
    if typing.get_origin(t) is Annotated:
        t, *more = typing.get_args(t)
        which = next((m.says for m in more if isinstance(m, Discriminator)), None)
        if which is not None:
            choices = {}
            for one in typing.get_args(t):
                own, tag = typing.get_args(one)
                choices[tag.tag] = _schema(own, {})
            return {"type": "tagged-union", "choices": choices, "discriminator": which}
        for m in more:
            if m is _STRICT:
                strict = {"strict": True}
            elif isinstance(m, FieldInfo):
                limits = {**{x.name: getattr(x, x.name) for x in m.metadata}, **limits}
        # (A strict type with limits is one annotated type in another, which Python folds into one.)
    origin, args = typing.get_origin(t), typing.get_args(t)
    if origin in (Union, types.UnionType):
        rest = [a for a in args if a is not type(None)]
        if len(rest) < len(args):
            inner = _schema(rest[0], limits) if len(rest) == 1 else _union(rest, limits)
            return {"type": "nullable", "schema": inner}
        return _union(rest, limits)
    plain = {str: "str", int: "int", float: "float", bool: "bool", datetime: "datetime", Path: "path"}
    if t in plain:
        return {"type": plain[t], **strict, **limits}
    if t is Any:
        return {"type": "any"}
    if origin is Literal:
        return {"type": "literal", "expected": list(args)}
    if t is dict or origin is dict:
        k, v = args or (Any, Any)
        return {"type": "dict", "keys_schema": _schema(k, {}), "values_schema": _schema(v, {}), **limits}
    if origin is list:
        return {"type": "list", "items_schema": _schema(args[0], {}), **limits}
    if origin is tuple:
        if len(args) == 2 and args[1] is ...:
            return {"type": "tuple", "items_schema": [_schema(args[0], {})], "variadic_item_index": 0, **limits}
        return {"type": "tuple", "items_schema": [_schema(a, {}) for a in args]}
    if isinstance(t, type) and issubclass(t, BaseModel):
        return {"type": "model", "cls": t}
    if isinstance(t, type) and issubclass(t, Enum):
        return {"type": "enum", "cls": t, "members": list(t), "sub_type": "str"}
    raise TypeError(f"no record has a field of type {t!r}")


def _union(of: list, limits: dict) -> dict:
    made = {"type": "union", "choices": [_schema(t, {}) for t in of]}
    if not limits:
        return made

    # (How pydantic holds a number that may be of two types to its limits, for its words.)
    def held(v):
        from pydantic_core import PydanticKnownError

        names = {"gt": "greater_than", "ge": "greater_than_equal", "lt": "less_than", "le": "less_than_equal"}
        sound = {"gt": lambda a: v > a, "ge": lambda a: v >= a, "lt": lambda a: v < a, "le": lambda a: v <= a}
        for name, limit in limits.items():
            if not sound[name](limit):
                raise PydanticKnownError(names[name], {name: limit})
        return v

    return {"type": "function-after", "function": {"type": "no-info", "function": held}, "schema": made,
            "metadata": dict(limits)}


# What a check, or what writes a field, is told of it.
class Info:
    def __init__(self, field_name: str, mode: str = "python"):
        self.field_name = field_name
        self.mode = mode


# Returns: Type ``t`` without what is annotated on it, as model_fields say it.
def _bare(t):
    return typing.get_args(t)[0] if typing.get_origin(t) is Annotated else t


# ``model_fields`` of a class: {field: its FieldInfo}.
class _Fields:
    def __get__(self, obj, owner) -> dict[str, FieldInfo]:
        owner._typed()
        return owner.__dict__["_own_fields"]


# What every record is.
class BaseModel:
    model_config: ClassVar[dict] = ConfigDict()
    model_fields: ClassVar = _Fields()
    # As each class declares them: {field: FieldInfo}, {name: PrivateAttr}, and its marked methods.
    _own_fields: ClassVar[dict] = {}
    _own_private: ClassVar[dict] = {}
    _marked: ClassVar[tuple] = ()

    # Takes what the class body declares: its fields' starts are no attributes of the class.
    def __init_subclass__(cls, **kw) -> None:
        super().__init_subclass__(**kw)
        body = cls.__dict__
        fields = {n: copy.copy(f) for n, f in cls._own_fields.items()}
        private, marked = dict(cls._own_private), list(cls._marked)
        for name, said in body.get("__annotations__", {}).items():
            if str(said).startswith(("ClassVar", "typing.ClassVar")):
                continue
            start = body.get(name, _NEEDED)
            if name.startswith("_"):
                private[name] = start
            else:
                fields[name] = start if isinstance(start, FieldInfo) else Field(start)
            if start is not _NEEDED:
                delattr(cls, name)
        for name, m in list(body.items()):
            if isinstance(m, _Marked):
                marked.append(m)
                # (A check of fields is called with the class, and stays a method of its own.)
                setattr(cls, name, classmethod(m.call) if m.what == "fields" else m.call)
        cls.model_config = {**cls.model_config, **body.get("model_config", {})}
        cls._own_fields, cls._own_private, cls._marked = fields, private, tuple(marked)
        cls._made_shape = None

    # Gives each field its type, once: when a class body runs, a type it names may not be there yet.
    @classmethod
    def _typed(cls) -> dict:
        types_ = cls.__dict__.get("_types")
        if types_ is None:
            types_ = typing.get_type_hints(cls, include_extras=True)
            for name, f in cls._own_fields.items():
                f.annotation = _bare(types_[name])
            cls._types = types_
        return types_

    # Returns: What reads and writes this class's records (Rust), made when it is first used.
    @classmethod
    def _haskap_shape(cls):
        made = cls.__dict__.get("_made_shape")
        if made is not None:
            return made
        types_, rows = cls._typed(), []
        for name, f in cls._own_fields.items():
            if f.default_factory is not None:
                how, start = "made", f.default_factory
            elif f.default is _NEEDED:
                how, start = "needed", None
            else:
                how, start = "copy" if isinstance(f.default, (dict, list, set)) else "is", f.default
            checks = [(m.call.__get__(cls), Info(name) if m.call.__code__.co_argcount > 2 else None)
                      for m in cls._marked if m.what == "fields" and name in m.names]
            writes = next((m.call for m in cls._marked if m.what == "writes" and name in m.names), None)
            rows.append((name, f.alias or name,
                         _schema(types_[name], {x.name: getattr(x, x.name) for x in f.metadata}),
                         how, start, checks,
                         None if writes is None else
                         lambda it, v, n, mode, writes=writes: writes(it, v, Info(n, mode)), f.exclude))
        config = cls.model_config
        cls._made_shape = made = native.part("typed").Shape(
            rows, [(n, p.make) for n, p in cls._own_private.items()],
            [m.call for m in cls._marked if m.what == "whole"], config["populate_by_name"],
            config["extra"] == "forbid")
        return made

    # Errors: pydantic's ValidationError naming every problem of ``data``.
    def __init__(self, /, **data) -> None:
        self._haskap_shape().fill(self, data, type(self).__name__)

    # Returns: ``obj`` (a mapping, or a record of this class, which is taken as it is) as one of these.
    # Errors: as above.
    @classmethod
    def model_validate(cls, obj):
        return native.part("typed").validated(cls, obj)

    # Returns: Its fields as plain data, the records in them too: ``mode`` "json" as JSON has it (lists,
    #   times and paths as text). ``by_alias``: by their names in a document; ``exclude_none``: without
    #   those that are None; ``include`` and ``exclude`` are names of its own fields.
    def model_dump(self, *, mode: str = "python", include=None, exclude=None, by_alias: bool = False,
                   exclude_none: bool = False) -> dict[str, Any]:
        return self._haskap_shape().dump(self, mode == "json", by_alias, exclude_none, include, exclude)

    # Returns: One like it with ``update``'s values, taken as they are given (unchecked).
    def model_copy(self, *, update: dict | None = None, deep: bool = False):
        made = copy.deepcopy(self) if deep else copy.copy(self)
        if update:
            made.__dict__.update(update)
        return made

    def __setattr__(self, name: str, value) -> None:
        if self.model_config["frozen"]:
            raise native.part("typed").unchanging(name, value, type(self).__name__)
        if name not in self._own_fields:
            raise ValueError(f'"{type(self).__name__}" object has no field "{name}"')
        self.__dict__[name] = value

    def __delattr__(self, name: str) -> None:
        if self.model_config["frozen"]:
            raise native.part("typed").unchanging(name, None, type(self).__name__)
        object.__delattr__(self, name)

    def __eq__(self, other) -> bool:
        if not isinstance(other, BaseModel):
            return NotImplemented
        return type(self) is type(other) and self.__dict__ == other.__dict__

    # Errors: TypeError for one that can change, or that holds what has no hash.
    def __hash__(self) -> int:
        if not self.model_config["frozen"]:
            raise TypeError(f"unhashable type: {type(self).__name__!r}")
        return hash(tuple(self.__dict__[n] for n in self._own_fields))

    # (dict(it): its fields by name.)
    def __iter__(self):
        return iter([(n, self.__dict__[n]) for n in self._own_fields])

    def _said(self) -> list[str]:
        return [f"{n}={self.__dict__.get(n)!r}" for n, f in self._own_fields.items() if f.repr]

    def __repr__(self) -> str:
        return f"{type(self).__name__}({', '.join(self._said())})"

    def __str__(self) -> str:
        return " ".join(self._said())
