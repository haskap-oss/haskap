# harness/haskap_agents/tool_search.py
# Purpose: Haskap's search over its tool library (the skills of the catalog's entries): the skills that best fit a request, by the pinned search model, or by keyword matching when the model is not installed.
#   The two indexes themselves are in harness/platform/shared/native/src/haskap_agents/tool_search.rs.
# Used by: harness.haskap_agents.tools (the planner's search_tools), harness.tool_search.install
#   (the first index), harness.haskap_agents.floor (likeness), harness.memory (fit_by_words),
#   tests/tool_search/.
#
# search(query, k) answers the k skills nearest the request: entry, skill, description, licence
# area (and, outside main, the licence line, what it allows and the question Haskap asks
# before a plan uses it) and score. Each skill is read as its name, description and its
# written "People ask for this when..." lines (harness.tool_search.library).
#
# Semantic mode: Qwen3-Embedding-0.6B (harness.tool_search: pinned, installed by
# `./setup.sh install tool-search`, run in its confined worker) embeds the request after its
# query instruction; the score is the cosine similarity with each skill's vector, and the order
# that ranking fused with the keyword ranking below (reciprocal rank fusion, RRF_K, the
# semantic ranking weighted SEMANTIC_WEIGHT to 1), so a request that names a skill's own words
# still finds it while one in other words is found by meaning. The vectors
# are the index: <data>/tool-search/index.json, with the model and revision they were made by,
# and per skill the digest of the text it was made from and its entry's pinned commit. A skill
# whose entry moved to another commit, whose text changed or that is new is embedded again
# before it is searched (up to SYNC_LIMIT at once; more, or another model, and the index is
# rebuilt in the background while this search uses keywords). Nothing is downloaded or
# written at run time beyond the index.
#
# A need searched as part of a request (search_tools' request, search_needs) is ranked in the
# light of the whole request: a short need's words have several meanings ("model the
# enclosure", "add a voiceover"), which the request settles (CONTEXT_WEIGHT, REQUEST_SIMILARITY).
#
# Keyword mode: BM25 (k1 1.5, b 0.75) over the same text, lightly stemmed, used when the model
# is not installed or cannot run here; the answer says that search is in its simpler mode. Its
# words are of any script (Chinese, Japanese and Korean as pairs of characters); a word in
# Latin letters has its accents dropped and its English ending taken off (tokens).

from __future__ import annotations

import array
import hashlib
import os
import threading
from collections.abc import Callable, Sequence
from pathlib import Path

from harness.platform import native
from harness.runtime import file_lock, text_words
from harness.tool_search import library

_RUST = native.part("tool_search")

DEFAULT_K = 20
MAX_K = 50
SYNC_LIMIT = 48
SEMANTIC, KEYWORD = "semantic", "keyword"
# Reciprocal rank fusion of the semantic and keyword rankings: each skill's 1/(RRF_K + rank) in
# each (the keyword one only where it matched a word), the semantic one weighted.
RRF_K = 60
SEMANTIC_WEIGHT = 2.0
# How much the whole request weighs on the ranking of one of its needs. By keywords (by_keywords):
# a skill that fits the request as well as the best one does scores (1 + CONTEXT_WEIGHT) times
# its score for the need. By the model (by_meaning): the similarity ranked is the need's
# plus REQUEST_SIMILARITY times the request's (weighing the fused score instead lowered best@1).
# Both chosen on the labelled requests' dev split and checked on the held-out one
# (tests/tool_search/test_tool_choice_eval.py): per need, keywords 0.741 -> 0.768 nDCG@10 and
# 0.678 -> 0.735 best@1; the model 0.776 -> 0.796 and 0.713 -> 0.748, completeness 0.933 -> 0.950.
CONTEXT_WEIGHT = 1.0
REQUEST_SIMILARITY = 0.5

# An embedder: texts -> unit vectors (array('f') each); query=True for a request. Its
# ``name`` says which model and revision made them (the index is rebuilt when it changes).
Embedder = Callable[..., list]


# The most documents the model embeds in one request (ModelEmbedder).
DOCUMENTS_AT_ONCE = 64


