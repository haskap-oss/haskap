# harness/compute/models.py
# Purpose: Declares compute limits and measurement inputs without exposing connection secrets.
# Used by: harness.compute.{resources,settings}.

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# The default limits of one measured command: memory, CPU time and wall time.
DEFAULT_LIMITS = {"mem_mb": 2048, "cpu_s": 1800, "timeout_s": 1800}


@dataclass(frozen=True)
class Limits:
    mem_mb: int = DEFAULT_LIMITS["mem_mb"]
    cpu_s: int = DEFAULT_LIMITS["cpu_s"]
    timeout_s: int = DEFAULT_LIMITS["timeout_s"]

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


