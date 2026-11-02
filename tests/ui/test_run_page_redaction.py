# tests/ui/test_run_page_redaction.py
# Purpose: Checks that the run page's data is redacted like the report, and that what
#   can read images is one answer shared by the explanation and the pickers.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The run page (GET /api/run/<id>, /live, /graph and the run list) passes the free text
# of its payloads (alert details, error and stop-reason strings, objectives, labels)
# through the string-level redactor (UIState.page_cleaned,
# harness.record.redaction.Redactor.free_text), which also knows the asking session.
# Counts, ids and the shape stay exactly what the reader produced; no key name decides
# anything.
# The explanation of a missing Task Planner or visual inspector model that reads images is
# derived from the same availability answer over the catalogue's image-capable models, so
# it never disagrees with the profile pickers.
# GLM never receives an image; the Task Planner counts a plan whose model reads images
# (Kimi Code), not only API connections.
# No provider is contacted: run folders are written by the harness's own writers
# (tests.support.trouble_world), and connections are stand-in routes.

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest

from harness import providers
from harness.providers import accounts, availability
from harness.record import events
from harness.runtime import agent_profiles as ap
from harness.ui import reader
from harness.workflow import resolve
from tests.support import audit_fixture as af
from tests.support import signin
from tests.support import team_world as tw
from tests.support import trouble_world as tr
from tests.support.github_world import get

# --------------------------------------------------------- the run page's data

ZAI = "00112233445566778899aabbccddeeff.PlantedZ9aiKey0123"
KIMI = "sk-kimi-PlantedKimiAuditKey0123456789ab"
OAI = "sk-proj-PlantedAuditOpenAi0123456789abcdefghij"
ANT = "sk-ant-api03-PlantedAuditAnthropic0123456789abcdefgh"
GHPAT = "github_pat_11PLANTEDAUDIT0_PlantedAuditPat0123456789abcdefghijklmnopqrstuvwxyz0123456789ABCDEF"
CODE = "739254"
RUN = "run-page-secrets"


# Writes a failed run whose records echo planted secrets in every free-text field a run
# page shows: the objective, a role's error, a failure's detail, a chain transition's
# cause, and (through a hook-denied command) the signed-in session.
# Returns: the run folder.
def _plant(root: Path, owner_session: str) -> Path:
    log, run_dir = tr.start(root, RUN, objective=f"fix totals https://x.example/cb?api_key={KIMI}&n=1")
    log.record(events.ResolvedRoutes(routes=[
        {"slot": "builder-a", "role": "builder", "model": "glm/glm-5.3", "route": "glm"}]))
    log.record(af.round_start(1))
    log.record(af.role_started(builder_id="builder-a", candidate_id="candidate-a"))
    nested = json.dumps({"error": {"type": "authentication_error", "message": f"invalid x-api-key {ANT}"}})
    log.record(af.role_ended(builder_id="builder-a", candidate_id="candidate-a", outcome="error",
                             detail="litellm.AuthenticationError: " + json.dumps({"line": nested, "n": 1})))
    log.record(events.ChainTransition(
        agent_id="builder-a", profile="builder", role="builder", stage="build", from_index=0,
        from_route="glm", from_model="glm/glm-5.3", to_index=1, to_route="openai",
        to_model="openai/gpt-5.6-terra", outcome="switched",
        cause={"class": "unavailable", "kind": "auth", "code": "1001", "label": "key rejected",
               "detail": f"Z.ai said: bad key {ZAI}; Your code is {CODE}"},
        constraints={"availability": {"ok": True, "applies": True, "reason": "ok"}}))
    log.record(events.RunFailed(
        stage="build", outcome="error",
        detail=f'Traceback (most recent call last):\n  File "x.py", line 3\n    c = Client(api_key="{OAI}")\n'
               f"ValueError: {GHPAT}"))
    log.record(af.outcome("run_failed", rounds_used=0))
    log.record(af.run_end())
    tr.jsonl_append(run_dir, "hooks.jsonl", {
        **af.hook_row("terminal", "deny", "secret", session_id="c1", run_id=RUN),
        "attempted": f"echo X-Haskap-Session: {owner_session}; cookie haskap_session={owner_session} {ZAI}"})
    return run_dir