# The search model of this installation as an embedder, or None when it is not installed.
class ModelEmbedder:
    # Keeps the installed runtime rt.
    def __init__(self, rt):
        self.rt = rt
        self.name = f"{rt.name}@{rt.revision}"

    # Returns: The unit vectors of texts (see harness.tool_search.worker.embed): documents
    #   DOCUMENTS_AT_ONCE to a request, each request given its own time, so that the whole
    #   library's index is never held to one request's (a slower computer takes minutes more
    #   for it: Windows' build of the engine does).
    # Errors: harness.tool_search.worker.WorkerError.
    def __call__(self, texts: Sequence[str], *, query: bool) -> list:
        from harness.tool_search import worker

        texts = list(texts)
        if query:
            return worker.embed(self.rt, texts, query=True, seconds=60.0)
        out: list = []
        for i in range(0, len(texts), DOCUMENTS_AT_ONCE):
            out += worker.embed(self.rt, texts[i:i + DOCUMENTS_AT_ONCE], query=False,
                                seconds=600.0)
        return out


# Returns: The installed model's embedder, or None (with why) when it is not installed or not
#   pinned for this computer.
def model_embedder() -> tuple[ModelEmbedder | None, str]:
    from harness.runtime import toolchains
    from harness.tool_search import runtime

    rt = runtime.find()
    if rt is not None:
        return ModelEmbedder(rt), ""
    decl = runtime.declared()
    if not decl:
        return None, "this Haskap pins no search model"
    if toolchains.unavailable(decl):
        return None, toolchains.unavailable(decl)
    return None, f"the search model is not installed ({runtime.INSTALL_HINT} installs it)"


# ----------------------------------------------------------------- the index

# Returns: Where the index is kept: <data>/tool-search/index.json.
def index_path() -> Path:
    from harness import paths

    return paths.data_dir() / "tool-search" / "index.json"


# Returns: The index at path (harness/platform/shared/native/src/haskap_agents/tool_search.rs, Meanings:
#   ``model``, its length, ``out_of_date``, ``updated``), or None when it is missing, unreadable or of another
#   format. Read again only when the file changes.
def load_index(path: Path | None = None):
    return _RUST.load(index_path() if path is None else path)


# Writes index to path (a temporary file renamed into place, owner-only).
def save_index(index, path: Path | None = None) -> None:
    path = index_path() if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.BINARY, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(index.stored())
    file_lock.replace(tmp, path)


# Returns: The skills of skills whose index row is missing or out of date in index (another
#   model, another pinned commit or another text): all of them when index is None or of
#   another model.
def out_of_date(index, skills: Sequence[library.Skill], model: str) -> list:
    if index is None or index.model != model:
        return list(skills)
    return [skills[i] for i in index.out_of_date([(s.id, s.pinned, s.digest()) for s in skills])]


# Returns: A vector's 32-bit floats as bytes, as this computer keeps them.
def _floats(vector) -> bytes:
    return array.array("f", vector).tobytes()


# Returns: The cosine similarity of two unit vectors.
def likeness(a, b) -> float:
    return _RUST.likeness(_floats(a), _floats(b))


# Brings the index up to date for skills with embed: embeds the out-of-date skills, drops rows
#   of skills no longer in the library, and saves it when anything changed.
# Inputs: limit: the most skills to embed now (None: no limit).
# Returns: The index, or None when more than limit skills are out of date (nothing embedded).
# Errors: Whatever embed raises (the index is left as it was).
def refresh(skills: Sequence[library.Skill], embed: Embedder, *, limit: int | None = None,
            path: Path | None = None):
    name = str(getattr(embed, "name", "embedder"))
    index = load_index(path)
    todo = out_of_date(index, skills, name)
    if limit is not None and len(todo) > limit:
        return None
    if index is None or index.model != name:
        index = _RUST.Meanings(name)
    vecs = embed([s.document() for s in todo], query=False) if todo else []
    changed = index.updated([(s.id, s.pinned, s.digest(), _floats(v)) for s, v in zip(todo, vecs)],
                            {s.id for s in skills})
    if changed is None:
        return index
    save_index(changed, path)
    return changed


_BUILD = {"thread": None, "error": ""}
_BUILD_LOCK = threading.Lock()


# Starts rebuilding the index in the background (once at a time).
# Returns: Whether a rebuild is running.
def rebuild_in_background(skills: Sequence[library.Skill], embed: Embedder,
                          path: Path | None = None) -> bool:
    with _BUILD_LOCK:
        t = _BUILD["thread"]
        if t is not None and t.is_alive():
            return True

        def work():
            try:
                refresh(skills, embed, path=path)
                _BUILD["error"] = ""
            except Exception as exc:  # noqa: BLE001 - kept for the next search's note
                _BUILD["error"] = f"{type(exc).__name__}: {exc}"

        t = threading.Thread(target=work, daemon=True, name="haskap-tool-search-index")
        _BUILD["thread"] = t
        t.start()
        return True


