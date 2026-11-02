# harness/compute/models.py
# Purpose: Declares compute limits and measurement inputs without exposing connection secrets.
# Used by: harness.compute.{execution,resources,routing}, UI compute integrations.

from __future__ import annotations

import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from harness.loop.spec import ENVELOPE


@dataclass(frozen=True)
class Limits:
    mem_mb: int = int(ENVELOPE["mem_mb"])
    cpu_s: int = int(ENVELOPE["cpu_s"])
    timeout_s: int = int(ENVELOPE["timeout_s"])

    @classmethod
    def from_envelope(cls, overrides: Mapping[str, Any] | Limits | None = None) -> Limits:
        if isinstance(overrides, cls):
            return overrides
        values = cls().record()
        aliases = {"memory_mb": "mem_mb", "cpu_seconds": "cpu_s", "wall_seconds": "timeout_s"}
        for key, value in (overrides or {}).items():
            name = aliases.get(key, key)
            if name not in values:
                raise ValueError(f"unknown compute limit {key!r}")
            if isinstance(value, bool):
                raise TypeError(f"compute limit {name} must be a positive number")
            try:
                number = int(value)
            except (TypeError, ValueError):
                raise ValueError(f"compute limit {name} must be a positive number") from None
            if number <= 0 or number != float(value):
                raise ValueError(f"compute limit {name} must be a positive whole number")
            values[name] = number
        return cls(**values)

    def record(self) -> dict[str, int]:
        return {"mem_mb": self.mem_mb, "cpu_s": self.cpu_s, "timeout_s": self.timeout_s}


def safe_relative(raw: str) -> str:
    if not isinstance(raw, str) or not raw or "\\" in raw or "\0" in raw:
        raise ValueError(f"unsafe output path {raw!r}")
    path = PurePosixPath(raw)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ValueError(f"unsafe output path {raw!r}")
    return path.as_posix()


@dataclass(frozen=True)
class Measurement:
    argv: tuple[str, ...]
    inputs: tuple[Path, ...] = ()
    outputs: tuple[str, ...] = ("metrics.json",)

    @classmethod
    def from_record(cls, declaration: Measurement | Mapping[str, Any]) -> Measurement:
        if isinstance(declaration, cls):
            return declaration
        command = declaration.get("argv", declaration.get("command"))
        if isinstance(command, str):
            command = shlex.split(command)
        if not isinstance(command, Sequence) or not command:
            raise ValueError("a measurement needs a declared command")
        argv = tuple(command)
        if any(not isinstance(arg, str) or not arg or "\0" in arg for arg in argv):
            raise ValueError("measurement arguments must be non-empty strings")
        inputs = tuple(Path(path) for path in declaration.get("inputs", ()))
        outputs = tuple(safe_relative(path) for path in declaration.get("outputs", ("metrics.json",)))
        return cls(argv=argv, inputs=inputs, outputs=outputs)

    def public_record(self) -> dict[str, Any]:
        return {"command": list(self.argv), "inputs": [path.name for path in self.inputs],
                "outputs": list(self.outputs)}
