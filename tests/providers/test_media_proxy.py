# tests/providers/test_media_proxy.py
# Purpose: Checks the media-provider connection (M6) end to end through a real proxy against
#   local stand-ins of OpenAI Images, fal.ai, Replicate and ElevenLabs: an entry's media
#   requests carry only its grant token and reach the provider with the real key; each billed
#   request is priced and reserved against the run's limit before it is sent and refused unsent
#   when it does not fit; it is charged at what the provider reports; an asynchronous job's
#   price is held from submission until a poll or result shows it finished; answers point back
#   at the proxy; a connection turned off or disconnected is refused unsent; every request is
#   one proxy.jsonl row with its provider and family. Also the media price table and the
#   in-jail environment helper.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from adapters._shared import media_env
from harness import providers
from harness.providers import accounts, media
from harness.record import prices
from harness.record.budget import Ledger
from harness.runtime import media_proxy
from harness.runtime import proxy as proxy_mod
from harness.runtime.proxy import Proxy
from tests.support import media_standin as ms

SECRETS = {"OPENAI_API_KEY": ms.OPENAI_KEY, "FAL_KEY": ms.FAL_KEY,
           "REPLICATE_API_TOKEN": ms.REPLICATE_KEY, "ELEVENLABS_API_KEY": ms.ELEVENLABS_KEY}
REAL_KEYS = tuple(SECRETS.values())


# A media stand-in with the proxy's upstreams pointed at it; shut down afterwards.
@pytest.fixture
def standin(monkeypatch):
    s = ms.start()
    for prefix, own in ms.PREFIXES.items():
        monkeypatch.setitem(media_proxy.UPSTREAM, prefix, s.base + own)
    monkeypatch.setitem(proxy_mod.UPSTREAM, "openai", s.base + "/oa")
    monkeypatch.setitem(media_proxy.FILE_UPSTREAM, "v3.fal.media", s.base + "/files-fal")
    monkeypatch.setitem(media_proxy.FILE_UPSTREAM, "replicate.delivery", s.base + "/files-rep")
    yield s
    s.shutdown()


# Returns: A ledger whose envelope is ``usd``, with today's media prices pinned for every service.
def _ledger(usd: float = 5.0) -> Ledger:
    return Ledger(run_usd_ceiling=usd, envelope_usd=usd,
                  prices=prices.snapshot_for([], media=["openai", "fal", "replicate",
                                                        "elevenlabs"]))


# Sends one request to the proxy with the header a service's client would use for its key.
# Returns: (status, body bytes, headers).
def _send(base: str, method: str, path: str, header: tuple[str, str], body: dict | None = None,
          raw: bytes | None = None, ctype: str = "application/json"):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(base + path, data=data, method=method)
    req.add_header(*header)
    if data is not None:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.read(), r.headers
    except urllib.error.HTTPError as e:
        return e.code, e.read(), e.headers


# Returns: proxy.jsonl's rows.
def _rows(log):
    return [json.loads(x) for x in log.read_text().splitlines()]


# Checks that no stand-in request carried a grant token and that the entry's side (every
# answer and every log row) never saw a real key.
def _no_leaks(standin, answers: list[bytes], log) -> None:
    for s in standin.seen:
        assert "hx-" not in json.dumps({k: v for k, v in s["headers"].items()}), s["path"]
    text = b"".join(answers).decode("latin-1") + log.read_text()
    for key in REAL_KEYS:
        assert key not in text