# Builds the whole index now with the installed model (setup's first index).
# Returns: How many skills it holds.
# Errors: RuntimeError when the model is not installed; WorkerError from the model.
def build_index(path: Path | None = None) -> int:
    embed, why = model_embedder()
    if embed is None:
        raise RuntimeError(why)
    index = refresh(library_skills(), embed, path=path)
    return len(index) if index is not None else 0


# ----------------------------------------------------------------- keyword search

# Returns: The stemmed words of text, lower case, without stop words, in any language
#   (harness.runtime.text_words: Chinese, Japanese and Korean as pairs of characters); a word in
#   Latin letters with its accents dropped ("configuración" meets "configuracion") and its
#   English ending taken off; a word of another script as it is.
def tokens(text: str) -> list[str]:
    return _RUST.tokens(text_words.compared(text))


# Returns: How well each of ``texts`` fits ``query`` by keywords (BM25 over just those texts).
def fit_by_words(texts: Sequence[str], query: str) -> list[float]:
    index = _RUST.Keywords([text_words.compared(t) for t in texts])
    return index.scores(text_words.compared(query))


_KEYWORDS: dict = {}


# Returns: The keyword index (BM25) of skills (kept per their texts).
def keywords_of(skills: Sequence[library.Skill]):
    key = hashlib.sha256("\0".join(s.digest() for s in skills).encode()).hexdigest()
    index = _KEYWORDS.get(key)
    if index is None:
        index = _RUST.Keywords([text_words.compared(s.document()) for s in skills])
        _KEYWORDS.clear()
        _KEYWORDS[key] = index
    return index


# ----------------------------------------------------------------- search

# The answer to one search: the skills found, best first, and how they were found.
class Results(list):
    # mode is SEMANTIC or KEYWORD; note says why search is in its simpler mode ("" when not).
    def __init__(self, rows, mode: str, note: str = ""):
        super().__init__(rows)
        self.mode, self.note = mode, note


_LIB: dict = {}


# Returns: The checkout's library (harness.tool_search.library.skills, from the shipped skills
#   file, so entries not installed here are searched too), read again when an entry's pinned
#   commit, the skills file or the written lines change.
def library_skills() -> list[library.Skill]:
    from harness.entries import registry
    from harness.paths import harness_root

    try:
        pins = tuple((i, e.manifest.upstream.commit) for i, e in registry.entries().items())
    except ValueError:
        pins = ()
    files = []
    for rel in (library.LINES, library.SKILLS):
        try:
            st = (harness_root() / rel).stat()
            files.append((st.st_size, st.st_mtime_ns))
        except OSError:
            files.append(None)
    key = (pins, tuple(files))
    if _LIB.get("key") != key:
        _LIB.update(key=key, skills=library.skills())
    return list(_LIB["skills"])


# Returns: One skill as a search result with its score.
def row(s: library.Skill, score: float) -> dict:
    out = {"entry": s.entry, "skill": s.name, "description": s.description, "area": s.area,
           "score": round(float(score), 4)}
    if s.area != "main":
        out["licence"] = s.licence_line
        out["allows"] = s.allows
        if s.question:
            out["ask_first"] = s.question
    return out


# Returns: The k skills that fit text best by the search model, best first, each its place in skills
#   and its cosine similarity: its rank by that similarity fused with its keyword rank (reciprocal
#   rank fusion, the semantic ranking weighted SEMANTIC_WEIGHT). With request (the whole request
#   text is one need of), the similarity ranked is the need's plus REQUEST_SIMILARITY times the
#   request's, and the keyword scores are weighed by the request's (by_keywords).
def by_meaning(skills: Sequence[library.Skill], text: str, embed: Embedder, index, k: int,
               request: str = "") -> list[tuple[int, float]]:
    vecs = embed([text, request] if request else [text], query=True)
    return _RUST.by_meaning(
        index, keywords_of(skills), [s.id for s in skills],
        (text_words.compared(text), text_words.compared(request)), [_floats(v) for v in vecs],
        (SEMANTIC_WEIGHT, RRF_K, REQUEST_SIMILARITY, CONTEXT_WEIGHT, k))


