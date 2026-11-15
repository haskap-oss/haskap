# harness/voice/__init__.py
# Purpose: Voice input for every conversation box: speech turned into text on this computer, beside typing.
# Used by: harness.voice.route (the UI server's /api/voice/transcribe), harness.voice.install
#   (`./setup.sh install voice`), tests/voice/.
#
# runtime.py finds the installed engine and model and says whether they are ready;
# transcribe.py checks a clip and runs the confined driver (driver.py) on it; install.py
# installs the pinned engine wheels and model files; route.py answers the page's requests.
