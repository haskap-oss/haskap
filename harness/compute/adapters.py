# harness/compute/adapters.py
# Purpose: Defines a SkyPilot-shaped pool boundary without provider-specific implementations.
# Used by: UI compute integrations and future cloud, Kubernetes, Slurm and SSH pool adapters.

from __future__ import annotations

from typing import Any, Protocol

from .models import Measurement


class ComputeAdapter(Protocol):
    def status(self) -> dict[str, Any]: ...

    def execute(self, measurement: Measurement, **kwargs: Any) -> dict[str, Any]: ...


class SkyPilotAdapter:
    def __init__(self) -> None:
        self.backends = ("cloud", "kubernetes", "slurm", "ssh")

    def status(self) -> dict[str, Any]:
        return {"id": "cloud-pool", "name": "Cloud pool", "kind": "skypilot",
                "state": "not_set_up", "not_set_up": True, "fits": False,
                "backends": list(self.backends),
                "detail": "Cloud and pooled compute are not set up."}

    def execute(self, measurement: Measurement, **kwargs: Any) -> dict[str, Any]:
        raise NotImplementedError("SkyPilot pools are not set up")