# Returns: The k skills that fit text best by keywords (BM25), best first, each its place in skills and
#   its score; a skill none of whose words match is left out. With request, the scores are weighed by
#   how well each skill fits the whole request: each times (1 + CONTEXT_WEIGHT x its share of the best
#   score for the request), so of the skills that fit a need, the one that fits the job it is part of
#   comes first ("add a voiceover" in a video job is a video's voice track, not screen-reader testing).
def by_keywords(skills: Sequence[library.Skill], text: str, k: int,
                request: str = "") -> list[tuple[int, float]]:
    return _RUST.by_words(keywords_of(skills), text_words.compared(text),
                          text_words.compared(request), CONTEXT_WEIGHT, k)


# Returns: The k skills that best fit query, best first (Results, with its mode and note):
#   by the search model when it is installed and runs, else by keywords.
# Inputs: embed: the embedder (the installed model's by default; tests pass a stand-in, or
#   None to force keyword search); skills: the library (the checkout's by default); index:
#   where the index is kept (index_path() by default); request: the whole request query is one
#   need of, when it is one, so that the skills that fit it in that job come first.
def search(query: str, k: int = DEFAULT_K, *, embed: Embedder | None | str = "model",
           skills: Sequence[library.Skill] | None = None, index: Path | None = None,
           request: str = "") -> Results:
    k = max(1, min(int(k or DEFAULT_K), MAX_K))
    skills = library_skills() if skills is None else list(skills)
    query = " ".join(str(query or "").split())
    request = " ".join(str(request or "").split())
    if request == query:
        request = ""
    if not query or not skills:
        return Results([], KEYWORD if embed is None else SEMANTIC,
                       "" if query else "Give a request to search for.")
    why = ""
    if embed == "model":
        embed, why = model_embedder()
    if embed is not None:
        try:
            idx = refresh(skills, embed, limit=SYNC_LIMIT, path=index)
            if idx is None:
                rebuild_in_background(skills, embed, index)
                why = ("the search model's index is being rebuilt for the catalog's current "
                       "skills")
            else:
                found = by_meaning(skills, query, embed, idx, k, request)
                return Results([row(skills[i], score) for i, score in found], SEMANTIC)
        except Exception as exc:  # noqa: BLE001 - search goes on with keywords
            why = f"the search model could not run here ({str(exc)[:200]})"
    note = ("Search is in its simpler mode (keyword matching): "
            + (why.rstrip(".") or "the search model is not installed") + ". "
            + "Results may miss skills described in other words; read_entry tells you more.")
    return Results([row(skills[i], score) for i, score in by_keywords(skills, query, k, request)],
                   KEYWORD, note)


# The most needs one search takes, and how many skills each gets by default when there are several.
MAX_NEEDS = 8
K_PER_NEED = 8


# Returns: Each of ``needs`` (the separate things one request needs, as the planner listed them)
#   searched on its own, in order: [{"need", "results"}], with the mode and note of the search
#   (Results-like: a list with .mode and .note) and, per skill found for more than one need, the
#   needs it came up for ("shared"), so the planner sees overlaps. A request that needs several
#   tools is found far more completely searched per need than as one query (Re-Invoke: +39%
#   relative on multi-tool requests; Arcade: most misses were a need never searched for).
#   Each need is ranked in the light of request, the person's whole request, when it is given
#   (by_keywords): a short need alone ("model the enclosure", "add a voiceover") has words of
#   several meanings, which the request settles.
# Inputs: as search; k: skills per need (K_PER_NEED by default).
def search_needs(needs: Sequence[str], k: int = K_PER_NEED, *, embed: Embedder | None | str = "model",
                 skills: Sequence[library.Skill] | None = None,
                 index: Path | None = None, request: str = "") -> Results:
    wanted = [" ".join(str(n or "").split()) for n in needs][:MAX_NEEDS]
    wanted = [n for n in dict.fromkeys(wanted) if n]
    if not wanted:
        return Results([], KEYWORD if embed is None else SEMANTIC, "List what the job needs.")
    skills = library_skills() if skills is None else list(skills)
    out, mode, note = [], SEMANTIC, ""
    for n in wanted:
        got = search(n, k, embed=embed, skills=skills, index=index, request=request)
        if got.mode == KEYWORD:
            mode, note = KEYWORD, got.note or note
        out.append({"need": n, "results": list(got)})
    seen: dict[str, list[str]] = {}
    for g in out:
        for r in g["results"]:
            seen.setdefault(f"{r['entry']}/{r['skill']}", []).append(g["need"])
    for g in out:
        for r in g["results"]:
            also = [x for x in seen[f"{r['entry']}/{r['skill']}"] if x != g["need"]]
            if also:
                r["shared"] = also
    return Results(out, mode, note)