# A fal queue job: its price is reserved at submission and held through an unfinished poll;
# the finished result settles it at fal's billable units; the answer's status, result and
# file URLs point at the proxy; the file comes through the proxy with no key; the stand-in
# saw fal's real key and never the grant token.
def test_a_fal_job_is_reserved_at_submission_and_charged_at_the_reported_units(standin, tmp_path):
    log = tmp_path / "proxy.jsonl"
    ledger = _ledger()
    with Proxy(SECRETS, log_path=log, run_id="run-m", ledger=ledger) as p:
        token, _ = p.state.mint(role="entry", adapter="fal", entry_id="studio", ttl=60,
                                call_id="c1")
        key = ("Authorization", f"Key {token}")
        status, out, _ = _send(p.base_url, "POST", "/fal/queue/fal-ai/flux/dev", key,
                               {"prompt": "a cat", "image_size": "landscape_16_9",
                                "num_images": 2})
        assert status == 200, out
        sub = json.loads(out)
        # 2 images of 1024x576, each rounded up to 1 megapixel, at $0.025.
        assert ledger.reserved() == pytest.approx(0.05)
        assert sub["status_url"].startswith(p.base_url + "/fal/queue/fal-ai/flux/requests/")
        assert sub["response_url"].startswith(p.base_url + "/fal/queue/")
        poll = sub["status_url"][len(p.base_url):]
        s1, o1, _ = _send(p.base_url, "GET", poll, key)
        assert s1 == 200 and json.loads(o1)["status"] == "IN_PROGRESS"
        assert ledger.reserved() == pytest.approx(0.05), "settled before the job finished"
        s2, o2, _ = _send(p.base_url, "GET", poll, key)
        assert s2 == 200 and json.loads(o2)["status"] == "COMPLETED"
        s3, o3, _ = _send(p.base_url, "GET", sub["response_url"][len(p.base_url):], key)
        assert s3 == 200
        url = json.loads(o3)["images"][0]["url"]
        assert url.startswith(p.base_url + "/fal/files/v3.fal.media/files/")
        s4, o4, _ = _send(p.base_url, "GET", url[len(p.base_url):], key)
        assert s4 == 200 and o4 == ms.FILE_BYTES
    # fal reported 2 billable units at $0.025.
    assert ledger.reserved() == 0
    assert ledger.outstanding["c1"] == pytest.approx(0.05)
    rows = _rows(log)
    assert [r["status"] for r in rows] == [200, 200, 200, 200, 200]
    assert {r["provider"] for r in rows} == {"fal"} and {r["family"] for r in rows} == {"fal"}
    assert rows[0]["reserved_usd"] == pytest.approx(0.05) and rows[0]["calculated_usd"] is None
    settled = [r for r in rows if r["calculated_usd"] is not None]
    assert len(settled) == 1 and settled[0]["calculated_usd"] == pytest.approx(0.05)
    assert settled[0]["request_id"] == rows[0]["request_id"]
    assert settled[0]["usage"] == {"megapixels": 2.0}
    assert settled[0]["model"] == "fal/fal-ai/flux/dev"
    sent = standin.to("/falq/")
    assert all(s["headers"]["authorization"] == f"Key {ms.FAL_KEY}" for s in sent)
    files = standin.to("/files-fal/")
    assert len(files) == 1 and "authorization" not in files[0]["headers"]
    _no_leaks(standin, [out, o1, o2, o3, o4], log)


# Over the run's limit: a 720p Wan video is reserved at its worst case ($0.08 a second for
# 5 s, $0.40), more than a $0.30 allowance; refused before anything is sent, and the ledger
# records the refusal. A model with no price is refused unsent too.
def test_a_media_request_over_the_limit_or_unpriced_is_refused_unsent(standin, tmp_path,
                                                                     monkeypatch):
    monkeypatch.setattr(media_proxy, "WAIT_SECONDS", 0.0)
    log = tmp_path / "proxy.jsonl"
    ledger = _ledger(0.30)
    with Proxy(SECRETS, log_path=log, ledger=ledger) as p:
        token, _ = p.state.mint(role="entry", adapter="fal", entry_id="studio", ttl=60,
                                call_id="c1")
        key = ("Authorization", f"Key {token}")
        status, out, _ = _send(p.base_url, "POST", "/fal/queue/fal-ai/wan/v2.2-a14b/text-to-video",
                               key, {"prompt": "waves", "resolution": "720p", "duration": 5})
        assert status == 400 and b"allowance" in out, out
        # Without a resolution it is reserved at the highest tier for its default length.
        status2, out2, _ = _send(p.base_url, "POST",
                                 "/fal/queue/fal-ai/wan/v2.2-a14b/text-to-video", key,
                                 {"prompt": "waves"})
        assert status2 == 400 and b"$0.41" in out2, out2
        status3, out3, _ = _send(p.base_url, "POST", "/fal/queue/fal-ai/unknown/model", key,
                                 {"prompt": "x"})
        assert status3 == 400 and b"no price is known for fal/fal-ai/unknown/model" in out3
    assert standin.seen == []
    assert ledger.refusals and ledger.reserved() == 0
    rows = _rows(log)
    assert [r["status"] for r in rows] == [400, 400, 400]
    assert all(r["provider"] == "fal" for r in rows)


