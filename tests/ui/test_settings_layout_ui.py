# tests/ui/test_settings_layout_ui.py
# Purpose: Checks the Settings layout in a real Chrome, on the stand-ins: each section's cards and
#   rows at a desk's and a phone's width, in light and dark; the pop-ups (Connect, Add machine,
#   a machine's Details, How access works) open as dialogs
#   with their title, close on Escape and on their close button, and give focus back; the
#   chevrons are New agent's, pointing right when closed and down when open, with no filled
#   triangle in the page.
# Used by: pytest (scripts/run_tests.py collects it).
#
# HASKAP_TEST_SHOTS=<folder> keeps a screenshot of each section (settings-layout/).

from __future__ import annotations

import pytest

from harness.runtime import confine
from tests.journeys.test_ui_journey import CAN, CHROME, WHY
from tests.support.shots import shots_folder
from tests.ui.test_settings_ui import _page

SHOTS = shots_folder("settings-layout")

pytestmark = [pytest.mark.browser,
              pytest.mark.skipif(CHROME is None, reason="no headless Chrome here"),
              pytest.mark.skipif(not CAN, reason=f"no sandbox here: {WHY}"),
              pytest.mark.skipif(confine.abi() < 6, reason="no Landlock ABI 6")]

# Each section, and what shows it has drawn.
SECTIONS = [("models", "#key-cap"), ("machines", "#finish-settings"), ("memory", "#memory-forget-all"),
            ("look", "#voice-settings"), ("notifications", "#notif-clear-list"), ("access", "#access-address"),
            ("system", "#system-removal")]


# Keeps screenshots of every section at a desk's and a phone's width, light and dark, when asked.
def _shots(page, tag: str) -> None:
    if not SHOTS.name:
        return
    for width, height in ((1280, 2400), (390, 3000)):
        for scheme in ("light", "dark"):
            page.size(width, height)
            page.call("Emulation.setEmulatedMedia",
                      features=[{"name": "prefers-color-scheme", "value": scheme}])
            page.js("await document.fonts.ready; await new Promise(r => setTimeout(r, 250)); return 1")
            page.shot(SHOTS / f"{tag}-{width}-{scheme}.png")
    page.size(1280, 1000)
    page.call("Emulation.setEmulatedMedia", features=[{"name": "prefers-color-scheme", "value": "light"}])


# Every section draws its cards with no script error, nothing wider than a phone's screen, and
# no filled triangle; the chevrons point right when closed.
@pytest.mark.parametrize("width", [1280, 390])
def test_each_section_draws_its_rows_and_fits(journey, tmp_path, width):
    page = _page(journey, tmp_path)
    try:
        page.size(width, 900)
        for sec, ready in SECTIONS:
            got = page.js(f"""location.hash = '#settings/{sec}';
              await until(() => document.querySelector('{ready}'), 20000);
              await new Promise(r => setTimeout(r, 150));
              const chev = [...document.querySelectorAll('[data-part=settings] .set-fold-toggle')];
              return {{wide: document.documentElement.scrollWidth, cards: document.querySelectorAll('[data-part=settings-body] .set-card').length,
                triangles: [...document.querySelectorAll('[data-part=settings] summary')].filter(s => getComputedStyle(s).listStyleType !== 'none').length,
                closed: chev.filter(t => t.getAttribute('aria-expanded') === 'false').map(t => getComputedStyle(t.querySelector('.ui-chev')).transform),
                text: document.querySelector('[data-part=settings-body]').innerText}}""")
            assert got["wide"] <= width, (sec, got["wide"])
            assert got["cards"] >= 1 and got["triangles"] == 0, (sec, got)
            assert all(t in ("none", "matrix(1, 0, 0, 1, 0, 0)") for t in got["closed"]), (sec, got["closed"])
            assert "undefined" not in got["text"] and "NaN" not in got["text"], (sec, got["text"][:400])
            if width == 1280:
                _shots(page, sec)
        assert not page.errors, page.errors
    finally:
        page.close()


