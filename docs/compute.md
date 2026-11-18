# Compute resources

**Settings → Machines** lists This PC and every machine added to Haskap
([machines.md](machines.md)). This PC is always present and is the default for measurement runs.
Its per-run envelope starts at 2048 MB, 1800 CPU seconds and 1800 wall seconds, and can be
edited on its card. Each machine shows its state, CPUs, memory and GPU; **Check now** checks it
again and **Remove** forgets it.

A measurement placed on a machine runs in an Incus instance of its own there, made for it with
its memory limit and no network device, and deleted after: Haskap copies the declared inputs
into the instance, runs the declared command there with the same limits as here, and fetches the
outputs. It does not copy Haskap's credentials, provider keys, settings or agent conversations to
the machine. Agents see only machine names and capabilities.

## Resource requests

An agent with **Interrupts · Requests approval** can ask for compute by name
(`run this on VM1`) or generically (`1 GPU, 16 GB, about 40 minutes`), with its
reason. One Needs-your-attention card then offers the choices that apply:

* **Run on a machine**, including redirecting a generic request to a suitable one;
* **Raise This PC's limits**, when the work can fit locally with a larger
  per-run envelope;
* **Decline**.

Each choice is marked **fits**, **slower** or **not set up** from the machine's
reported capabilities. Declining is recorded and told to the agent; the study's
report must then say what could not be run because of that limit.

A result is written with the originating run id, chosen resource, command and
output metadata, so every number it contains is evidence of that run, not an
unattached remote result. Future cloud, Kubernetes and Slurm pools use the same
resource abstraction (a SkyPilot-shaped adapter); a pool with no configured
credentials or adapter is shown as **not set up**, never as a working resource.
