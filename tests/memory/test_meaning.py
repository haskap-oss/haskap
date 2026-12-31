# tests/memory/test_meaning.py
# Purpose: Checks how Haskap's memory finds things by meaning (harness.memory.meaning) with a
#   stand-in for the search model: a request finds the fact it is about in other words and
#   another language; without the model, or when it fails, by words; the model is asked only
#   when not every fact fits; a text is read once, read again when it changes, and its vector
#   goes with it; what one search cannot read in time is read behind it; a call never waits for
#   the model to load. The same for the archive of conversations (harness.haskap_agents.recall),
#   whose search by words works in every script, and Delete forever leaves nothing of it.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import threading

import pytest

from harness import memory
from harness.haskap_agents import conversation, ledger, recall
from harness.memory import meaning
from harness.memory.store import Fact, SqliteStore

PROJECT = "/work/shop"
# What each word means to the stand-in: the place in its vectors it adds to.
MEANINGS = {"cents": 0, "price": 0, "19.98": 0, "Preis": 0, "tax": 1, "VAT": 1, "deploy": 2,
            "live": 2, "上线": 2}


# A search model that knows MEANINGS: a text's vector is the count of each meaning in it.
class Standin:
    name = "standin@1"

    def __init__(self):
        self.read: list[str] = []
        self.fails = False

    def __call__(self, texts, *, query):
        if self.fails:
            raise RuntimeError("the search model gave no answer")
        if not query:
            self.read += texts
        out = []
        for t in texts:
            v = [0.0, 0.0, 0.0, 0.01]
            for word, place in MEANINGS.items():
                v[place] += word in t
            size = sum(x * x for x in v) ** 0.5
            out.append([x / size for x in v])
        return out


@pytest.fixture
def model(monkeypatch):
    m = Standin()
    monkeypatch.setattr(meaning, "_embedder", lambda wait: m)
    return m


@pytest.fixture
def db(tmp_path):
    return SqliteStore(tmp_path / "memory.sqlite3")


def _keep(db: SqliteStore, text: str) -> Fact:
    return db.put(Fact(project=PROJECT, kind="remembered", key=text[:30], text=text,
                       source={"type": "person", "at": 1.0}))


# Returns: The facts given for ``query`` when only ``limit`` fit.
def _given(db: SqliteStore, query: str, limit: int = 1, **more) -> list[str]:
    return [f.text for f in memory.ranked(db.facts(PROJECT), query, limit, 4000, db=db, **more)]


def _vectors(db) -> int:
    with db._db() as c:
        return c.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]


def test_a_request_finds_its_fact_in_other_words_and_another_language(db, model):
    cents = _keep(db, "Amounts are stored as integer cents").text
    _keep(db, "Invoices show the VAT of the buyer's country")
    ship = _keep(db, "We deploy with make ship").text
    _keep(db, "Write docs in British English")
    assert _given(db, "The basket says 19.98999") == [cents]
    assert _given(db, "Der Preis stimmt nicht") == [cents]
    assert _given(db, "明天上线") == [ship]


def test_without_the_model_or_when_it_fails_words_find_it(db, model, monkeypatch):
    _keep(db, "Amounts are stored as integer cents")
    ship = _keep(db, "We deploy with make ship").text
    _keep(db, "Write docs in British English")
    model.fails = True
    assert _given(db, "deploying the shop") == [ship]
    monkeypatch.setattr(meaning, "_embedder", lambda wait: None)
    assert _given(db, "deploying the shop") == [ship]
    assert len(_given(db, "nothing it names", limit=2)) == 2    # the rest still fills the space


def test_the_model_is_asked_only_when_not_every_fact_fits(db, model):
    _keep(db, "Amounts are stored as integer cents")
    _keep(db, "We deploy with make ship")
    assert len(_given(db, "go live", limit=2)) == 2
    assert model.read == []


def test_a_text_is_read_once_and_its_vector_goes_with_it(db, model):
    a, b = _keep(db, "Amounts are stored as integer cents"), _keep(db, "We deploy with make ship")
    _given(db, "price")
    _given(db, "price")
    assert sorted(model.read) == sorted([a.text, b.text])
    db.update(b.id, text="VAT comes from tax_rates")
    assert _given(db, "Which tax applies?") == ["VAT comes from tax_rates"]
    assert model.read[2:] == ["VAT comes from tax_rates"]
    db.delete(a.id)
    assert _vectors(db) == 1
    db.forget(PROJECT)
    assert _vectors(db) == 0