# Opens the pop-up `opener` (a selector) opens and returns what it shows: its title, whether it
# is a modal dialog, the element focused in it, and its text.
def _pop(page, opener: str, part: str) -> dict:
    page.click(opener)
    if SHOTS.name:
        page.js(f"await until(() => document.querySelector('.modal [data-part={part}]'), 15000); await new Promise(r => setTimeout(r, 300)); return 1")
        page.shot(SHOTS / f"pop-{opener.strip('#').replace(' ', '-')}.png")
    return page.js(f"""const s = await until(() => document.querySelector('.modal [data-part={part}]'), 15000);
      await new Promise(r => setTimeout(r, 50));
      return {{title: s.querySelector('h3').innerText, role: s.getAttribute('role'), modal: s.getAttribute('aria-modal'),
              focus: s.contains(document.activeElement), text: s.innerText,
              close: !!s.querySelector('[data-part=pop-close]')}}""")


# Closes the open pop-up with Escape (or its close button) and returns the id focused after.
def _close(page, how: str = "escape") -> str:
    if how == "escape":
        page.press("Escape")
    else:
        page.js("document.querySelector('.modal [data-part=pop-close]').click(); return 1")
    return page.js("await until(() => !document.querySelector('.modal')); return document.activeElement.id")


# The Settings menu is a column beside the page while there is room for both, and from 760px
# down one row (wrapping only when it must) above the page, which then has the whole width:
# never a column of short rows squeezed beside it.
def test_the_settings_menu_is_a_column_or_a_row_above(journey, tmp_path):
    page = _page(journey, tmp_path)
    got = {}
    try:
        for width in (1280, 800, 760, 700, 390):
            page.size(width, 900)
            got[width] = page.js("""location.hash = '#settings/models';
              await until(() => document.querySelector('[data-part=settings-nav] a') && document.querySelector('#key-cap'), 20000);
              await new Promise(r => setTimeout(r, 150));
              const as = [...document.querySelectorAll('[data-part=settings-nav] a')].map(a => a.getBoundingClientRect());
              const nav = document.querySelector('[data-part=settings-nav]').getBoundingClientRect();
              const body = document.querySelector('[data-part=settings-body]').getBoundingClientRect();
              const page = document.querySelector('.settings').getBoundingClientRect();
              return {rows: new Set(as.map(r => Math.round(r.top))).size, cols: new Set(as.map(r => Math.round(r.left))).size,
                n: as.length, above: nav.bottom <= body.top + 1, body: body.width, page: page.width}""")
    finally:
        page.close()
    for width in (1280, 800):
        g = got[width]
        assert g["cols"] == 1 and g["rows"] == g["n"] and not g["above"], (width, g)
    for width in (760, 700, 390):
        g = got[width]
        assert g["above"] and g["body"] >= g["page"] - 2, (width, g)
        assert g["rows"] < g["n"] / 2 and g["cols"] > 2, (width, g)
    assert got[760]["rows"] == 1, got[760]


