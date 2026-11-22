# tests/local_llm/test_local_models_ui.py
# Purpose: Settings, Models, Local model in headless Chrome: before opting in the card says what local models are and cost, and the own server's form is there; "Yes, I want to use local models" shows the way (which says the one in force) and the runtimes, each saying whether it suits this computer (vLLM not, without an NVIDIA card); Install shows Installing · N% with Cancel, one at a time, and Cancel keeps nothing; once installed the runtime is in use and its models are listed with their size, memory and fit, the one too big not downloadable; a download shows its percent and ends ✓ Downloaded and picked; the server says Not running (no Start button anywhere); Remove says what goes with it; "Your own server" shows today's form.
# Used by: pytest (scripts/run_tests.py collects it).
#
# The real server with the owner signed in; the runtimes' and models' downloads are stand-ins
# (tests/local_llm/world.py, local files), held at the percent the test sets until let go, so
# nothing is downloaded and nothing runs.

from __future__ import annotations

import threading
import time

import pytest

from harness.local_llm import catalogue, install
from tests.local_llm.world import world  # noqa: F401
from tests.support import browser, owner_auth_world, signin

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]


@pytest.fixture
def held(world, monkeypatch):  # noqa: F811
    # Each install goes to the percent in held["percent"] and waits until held["go"] is set.
    state = {"percent": 30, "go": threading.Event()}
    real = install._fetch

    def fetch(url, dest, size, sha, progress=None):
        while not state["go"].is_set():
            if progress:
                progress((size * state["percent"] + 99) // 100)
            time.sleep(0.05)
        real(url, dest, size, sha, progress)

    monkeypatch.setattr(install, "_fetch", fetch)
    yield state
    state["go"].set()


def _open(page, world_auth, session):
    signin.open_signed_in(page, world_auth.base, "/#settings/models", session=session)
    page.js("await until(() => document.getElementById('connect-local'), 30000);"
            " document.getElementById('connect-local').click();"
            " await until(() => document.getElementById('local-models-yes') || document.getElementById('local-way'), 30000); return 1",
            timeout=60)


def _wait(page, js: str, ms: int = 15000):
    page.js(f"await until(() => {js}, {ms}); return 1", timeout=ms / 1000 + 10)


def _rows(page, which: str) -> dict:
    return page.js(f"""const out = {{}};
      for (const li of document.querySelectorAll('[data-part={which}]')) {{
        const r = li.querySelector('input[type=radio]');
        out[li.dataset.runtime || li.dataset.model] = {{state: li.dataset.state, chosen: li.dataset.chosen === 'true',
          radioDisabled: r.disabled, tag: (li.querySelector('.set-tag') || {{}}).textContent || '',
          fit: (li.querySelector('.lm-fit') || {{}}).textContent || '',
          buttons: [...li.querySelectorAll('.lm-act button')].map(b => ({{t: b.textContent, off: b.disabled}}))}};
      }}
      return out;""")


def test_opt_in_install_download_pick_and_remove(auth, held, tmp_path):
    auth.enroll()
    session = auth.sign_in()
    page = browser.Page(tmp_path / "profile", width=1440, height=1300)
    try:
        _open(page, auth, session)
        about = page.js("return document.getElementById('local-models-about').innerText")
        assert "nothing is billed" in about and "disk space" in about and "slower" in about
        # Today's form is there before opting in.
        assert page.js("return !!document.querySelector('.modal #local-address')")
        page.click("#local-models-yes")
        _wait(page, "document.getElementById('local-runtimes')")
        assert "In force: Haskap runs it for you." in page.js("return document.getElementById('local-way-now').innerText")
        assert page.js("return document.getElementById('local-way-haskap').getAttribute('aria-pressed')") == "true"
        assert page.js("return document.querySelector('.modal #localform-local').hidden")
        rows = _rows(page, "local-runtime")
        assert rows["vllm"]["fit"].startswith("Not suitable here") and rows["vllm"]["buttons"][0]["off"]
        assert rows["llama_cpp"]["fit"].startswith("Suits this computer") and rows["llama_cpp"]["radioDisabled"]
        # Install: its percent, Cancel; the others wait; Cancel keeps nothing.
        page.click("#lm-install-llama_cpp")
        _wait(page, "/Installing · 30%/.test(document.querySelector('[data-runtime=llama_cpp] .set-tag').textContent)")
        rows = _rows(page, "local-runtime")
        assert rows["llama_cpp"]["buttons"] == [{"t": "Cancel", "off": False}]
        assert rows["ollama"]["buttons"][0]["off"]
        page.click("#lm-cancel-llama_cpp")
        _wait(page, "document.querySelector('[data-runtime=llama_cpp]').dataset.state === 'not_installed'")
        assert not catalogue.runtime_installed(catalogue.runtime("llama_cpp"))
        # Install again and let it finish: in use, and its models listed.
        held["go"].set()
        page.click("#lm-install-llama_cpp")
        _wait(page, "document.querySelector('[data-runtime=llama_cpp]').dataset.chosen === 'true'"
                    " && document.getElementById('local-models-list')")
        models = _rows(page, "local-model")
        assert models["small"]["fit"].startswith("Fits this computer") and models["small"]["radioDisabled"]
        assert models["huge"]["fit"].startswith("Too big") and models["huge"]["buttons"][0]["off"]
        assert "Not running" in page.js("return document.getElementById('local-server').innerText")
        page.click("#lm-download-small")
        _wait(page, "document.querySelector('[data-model=small]').dataset.chosen === 'true'")
        models = _rows(page, "local-model")
        assert models["small"]["tag"] == "✓ Downloaded" and not models["small"]["radioDisabled"]
        # No Start button anywhere on the card.
        assert not page.js("return [...document.querySelectorAll('.modal button')].some(b => /^(Start|Run)\\b/.test(b.textContent))")
        # Remove says what goes with it.
        page.click("#lm-remove-llama_cpp")
        _wait(page, "document.getElementById('lm-goes-with')")
        assert "Small model" in page.js("return document.getElementById('lm-goes-with').innerText")
        page.click("#lm-remove-yes")
        _wait(page, "document.querySelector('[data-runtime=llama_cpp]').dataset.state === 'not_installed'")
        # Your own server: today's form.
        page.click("#local-way-own")
        _wait(page, "!document.querySelector('.modal #localform-local').hidden")
        assert "In force: your own server." in page.js("return document.getElementById('local-way-now').innerText")
        assert not page.errors, page.errors
    finally:
        held["go"].set()
        page.close()