def test_what_a_search_cannot_read_in_time_is_read_behind_it(db, model, monkeypatch):
    for n in range(5):
        _keep(db, f"Note {n} about the weather")
    ship = _keep(db, "We deploy with make ship").text
    monkeypatch.setattr(meaning, "READ_SECONDS", 0.0)
    _given(db, "go live")
    for t in threading.enumerate():
        if t.name == "haskap-memory-reader":
            t.join(10)
    assert _vectors(db) == 6
    assert _given(db, "go live") == [ship]


def test_a_call_does_not_wait_for_the_model_to_load(db, monkeypatch):
    from harness.haskap_agents import tool_search
    from harness.tool_search import worker

    class Asleep:
        def alive(self):
            return False

    class Installed(Standin):
        rt = None

    m = Installed()
    monkeypatch.setattr(tool_search, "model_embedder", lambda: (m, ""))
    monkeypatch.setattr(worker, "shared", lambda rt: Asleep())
    monkeypatch.setattr(worker, "available_mb", lambda: 64_000)
    _keep(db, "Amounts are stored as integer cents")
    _keep(db, "We deploy with make ship")
    _given(db, "price", wait=False)
    assert m.read == []
    # Nor is it loaded for anything on a computer short of memory.
    monkeypatch.setattr(worker, "available_mb", lambda: 2_000)
    _given(db, "price")
    assert m.read == []
    monkeypatch.setattr(worker, "available_mb", lambda: 64_000)
    assert _given(db, "price") == ["Amounts are stored as integer cents"]


# ----------------------------------------------------------------- the archive

CID, OTHER = "planner-" + "a" * 16, "planner-" + "b" * 16


def _say(root, cid: str, *texts: str) -> None:
    for i, t in enumerate(texts):
        recall.archive(cid, "message", str(i), f"[Person] {t}", {"who": "Person"}, root=root)


# Returns: The texts search_memory finds for ``query`` in conversation CID, best first.
def _found(root, query: str) -> list[str]:
    return [h["text"].removeprefix("[Person] ") for h in recall.search(CID, query, root=root)]


def test_an_old_message_is_found_by_meaning(tmp_path, model):
    _say(tmp_path, CID, "Keep integer cents everywhere", "Use the blue logo", "Tuesday is fine")
    _say(tmp_path, OTHER, "Their price list is old")
    assert _found(tmp_path, "what about the price?")[0] == "Keep integer cents everywhere"
    assert "Their price list is old" not in _found(tmp_path, "price")


@pytest.mark.parametrize("said, asked", [
    ("登录页面用蓝色", "蓝色的登录"), ("Кнопка должна быть синей", "какая кнопка"),
    ("الزر يجب أن يكون أزرق", "الزر"), ("बटन नीला होना चाहिए", "नीला बटन"),
    ("ログイン画面は青にする", "青にする画面")])
def test_words_of_every_script_are_searched(tmp_path, monkeypatch, said, asked):
    monkeypatch.setattr(meaning, "_embedder", lambda wait: None)
    _say(tmp_path, CID, said, "Nothing to do with it")
    assert _found(tmp_path, asked) == [said]


def test_delete_forever_leaves_nothing_of_a_conversation(tmp_path, model):
    _say(tmp_path, CID, "The secret launch name is Marzipan", "It costs a price")
    _say(tmp_path, OTHER, "The other conversation stays")
    folder = ledger.folder(CID, tmp_path)
    folder.mkdir(parents=True)
    (folder / "summary.json").write_text('{"text": "Marzipan"}')
    assert _found(tmp_path, "launch name")
    conversation.delete(CID, tmp_path)
    assert _found(tmp_path, "launch name") == [] and not folder.exists()
    assert all(b"Marzipan" not in p.read_bytes() for p in tmp_path.rglob("*") if p.is_file())
    assert [h["text"] for h in recall.search(OTHER, "conversation", root=tmp_path)] == [
        "[Person] The other conversation stays"]
    assert _vectors(recall.store(tmp_path).archive) == 1
