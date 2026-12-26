# adapters/videolingo_adapter/shim/haskap_videolingo_steps.py
# Purpose: Has VideoLingo's own pipeline (core/pipeline.py, unmodified) say on its output as each of
#   its functions begins, one plain line each, which Haskap's live graph reads (manifest.yaml
#   signals): its status names only its groups of them. A function that finds its result already
#   there (its subtitles were given, a retry) says nothing. Run as a program, it is Streamlit's
#   own command line in this process, so its page's runs say the same.
# Used by: shim/haskap_videolingo_run.py (say_steps for its API; `python -m
#   haskap_videolingo_steps run st.py ...` for its page).

from __future__ import annotations

import os
import sys

# (What the pipeline calls: how it is said, and the name in core.utils.models of the file that
# makes it skip, "" for none.)
LINES = {
    "_2_asr.transcribe": ("Recognising the speech", "_2_CLEANED_CHUNKS"),
    "_3_1_split_nlp.split_by_spacy": ("Splitting sentences by grammar", "_3_1_SPLIT_BY_NLP"),
    "_3_2_split_meaning.split_sentences_by_meaning":
        ("Splitting long sentences by meaning", "_3_2_SPLIT_BY_MEANING"),
    "_4_1_summarize.get_summary": ("Summarising it and listing its terms", ""),
    "_4_2_translate.translate_all": ("Translating the sentences", "_4_2_TRANSLATION"),
    "_5_split_sub.split_for_sub_main": ("Fitting the subtitles", ""),
    "_6_gen_sub.gen_source_subtitles": ("Writing the source subtitles", ""),
    "_7_sub_into_vid.merge_subtitles_to_video": ("Drawing the subtitles onto the video", ""),
    "_8_1_audio_task.gen_audio_task_main": ("Dubbing the lines", ""),
    "_11_merge_audio.merge_full_audio": ("Merging the dubbed sound", ""),
}
GIVEN = "Taking your subtitles"


# Returns: The line pipeline call ``name`` ("<module>.<function>") is said as now, "" for none.
def line_of(name: str) -> str:
    from core.utils import models

    line, made = LINES.get(name, ("", ""))
    if made and os.path.exists(getattr(models, made)):
        return ""
    if name.startswith("_7_"):
        from core._1_ytdlp import is_audio_only_input

        return "" if is_audio_only_input() else line
    return line


# One module of core, as its pipeline asks for it: a function of it says its line when it begins.
class _Module:
    def __init__(self, module) -> None:
        self._module = module

    def __getattr__(self, name: str):
        from core.utils import models

        call = getattr(self._module, name)
        where = f"{self._module.__name__.rpartition('.')[2]}.{name}"

        # The function, its line first (its given subtitles: once they are taken).
        def said(*args, **kwargs):
            line = line_of(where)
            if line:
                print(line, flush=True)
            before = os.path.exists(models._2_CLEANED_CHUNKS)
            got = call(*args, **kwargs)
            if name == "import_subtitles" and not before \
                    and os.path.exists(models._2_CLEANED_CHUNKS):
                print(GIVEN, flush=True)
            return got

        return said


# Has its pipeline say each of its steps as it begins, in this process.
def say_steps() -> None:
    from core import pipeline

    load = pipeline.import_module
    pipeline.import_module = lambda name: _Module(load(name))


if __name__ == "__main__":
    sys.path.insert(0, os.getcwd())
    say_steps()
    from streamlit.web import cli

    sys.argv = ["streamlit", *sys.argv[1:]]
    sys.exit(cli.main())
