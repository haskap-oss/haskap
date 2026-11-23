# dev/tools/idle_footprint/process_tree.py
# Purpose: Measure Linux host-plus-backend process trees without double counting.
# Used by: local desktop validation; explicit PIDs only, no process-name selection.

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path


def processes(proc: Path = Path("/proc")) -> dict[int, dict]:
    result = {}
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            text = (entry / "stat").read_text()
            fields = text[text.rfind(")") + 2:].split()
            result[int(entry.name)] = {
                "parent": int(fields[1]), "ticks": int(fields[11]) + int(fields[12]),
                "start": int(fields[19])}
        except (OSError, ValueError, IndexError):
            continue
    return result


def descendants(table: dict[int, dict], roots: list[int]) -> set[int]:
    found = set(roots) & table.keys()
    while True:
        expanded = found | {pid for pid, data in table.items() if data["parent"] in found}
        if expanded == found:
            return found
        found = expanded


def measure(roots: list[int], seconds: float, interval: float = 1) -> dict:
    first = processes()
    if not roots or any(pid not in first for pid in roots):
        raise ValueError("Every explicit root PID must be alive before sampling")
    identities = {pid: first[pid]["start"] for pid in roots}
    previous, started, cpu, memory = {}, time.monotonic(), 0, []
    samples = 0
    while True:
        table = processes()
        if any(table.get(pid, {}).get("start") != identity for pid, identity in identities.items()):
            raise ValueError("A root exited or its PID was reused; measurement is incomplete")
        selected = descendants(table, roots)
        current = {(pid, table[pid]["start"]): table[pid]["ticks"] for pid in selected}
        cpu += sum(max(0, ticks - previous[key]) for key, ticks in current.items() if key in previous)
        previous = current
        pss = uss = 0
        for pid in selected:
            try:
                fields = dict(line.split(":", 1) for line in
                              Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines() if ":" in line)
                values = {key: int(fields.get(key, "0").split()[0])
                          for key in ("Pss", "Private_Clean", "Private_Dirty")}
                pss += values["Pss"]
                uss += values["Private_Clean"] + values["Private_Dirty"]
            except (FileNotFoundError, ProcessLookupError):
                # A descendant that exited after the table was read: short-lived, left out
                # (see "limitations"). A root that went is caught at the next sample.
                if pid in identities:
                    raise ValueError(f"Cannot read memory for selected PID {pid}") from None
            except (OSError, ValueError):
                raise ValueError(f"Cannot read memory for selected PID {pid}") from None
        memory.append((pss / 1024, uss / 1024))
        samples += 1
        elapsed = time.monotonic() - started
        if elapsed >= seconds and samples >= 2:
            break
        time.sleep(max(0, min(interval, seconds - elapsed)))
    return {"scope": "explicit Linux process trees; excludes Docker VM and external services",
            "roots": roots, "seconds": round(elapsed, 2), "samples": samples,
            "cpu_pct_of_one_core": round(100 * cpu / os.sysconf("SC_CLK_TCK") / elapsed, 2),
            "pss_mb_average": round(sum(p for p, _ in memory) / samples, 2),
            "pss_mb_max": round(max(p for p, _ in memory), 2),
            "uss_mb_average": round(sum(u for _, u in memory) / samples, 2),
            "last_process_count": len(previous),
            "limitations": "Short-lived processes between samples and CPU before first observation are omitted"}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, action="append", required=True)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.seconds <= 0:
        parser.error("--seconds must be positive")
    args.out.write_text(json.dumps(measure(args.pid, args.seconds), indent=2) + "\n")