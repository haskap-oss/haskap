# harness/decide/__init__.py
# Purpose: Package of deterministic decision modules (gates, checks, plans) that never call a model or the network.
# Used by: every module that imports a harness.decide submodule (harness.pipeline,
#   harness.loop.engine, harness.cli, harness.ui.server, harness.agents.spec and others).
# Every module here is held to the rule because it is here:
# tests/review_gate/test_gate_is_deterministic.py checks each file's own imports against
# model and network libraries (openhands, litellm, anthropic, openai, httpx, requests,
# aiohttp, urllib, socket, http) and that importing it does not pull in a model library
# through a helper module. What these modules decide can be changed only by changing
# their code, never by a model. The package module itself defines nothing.
