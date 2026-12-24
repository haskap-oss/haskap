# harness/host/__init__.py
# Purpose: The LangGraph host (milestone M4): runs a Haskap host workflow (catalog entry
#   steps, host-agent turns, agents extracted from entries, person approvals and result
#   checks, joined by conditional and bounded edges) as a LangGraph StateGraph, under the same controls a run gives every
#   entry: budget admission per step, strict audit events, a checkpoint in the run folder
#   for pause and crash resume, and a bound on its total steps.
# Used by: harness.cli (`harness host`), harness.ui (listing host runs), tests/host.
#
#   workflow.py    the host workflow format and its checks;
#   checkpoint.py  LangGraph's checkpointer kept as one JSON file in the run folder;
#   graph.py       compiling a host workflow into a StateGraph and driving it;
#   agentspec.py   Open Agent Spec import and export;
#   checks.py      Haskap's candidate checks of a code change;
#   apply.py       the approval mode, and an approved change put on a branch of the
#                  person's repository;
#   runs.py        the host runs on this computer and their states, for listing;
#   extracted.py   extracted agents as steps: finding one, whether it runs, its credit,
#                  and the entry Runner that runs its spec in its entry's jail;
#   extracted_injail.py  the program that runs inside that jail (the reference executor
#                  with the spec's model client and Haskap's command check);
#   routes.py      routes that run at the same time, each on a copy of its own; lead.py, the team an
#                  agent leads;
#   forker.py      the process runs side by side are forked from, sharing its memory;
#   cli.py         the `harness host` command.
