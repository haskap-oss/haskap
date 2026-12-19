# tests/entries/test_gated_hub.py
# Purpose: Checks an optional data set of a gated Hugging Face repository (manifest HubFile,
#   OptionalData.account: godogen's Stable Audio 3 small-sfx), without a network: its files are
#   pinned by what the Hub shows anyone (path, size, git object id); fetched only with the
#   person's own account's token, each LFS file's sha256 read from the Hub's API with it and
#   checked against its pinned pointer's git object, then the file against that sha256, a plain
#   file against its pinned git blob; the token sent to huggingface.co only (never along a
#   redirect); a mismatch, a refused listing or an account not connected refused with nothing
#   laid out; the sha256s found recorded with the set; a run leaves the set, saying so, while
#   the account is not connected. And godogen's own set is pinned that way.
# Used by: pytest (scripts/run_tests.py collects it).

from __future__ import annotations

import hashlib
import io
import json
from types import SimpleNamespace

import pytest

from harness.entries import install, manifest, registry

REPO, COMMIT = "org/gated", "0" * 39 + "1"
WEIGHTS = b"weights" * 100
CONFIG = b'{"a": 1}\n'


def _blob(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def _pointer(sha: str, size: int) -> bytes:
    return f"version https://git-lfs.github.com/spec/v1\noid sha256:{sha}\nsize {size}\n".encode()


WEIGHTS_SHA = hashlib.sha256(WEIGHTS).hexdigest()


def _set(weights_oid: str | None = None):
    base = f"https://huggingface.co/{REPO}/resolve/{COMMIT}"
    return manifest.OptionalData.model_validate({
        "why": "Gated weights, a test's.", "first_use": True, "account": "huggingface",
        "hub": f"{REPO}@{COMMIT}", "terms": "a community licence",
        "files": [
            {"url": f"{base}/model.safetensors", "to": "model.safetensors", "size": len(WEIGHTS),
             "oid": weights_oid or _blob(_pointer(WEIGHTS_SHA, len(WEIGHTS))), "lfs": True},
            {"url": f"{base}/config.json", "to": "config.json", "size": len(CONFIG),
             "oid": _blob(CONFIG)}]})


@pytest.fixture
def hub(tmp_path, monkeypatch):
    seen: list[tuple[str, dict]] = []
    state = {"lfs_sha": WEIGHTS_SHA, "weights": WEIGHTS, "token": "hf_test"}

    class Resp(io.BytesIO):
        def __init__(self, data: bytes):
            super().__init__(data)
            self.headers: dict[str, str] = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None):
        url = req.full_url
        seen.append((url, {**req.headers, **req.unredirected_hdrs}))
        if "/api/models/" in url:
            resp = Resp(json.dumps([
                {"type": "file", "path": "model.safetensors", "size": len(WEIGHTS),
                 "lfs": {"oid": state["lfs_sha"], "size": len(WEIGHTS)}},
                {"type": "file", "path": "config.json", "size": len(CONFIG)}]).encode())
            if state.get("next") and "cursor=" not in url:
                resp.headers["Link"] = f'<{state["next"]}>; rel="next"'
            return resp
        return Resp(state["weights"] if url.endswith("model.safetensors") else CONFIG)

    monkeypatch.setattr(install.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(install, "data_store", lambda: tmp_path / "store")
    monkeypatch.setattr(install, "_account_token", lambda account: state["token"])

    def entry(d=None):
        m = SimpleNamespace(name="Pack", install=SimpleNamespace(optional_data={"sfx": d or _set()}))
        return SimpleNamespace(id="pack", manifest=m)

    return SimpleNamespace(seen=seen, state=state, entry=entry)


def test_it_is_fetched_with_the_token_and_checked_against_its_pins(hub):
    e = hub.entry()
    where = install.fetch_optional(e, "sfx")
    assert (where / "model.safetensors").read_bytes() == WEIGHTS
    assert install.optional_ready(e, "sfx") == where
    record = json.loads((where / install.GATED_RECORD).read_text(encoding="utf-8"))
    assert record["sha256"] == {"model.safetensors": WEIGHTS_SHA,
                                "config.json": hashlib.sha256(CONFIG).hexdigest()}
    # The token on every request to huggingface.co, and only as an unredirected header.
    assert all(h.get("Authorization") == "Bearer hf_test" for _u, h in hub.seen)
    assert all(u.startswith("https://huggingface.co/") for u, _h in hub.seen)
    assert hub.seen[0][0] == (f"https://huggingface.co/api/models/{REPO}/tree/{COMMIT}"
                              "?recursive=true")


# The listing's next page is followed with the token only on huggingface.co itself.
@pytest.mark.parametrize("next_url", [
    f"https://huggingface.co/api/models/{REPO}/tree/{COMMIT}?recursive=true&cursor=x",
    "https://elsewhere.example/api/models/x?cursor=x",
    "http://huggingface.co/api/models/x?cursor=x",
    "https://huggingface.co.elsewhere.example/x?cursor=x"])
def test_a_listings_next_page_elsewhere_is_not_sent_the_token(hub, next_url):
    hub.state["next"] = next_url
    e = hub.entry()
    if next_url.startswith("https://huggingface.co/"):
        install.fetch_optional(e, "sfx")
        assert hub.seen[1][0] == next_url
    else:
        with pytest.raises(install.InstallError, match="not on huggingface.co"):
            install.fetch_optional(e, "sfx")
    assert all(u.startswith("https://huggingface.co/") for u, _h in hub.seen), hub.seen


@pytest.mark.parametrize("change", ["sha", "file", "pin"])
def test_a_file_that_is_not_the_pinned_one_is_refused(hub, change):
    d = _set()
    if change == "sha":
        # The Hub names another sha256 than the one the pinned pointer holds.
        hub.state["lfs_sha"] = "f" * 64
    elif change == "file":
        # The file downloaded is not the one its sha256 names.
        hub.state["weights"] = WEIGHTS[:-1] + b"X"
    else:
        d = _set(weights_oid="a" * 40)
    e = hub.entry(d)
    with pytest.raises(install.InstallError, match="not the pinned file|not the file whose"):
        install.fetch_optional(e, "sfx")
    assert install.optional_ready(e, "sfx") is None


def test_without_the_account_it_is_refused_and_a_run_leaves_it(hub, tmp_path, monkeypatch):
    hub.state["token"] = ""
    e = hub.entry()
    with pytest.raises(install.InstallError, match="not connected"):
        install.fetch_optional(e, "sfx")
    from harness import paths
    from harness.entries import run

    monkeypatch.setattr(paths, "state_dir", lambda: tmp_path / "state")
    events: list[dict] = []
    e.manifest.compute = SimpleNamespace(gpu="optional")
    e.manifest.sandbox = SimpleNamespace(needs=())
    run._pack_first_use(e, SimpleNamespace(run_dir=tmp_path / "run"), events.append)
    assert events[0]["fetched"] is False
    assert "huggingface account, which can be connected in Pack's Setup" in events[0]["reason"]
    assert not (tmp_path / "run").exists()


def test_the_manifest_checks_a_gated_set():
    good = _set().model_dump()
    with pytest.raises(ValueError):
        manifest.OptionalData.model_validate({**good, "account": ""})
    other = {**good["files"][0], "url": "https://huggingface.co/x/y/resolve/" + COMMIT + "/m"}
    with pytest.raises(ValueError):
        manifest.OptionalData.model_validate({**good, "files": [other]})
    with pytest.raises(ValueError):
        manifest.HubFile.model_validate({**good["files"][0], "oid": "nope"})


# godogen's Stable Audio 3 small-sfx: its 17 files at the repository's commit, its 5 LFS files
# among them, fetched with the person's Hugging Face account, under its community licence.
def test_godogens_stable_audio_set_is_pinned_by_the_hubs_git_objects():
    d = registry.load_one("godogen").manifest.install.optional_data["stable-audio-3-small-sfx"]
    assert d.account == "huggingface" and d.first_use and not d.gpu
    assert d.hub == "stabilityai/stable-audio-3-small-sfx@05ca3857881c94a2b84026b1111c537d78f5f9f0"
    assert len(d.files) == 17 and sum(f.lfs for f in d.files) == 5
    assert {f.to for f in d.files} >= {"model.safetensors", "t5gemma-b-b-ul2/model.safetensors"}
    assert "Stability AI Community License" in d.terms and "Gemma" in d.terms


def test_a_gated_file_past_its_pin_is_refused_at_the_cap_and_removed(hub, tmp_path):
    # The endpoint sends far more than the pinned size: the fetch stops at the pin
    # instead of writing the whole body out, and nothing oversized is left behind.
    hub.state["weights"] = b"x" * (len(WEIGHTS) + 100_000)
    d = _set()
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    with pytest.raises(install.InstallError, match="larger than its pinned"):
        install._stored_gated(d, d.files[0], {"model.safetensors": WEIGHTS_SHA}, tmp)
    assert list(tmp.iterdir()) == []


def test_an_endless_listing_is_refused_at_the_page_cap(hub, monkeypatch):
    monkeypatch.setattr(install, "_GATED_LISTING_MAX_PAGES", 3)
    calls = {"n": 0}

    class Resp(io.BytesIO):
        def __init__(self, data: bytes):
            super().__init__(data)
            self.headers = {"Link": '<https://huggingface.co/api/models/org/gated/tree/'
                                    f'{COMMIT}?recursive=true&cursor=x>; rel="next"'}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def urlopen(req, timeout=None):
        calls["n"] += 1
        return Resp(b"[]")

    monkeypatch.setattr(install.urllib.request, "urlopen", urlopen)
    e = hub.entry()
    with pytest.raises(install.InstallError, match="past 3 pages"):
        install._gated_sha256s(e, _set())
    assert calls["n"] == 3


def test_a_swollen_listing_is_refused_at_the_byte_cap(hub, monkeypatch):
    monkeypatch.setattr(install, "_GATED_LISTING_MAX_BYTES", 64)

    class Resp(io.BytesIO):
        def __init__(self, data: bytes):
            super().__init__(data)
            self.headers: dict[str, str] = {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(install.urllib.request, "urlopen",
                        lambda req, timeout=None: Resp(b"[" + b" " * 200 + b"]"))
    e = hub.entry()
    with pytest.raises(install.InstallError, match="larger than 64 bytes"):
        install._gated_sha256s(e, _set())
