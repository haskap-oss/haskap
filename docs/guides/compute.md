# Compute resources

**Settings → Machines** lists This PC and every machine added to Haskap
([machines.md](machines.md)). This PC is always present and is the default for measurement runs.
Each machine row shows its CPUs, memory, GPU and free disk. **Details** opens its full facts and,
for an added machine, **Check now** (checks it again) and **Remove** (forgets it).

**Limits for measurements on this PC** sets the per-measurement envelope: memory, CPU seconds
and wall seconds. It starts at 2 GB, 1800 CPU seconds and 1800 wall seconds.

A measurement placed on a machine runs in an Incus instance of its own there, made for it with
its memory limit and no network device, and deleted after: Haskap copies the declared inputs
into the instance, runs the declared command there with the same limits as here, and fetches the
outputs. It does not copy Haskap's credentials, provider keys, settings or agent conversations to
the machine. Agents see only machine names and capabilities.

A result is written with the originating run id, chosen resource, command and output metadata,
so every number it contains is evidence of that run, not an unattached remote result.