# Models: a connected key opens to its models, its Replace key and Disconnect, the chevron
# turning down; Connect opens a guide with what it is, what it costs, the steps and the real
# key field, closes on Escape and on its close button with focus back on Connect; a key saved
# there moves the connection to Connected, open.
def test_models_rows_open_and_connect_pop_ups(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/models'; await until(() => document.getElementById('connect-openrouter'), 20000); return 1")
        row = page.js("""const t = document.querySelector('#route-anthropic .set-fold-toggle'); t.click();
          const body = document.getElementById(t.getAttribute('aria-controls'));
          await new Promise(r => setTimeout(r, 250));
          return {open: t.getAttribute('aria-expanded'), shown: !body.hidden,
            turn: getComputedStyle(t.querySelector('.ui-chev')).transform,
            models: body.querySelectorAll('#models-anthropic li').length,
            actions: [...body.querySelectorAll('.pactions button')].map(b => b.innerText),
            tag: document.querySelector('#route-anthropic [data-part=settings-tag]').innerText,
            sw: document.getElementById('use-anthropic').getAttribute('aria-checked')}""")
        assert row["open"] == "true" and row["shown"] and row["models"] > 0, row
        assert row["turn"].startswith("matrix(0") or row["turn"].startswith("matrix(6"), row["turn"]
        assert "Replace key" in row["actions"] and "Disconnect" in row["actions"], row
        assert row["tag"] == "pay per use" and row["sw"] == "true", row
        if SHOTS.name:
            page.shot(SHOTS / "models-row-open.png")
        pop = _pop(page, "#connect-openrouter", "connect-pop")
        assert pop["title"] == "Connect OpenRouter" and pop["role"] == "dialog" and pop["modal"] == "true", pop
        assert pop["focus"] and pop["close"], pop
        for words in ("Cost", "Per token", "openrouter.ai", "Paste it below"):
            assert words in pop["text"], (words, pop["text"])
        assert page.js("return !!document.querySelector('.modal #key-openrouter')")
        assert _close(page) == "connect-openrouter"
        _pop(page, "#connect-openrouter", "connect-pop")
        assert _close(page, "button") == "connect-openrouter"
        # GLM: the region and which key type to paste, in its pop-up.
        glm = _pop(page, "#connect-glm-coding", "connect-pop")
        assert "Personal Coding Plan key" in glm["text"] and page.js("return !!document.querySelector('.modal #key-region-glm-coding')")
        _close(page)
        # Kimi Code: where the account is, beside Continue with Kimi.
        kimi = _pop(page, "#connect-kimi-code", "connect-pop")
        assert "Continue with Kimi" in kimi["text"] and page.js("return !!document.querySelector('.modal #kimi-region')")
        _close(page)
        # A local server: its address, models and key, with Connect.
        local = _pop(page, "#connect-local", "connect-pop")
        assert page.js("return !!document.querySelector('.modal #local-address') && !!document.querySelector('.modal #local-save')"), local
        _close(page)
        assert not page.errors, page.errors
    finally:
        page.close()


# Machines: Details shows this PC's facts; Add machine is one guide with the two kinds, each
# with its steps, fields and button; Escape closes them, focus back where it was.
def test_machines_details_and_add_machine_pop_ups(journey, tmp_path):
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/machines'; await until(() => document.getElementById('machine-add'), 20000); return 1")
        det = _pop(page, "#machine-details-this-pc", "machine-details")
        assert det["title"] == "This PC" and det["role"] == "dialog" and "CPUs" in det["text"] and "Memory" in det["text"], det
        assert _close(page) == "machine-details-this-pc"
        add = _pop(page, "#machine-add", "machine-add")
        assert add["title"] == "Add a machine" and "A computer I can SSH into" in add["text"] and "A new VM or server" in add["text"], add
        assert "How steps are kept apart there" in add["text"] and "Recommended" in add["text"], add
        assert page.js("return !!document.getElementById('machine-host') && !!document.getElementById('machine-existing-go')")
        new = page.js("""document.getElementById('machine-kind-new').click();
          await until(() => document.getElementById('machine-new-make'));
          return {host: !!document.getElementById('machine-host'), text: document.querySelector('.modal').innerText}""")
        assert not new["host"] and "cloud-init" in new["text"], new
        # Without Incus, on a computer over SSH: its own fields, and container-style rentals said
        # to be unsupported; a new one without Incus makes its own snippet.
        page.js("document.getElementById('machine-iso-bare').click(); return 1")
        newbare = page.js("""await until(() => document.getElementById('machine-newbare-make')); return 1""")
        assert newbare == 1
        bare = page.js("""document.getElementById('machine-kind-ssh').click();
          await until(() => document.getElementById('machine-bare-go'));
          return {host: !!document.getElementById('machine-bare-host'), text: document.querySelector('.modal').innerText}""")
        assert bare["host"] and "bubblewrap sandbox" in bare["text"], bare
        assert "RunPod pods, Vast.ai, Modal" in bare["text"], bare
        assert _close(page) == "machine-add"
        assert not page.errors, page.errors
    finally:
        page.close()


# Access & devices, Open Haskap from another device: How access works opens and closes; Turn on
# starts the gateway (stood in here: no container starts) and the card shows the address with
# Copy; Devices then offers Add a device: a name and what it is, then ONE file (an iPhone's
# profile) with its password and one line on installing it and opening the address; the device
# is listed; Revoke asks first; Change address opens the address field; Turn off turns it off.
def test_access_how_it_works_and_turn_on(journey, tmp_path, monkeypatch):
    from harness.runtime import remote_access

    box = {"container": "absent"}
    def start(origin, port, wait=90.0, extra=()):
        remote_access.write_trust_files()
        from harness.access import device_certs
        (remote_access.gateway_dir() / remote_access.ROOT_FILE).write_bytes(device_certs.ca_pem())
        box["container"] = "running"
        return {"ok": True, "state": "running", "kept": False, "detail": "running"}
    def stop():
        box["container"] = "stopped"
        return {"ok": True, "detail": ""}
    monkeypatch.setattr(remote_access, "start_gateway", start)
    monkeypatch.setattr(remote_access, "stop_gateway", stop)
    monkeypatch.setattr(remote_access, "gateway_state", lambda: box["container"])
    monkeypatch.setattr(remote_access, "reload_gateway", lambda timeout=60.0: {"reloaded": True, "state": "restarted", "detail": ""})
    monkeypatch.setattr(remote_access, "vpns", lambda: [{"name": "Tailscale", "interface": "tailscale0",
                                                         "address": "100.101.102.103"}])
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/access'; await until(() => document.getElementById('access-how'), 20000); return 1")
        how = _pop(page, "#access-how", "access-how")
        assert how["title"] == "How access works" and "code emailed" in how["text"], how
        assert "SSH" not in how["text"], how
        assert _close(page) == "access-how"
        off = page.js("return {turn: document.getElementById('access-turn').disabled, devices: !!document.getElementById('access-certs')}")
        if off["turn"]:
            return
        assert not off["devices"], "no Devices card before the gateway runs"
        on = page.js("""document.getElementById('access-turn').click();
          await until(() => document.getElementById('access-origin-now') && document.getElementById('access-cert-make'), 10000);
          return {origin: document.getElementById('access-origin-now').textContent,
                  card: document.getElementById('access-address').innerText,
                  turn: document.getElementById('access-turn').innerText}""")
        assert on["origin"].startswith("https://") and on["turn"] == "Turn off", on
        # From anywhere, through the VPN this computer is on: one press, then its address.
        far = page.js("""const row = document.getElementById('access-anywhere-row');
          const before = row.innerText;
          document.getElementById('access-anywhere').click();
          await until(() => document.querySelector('[data-part=access-anywhere-address]'), 10000);
          return {before, after: document.getElementById('access-anywhere-row').innerText,
                  address: document.querySelector('[data-part=access-anywhere-address]').textContent}""")
        assert "Through Tailscale" in far["before"] and far["address"] == "https://100.101.102.103:" + on["origin"].rsplit(":", 1)[1], far
        assert "Devices on Tailscale open" in far["after"], far
        made = page.js(r"""document.getElementById('access-cert-make').click();
          const pop = await until(() => document.querySelector('.modal [data-part=access-cert-pop]'), 5000);
          const ready = !document.getElementById('access-cert-go').disabled;
          document.getElementById('access-cert-kind-iphone').click();
          const name = document.getElementById('access-cert-name').value;
          const kinds = [...document.querySelectorAll('#access-cert-kind button')].map(b => b.innerText + ':' + b.getAttribute('aria-pressed'));
          document.getElementById('access-cert-go').click();
          const dl = await until(() => document.getElementById('access-cert-download'), 10000);
          const r = {ready, name, kinds, file: dl.getAttribute('download'), href: dl.href.slice(0, 5),
                     password: document.getElementById('access-cert-password').innerText,
                     how: document.getElementById('access-cert-how').innerText, words: pop.innerText.split(/\s+/).length};
          document.getElementById('access-cert-done').click();
          await until(() => !document.querySelector('.modal') && document.querySelector('[data-part=device-cert]'), 10000);
          r.rows = [...document.querySelectorAll('[data-part=device-cert]')].map(x => x.innerText);
          return r;""")
        assert not made["ready"], "nothing is made before saying what the device is"
        assert made["name"] == "My iPhone" and made["kinds"][0] == "iPhone or iPad:true", made
        assert made["file"] == "haskap-My-iPhone.mobileconfig" and made["href"] == "blob:", made
        assert len(made["password"]) == 20 and made["password"].isalnum(), made
        assert on["origin"] in made["how"] and "Certificate Trust Settings" in made["how"], made
        assert "the file’s password" in made["how"], made
        assert "Away from home: turn on Tailscale on the device and open https://100.101.102.103:" in made["how"], made
        assert made["words"] < 110, made
        assert len(made["rows"]) == 1 and made["rows"][0].startswith("My iPhone"), made
        page.js("document.getElementById('access-change').click(); await until(() => !document.getElementById('access-enable').hidden); return 1")
        assert page.js("return document.getElementById('access-on').innerText") == "Use this address"
        # Revoke asks first, then says it was revoked; the list then shows it no more.
        gone = page.js("""document.querySelector('[data-part=device-cert] .set-link').click();
          const yes = await until(() => document.getElementById('cert-revoke-yes'), 5000);
          const ask = document.querySelector('.modal').innerText;
          yes.click();
          await until(() => document.querySelector('.modal')?.innerText.includes('was revoked'), 10000);
          document.querySelector('.modal .primary').click();
          await until(() => !document.querySelector('.modal') && document.getElementById('access-certs') && !document.querySelector('[data-part=device-cert]'), 10000);
          return {ask, left: document.getElementById('access-certs').innerText};""")
        assert "Revoke the certificate for My iPhone?" in gone["ask"], gone
        assert "No device yet" in gone["left"], gone
        # Windows, Mac and Linux each get their own steps; Linux, whose browsers keep their own
        # lists, also gets the gateway's root certificate as a second file to import as trusted.
        lin = page.js("""document.getElementById('access-cert-make').click();
          await until(() => document.querySelector('.modal [data-part=access-cert-pop]'), 5000);
          const kinds = [...document.querySelectorAll('#access-cert-kind button')].map(b => b.innerText);
          document.getElementById('access-cert-kind-linux').click();
          const name = document.getElementById('access-cert-name').value;
          document.getElementById('access-cert-go').click();
          const root = await until(() => document.getElementById('access-cert-root'), 10000);
          const r = {kinds, name, file: document.getElementById('access-cert-download').getAttribute('download'),
                     root: root.getAttribute('download'), href: root.href.slice(0, 5),
                     how: document.getElementById('access-cert-how').innerText};
          document.getElementById('access-cert-done').click();
          await until(() => !document.querySelector('.modal') && document.querySelector('[data-part=device-cert]'), 10000);
          return r;""")
        assert lin["kinds"] == ["iPhone or iPad", "Android", "Windows", "Mac", "Linux"], lin
        assert lin["name"] == "My Linux computer" and lin["file"] == "haskap-My-Linux-computer.p12", lin
        assert lin["root"] == "haskap-gateway.crt" and lin["href"] == "blob:", lin
        assert "Download these files" in lin["how"] and "under Authorities" in lin["how"], lin
        off = page.js("""document.getElementById('access-turn').click();
          await until(() => !document.getElementById('access-origin-now') && document.getElementById('access-turn')?.innerText === 'Turn on', 10000);
          return document.getElementById('access-address').innerText""")
        assert "Off." in off, off
        assert not page.errors, page.errors
    finally:
        page.close()



# From anywhere with no VPN on this computer: one line on what to install and Download Tailscale,
# a link to Tailscale's own download page (it opens in a new tab), and no Turn on.
def test_from_anywhere_without_a_vpn_offers_tailscale(journey, tmp_path, monkeypatch):
    from harness.runtime import remote_access

    box = {"gw": "absent"}
    def start(origin, port, wait=90.0, extra=()):
        remote_access.write_trust_files()
        remote_access.ensure_server_cert([origin, *extra])
        box["gw"] = "running"
        return {"ok": True, "state": "running", "kept": False, "detail": "running"}
    monkeypatch.setattr(remote_access, "start_gateway", start)
    monkeypatch.setattr(remote_access, "gateway_state", lambda: box["gw"])
    monkeypatch.setattr(remote_access, "vpns", list)
    page = _page(journey, tmp_path)
    try:
        page.js("location.hash = '#settings/access'; await until(() => document.getElementById('access-turn'), 20000); return 1")
        if page.js("return document.getElementById('access-turn').disabled"):
            return
        got = page.js("""document.getElementById('access-turn').click();
          const a = await until(() => document.getElementById('access-anywhere-get'), 10000);
          return {text: document.getElementById('access-anywhere-row').innerText, href: a.href, target: a.target,
                  rel: a.rel, on: !!document.getElementById('access-anywhere')}""")
        assert "free Tailscale app" in got["text"] and "Download Tailscale" in got["text"], got
        assert got["href"] == "https://tailscale.com/download" and got["target"] == "_blank", got
        assert "noopener" in got["rel"] and not got["on"], got
        assert not page.errors, page.errors
    finally:
        page.close()