# A Replicate prediction for two FLUX dev images: $0.05 reserved at submission, held while it
# is processing, charged at the outputs it reports when it succeeds; a failed one is charged
# nothing ("Failed runs of public or official models aren't charged"). The poll URL in the
# answer points at the proxy, and output URLs at its download path.
def test_a_replicate_prediction_is_settled_when_a_poll_shows_it_finished(standin, tmp_path):
    log = tmp_path / "proxy.jsonl"
    ledger = _ledger()
    with Proxy(SECRETS, log_path=log, ledger=ledger) as p:
        token, _ = p.state.mint(role="entry", adapter="replicate", entry_id="studio", ttl=60,
                                call_id="c1")
        key = ("Authorization", f"Bearer {token}")
        s, out, _ = _send(p.base_url, "POST",
                          "/replicate/v1/models/black-forest-labs/flux-dev/predictions", key,
                          {"input": {"prompt": "a fox", "num_outputs": 2}})
        assert s == 201, out
        pred = json.loads(out)
        assert pred["urls"]["get"] == f"{p.base_url}/replicate/v1/predictions/{pred['id']}"
        assert pred["urls"]["web"].startswith("https://replicate.com/")
        assert ledger.reserved() == pytest.approx(0.05)
        get = pred["urls"]["get"][len(p.base_url):]
        _, o1, _ = _send(p.base_url, "GET", get, key)
        assert json.loads(o1)["status"] == "processing" and ledger.reserved() == pytest.approx(0.05)
        _, o2, _ = _send(p.base_url, "GET", get, key)
        done = json.loads(o2)
        assert done["status"] == "succeeded" and len(done["output"]) == 2
        assert done["output"][0].startswith(p.base_url + "/replicate/files/replicate.delivery/")
        assert ledger.reserved() == 0 and ledger.outstanding["c1"] == pytest.approx(0.05)
        # Polled again after it settled: answered, not charged twice.
        _send(p.base_url, "GET", get, key)
        assert ledger.outstanding["c1"] == pytest.approx(0.05)

        standin.config["replicate_final"] = "failed"
        s, out, _ = _send(p.base_url, "POST",
                          "/replicate/v1/models/black-forest-labs/flux-1.1-pro/predictions",
                          key, {"input": {"prompt": "a fox"}})
        failed = json.loads(out)["urls"]["get"][len(p.base_url):]
        _send(p.base_url, "GET", failed, key)
        _send(p.base_url, "GET", failed, key)
    assert ledger.reserved() == 0 and ledger.outstanding["c1"] == pytest.approx(0.05)
    rows = _rows(log)
    assert [r["calculated_usd"] for r in rows if r["calculated_usd"] is not None] == \
        [pytest.approx(0.05), 0.0]
    assert {r["family"] for r in rows} == {"replicate"}
    assert all(s["headers"]["authorization"] == f"Bearer {ms.REPLICATE_KEY}"
               for s in standin.to("/rep/"))
    _no_leaks(standin, [out], log)


