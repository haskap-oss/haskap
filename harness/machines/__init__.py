# harness/machines/__init__.py
# Purpose: Machines: this PC and other computers the steps of a run can be placed on, each step
#   in an Incus instance of its own, with the same controls as on this PC (docs/guides/machines.md).
#   incus: the pinned Incus client and its own configuration; registry: the machines and the
#   one-time join codes; tunnel: the SSH tunnel to a machine's Incus; setup: the Ansible
#   playbook and the cloud-init snippet that set a machine up; join: adding a machine with its
#   one-time trust token; placement: running a step in an instance there and bringing its
#   outputs back, checked by their fingerprints; install: installing the pinned client and
#   Ansible.
# Used by: harness.entries.broker, harness.entries.support, harness.compute, harness.ui.server,
#   harness.cli.
