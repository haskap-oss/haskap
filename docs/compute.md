# Compute resources

**Settings → Compute** lists This PC and every saved execution machine. This PC
is always present and is the default for measurement runs. Its per-run envelope
starts at 2048 MB, 1800 CPU seconds and 1800 wall seconds, and can be edited.
The page shows CPUs, memory and GPU (none on this installation), reachability
and each saved machine's capabilities. **Check now** rechecks a machine;
**Remove** deletes its registration.

A saved SSH machine uses the pinned host key and private-key path already in
**Settings → Compute → SSH connections**. Haskap copies declared inputs to an isolated working
folder on that host, runs the declared measurement command there, and fetches
the outputs. It does not copy Haskap's credentials, provider keys, settings or
agent conversations to the host. Agents see only machine names and capabilities,
never the private key or its path.

## Resource requests

An agent with **Interrupts · Requests approval** can ask for compute by name
(`run this on VM1`) or generically (`1 GPU, 16 GB, about 40 minutes`), with its
reason. One Needs-your-attention card then offers the choices that apply:

* **Run on a saved machine**, including redirecting a generic request to a
  suitable host;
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
