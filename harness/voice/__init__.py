# harness/voice/__init__.py
# Purpose: Voice input for every conversation box (speech turned into text on this computer, beside typing) and the voice call of a conversation with Haskap.
# Used by: harness.voice.route (the UI server's /api/voice/transcribe), harness.voice.call_route
#   (/api/voice/call, /api/voice/voices), harness.voice.install (`./setup.sh install voice`),
#   tests/voice/.
#
# runtime.py finds the installed engine and model and says whether they are ready;
# transcribe.py checks a clip and runs the confined driver (driver.py) on it; install.py
# installs the pinned engine wheels and model files; route.py answers the page's requests.
# The voice call: speech.py (its voices, installed on the first call, and each member's voice
# setting; the voice sources), worker.py and speech_driver.py (the confined speaker and
# listener kept up for a call), speakable.py (a reply as sentences to say), call.py (the call:
# members, turns, barge-in, the stage, actions to approve), call_tools.py (what Haskap may do
# on a call), stage.py (the stage's pinned tools, anchors, cues and decks), call_route.py (the
# page's requests).