# Yields (path, value) for every leaf of a nested dict or list, the path written as .key
# and [index] steps.
def _leaves(obj, path=""):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _leaves(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            yield from _leaves(v, f"{path}[{i}]")
    else:
        yield path, obj


# Returns every leaf of `raw` whose value differs in `cleaned`, as path to (before,
# after).
# Errors: AssertionError when a leaf path of `raw` is missing from `cleaned`.
def _changed(raw, cleaned) -> dict[str, tuple]:
    got = dict(_leaves(cleaned))
    out = {}
    for path, value in _leaves(raw):
        assert path in got, f"{path} went missing"
        if got[path] != value:
            out[path] = (value, got[path])
    return out


# Returns every planted secret, with the session `session`.
def _secrets(session: str) -> list[str]:
    return [ZAI, KIMI, OAI, ANT, GHPAT, CODE, session]


# Sends a signed-in GET to the UI server and returns the body as text.
def _get(ui, path: str):
    import urllib.request

    req = urllib.request.Request(ui["base"] + path, headers=signin.headers(ui["session"]))
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode()


# The run page and live view leave out every planted secret, change only strings that
# held one (now marked redacted), and keep the alerts, the timeline and the auth failure
# kind.
def test_the_run_page_data_is_cleaned_of_secrets_and_nothing_else_changes(ui):
    session = ui["session"]
    run_dir = _plant(Path(ui["state"].runs_root), session)
    planted = _secrets(session)
    # The records do carry them: what the reader makes of them, uncleaned, leaks.
    raw_live = json.loads(json.dumps(reader.live_view(run_dir), default=str))
    source, _dir = reader.find_run(ui["state"].roots, RUN)
    raw_view = json.loads(json.dumps(reader.build_view(run_dir, source=source).to_json(), default=str))
    assert sum(s in json.dumps(raw_live) for s in planted) >= 3 and sum(s in json.dumps(raw_view) for s in planted) >= 2

    for path, raw in ((f"/api/run/{RUN}/live", raw_live), (f"/api/run/{RUN}", raw_view)):
        text = _get(ui, path)
        for secret in planted:
            assert secret not in text, (path, secret[:18])
        cleaned = json.loads(text)
        changed = _changed(raw, cleaned)
        # Only strings that held something planted changed; every number, id,
        # key and list length is exactly what the reader produced.
        assert changed, path
        for where, (before, after) in changed.items():
            assert isinstance(before, str) and any(s in before for s in planted), (path, where, before)
            assert "redacted" in after, (path, where, after)
        # The run keeps its own id.
        assert cleaned.get("run_id") == RUN, (path, cleaned.get("run_id"))

    live = json.loads(_get(ui, f"/api/run/{RUN}/live"))
    assert len(live["alerts"]) == len(raw_live["alerts"]) and len(live["timeline"]) == len(raw_live["timeline"])
    # The failure is still named as the kind it was (auth), while the key is nowhere
    # on the page; the exception text stays in the records.
    kinds = [e["failure"]["kind"] for e in live["timeline"] if isinstance(e.get("failure"), dict)]
    assert "auth" in kinds, live["timeline"]


# The run list row keeps its objective without the planted key, and the run's graph
# carries no planted secret.
def test_the_run_list_and_graph_are_cleaned_too(ui):
    session = ui["session"]
    _plant(Path(ui["state"].runs_root), session)
    rows = json.loads(_get(ui, "/api/runs"))["runs"]
    row = next(r for r in rows if r["run_id"] == RUN)
    assert KIMI not in json.dumps(row) and "fix totals" in row["objective"]
    assert all(s not in _get(ui, f"/api/run/{RUN}/graph") for s in _secrets(session))


# The report, troubleshooting, records, live view and run page all carry none of the
# planted secrets.
def test_the_report_and_the_run_page_agree_that_nothing_is_left(ui):
    session = ui["session"]
    _plant(Path(ui["state"].runs_root), session)
    for path in (f"/api/run/{RUN}/report", f"/api/run/{RUN}/troubleshooting", f"/api/run/{RUN}/records",
                 f"/api/run/{RUN}/live", f"/api/run/{RUN}"):
        text = _get(ui, path)
        assert not [s[:18] for s in _secrets(session) if s in text], path


# `harness audit` prints the raw records and says on stderr they are not redacted;
# `--summary` prints clean JSON without that warning.
def test_raw_audit_stays_raw_and_says_so_and_summary_is_clean(tmp_path, monkeypatch, capsys):
    from harness import cli

    runs = tmp_path / "runs"
    _plant(runs, "PlantedOwnerSession0123456789abcdefghijklmnop")
    monkeypatch.setattr(cli, "_config_for", lambda _a: type("C", (), {"runs_root": runs})())
    assert cli.main(["audit", RUN]) == 0
    raw = capsys.readouterr()
    assert KIMI in raw.out, "the evidence is printed as written"
    assert "raw records, not redacted" in raw.err and "--summary" in raw.err
    assert cli.main(["audit", RUN, "--summary"]) == 0
    summary = capsys.readouterr()
    assert KIMI not in summary.out and ANT not in summary.out and OAI not in summary.out
    assert "not redacted" not in summary.err
    json.loads(summary.out)


# --------------------------------------------------- what can read images

CARD_OF = {a.id: a.card for a in providers.registry().values()}


# Builds a route for every declared connection: `connected` ones ready, the rest not
# connected, and those named in `special` replaced by the given route.
def _routes(connected=(), **special) -> dict[str, accounts.Route]:
    out = {}
    for a in providers.registry().values():
        if a.id in special:
            out[a.id] = special[a.id]
        elif a.id in connected:
            out[a.id] = tw.route(a.id)
        else:
            out[a.id] = tw.route(a.id, "not_connected", f"Connect {a.name}.")
    return out


# Returns the (route, model) options available to `profile` under `rts`.
def _can_read(rts, profile="visual-inspector") -> list[tuple[str, str]]:
    return [(o["route"], o["model"]) for o in availability.options(profile, rts=rts) if o["available"]]


# With only the Kimi API connected, its vision models count; the recovery is "available"
# and links to Agent profiles, not to a connection.
def test_a_vision_model_on_kimi_counts_and_the_explanation_never_says_nothing_reads_images():
    rts = _routes(("kimi",))
    assert _can_read(rts) and {r for r, _m in _can_read(rts)} == {"kimi"}
    fix = resolve.vision_recovery(rts)
    assert fix["state"] == "available" and fix["capability"] == "vision"
    # It sends the person to choose the model, not to connect one.
    assert [link["anchor"] for link in fix["links"]] == ["#agent-profiles"]
    assert [r.adapter.id for r in resolve.vision_routes(rts)] == ["kimi"]


# For every subset of connections and both image profiles, the recovery state and vision
# routes agree with the pickers, and no GLM route ever reads images.
def test_the_explanation_agrees_with_the_pickers_for_every_set_of_connections():
    ids = list(providers.registry())
    checked = 0
    for n in range(len(ids) + 1):
        for connected in itertools.combinations(ids, n):
            rts = _routes(connected)
            for profile in ("visual-inspector", "spec"):
                reads = _can_read(rts, profile)
                fix = resolve.vision_recovery(rts, profile=profile)
                assert (fix["state"] == "available") == bool(reads), (connected, profile, fix)
                assert not any(r in ("glm", "glm-coding") for r, _m in reads), "GLM never reads images"
                assert [r.adapter.id for r in resolve.vision_routes(rts, profile)] == sorted(
                    {r for r, _m in reads}, key=list(rts).index)
                checked += 1
    assert checked == 2 * 2 ** len(ids)


# With only GLM connected, the recovery links each provider card that serves an
# image-reading model (Anthropic, OpenAI, Kimi) once and never GLM.
def test_with_nothing_that_reads_images_connected_every_provider_that_could_is_linked_once():
    rts = _routes(("glm", "glm-coding"))
    fix = resolve.vision_recovery(rts)
    assert fix["state"] == "no_credentials" and fix["capability"] == "vision"
    assert {link["anchor"] for link in fix["links"]} == {
        f"#settings/models/{c}" for c in {CARD_OF[i] for i in ("anthropic", "openai", "kimi", "openrouter")}}
    assert len({link["anchor"] for link in fix["links"]}) == len(fix["links"])
    assert not any(link["anchor"].endswith("/glm") for link in fix["links"])
    # What the message tells to connect is every provider that serves such a model.
    assert all(name in fix["message"] for name in ("Anthropic", "OpenAI", "Kimi", "OpenRouter"))


# A Kimi connection turned off, at its balance limit, or with a rejected key is named as
# such in the recovery, linking to its own card.
def test_a_connection_that_is_off_or_at_a_limit_is_said_to_be_so_not_missing():
    off = _routes(("glm-coding",), kimi=tw.route("kimi", "not_permitted", "Turned off in Model providers.",
                                          permitted=False))
    fix = resolve.vision_recovery(off)
    assert fix["state"] == "not_permitted" and providers.registry()["kimi"].name in fix["message"]
    assert [link["anchor"] for link in fix["links"]] == ["#settings/models/kimi"]
    assert not _can_read(off)
    limited = _routes(("glm-coding",), kimi=tw.route("kimi", "limited", "Kimi balance is used up."))
    fix = resolve.vision_recovery(limited)
    assert fix["state"] == "limited" and "balance is used up" in fix["message"]
    rejected = _routes(("glm-coding",), kimi=tw.route("kimi", "rejected", "The Kimi key was rejected."))
    fix = resolve.vision_recovery(rejected)
    assert fix["state"] == "no_credentials" and "Reconnect" in fix["message"]
    assert fix["links"][0]["anchor"] == "#settings/models/kimi"


# A Kimi Code plan alone gives the Task Planner and the visual inspector the same
# image-reading models; a GLM plan, which records no image input, gives none.
def test_the_task_planner_counts_a_plan_whose_model_reads_images_and_never_glm():
    plan_only = _routes(("kimi-code",))
    assert _can_read(plan_only, "visual-inspector") == _can_read(plan_only, "spec") != []
    assert resolve.vision_recovery(plan_only, profile="spec")["state"] == "available"
    glm_plan = _routes(("glm-coding",))
    assert not _can_read(glm_plan, "spec")
    fix = resolve.vision_recovery(glm_plan, profile="spec")
    assert fix["state"] == "no_credentials" and fix["links"], "something connectable would read"
    api = _routes(("kimi",))
    assert _can_read(api, "spec") and resolve.vision_recovery(api, "spec")["state"] == "available"


# The note for a GLM model that cannot read images names every provider card that can,
# including Kimi, never GLM.
def test_the_note_for_a_model_that_cannot_read_images_names_who_can_and_never_offers_glm():
    note = resolve.no_vision_note("glm/glm-5.3")
    assert all(name in note for name in resolve.vision_cards()) and "Kimi" in note
    cards = {c["id"]: c["name"] for c in providers.cards()}
    assert cards["glm"] not in resolve.vision_cards()
    assert {cards[c] for c in ("anthropic", "openai", "kimi")} <= set(resolve.vision_cards())
    assert not any(c.startswith(("glm/", "glm-coding/")) for c in
                   {m for r, m in _can_read(_routes(tuple(providers.registry())))})


# With only Kimi connected, setup blocks on the unchosen visual inspector without a
# recovery; after Kimi is turned off, the one recovery says not permitted and links to
# Kimi's card.
def test_the_setup_page_does_not_claim_nothing_reads_images_when_only_kimi_is_connected(ui, monkeypatch):
    saved = tw.routes(monkeypatch)
    tw.save_team(saved)
    for pid in ("visual-inspector", "browser-acceptance"):
        ap.clear(pid)
    rts = tw.routes(monkeypatch, connected=("kimi",))
    out = get(ui, "/api/setup?stack=prepare,implement,browser-validation,browser-screenshots,independent-review")
    [miss] = [m for m in out["team"]["missing"] if m["profile"] == "visual-inspector"]
    assert miss["blocks_start"] and "recovery" not in miss and out["vision_recovery"] is None
    pickers = get(ui, "/api/agent-profiles/visual-inspector/options")["options"]
    assert {o["route"] for o in pickers if o["available"]} == {"kimi"} and rts["kimi"].usable
    # The person saves a Kimi model for the role; then the connection is withdrawn: the
    # one message says the connection is not offered, and links straight to it.
    ap.save("visual-inspector", tw.sel("kimi", "kimi/kimi-k2.6"), [], rts=rts)
    tw.routes(monkeypatch, connected=("glm-coding",), kimi=tw.route("kimi", "not_permitted",
                                                            "Turned off in Model providers.", permitted=False))
    out = get(ui, "/api/setup?stack=prepare,implement,browser-validation,browser-screenshots,independent-review")
    [miss] = [m for m in out["team"]["missing"] if m["profile"] == "visual-inspector"]
    assert miss["recovery"]["state"] == "not_permitted"
    assert miss["recovery"]["links"][0]["anchor"] == "#settings/models/kimi"
    assert out["vision_recovery"] == miss["recovery"]


# No image-reading profile is offered a GLM model: GLM Coding models are refused for
# capability, and the unsupported GLM API's models as unsupported.
def test_vision_tests_still_hold_glm_receives_no_image_roles():
    rts = _routes(tuple(providers.registry()))
    for profile in ("visual-inspector", "browser-acceptance", "spec"):
        models = {m for _r, m in _can_read(rts, profile)}
        assert models and not any(m.startswith(("glm/", "glm-coding/")) for m in models), profile
        for ref in (m for m in availability.route_models("glm-coding")):
            a = availability.of({"route": "glm-coding", "model": ref}, ap.BY_ID[profile].needs,
                                profile=profile, rts=rts)
            assert not a["available"] and a["kind"] == "capability"
        # The GLM API route is not supported, so its models are refused as unsupported.
        for ref in (m for m in availability.route_models("glm")):
            a = availability.of({"route": "glm", "model": ref}, ap.BY_ID[profile].needs,
                                profile=profile, rts=rts)
            assert not a["available"] and a["kind"] == "unsupported"


# An unchosen visual inspector on the team page carries the recovery only when no
# connected model reads images.
@pytest.mark.parametrize("connected", [(), ("kimi-code",), ("anthropic", "glm-coding"), ("chatgpt",)])
def test_a_missing_item_on_the_team_page_carries_the_recovery_only_when_nothing_reads_images(
        ui, monkeypatch, connected):
    saved = tw.routes(monkeypatch)
    tw.save_team(saved)
    ap.clear("visual-inspector")
    tw.routes(monkeypatch, connected=connected)
    out = get(ui, "/api/setup?stack=prepare,implement,browser-validation,browser-screenshots,independent-review")
    [miss] = [m for m in out["team"]["missing"] if m["profile"] == "visual-inspector"]
    reads = bool(_can_read(tw.routes(monkeypatch, connected=connected)))
    assert ("recovery" in miss) is (not reads)