# A job is the grant's own: another grant cannot poll it, an unknown id is refused unsent,
# and a deployment (billed for idle time) or a webhook (output sent outside Haskap) is refused.
def test_jobs_belong_to_their_grant_and_unboundable_requests_are_refused(standin, tmp_path):
    with Proxy(SECRETS, log_path=tmp_path / "proxy.jsonl", ledger=_ledger()) as p:
        mine, _ = p.state.mint(role="entry", adapter="replicate", entry_id="a", ttl=60)
        other, _ = p.state.mint(role="entry", adapter="replicate", entry_id="b", ttl=60)
        s, out, _ = _send(p.base_url, "POST",
                          "/replicate/v1/models/black-forest-labs/flux-schnell/predictions",
                          ("Authorization", f"Bearer {mine}"), {"input": {"prompt": "x"}})
        assert s == 201
        pid = json.loads(out)["id"]
        n = len(standin.seen)
        s2, _, _ = _send(p.base_url, "GET", f"/replicate/v1/predictions/{pid}",
                         ("Authorization", f"Bearer {other}"))
        s3, _, _ = _send(p.base_url, "GET", "/replicate/v1/predictions/nope",
                         ("Authorization", f"Bearer {mine}"))
        s4, o4, _ = _send(p.base_url, "POST", "/replicate/v1/deployments/me/x/predictions",
                          ("Authorization", f"Bearer {mine}"), {"input": {}})
        s5, o5, _ = _send(p.base_url, "POST",
                          "/replicate/v1/models/black-forest-labs/flux-schnell/predictions",
                          ("Authorization", f"Bearer {mine}"),
                          {"input": {"prompt": "x"}, "webhook": "https://example.com/hook"})
        s6, _, _ = _send(p.base_url, "POST", "/replicate/v1/../v1/predictions",
                         ("Authorization", f"Bearer {mine}"), {"input": {}})
        s7, _, _ = _send(p.base_url, "POST", "/chat/completions",
                         ("Authorization", f"Bearer {mine}"), {"model": "m"})
    assert (s2, s3) == (404, 404)
    assert s4 == 403 and b"idle time" in o4
    assert s5 == 400 and b"webhook" in o5
    assert s6 in (400, 403, 404) and s7 == 403
    assert len(standin.seen) == n


# ElevenLabs text to speech: the entry presents its grant as xi-api-key and gets the audio;
# the stand-in saw the real key; the request is reserved at its characters and charged at
# the characters ElevenLabs reports billing (character-cost), at $0.08 per 1,000.
def test_elevenlabs_speech_is_charged_at_the_reported_characters(standin, tmp_path):
    log = tmp_path / "proxy.jsonl"
    ledger = _ledger()
    standin.config["character_cost"] = 10
    text = "Hello there, world"          # 18 characters
    with Proxy(SECRETS, log_path=log, ledger=ledger) as p:
        token, _ = p.state.mint(role="entry", adapter="elevenlabs", entry_id="v", ttl=60,
                                call_id="c1")
        s, out, h = _send(p.base_url, "POST", "/elevenlabs/v1/text-to-speech/voice1?output_format=mp3_44100_128",
                          ("xi-api-key", token), {"text": text, "model_id": "eleven_v3"})
        assert s == 200 and out == b"ID3 stand-in audio" and h["Content-Type"] == "audio/mpeg"
        s2, _, _ = _send(p.base_url, "GET", "/elevenlabs/v1/voices", ("xi-api-key", token))
        assert s2 == 200
    sent = standin.to("/el/")
    assert sent[0]["path"] == "/el/v1/text-to-speech/voice1?output_format=mp3_44100_128"
    assert all(x["headers"]["xi-api-key"] == ms.ELEVENLABS_KEY for x in sent)
    rows = _rows(log)
    assert rows[0]["reserved_usd"] == pytest.approx(18 * 0.00008)
    assert rows[0]["calculated_usd"] == pytest.approx(10 * 0.00008)
    assert rows[0]["usage"] == {"characters": 10.0} and rows[0]["family"] == "elevenlabs"
    assert rows[1]["calculated_usd"] is None and rows[1]["reserved_usd"] is None
    assert ledger.outstanding["c1"] == pytest.approx(10 * 0.00008)
    _no_leaks(standin, [out], log)


