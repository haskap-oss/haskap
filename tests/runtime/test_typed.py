# tests/runtime/test_typed.py
# Purpose: Checks that Haskap's records (harness.runtime.typed) read, refuse and write a document as pydantic does: the
#   same class body is declared with each, and both are given the same documents.
# Used by: pytest (scripts/run_tests.py collects it).

import pickle
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Annotated, Any, Literal

import pydantic
import pytest

from harness.runtime import typed


class Way(str, Enum):
    ON = "on"
    OFF = "off"


# Returns: The record class both are tried with, declared with ``of`` (pydantic, or harness.runtime.typed).
def _declared(of):
    class Part(of.BaseModel):
        model_config = of.ConfigDict(frozen=True, extra="forbid")
        name: Annotated[of.StrictStr, of.Field(pattern="^[a-z]+$")]
        size: of.StrictInt | of.StrictFloat = of.Field(default=1, ge=0, le=9)

    class Whole(of.BaseModel):
        model_config = of.ConfigDict(extra="forbid", populate_by_name=True)
        from_: str = of.Field(alias="from")
        way: Way = Way.ON
        kind: Literal["a", "b"] = "a"
        at: datetime | None = None
        where: Path = Path(".")
        parts: tuple[Part, ...] = of.Field(default=(), max_length=2)
        counts: dict[str, int] = of.Field(default_factory=dict)
        share: float = 0.5
        rest: list[Any] = of.Field(default_factory=list, min_length=1)

        @of.field_validator("kind")
        @classmethod
        def _no_b(cls, v):
            if v == "b":
                raise ValueError("no b today")
            return v

        @of.model_validator(mode="after")
        def _together(self):
            if self.way is Way.OFF and self.parts:
                raise ValueError("off has no parts")
            return self

    return Whole, Part


# Returns: What class ``whole`` makes of ``doc``: what it writes of it, both ways, or its refusal's errors and words.
def _of(whole, doc):
    try:
        it = whole.model_validate(doc)
    except pydantic.ValidationError as exc:
        return exc.errors(include_context=False), str(exc)
    # (As text: a number that is none is not equal to itself.)
    return (repr(it.model_dump(mode="json", by_alias=True, exclude_none=True)), repr(it.model_dump(exclude={"at"})),
            it.model_dump(include={"parts"}), repr(it.parts))


@pytest.mark.parametrize("doc", [
    {"from": "x"},
    {"from_": "x", "way": "off", "at": "2026-12-01T10:00:00Z", "where": "a/b", "counts": {"n": "3"}, "rest": [None]},
    {"from": "x", "parts": [{"name": "a"}, {"name": "b", "size": 2.5}], "rest": [{"k": Path("p")}]},
    {"from": "x", "counts": {"\ud83d": 1}, "share": float("nan"), "rest": [float("nan")]},
    {"from": 1, "way": "no", "kind": "b", "at": "never", "where": 3, "counts": {"n": "x"}, "rest": []},
    {"from": "x", "parts": [{"name": "A", "size": 10}, {"name": 2, "size": "1", "more": 1}, {}]},
    {"from": "x", "parts": [{"name": "a"}] * 3, "zz": 1, 4: 5},
    {"from": "x", "way": "off", "parts": [{"name": "a"}]},
    {}, [], None,
])
def test_a_document_is_read_refused_and_written_as_pydantic_does(doc):
    assert _of(_declared(typed)[0], doc) == _of(_declared(pydantic)[0], doc)


def test_a_record_that_cannot_change_does_not_and_is_the_same_after_a_copy():
    part = _declared(typed)[1](name="a")
    with pytest.raises(pydantic.ValidationError, match="Instance is frozen"):
        part.name = "b"
    assert part.model_copy(update={"size": 3}).size == 3 and part.size == 1
    assert part == part.model_copy() and hash(part) == hash(part.model_copy())


def test_a_records_pickle_is_equal_to_it():
    from harness.models import Exposure

    it = Exposure(files_viewed=("a",))
    assert pickle.loads(pickle.dumps(it)) == it
