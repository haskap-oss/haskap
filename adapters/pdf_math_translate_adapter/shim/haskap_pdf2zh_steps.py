# adapters/pdf_math_translate_adapter/shim/haskap_pdf2zh_steps.py
# Purpose: pdf2zh's own command line (pdf2zh/pdf2zh.py, unmodified), which says on its output as
#   each of its steps begins, one plain line each, page by page: Haskap's live graph reads them
#   (manifest.yaml signals). pdf2zh itself shows only a bar of pages. Its --babeldoc pipeline is
#   another project's and says nothing of these.
# Used by: adapters/pdf_math_translate_adapter/runner.py (translate and app) and
#   shim/haskap_pdf2zh_api.py (its Celery worker): python haskap_pdf2zh_steps.py <its options>.

from __future__ import annotations

import os
import sys
from types import SimpleNamespace


# Writes ``line`` to this program's own output (a Celery worker's sys.stdout is its log), on a line of
# its own: pdf2zh's bar of pages leaves its line open.
def say(line: str) -> None:
    os.write(1, ("\n" + line + "\n").encode())


# Returns: ``call``, which says ``line`` each time it begins (and ``after`` once it is done).
def said(call, line: str, after: str = ""):
    def wrapped(*args, **kwargs):
        if line:
            say(line)
        got = call(*args, **kwargs)
        if after:
            say(after)
        return got

    return wrapped


# Has pdf2zh say each of its steps as it begins, in this process.
def say_steps() -> None:
    import concurrent.futures

    from pdf2zh import converter, doclayout, high_level

    # The page's paragraphs, translated side by side in a pool of its own.
    class Pool(concurrent.futures.ThreadPoolExecutor):
        def __enter__(self):
            say("Translating a page's paragraphs")
            return super().__enter__()

        def __exit__(self, *exc):
            done = super().__exit__(*exc)
            if exc[0] is None:
                say("Setting a page's translation in place")
            return done

    converter.concurrent = SimpleNamespace(futures=SimpleNamespace(ThreadPoolExecutor=Pool))
    doclayout.OnnxModel.predict = said(doclayout.OnnxModel.predict, "Finding a page's layout")
    device = converter.TranslateConverter
    device.receive_layout = said(device.receive_layout, "Grouping a page's text")
    high_level.translate_patch = said(high_level.translate_patch, "",
                                      "Writing the translated and bilingual PDFs")


if __name__ == "__main__":
    # (Its own modules first, as `python -m pdf2zh.pdf2zh` has them: not this file's folder.)
    sys.path.pop(0)
    say_steps()
    from pdf2zh.pdf2zh import main

    sys.exit(main())
