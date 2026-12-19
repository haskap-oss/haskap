# harness/haskap_agents/tool_search.py
# Purpose: Haskap's search over its tool library (the skills of the catalog's entries): the skills that best fit a request, by the pinned search model, or by keyword matching when the model is not installed.
# Used by: harness.haskap_agents.tools (the planner's search_tools), harness.tool_search.install
#   (the first index), tests/tool_search/.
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
import base64
import hashlib
import json
import math
import operator
import os
import sys
import threading
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

from harness.runtime import file_lock, text_words
from harness.tool_search import library

DEFAULT_K = 20
MAX_K = 50
INDEX_FORMAT = 1
SYNC_LIMIT = 48
SEMANTIC, KEYWORD = "semantic", "keyword"
# Reciprocal rank fusion of the semantic and keyword rankings: each skill's 1/(RRF_K + rank) in
# each (the keyword one only where it matched a word), the semantic one weighted.
RRF_K = 60
SEMANTIC_WEIGHT = 2.0
# How much the whole request weighs on the ranking of one of its needs. By keywords (in_context):
# a skill that fits the request as well as the best one does scores (1 + CONTEXT_WEIGHT) times
# its score for the need. By the model (semantic_scores): the similarity ranked is the need's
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


# The index last read (by path, size and modification time), so a search does not read it again.
_LOADED: dict = {}


# Returns: The index at path ({"format", "model", "dim", "rows": {id: {"pinned", "digest",
#   "vector": array('f')}}}), or None when it is missing, unreadable or of another format. The
#   copy returned is shared: refresh() copies it before changing it.
def load_index(path: Path | None = None) -> dict | None:
    path = index_path() if path is None else path
    try:
        st = path.stat()
        key = (str(path), st.st_size, st.st_mtime_ns)
        if _LOADED.get("key") == key:
            return _LOADED["index"]
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("format") != INDEX_FORMAT:
        return None
    rows = {}
    for sid, row in (doc.get("rows") or {}).items():
        try:
            v = array.array("f")
            v.frombytes(base64.b64decode(row["vector"]))
            if sys.byteorder != "little":
                v.byteswap()
        except (KeyError, TypeError, ValueError):
            continue
        rows[sid] = {"pinned": row.get("pinned"), "digest": row.get("digest"), "vector": v}
    index = {"format": INDEX_FORMAT, "model": doc.get("model"), "dim": doc.get("dim"),
             "rows": rows}
    _LOADED.update(key=key, index=index)
    return index


# Writes index to path (a temporary file renamed into place, owner-only).
def save_index(index: dict, path: Path | None = None) -> None:
    path = index_path() if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = {}
    for sid, row in sorted(index["rows"].items()):
        v = array.array("f", row["vector"])
        if sys.byteorder != "little":
            v.byteswap()
        rows[sid] = {"pinned": row["pinned"], "digest": row["digest"],
                     "vector": base64.b64encode(v.tobytes()).decode()}
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | file_lock.BINARY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"format": INDEX_FORMAT, "model": index["model"], "dim": index["dim"],
                   "rows": rows}, fh)
    file_lock.replace(tmp, path)


# Returns: The skills of skills whose index row is missing or out of date in index (another
#   model, another pinned commit or another text): all of them when index is None or of
#   another model.
def out_of_date(index: dict | None, skills: Sequence[library.Skill], model: str) -> list:
    if index is None or index.get("model") != model:
        return list(skills)
    rows = index["rows"]
    return [s for s in skills if (rows.get(s.id) or {}).get("digest") != s.digest()
            or (rows.get(s.id) or {}).get("pinned") != s.pinned]


