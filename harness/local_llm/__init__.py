# harness/local_llm/__init__.py
# Purpose: Local models Haskap runs for you: opting in, one pinned runtime (llama.cpp, Ollama or
#   vLLM) installed through Haskap's installer, pinned models downloaded through it, one picked,
#   and its server started on demand (confined, loopback only, memory-limited) and stopped when
#   idle. Requests to it go through Haskap's model proxy like every connection's.
# Used by: harness.providers.local_models (the Local model connection's "Haskap runs it for you"
#   way), harness.ui.server (Settings, Models: /api/local-models), harness.runtime.proxy
#   (through local_models), tests/local_llm/.
#
# Modules: catalogue (the pins in config/toolchains.yaml, section local_models, and where each
# is installed), hardware (whether a runtime suits this computer and a model fits it), settings
# (the person's choices: opted in, the runtime, the model, which way the connection works),
# install (installing a runtime or a model, one at a time in the background, Cancel, Remove),
# server (starting, watching and stopping the model server) and route (the Settings page's
# requests).