# OpenAI Images on the OpenAI connection: only for a grant allowed image generation
# (refused unsent otherwise); reserved at the published high-quality price of a gpt-image-2
# image scaled to its area, and charged at the usage tokens it reports.
def test_openai_images_need_the_permission_and_are_charged_at_reported_usage(standin, tmp_path):
    log = tmp_path / "proxy.jsonl"
    ledger = _ledger()
    body = {"model": "gpt-image-2", "prompt": "a lighthouse", "size": "2048x1024",
            "quality": "high"}
    with Proxy(SECRETS, log_path=log, ledger=ledger) as p:
        plain, _ = p.state.mint(role="entry", adapter="openai", entry_id="e", ttl=60)
        s, out, _ = _send(p.base_url, "POST", "/images/generations",
                          ("Authorization", f"Bearer {plain}"), body)
        assert s == 403 and b"not allowed" in out
        assert standin.seen == []
        token, _ = p.state.mint(role="entry", adapter="openai", entry_id="e", ttl=60,
                                call_id="c1", hosted_tools=frozenset({"image_generation"}))
        s, out, _ = _send(p.base_url, "POST", "/images/generations",
                          ("Authorization", f"Bearer {token}"), body)
        assert s == 200, out
    rows = _rows(log)
    # 2048x1024 is twice 1024x1024's area: 2 x $0.211, plus the prompt's input bound.
    assert rows[1]["reserved_usd"] == pytest.approx(0.422 + (12 + prices.BOUND_OVERHEAD) * 5e-6)
    # 50 text input tokens at $5/M and 4,000 image output tokens at $30/M.
    assert rows[1]["calculated_usd"] == pytest.approx((50 * 5 + 4000 * 30) / 1e6)
    assert rows[1]["provider"] == "openai" and rows[1]["family"] == "openai"
    assert rows[1]["model"] == "openai/gpt-image-2"
    assert standin.to("/oa/")[0]["headers"]["authorization"] == f"Bearer {ms.OPENAI_KEY}"
    _no_leaks(standin, [out], log)


# A media connection turned off, or disconnected, is refused unsent, like a model's; a
# revoked entry grant is refused before anything is read.
def test_a_media_connection_turned_off_or_disconnected_is_refused_unsent(standin, tmp_path):
    log = tmp_path / "proxy.jsonl"
    with Proxy(SECRETS, log_path=log, ledger=_ledger()) as p:
        fal, fal_id = p.state.mint(role="entry", adapter="fal", entry_id="s", ttl=60)
        el, _ = p.state.mint(role="entry", adapter="elevenlabs", entry_id="s", ttl=60)
        accounts.set_permitted("fal", False)
        try:
            s, out, _ = _send(p.base_url, "POST", "/fal/run/fal-ai/flux/schnell",
                              ("Authorization", f"Key {fal}"), {"prompt": "x"})
        finally:
            accounts.set_permitted("fal", True)
        assert s == 403 and b"fal.ai was turned off" in out
        accounts.mark_disconnected("elevenlabs")
        s2, out2, _ = _send(p.base_url, "POST", "/elevenlabs/v1/text-to-speech/v",
                            ("xi-api-key", el), {"text": "hi"})
        assert s2 == 403 and b"ElevenLabs was disconnected" in out2
        p.state.revoke(grant_id=fal_id)
        s3, out3, _ = _send(p.base_url, "POST", "/fal/run/fal-ai/flux/schnell",
                            ("Authorization", f"Key {fal}"), {"prompt": "x"})
        assert s3 == 403 and b"grant revoked" in out3
    assert standin.seen == []
    rows = _rows(log)
    assert [r["status"] for r in rows] == [403, 403, 403]


# A synchronous fal request with no billable-units header is charged at what the request
# fixed when it named its size, and holds its reservation (usage unknown) when it did not.
def test_a_fal_answer_without_reported_units_falls_back_to_the_request_or_its_reservation(
        standin, tmp_path):
    standin.config["fal_units"] = None
    log = tmp_path / "proxy.jsonl"
    ledger = _ledger()
    with Proxy(SECRETS, log_path=log, ledger=ledger) as p:
        token, _ = p.state.mint(role="entry", adapter="fal", entry_id="s", ttl=60, call_id="c1")
        key = ("Authorization", f"Key {token}")
        _send(p.base_url, "POST", "/fal/run/fal-ai/flux-pro/v1.1", key,
              {"prompt": "x", "image_size": {"width": 2048, "height": 1536}})
        _send(p.base_url, "POST", "/fal/run/fal-ai/kling-video/v2.5-turbo/pro/text-to-video",
              key, {"prompt": "x"})
    rows = _rows(log)
    # 2048x1536 = 3.1 MP, rounded up to 4, at $0.04.
    assert rows[0]["calculated_usd"] == pytest.approx(0.16) and not rows[0]["usage_unknown"]
    assert rows[1]["calculated_usd"] is None and rows[1]["usage_unknown"]
    assert rows[1]["reserved_usd"] == pytest.approx(0.35)
    assert ledger.outstanding["c1"] == pytest.approx(0.16 + 0.35)
    assert ledger.unknown["c1"] == pytest.approx(0.35)