# Brings the index up to date for skills with embed: embeds the out-of-date skills, drops rows
#   of skills no longer in the library, and saves it when anything changed.
# Inputs: limit: the most skills to embed now (None: no limit).
# Returns: The index, or None when more than limit skills are out of date (nothing embedded).
# Errors: Whatever embed raises (the index is left as it was).
def refresh(skills: Sequence[library.Skill], embed: Embedder, *, limit: int | None = None,
            path: Path | None = None) -> dict | None:
    name = str(getattr(embed, "name", "embedder"))
    index = load_index(path)
    todo = out_of_date(index, skills, name)
    if limit is not None and len(todo) > limit:
        return None
    if index is None or index.get("model") != name:
        index = {"format": INDEX_FORMAT, "model": name, "dim": None, "rows": {}}
    elif todo or any(k not in {s.id for s in skills} for k in index["rows"]):
        index = {**index, "rows": dict(index["rows"])}
    changed = bool(todo)
    if todo:
        vecs = embed([s.document() for s in todo], query=False)
        for s, v in zip(todo, vecs):
            index["rows"][s.id] = {"pinned": s.pinned, "digest": s.digest(), "vector": v}
            index["dim"] = len(v)
    ids = {s.id for s in skills}
    for sid in [k for k in index["rows"] if k not in ids]:
        del index["rows"][sid]
        changed = True
    if changed:
        save_index(index, path)
    return index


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
    return len(index["rows"]) if index else 0


# ----------------------------------------------------------------- keyword search

_STOP_WORDS = """a an the and or of to in on for with my me i we our you your it is are be
can could would should please want need help this that these those some any from by at as so
do does did have has just like make get into about up out how what when which who people ask
"""
STOP = frozenset(_STOP_WORDS.split())
_SUFFIXES = ("ization", "ational", "fulness", "iveness", "ations", "ation", "ments", "ingly",
             "ness", "ment", "ings", "ing", "ies", "ied", "ers", "est", "ed", "er", "ly", "es",
             "s")


# Returns: word with a common English suffix removed (a light stemmer: "testing", "tests" and
#   "tested" become "test"), when at least three letters stay.
def stem(word: str) -> str:
    for suf in _SUFFIXES:
        if word.endswith(suf) and len(word) - len(suf) >= 3:
            base = word[:-len(suf)]
            if suf in ("ies", "ied"):
                base += "y"
            return base
    return word


# Returns: The stemmed words of text, lower case, without stop words, in any language
#   (harness.runtime.text_words: Chinese, Japanese and Korean as pairs of characters); a word in
#   Latin letters with its accents dropped ("configuración" meets "configuracion") and its
#   English ending taken off; a word of another script as it is.
def tokens(text: str) -> list[str]:
    out = []
    for w in text_words.words(text):
        if w in STOP:
            continue
        folded = text_words.latin_folded(w)
        out.append(stem(folded) if folded.isascii() else w)
    return out


# BM25 (Okapi) over documents' tokens, with rank_bm25's floor for common words' idf.
class BM25:
    # Indexes docs (lists of tokens).
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75,
                 epsilon: float = 0.25):
        self.k1, self.b = k1, b
        self.tf = [Counter(d) for d in docs]
        self.len = [len(d) for d in docs]
        self.avg = (sum(self.len) / len(docs)) if docs else 0.0
        df = Counter(w for d in docs for w in set(d))
        n = len(docs)
        idf = {w: math.log(n - c + 0.5) - math.log(c + 0.5) for w, c in df.items()}
        floor = epsilon * (sum(idf.values()) / len(idf)) if idf else 0.0
        self.idf = {w: (v if v >= 0 else floor) for w, v in idf.items()}

    # Returns: Each document's score for query tokens q.
    def scores(self, q: list[str]) -> list[float]:
        out = []
        for tf, n in zip(self.tf, self.len):
            s = 0.0
            for w in q:
                f = tf.get(w)
                if f:
                    s += self.idf.get(w, 0.0) * f * (self.k1 + 1) / (
                        f + self.k1 * (1 - self.b + self.b * n / (self.avg or 1)))
            out.append(s)
        return out


_BM25: dict[str, BM25] = {}


# Returns: The BM25 index of skills (kept per their texts).
def bm25_of(skills: Sequence[library.Skill]) -> BM25:
    key = hashlib.sha256("\0".join(s.digest() for s in skills).encode()).hexdigest()
    if key not in _BM25:
        _BM25.clear()
        _BM25[key] = BM25([tokens(s.document()) for s in skills])
    return _BM25[key]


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


