# scripts/negative_control/counterfactual_consistency.py
# Purpose: Compatibility entry point for the optional developer tool in dev/tools/negative_control/counterfactual_consistency.py.
# Used by: Existing development commands and source-checkout tests.
from pathlib import Path as _DeveloperPath

_developer_source = _DeveloperPath(__file__).resolve().parents[2] / "dev/tools/negative_control/counterfactual_consistency.py"
if not _developer_source.is_file():
    raise ImportError("Optional Haskap developer tools are missing. Install the matching DeveloperTools archive into this source folder.")
__file__ = str(_developer_source)
exec(compile(_developer_source.read_bytes(), __file__, "exec"), globals(), globals())
