# tests/runtime/test_run_keys.py
# Purpose: Checks the person's keys for runs (harness.runtime.run_keys) end to end, short of a
#   real run: the store (one list, mode 0600, names checked, values never listed, a model
#   provider's address marked), hidden from every sandbox and scrubbed from pages; the API
#   (never answering a value); the run's .env (written before its first step, kept out of Git,
#   taken out when it ends, a folder's own .env put back); a change holding a key's value found
#   by the secrets scan (naming the key, never its value) and refused before publishing; the
#   plan's Start offering the keys and passing only the names ticked, refused for a run on a
#   machine; and Haskap told the keys' names and what the person said each is for, never their
#   values (what a key is for refused when it holds a key, editable without the value); and
#   Haskap's key question, asked once, keeping the answer with the key.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from harness.checks.secrets import scan_secrets
from harness.host import run_key_files
from harness.runtime import run_keys
from tests.ui.test_catalog_and_results import call, ui  # noqa: F401 - the fixture
from tests.ui.test_plan_on_host import _arg, _planned, world  # noqa: F401 - the fixture

KEY = "sk-test-0123456789abcdefXYZ"
AI = "sk-proj-abcdefghijklmnopqrstuvwx"


def test_keys_are_kept_privately_and_never_listed_with_their_value():
    run_keys.save("STRIPE_SECRET_KEY", KEY, "api.stripe.com")
    run_keys.save("OPENAI_API_KEY", AI, ["https://api.openai.com", "api.openai.com"])
    rows = {r["name"]: r for r in run_keys.listing()}
    assert rows["STRIPE_SECRET_KEY"]["hosts"] == ["api.stripe.com"]
    assert rows["STRIPE_SECRET_KEY"]["masked"] == "…fXYZ" and not rows["STRIPE_SECRET_KEY"]["ai"]
    assert rows["OPENAI_API_KEY"]["hosts"] == ["api.openai.com"] and rows["OPENAI_API_KEY"]["ai"]
    assert KEY not in json.dumps(rows) and AI not in json.dumps(rows)
    path = run_keys.store_path()
    if os.name != "nt":  # Windows has no permission bits: its access lists decide
        assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert run_keys.values(["STRIPE_SECRET_KEY", "NOPE"]) == {"STRIPE_SECRET_KEY": KEY}
    assert run_keys.hosts(["OPENAI_API_KEY", "STRIPE_SECRET_KEY"]) == ["api.openai.com",
                                                                       "api.stripe.com"]
    for bad in [("lower_case", KEY, "api.stripe.com"), ("OK_NAME", "short", "api.stripe.com"),
                ("OK_NAME", "two\nlines-here", "api.stripe.com"), ("OK_NAME", KEY, ""),
                ("OK_NAME", KEY, "not a host"), ("OK_NAME", KEY, "10.0.0.1")]:
        with pytest.raises(ValueError):
            run_keys.save(*bad)
    assert run_keys.remove("STRIPE_SECRET_KEY") and not run_keys.remove("STRIPE_SECRET_KEY")
    run_keys.remove("OPENAI_API_KEY")


def test_what_a_key_is_for_is_kept_checked_and_changed_without_its_value():
    run_keys.save("AWS_SECRET_ACCESS_KEY", KEY, "lambda.us-east-1.amazonaws.com",
                  "  Deploys to Lambda,\n test account only  ")
    try:
        row = run_keys.listing()[0]
        assert row["about"] == "Deploys to Lambda, test account only"
        for bad in [f"use {KEY} for it", "token ghp_abcdefghijklmnopqrstuvwxyz0123456789",
                    "x" * 301]:
            with pytest.raises(ValueError):
                run_keys.save("AWS_SECRET_ACCESS_KEY", "", "lambda.us-east-1.amazonaws.com", bad)
        with pytest.raises(ValueError):  # a new key still needs its value
            run_keys.save("OTHER_KEY", "", "api.stripe.com", "payments")
        run_keys.save("AWS_SECRET_ACCESS_KEY", "", "lambda.eu-west-1.amazonaws.com", "Lambda, EU")
        row = run_keys.listing()[0]
        assert row["about"] == "Lambda, EU" and row["hosts"] == ["lambda.eu-west-1.amazonaws.com"]
        assert run_keys.values(["AWS_SECRET_ACCESS_KEY"]) == {"AWS_SECRET_ACCESS_KEY": KEY}
    finally:
        run_keys.remove("AWS_SECRET_ACCESS_KEY")


def test_the_store_is_hidden_from_runs_and_its_values_scrubbed():
    from harness.record import redaction
    from harness.runtime import sandbox

    run_keys.save("STRIPE_SECRET_KEY", KEY, "api.stripe.com")
    try:
        assert run_keys.store_path() in sandbox.secret_paths()
        assert KEY in redaction.known_secrets()
    finally:
        run_keys.remove("STRIPE_SECRET_KEY")