# Returns: The dot product of two vectors of equal length.
def _dot(a, b) -> float:
    return sum(map(operator.mul, a, b))


# Returns: Each skill's score for text by keywords (BM25), by index in skills.
def keyword_scores(skills: Sequence[library.Skill], text: str) -> list[float]:
    return bm25_of(skills).scores(tokens(text))


# Returns: Each skill's score for text by the search model, by index in skills (0.0 for a skill
#   not in the index): its rank by cosine similarity fused with its keyword rank (reciprocal rank
#   fusion, the semantic ranking weighted SEMANTIC_WEIGHT), and each skill's cosine similarity.
#   With request (the whole request text is one need of), the similarity ranked is the need's plus
#   REQUEST_SIMILARITY times the request's, and the keyword scores are weighed by the request's
#   (in_context).
def semantic_scores(skills: Sequence[library.Skill], text: str, embed: Embedder, idx: dict,
                    request: str = "") -> tuple[list[float], list[float]]:
    vecs = embed([text, request] if request else [text], query=True)
    rows = idx["rows"]
    cos = [_dot(vecs[0], rows[s.id]["vector"]) if s.id in rows else 0.0 for s in skills]
    sim = cos
    if request:
        sim = [c + REQUEST_SIMILARITY * (_dot(vecs[1], rows[s.id]["vector"]) if s.id in rows
                                         else 0.0) for c, s in zip(cos, skills)]
    order = sorted((i for i, s in enumerate(skills) if s.id in rows), key=lambda i: -sim[i])
    kw = keyword_scores(skills, text)
    if request:
        kw = in_context(kw, keyword_scores(skills, request))
    kw_order = sorted((i for i in range(len(skills)) if kw[i] > 0), key=lambda i: -kw[i])
    fused = [0.0] * len(skills)
    for r, i in enumerate(order):
        fused[i] += SEMANTIC_WEIGHT / (RRF_K + r)
    for r, i in enumerate(kw_order):
        if skills[i].id in rows:
            fused[i] += 1 / (RRF_K + r)
    return fused, cos


# Returns: scores weighed by how well each skill fits the whole request: each times
#   (1 + CONTEXT_WEIGHT x its share of the best context score), so of the skills that fit a
#   need, the one that fits the job it is part of comes first ("add a voiceover" in a video job
#   is a video's voice track, not screen-reader testing). A skill that does not fit the need
#   (score 0) stays out however well it fits the request.
def in_context(scores: list[float], context: list[float]) -> list[float]:
    top = max(context, default=0.0)
    if top <= 0:
        return scores
    return [s * (1 + CONTEXT_WEIGHT * max(c, 0.0) / top) for s, c in zip(scores, context)]


# Returns: The k skills that best fit query, best first (Results, with its mode and note):
#   by the search model when it is installed and runs, else by keywords.
# Inputs: embed: the embedder (the installed model's by default; tests pass a stand-in, or
#   None to force keyword search); skills: the library (the checkout's by default); index:
#   where the index is kept (index_path() by default); request: the whole request query is one
#   need of, when it is one, so that the skills that fit it in that job come first (in_context).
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
                fused, cos = semantic_scores(skills, query, embed, idx, request)
                order = sorted((i for i, s in enumerate(skills) if s.id in idx["rows"]),
                               key=lambda i: -fused[i])
                return Results([row(skills[i], cos[i]) for i in order[:k]], SEMANTIC)
        except Exception as exc:  # noqa: BLE001 - search goes on with keywords
            why = f"the search model could not run here ({str(exc)[:200]})"
    scores = keyword_scores(skills, query)
    if request:
        scores = in_context(scores, keyword_scores(skills, request))
    best = sorted(range(len(skills)), key=lambda i: -scores[i])[:k]
    note = ("Search is in its simpler mode (keyword matching): "
            + (why.rstrip(".") or "the search model is not installed") + ". "
            + "Results may miss skills described in other words; read_entry tells you more.")
    return Results([row(skills[i], scores[i]) for i in best if scores[i] > 0], KEYWORD, note)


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
#   (in_context): a short need alone ("model the enclosure", "add a voiceover") has words of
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