# fal's cancel is passed on for the grant's own job; GET or PUT from a grant that is not a
# media grant is answered 501 as before, unrecorded.
def test_fal_cancel_and_other_methods(standin, tmp_path):
    log = tmp_path / "proxy.jsonl"
    with Proxy(SECRETS, log_path=log, ledger=_ledger()) as p:
        token, _ = p.state.mint(role="entry", adapter="fal", entry_id="s", ttl=60)
        key = ("Authorization", f"Key {token}")
        _, out, _ = _send(p.base_url, "POST", "/fal/queue/fal-ai/flux/schnell", key,
                          {"prompt": "x"})
        cancel = json.loads(out)["cancel_url"][len(p.base_url):]
        s, _, _ = _send(p.base_url, "PUT", cancel, key)
        assert s == 202
        model, _ = p.state.mint(role="builder", adapter="openai")
        s2, _, _ = _send(p.base_url, "GET", "/models", ("Authorization", f"Bearer {model}"))
        assert s2 == 501
    assert [x["method"] for x in standin.to("/falq/")] == ["POST", "PUT"]
    assert len(_rows(log)) == 2


# Path classification: documented paths only; segments are checked; file hosts are the
# service's own.
@pytest.mark.parametrize("adapter,method,path,kind", [
    ("fal", "POST", "/fal/queue/fal-ai/flux/dev", media.SUBMIT),
    ("fal", "GET", "/fal/queue/fal-ai/flux/requests/abc/status", media.POLL),
    ("fal", "GET", "/fal/queue/fal-ai/flux/requests/abc", media.RESULT),
    ("fal", "PUT", "/fal/queue/fal-ai/flux/requests/abc/cancel", media.CANCEL),
    ("fal", "POST", "/fal/run/fal-ai/flux/dev", media.SYNC),
    ("fal", "GET", "/fal/files/v3.fal.media/files/x.png", media.FILE),
    ("replicate", "POST", "/replicate/v1/predictions", media.SUBMIT),
    ("replicate", "GET", "/replicate/v1/predictions/abc", media.POLL),
    ("elevenlabs", "POST", "/elevenlabs/v1/text-to-speech/v/stream", media.SYNC),
    ("elevenlabs", "POST", "/elevenlabs/v1/music", media.SYNC),
    ("openai", "POST", "/images/edits", media.SYNC),
])
def test_documented_paths_are_classified(adapter, method, path, kind):
    assert media.operation(adapter, method, path).kind == kind


@pytest.mark.parametrize("adapter,method,path", [
    ("fal", "GET", "/fal/queue/fal-ai/flux/dev"),
    ("fal", "GET", "/fal/queue/fal-ai/flux/requests/abc/status/stream"),
    ("fal", "GET", "/fal/files/evil.example/x.png"),
    ("fal", "GET", "/fal/files/fal.media.evil.example/x.png"),
    ("fal", "POST", "/fal/queue/../x"),
    ("replicate", "POST", "/replicate/v1/deployments/a/b/predictions"),
    ("replicate", "GET", "/replicate/v1/account"),
    ("elevenlabs", "POST", "/elevenlabs/v1/speech-to-text"),
    ("openai", "POST", "/images/variations"),
    ("openai", "POST", "/chat/completions"),
])
def test_undocumented_paths_are_refused(adapter, method, path):
    with pytest.raises(media.Refusal):
        media.operation(adapter, method, path)


