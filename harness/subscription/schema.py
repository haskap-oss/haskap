# harness/subscription/schema.py
# Purpose: Converts a role's answer schema to a strict structured-output schema and reads answers back against it.
# Used by: harness.subscription.plan_role, harness.subscription.kimi_runtime, harness.subscription.runtime_records,
#   harness.agents.resume_lineage, scripts.plan_probe.
# On the API path a role answers by calling ``finish`` with its response schema. On a
# plan runtime it answers with its final message, constrained by the output schema
# ``strict`` builds (Codex sends it as a strict ``outputSchema``). Strict schemas need
# every property required and no undeclared properties, so an optional field becomes
# required-and-nullable, and a null that comes back for a field that is not nullable
# in the role's own schema is dropped, leaving the role's default. The answer is then
# validated by the same pydantic model the API path uses.

from __future__ import annotations

import copy
import json
import re

from pydantic import BaseModel, ValidationError

_DROP = ("default", "examples", "title")


# Whether schema ``s`` allows null (its type, or one ``anyOf`` branch).
def _nullable(s: dict) -> bool:
    if s.get("type") == "null":
        return True
    return any(isinstance(x, dict) and x.get("type") == "null" for x in s.get("anyOf") or [])


# Schema ``s`` made strict, recursively: every property required (an optional one
# made nullable), no additional properties, the ``_DROP`` keywords removed, a
# ``$ref`` kept alone. ``defs_seen`` is unused.
def _strict(s, defs_seen=None):
    if isinstance(s, list):
        return [_strict(x) for x in s]
    if not isinstance(s, dict):
        return s
    if "$ref" in s:
        return {"$ref": s["$ref"]}
    # The keywords in _DROP are dropped where they are keywords; a property
    # *named* "title" (a milestone's, a report section's) is a field, kept.
    out = {k: ({name: _strict(sub) for name, sub in v.items()} if k == "properties"
               and isinstance(v, dict) else _strict(v))
           for k, v in s.items() if k not in _DROP}
    if out.get("type") == "object" or "properties" in out:
        props = out.get("properties") or {}
        required = set(s.get("required") or [])
        for name, sub in list(props.items()):
            if name not in required and not _nullable(sub):
                props[name] = {"anyOf": [sub, {"type": "null"}]}
        out["properties"] = props
        out["required"] = list(props)
        out["additionalProperties"] = False
        out.setdefault("type", "object")
    return out


# ``model``'s JSON schema as a strict schema, its ``$defs`` made strict too.
def strict(model: type[BaseModel]) -> dict:
    schema = model.model_json_schema()
    defs = schema.pop("$defs", {})
    out = _strict(schema)
    if defs:
        out["$defs"] = {k: _strict(v) for k, v in defs.items()}
    return out


# Follows ``$ref`` links through ``defs``; {} for an unknown one.
def _resolve(s: dict, defs: dict) -> dict:
    while isinstance(s, dict) and "$ref" in s:
        s = defs.get(s["$ref"].rsplit("/", 1)[-1], {})
    return s


# ``value`` with the nulls schema ``s`` does not allow dropped, recursively through
# objects (or an ``anyOf`` object branch) and arrays.
def _clean(value, s: dict, defs: dict):
    s = _resolve(s, defs)
    if isinstance(value, dict):
        props = s.get("properties") or {}
        if not props:
            for alt in s.get("anyOf") or []:
                alt = _resolve(alt, defs)
                if alt.get("properties"):
                    props = alt["properties"]
                    break
        out = {}
        for k, v in value.items():
            sub = _resolve(props.get(k, {}), defs)
            if v is None and not _nullable(sub):
                continue
            out[k] = _clean(v, sub, defs)
        return out
    if isinstance(value, list):
        items = s.get("items") or {}
        if not items:
            for alt in s.get("anyOf") or []:
                alt = _resolve(alt, defs)
                if alt.get("items"):
                    items = alt["items"]
                    break
        return [_clean(v, items, defs) for v in value]
    return value


# A whole message that is one fenced code block, untagged or tagged ``json``,
# with nothing but whitespace around it.
_FENCED = re.compile(r"\A\s*```(?:json)?[ \t]*\r?\n(.*?)\r?\n[ \t]*```\s*\Z",
                     re.DOTALL | re.IGNORECASE)


# The message as JSON: the whole message, or the one fenced block that is the whole
# message. Never JSON taken out of prose or out of one of several blocks.
# Errors: ValueError when it is neither.
def _json_of(text: str):
    try:
        return json.loads(text)
    except ValueError:
        pass
    m = _FENCED.match(text or "")
    # One block: no fence line inside it (a fence inside a JSON string, on
    # the string's own line, is not one).
    if m is None or re.search(r"^[ \t]*```", m.group(1), re.MULTILINE):
        raise ValueError("not a JSON answer")
    return json.loads(m.group(1))


# ``value`` with the nulls ``model``'s schema does not allow dropped, as ``parse``
# reads an answer; used for an answer recorded earlier and taken up on a resume.
def cleaned(model: type[BaseModel], value):
    schema = model.model_json_schema()
    return _clean(value, schema, copy.deepcopy(schema.get("$defs") or {}))


# The role's answer from the final message.
# Returns: The validated ``model`` instance, or None when the text is not JSON (or one
#   whole fenced block) or does not validate.
def parse[T: BaseModel](model: type[T], text: str) -> T | None:
    try:
        value = _json_of(text)
    except ValueError:
        return None
    schema = model.model_json_schema()
    value = _clean(value, schema, copy.deepcopy(schema.get("$defs") or {}))
    try:
        return model.model_validate(value)
    except ValidationError:
        return None