def test_the_page_saves_lists_and_removes_keys_without_ever_getting_a_value(ui):  # noqa: F811
    st, out = call(ui, "POST", "/api/run-keys", {"name": "STRIPE_SECRET_KEY", "value": KEY,
                                                 "hosts": "api.stripe.com"})
    assert st == 200 and [k["name"] for k in out["keys"]] == ["STRIPE_SECRET_KEY"]
    st, got = call(ui, "GET", "/api/run-keys")
    assert st == 200 and KEY not in json.dumps(got) and got["keys"][0]["masked"] == "…fXYZ"
    st, out = call(ui, "POST", "/api/run-keys", {"name": "STRIPE_SECRET_KEY", "value": "",
                                                 "hosts": "api.stripe.com", "about": "Test mode"})
    assert st == 200 and out["keys"][0]["about"] == "Test mode" and KEY not in json.dumps(out)
    st, bad = call(ui, "POST", "/api/run-keys", {"name": "x", "value": KEY, "hosts": "a.b"})
    assert st == 400 and bad["error"]
    assert call(ui, "GET", "/api/run-keys", session=False)[0] == 401
    st, out = call(ui, "POST", "/api/run-keys/remove", {"name": "STRIPE_SECRET_KEY"})
    assert st == 200 and out["keys"] == []
    assert call(ui, "POST", "/api/run-keys/remove", {"name": "STRIPE_SECRET_KEY"})[0] == 404


def _git(folder: Path) -> None:
    subprocess.run(["git", "init", "-q", str(folder)], check=True)


def test_a_run_gets_its_keys_in_env_out_of_git_and_they_go_when_it_ends(tmp_path):
    run_keys.save("STRIPE_SECRET_KEY", KEY, "api.stripe.com")
    run_keys.save("ODD_KEY", 'has "quotes" and spaces', "api.example.com")
    try:
        ws, host = tmp_path / "ws", tmp_path / "host"
        ws.mkdir()
        host.mkdir()
        _git(ws)
        got = run_key_files.write(ws, host, ["STRIPE_SECRET_KEY", "ODD_KEY", "GONE"])
        assert got == ["STRIPE_SECRET_KEY", "ODD_KEY"]
        env = (ws / ".env").read_text()
        assert f"STRIPE_SECRET_KEY={KEY}\n" in env
        assert 'ODD_KEY="has \\"quotes\\" and spaces"' in env
        if os.name != "nt":  # Windows has no permission bits: its access lists decide
            assert stat.S_IMODE(os.stat(ws / ".env").st_mode) == 0o600
        assert "/.env" in (ws / ".git/info/exclude").read_text().splitlines()
        status = subprocess.run(["git", "-C", str(ws), "status", "--porcelain"],
                                capture_output=True, text=True, check=True).stdout
        assert ".env" not in status
        run_key_files.remove(ws, host)
        assert not (ws / ".env").exists()
        # A folder's own .env keeps its other lines while the run has the keys, and comes back.
        (ws / ".env").write_text("DEBUG=1\nSTRIPE_SECRET_KEY=placeholder\n")
        run_key_files.write(ws, host, ["STRIPE_SECRET_KEY"])
        assert (ws / ".env").read_text() == f"DEBUG=1\nSTRIPE_SECRET_KEY={KEY}\n"
        run_key_files.remove(ws, host)
        assert (ws / ".env").read_text() == "DEBUG=1\nSTRIPE_SECRET_KEY=placeholder\n"
        # Links a run left in their places: the person's files they name are neither written nor made.
        theirs = tmp_path / "theirs"
        theirs.mkdir()
        (theirs / "exclude").write_text("mine\n")
        info = ws / ".git" / "info"
        for link, to in ((info / "exclude", theirs / "exclude"), (info / "exclude", theirs / "new"), (info, theirs)):
            shutil.rmtree(link) if link.is_dir() else link.unlink()
            link.symlink_to(to)
            (ws / ".env").unlink()
            (ws / ".env").symlink_to(theirs / "env")
            run_key_files.write(ws, host, ["STRIPE_SECRET_KEY"])
            assert KEY in (ws / ".env").read_text() and (info / "exclude").read_text() == "/.env\n"
            assert {p.name: p.read_text() for p in theirs.iterdir()} == {"exclude": "mine\n"}
    finally:
        run_keys.remove("STRIPE_SECRET_KEY")
        run_keys.remove("ODD_KEY")


def test_a_change_holding_a_key_s_value_is_found_naming_the_key():
    patch = ("diff --git a/app.js b/app.js\n--- a/app.js\n+++ b/app.js\n@@ -0,0 +1,2 @@\n"
             f"+const stripe = require('stripe')('{KEY}');\n+console.log('hi');\n")
    [f] = scan_secrets(patch, known={KEY: "STRIPE_SECRET_KEY"})
    assert f.kind == "run_key" and f.file == "app.js" and f.line_no == 1
    assert "STRIPE_SECRET_KEY" in f.excerpt and KEY not in f.excerpt
    assert scan_secrets(patch.replace(KEY, "process.env.STRIPE_SECRET_KEY"),
                        known={KEY: "STRIPE_SECRET_KEY"}) == []