# The media services are declared adapters on their own cards, billed per use, each with
# a capability record; their keys are presented the way each service documents.
def test_media_adapters_are_declared_with_their_auth():
    ids = [a.id for a in providers.media_adapters()]
    assert ids == ["fal", "replicate", "elevenlabs"]
    reg = providers.registry()
    assert reg["fal"].headers("k")["Authorization"] == "Key k"
    assert reg["replicate"].headers("k")["Authorization"] == "Bearer k"
    assert reg["elevenlabs"].headers("k")["xi-api-key"] == "k"
    for a in providers.media_adapters():
        assert a.card_label == "Media" and a.route == providers.API and a.family == a.id
        assert not a.protocols and a.id in {c["id"] for c in providers.cards()}


# The media price table: every entry is complete and sourced; a run pins the services it
# can use (and an unknown one is listed as unpriced); the pinned table reads back the same,
# and a run that uses no media pins exactly what it pinned before.
def test_the_media_price_table_is_complete_and_pinned_with_the_run(tmp_path):
    t = prices.configured_media()
    assert t.version and t.checked and t.prices
    for ref, p in t.prices.items():
        assert ref.split("/", 1)[0] in media.SERVICES, ref
        assert p.source.startswith("config/media_prices.yaml") and "http" in p.source, ref
    snap = prices.snapshot_for(["openai/gpt-5.6-terra"], media=["fal", "replicate/nope/x"])
    assert set(snap.media) == {r for r in t.prices if r.startswith("fal/")}
    assert "replicate/nope/x" in snap.unpriced
    digest = prices.pin(tmp_path, snap)
    back = prices.pinned(tmp_path, digest)
    assert back is not None and back.media == snap.media
    assert prices.media_price_of("fal/fal-ai/flux/dev", back) == snap.media["fal/fal-ai/flux/dev"]
    plain = prices.snapshot_for(["openai/gpt-5.6-terra"])
    assert "media" not in plain.as_dict()


# Quotes: a request that asks for something the table cannot bound is refused.
def test_quotes_refuse_what_cannot_be_bounded():
    t = prices.configured_media().prices
    gen = media.operation("openai", "POST", "/images/generations")
    with pytest.raises(media.Refusal):
        media.quote(gen, {"model": "gpt-image-1.5", "size": "2048x1024"}, t["openai/gpt-image-1.5"])
    with pytest.raises(media.Refusal):
        media.quote(gen, {"model": "gpt-image-2", "quality": "ultra"}, t["openai/gpt-image-2"])
    q = media.quote(gen, {"model": "gpt-image-2", "n": 2, "quality": "auto"},
                    t["openai/gpt-image-2"])
    assert q.reserve_usd > 2 * 0.211
    fal = media.operation("fal", "POST", "/fal/queue/fal-ai/flux/dev")
    with pytest.raises(media.Refusal):
        media.quote(fal, {"image_size": "huge"}, t["fal/fal-ai/flux/dev"])
    with pytest.raises(media.Refusal):
        media.quote(fal, {"num_images": 0}, t["fal/fal-ai/flux/dev"])
    tts = media.operation("elevenlabs", "POST", "/elevenlabs/v1/text-to-speech/v")
    with pytest.raises(media.Refusal):
        media.quote(tts, {"text": ""}, t["elevenlabs/eleven_v3"])


# The in-jail environment: each service's base URL is the proxy's path for it and each key
# variable holds the grant token, never a provider key; an undeclared service is refused.
def test_media_env_points_each_client_at_the_proxy_with_its_grant():
    env = media_env.for_services("http://127.0.0.1:9/", {"fal": "hx-a", "openai": "hx-b",
                                                         "elevenlabs": "hx-c"})
    assert env["FAL_KEY"] == "hx-a" and env["HASKAP_MEDIA_FAL_QUEUE_URL"] == "http://127.0.0.1:9/fal/queue"
    assert env["OPENAI_BASE_URL"] == "http://127.0.0.1:9" and env["OPENAI_API_KEY"] == "hx-b"
    assert env["ELEVENLABS_API_KEY"] == "hx-c"
    assert env["HASKAP_MEDIA_ELEVENLABS_URL"] == "http://127.0.0.1:9/elevenlabs"
    assert all(v.startswith(("hx-", "http://127.0.0.1")) for v in env.values())
    with pytest.raises(ValueError):
        media_env.for_services("http://127.0.0.1:9", {"midjourney": "hx-d"})
