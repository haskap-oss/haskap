# tests/providers/test_local_params_ui.py
# Purpose: Settings → Models → Local model, the per-model advanced generation settings panel
#   (page/local_params.js) through the real page in headless Chrome: every field defaults to Auto,
#   a set value shows in the fold's summary, a field the runtime does not read is greyed with a
#   line saying so (Ollama's Top-k/Min-p/thinking), an own server whose runtime is unnamed shows
#   those with a caveat, and a value out of range is refused with a plain message. Desktop and
#   phone widths, light and dark; HASKAP_TEST_SHOTS names a directory for screenshots.

from __future__ import annotations

import pytest

from harness.providers import local_models
from tests.support import browser, owner_auth_world, signin
from tests.support.shots import shots_folder

auth = owner_auth_world.auth
pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(browser.CHROME is None, reason="no Chrome or Chromium here")]

SHOTS = shots_folder("local-params-ui")
SIZES = {"desktop": (1280, 900), "phone": (390, 844)}
MODEL = "qwen3-coder:30b"


def _theme(page, scheme):
    page.js(f"document.documentElement.setAttribute('data-theme', '{scheme}'); return 1")


def _shot(page, name):
    if not SHOTS.name:
        return
    page.js("document.querySelector('[data-part=local-advanced]')?.scrollIntoView({block: 'start'}); return 1")
    import time
    time.sleep(0.3)
    page.shot(SHOTS / name)


# Opens Settings → Models signed in, opens the connected Local card, then the model's advanced fold.
def _open(page, base, session):
    signin.open_signed_in(page, base, "/#settings/models", session=session)
    page.js("await until(() => document.getElementById('route-local'), 30000);"
            " document.querySelector('#route-local .set-fold-toggle')?.click();"
            " await until(() => document.querySelector('[data-part=local-advanced-model]'), 30000);"
            " document.querySelector('[data-part=local-advanced-model] .set-fold-toggle')?.click();"
            " await until(() => document.querySelector('[data-part=local-advanced-model] .lp-foot'), 30000);"
            " return 1", timeout=60)


def _field(page, fid):
    return page.js(f"""const w = [...document.querySelectorAll('[data-part=local-advanced-model] .lp-field')]
        .find(x => (x.querySelector('label')||{{}}).textContent &&
          x.querySelector('label').htmlFor.startsWith('lp-{fid}-'));
      if (!w) return null;
      const i = w.querySelector('input,select');
      return {{off: w.dataset.off === 'true', disabled: !!(i && i.disabled),
        eff: (w.querySelector('.lp-eff')||{{}}).textContent || ''}};""")


def test_the_advanced_panel_greys_and_validates(auth, tmp_path, monkeypatch):
    auth.enroll()
    session = auth.sign_in()
    # The runtime and its thinking field are flipped per scenario; the in-process server reads them.
    kind = {"v": "llama_cpp", "think": "thinking_budget_tokens"}
    monkeypatch.setattr(local_models, "runtime_kind", lambda: kind["v"])
    monkeypatch.setattr(local_models, "thinking_budget_field", lambda: kind["think"])
    local_models.save("http://127.0.0.1:8099/v1", [MODEL])

    for size, (w, h) in SIZES.items():
        page = browser.Page(tmp_path / ("p-" + size), width=w, height=h)
        try:
            # --- All Auto on llama.cpp: every field editable, nothing greyed.
            kind["v"], kind["think"] = "llama_cpp", "thinking_budget_tokens"
            local_models.save_params(MODEL, {})
            _open(page, auth.base, session)
            assert MODEL in page.js("return document.querySelector('[data-part=local-advanced-model]').innerText")
            assert "All Auto" in page.js("return document.getElementById('lp-sum-" + MODEL + "').textContent")
            assert _field(page, "top_k")["off"] is False
            for scheme in ("light", "dark"):
                _theme(page, scheme); _shot(page, f"all-auto-{size}-{scheme}")

            # --- Some set on llama.cpp: the summary names them.
            local_models.save_params(MODEL, {"temperature": 0.2, "top_k": 40, "thinking": 600})
            _open(page, auth.base, session)
            summ = page.js("return document.getElementById('lp-sum-" + MODEL + "').textContent")
            assert "Temperature 0.2" in summ and "Thinking 600" in summ
            for scheme in ("light", "dark"):
                _theme(page, scheme); _shot(page, f"some-set-{size}-{scheme}")

            # --- Ollama: Top-k, Min-p and thinking are greyed with a line saying so.
            kind["v"], kind["think"] = "ollama", ""
            local_models.save_params(MODEL, {})
            _open(page, auth.base, session)
            tk = _field(page, "top_k")
            assert tk["off"] and tk["disabled"] and "does not read this field" in tk["eff"]
            assert _field(page, "temperature")["off"] is False
            assert "does not read a thinking control" in page.js(
                "return document.querySelector('[data-part=local-advanced-model] .lp-off[data-off=true] .lp-eff').textContent")
            for scheme in ("light", "dark"):
                _theme(page, scheme); _shot(page, f"ollama-greyed-{size}-{scheme}")

            # --- An own server whose runtime is unnamed: Top-k/Min-p offered with a caveat.
            kind["v"], kind["think"] = "server", ""
            _open(page, auth.base, session)
            assert "Sent only if your server reads it" in _field(page, "top_k")["eff"]

            # --- A value out of range is refused with a plain message.
            kind["v"], kind["think"] = "llama_cpp", "thinking_budget_tokens"
            _open(page, auth.base, session)
            page.js("const i = document.getElementById('lp-temperature-" + MODEL + "');"
                    " i.value = '5'; document.getElementById('lp-save-" + MODEL + "').click(); return 1")
            page.js("await until(() => { const e = document.getElementById('lp-err-" + MODEL + "');"
                    " return e && !e.hidden; }, 10000); return 1", timeout=12)
            err = page.js("return document.getElementById('lp-err-" + MODEL + "').textContent")
            assert "Temperature must be" in err and "between 0 and 2" in err
            for scheme in ("light", "dark"):
                _theme(page, scheme)
                page.js("document.getElementById('lp-err-" + MODEL + "')"
                        ".scrollIntoView({block: 'center'}); return 1")
                import time
                time.sleep(0.2)
                page.shot(SHOTS / f"validation-error-{size}-{scheme}") if SHOTS.name else None

            assert not page.errors, page.errors
        finally:
            page.quit()