def test_haskap_is_told_the_keys_names_never_their_values():
    from harness.haskap_agents import planner

    assert planner.run_keys_note() == ""
    run_keys.save("OPENAI_API_KEY", AI, "api.openai.com")
    try:
        said = planner.run_keys_note()
        assert "OPENAI_API_KEY (api.openai.com, an AI provider's)" in said and AI not in said
        run_keys.save("OPENAI_API_KEY", "", "api.openai.com", "Classifies the scraped reviews")
        said = planner.run_keys_note()
        assert 'it is for: "Classifies the scraped reviews"' in said and AI not in said
    finally:
        run_keys.remove("OPENAI_API_KEY")


def test_start_offers_the_keys_and_passes_only_the_names_ticked(ui, world):  # noqa: F811
    run_keys.save("STRIPE_SECRET_KEY", KEY, "api.stripe.com")
    try:
        cid = _planned(ui, world)
        st, form = call(ui, "GET", f"/api/agents/c/{cid}/plan")
        assert [k["name"] for k in form["run_keys"]] == ["STRIPE_SECRET_KEY"]
        assert form["run_keys_why"] == "" and KEY not in json.dumps(form)
        body = {"task_version": 1, "workflow": "plan", "model": "claude-code/claude-haiku-5-5",
                "works_on": "project", "max_usd": "2", "request_id": "rk-1"}
        st, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {**body, "run_keys": ["NOT_SAVED"], "request_id": "rk-0"})
        assert st == 400 and "NOT_SAVED" in out["error"] and not world["started"]
        st, out = call(ui, "POST", f"/api/agents/c/{cid}/start",
                       {**body, "run_keys": ["STRIPE_SECRET_KEY"]})
        assert st == 202, out
        argv = world["started"][0]
        assert _arg(argv, "--run-keys") == "STRIPE_SECRET_KEY" and KEY not in " ".join(argv)
    finally:
        run_keys.remove("STRIPE_SECRET_KEY")


@pytest.mark.parametrize("answer, kept", [
    ({"choice": 0}, "A test or sandbox key"), ({"choice": 1}, "A live key"),
    ({"other": "Only for the staging bucket"}, "Only for the staging bucket")])
def test_haskap_asks_once_what_a_key_is_for_and_keeps_the_answer(tmp_path, answer, kept):
    from harness.haskap_agents import planner
    from tests.haskap_agents.test_haskap_agents import CLAUDE, _error, opener

    run_keys.save("STRIPE_SECRET_KEY", KEY, "api.stripe.com")
    try:
        ask = {"questions": [{"question": "x", "sets": "key_use", "key": "STRIPE_SECRET_KEY"}]}
        op, made = opener([[("call", "ask_questions", {"questions": [
                                {"question": "x", "sets": "key_use", "key": "NOT_SAVED"}]}),
                            ("call", "ask_questions", ask), ("text", "One question first.")],
                           [("call", "ask_questions", ask), ("text", "ok")]])
        view = planner.start("Take payments in the shop", CLAUDE, root=tmp_path, opener=op)
        assert "not 'NOT_SAVED'" in _error(made[0].results[0])[1]
        [survey] = view["surveys"]
        q = survey["questions"][0]
        assert q["question"] == "What may STRIPE_SECRET_KEY (api.stripe.com) be used for?"
        assert [o["value"] for o in q["options"]] == ["test", "live"] and q["key"] == "STRIPE_SECRET_KEY"
        assert "key_use" in planner.run_keys_note() and KEY not in json.dumps(view)
        planner.answer_survey(view["id"], [answer], root=tmp_path, opener=op)
        about = run_keys.listing()[0]["about"]
        assert about.startswith(kept) and run_keys.values(["STRIPE_SECRET_KEY"]) == {
            "STRIPE_SECRET_KEY": KEY}
        assert "STRIPE_SECRET_KEY is kept as: " + about in made[0].texts[1]
        # Asked once: the key says what it is for now.
        assert "already says what it is for" in _error(made[0].results[2])[1]
        assert f'it is for: "{about}"' in planner.run_keys_note()
    finally:
        run_keys.remove("STRIPE_SECRET_KEY")


# A value that also stands in the person's own words and code is hidden there, so Settings says so.
@pytest.mark.parametrize("value, common", [
    ("customer", True), ("Customer2024", True), ("customer data", True), ("CustomerData2024", True), ("internationalization", True),
    ("ann.lee@example.com", True), ("db-password", True), ("customer_data_2024", True), ("2024-customer", True),
     ("sk-ant-api03-Zk3vWq8LmT0x", False), ("qz7/Vw+93kLmR0pT", False),
    ("xKqLmZrTbNwPsVdG", False), ("sk-test-qzvwkxmlrtpnbyhdjcgfsaue", False),
    ("correct horse battery staple", False), ("postgres://app:qz7Vw93k@localhost/app", False)])
def test_a_key_that_is_an_ordinary_word_is_said(value, common):
    run_keys.save("SOME_KEY", value, "db.example.org")
    try:
        assert next(r for r in run_keys.listing() if r["name"] == "SOME_KEY")["common"] is common
    finally:
        run_keys.remove("SOME_KEY")
