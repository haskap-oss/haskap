# harness/extract/__init__.py
# Purpose: Maintainer-time extraction of a catalog entry's agents into Open Agent Spec, and
#   the proof it is complete: the instrumented clone (clone, patches, injail/hx_observe,
#   recorder), declaration readers (declarations), code facts (pycode), the spec writer and
#   checker (agentspec, expr), a reference executor (executor) and the fidelity-suite runner
#   against a scripted model stand-in (fidelity, standin). For an entry whose clone cannot be
#   built (Codex CLI, Rust), extraction through the wire: its Responses-API stand-in
#   (responses_standin), traffic capture, comparison and branch arms (wire), and the
#   executor of a Responses-API agent (responses_agent, with code_mode for its V8 scripts).
# Used by: scripts/extract_entry.py, adapters/<id>_adapter/extraction/build_spec.py,
#   tests/extract. Nothing here runs at run time; Designer and the host read its output.
