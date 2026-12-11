// harness/ui/page/device_certs.js
// Purpose: Settings, Access & devices, Devices: the HTTPS gateway lets in only a device with one
//   of Haskap's device certificates (mutual TLS, harness.access.device_certs). The card lists
//   them (name, made, expires, last seen) with Revoke for each, and Add a device: the owner names
//   the device and says what it is (iPhone or iPad, Android, Windows, Mac, Linux); Haskap makes ONE file for
//   it, holding its certificate and the gateway's own (a profile for an iPhone or iPad, a .p12
//   file otherwise), offered once with a one-time password and one line on installing it. Making
//   and revoking are for a browser on the execution computer, connected directly (POST
//   /api/access/device-cert {name, kind}, /api/access/device-cert/revoke); the server checks it.
// Used by: drawAccess in index.html (Settings, Access & devices).

// Returns: the Devices card for Access & devices answer d, or null while the gateway is off and
//   no device has a certificate; redraw draws the page again. Add a device shows while the
//   gateway runs (the file then holds the gateway's certificate too).
function drawDeviceCerts(d, redraw){
  const certs = d.device_certs || [];
  const shown = certs.filter(c => c.state !== 'revoked');
  const running = !!d.enabled && (d.gateway || {}).container === 'running';
  if (!running && !shown.length) return null;
  const card = setCard(T('Devices'), null, 'access-certs');
  const list = el('div', 'set-list'); list.id = 'access-cert-list'; card.append(list);
  for (const c of shown) {
    const facts = [c.state === 'expired' ? T('expired {when}', {when: recorded(c.expires)}) : T('expires {when}', {when: recorded(c.expires)})];
    facts.push(c.last_seen ? T('last seen {when}', {when: recorded(c.last_seen)}) : T('not used through the gateway yet'));
    const controls = [];
    if (d.local) {
      const rv = setLink(T('Revoke')); rv.id = 'cert-revoke-' + c.id;
      rv.setAttribute('aria-label', T('Revoke the certificate for {name}', {name: c.name}));
      rv.onclick = () => confirmRevokeCert(c, redraw);
      controls.push(rv);
    }
    const row = setRow(c.name, facts.join(' · '), ...controls);
    row.prepend(setDot(c.state === 'active' ? 'on' : 'warn'));
    row.dataset.cert = c.id; row.dataset.part = 'device-cert';
    list.append(row);
  }
  const lead = shown.length ? '' : T('No device yet.');
  if (d.local && running) {
    const add = el('button', shown.length ? null : 'primary', T('Add a device')); add.type = 'button'; add.id = 'access-cert-make';
    add.onclick = () => addDevice(d, redraw, certs);
    card.append(setRow(null, lead || null, add));
  } else if (!d.local) {
    const p = el('p', 'set-d', platformText(T('Only a browser on the execution computer, connected to it directly, can make or revoke device certificates.')));
    p.id = 'access-cert-local'; card.append(p);
  }
  return card;
}

// Add a device, in a pop-up: what it is first (iPhone or iPad, Android, Windows, Mac, Linux), which
// names it ("My iPhone", "My Mac"…, a number added when taken; the person may change it), then its
// file and how to set it up (showMadeCert).
function addDevice(d, redraw, certs){
  const s = setPop(T('Add a device'), {part: 'access-cert-pop'});
  const taken = new Set((certs || []).filter(c => c.state !== 'revoked').map(c => c.name));
  const free = base => { let n = base, i = 2; while (taken.has(n)) n = base + ' ' + i++; return n; };
  const kinds = [['iphone', T('iPhone or iPad'), T('My iPhone')], ['android', T('Android'), T('My Android')],
    ['windows', T('Windows'), T('My Windows PC')], ['mac', T('Mac'), T('My Mac')], ['linux', T('Linux'), T('My Linux computer')]];
  const name = el('input'); name.type = 'text'; name.maxLength = 60; name.autocomplete = 'off'; name.spellcheck = false;
  let kind = '', typed = false;
  name.oninput = () => { typed = true; };
  const make = el('button', 'primary', T('Make its file')); make.type = 'button'; make.id = 'access-cert-go'; make.disabled = true;
  const seg = el('div', 'set-seg'); seg.id = 'access-cert-kind'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', T('What is it?'));
  for (const [k, label, guess] of kinds) {
    const b = el('button', null, label); b.type = 'button'; b.id = 'access-cert-kind-' + k; b.setAttribute('aria-pressed', 'false');
    b.onclick = () => { kind = k; make.disabled = false; for (const x of seg.children) x.setAttribute('aria-pressed', String(x === b));
      if (!typed) name.value = free(guess); };
    seg.append(b);
  }
  const msg = setStatus('access-cert-said');
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = s.close;
  make.onclick = async () => { make.disabled = true; msg.textContent = '';
    const r = await post('/api/access/device-cert', {name: name.value, kind}).catch(reachError);
    if (!r.ok) { make.disabled = false; msg.textContent = r.error || ''; name.focus(); return; }
    showMadeCert(s, r, redraw, kind, d); };
  name.onkeydown = e => { if (e.key === 'Enter' && !make.disabled) make.click(); };
  const ask = el('p', 'set-t', T('What is it?'));
  s.body.append(ask, seg, field('access-cert-name', T('Its name'), name), msg);
  s.foot.append(cancel, make);
}

// Shows the made device's setup in pop-up s, as numbered steps: download its file and open it on
// the device; the file's password (shown only now); the step that device needs to trust the
// gateway; the address to open at home; and, with From anywhere on, the VPN to turn on and the
// address to open away from home. Done draws the page again.
function showMadeCert(s, r, redraw, kind, d){
  const bytes = Uint8Array.from(atob(r.file || r.p12), ch => ch.charCodeAt(0));
  const type = /\.mobileconfig$/.test(r.filename) ? 'application/x-apple-aspen-config' : 'application/x-pkcs12';
  const url = URL.createObjectURL(new Blob([bytes], {type}));
  const dl = el('a', 'button primary', T('Download {file}', {file: r.filename})); dl.href = url; dl.download = r.filename; dl.id = 'access-cert-download';
  const pw = el('code', 'set-mono', r.password); pw.id = 'access-cert-password'; pw.style.marginInlineEnd = '10px';
  const row = (...xs) => { const a = el('div', 'set-actions'); a.append(...xs); return a; };
  const trust = {
    iphone: T('Then, in Settings > General > About > Certificate Trust Settings, turn on “Haskap gateway”.'),
    android: T('Install it as a “VPN & app user certificate” (Settings > Security > Encryption & credentials > Install a certificate).'),
    windows: T('The Certificate Import Wizard opens: choose Next on each page, keeping “Automatically select the certificate store”, then Finish. When Windows asks whether to install a certificate from “Haskap gateway”, choose Yes. Edge, Chrome and Firefox then use it.'),
    mac: T('Keychain Access opens and adds it. There, double-click “Haskap gateway”, open Trust and set “When using this certificate” to Always Trust. Safari, Chrome and Firefox then use it.'),
    linux: T('Opening the file does nothing on Linux: add both files in the browser. In Chrome: Settings > Privacy and security > Security > Manage certificates; import the .p12 file as your certificate and haskap-gateway.crt as a trusted certificate. In Firefox: Settings > Privacy & Security > View Certificates; import the .p12 file under Your Certificates and haskap-gateway.crt under Authorities, ticking “Trust this CA to identify websites”.')}[kind] || '';
  const home = (d && d.origin) || '';
  // Linux browsers keep their own lists and do not trust a root that arrives inside a .p12, so
  // the gateway's root certificate comes as a second file to import as trusted.
  let root = null;
  if (kind === 'linux' && r.root) {
    root = el('a', 'button', T('Download {file}', {file: 'haskap-gateway.crt'}));
    root.href = URL.createObjectURL(new Blob([r.root], {type: 'application/x-x509-ca-cert'}));
    root.download = 'haskap-gateway.crt'; root.id = 'access-cert-root';
  }
  const steps = [
    root ? [el('div', null, T('Download these files to the device:')), row(dl, root)]
      : [el('div', null, T('Download this file and open it on the device:')), row(dl)],
    [el('div', null, T('When the device asks for the file’s password, enter:')), row(pw, copyBtn(r.password))],
    [el('div', null, trust)],
    [el('div', null, T('At home, open {address} on the device and sign in as usual.', {address: home}))]];
  const how = el('div'); how.id = 'access-cert-how';
  const g = (d && d.gateway) || {}, far = g.anywhere ? (g.extra || []) : [];
  if (far.length) {
    const names = [...new Set((g.vpns || []).map(v => v.name))].join(', ');
    steps.push([el('div', null, T('Away from home: turn on {names} on the device and open {address}.', {names, address: far.join(', ')}))]);
  }
  const list = setSteps(steps);
  how.append(list);
  s.body.replaceChildren(how, el('p', 'dim', T('Delete the file from wherever you copied it once it is installed. With its password, it opens the sign-in page.')));
  s.foot.replaceChildren();
  const done = el('button', null, T('Done')); done.type = 'button'; done.id = 'access-cert-done';
  done.onclick = () => { URL.revokeObjectURL(url); if (root) URL.revokeObjectURL(root.href); s.close(); redraw(); };
  s.foot.append(done);
}

// Asks before revoking certificate c; revokes it on yes and says whether the gateway was restarted.
function confirmRevokeCert(c, redraw){
  const s = sheet(T('Revoke the certificate for {name}?', {name: c.name}), 'mach-dialog');
  s.body.append(el('p', null, T('That device can no longer reach the gateway. To use it again, make a new certificate for it.')));
  const error = el('p', 'mach-error'); error.setAttribute('role', 'status'); s.body.append(error);
  const no = el('button', 'ghost', T('Keep it')); no.type = 'button'; no.onclick = s.close;
  const yes = el('button', 'primary', T('Revoke')); yes.type = 'button'; yes.id = 'cert-revoke-yes';
  yes.onclick = async () => { yes.disabled = true;
    const r = await post('/api/access/device-cert/revoke', {id: c.id}).catch(reachError);
    if (!r.ok) { yes.disabled = false; error.textContent = r.error || ''; return; }
    s.body.replaceChildren(el('p', null, T('The certificate for {name} was revoked. Haskap refuses it from now on.', {name: c.name})),
      el('p', 'dim', gatewaySaid(r.gateway)));
    s.foot.replaceChildren(); const done = el('button', 'primary', T('Done')); done.type = 'button';
    done.onclick = () => { s.close(); redraw(); }; s.foot.append(done); done.focus(); };
  s.foot.append(no, yes);
}

// Returns: what happened to the gateway after a certificate was made or revoked (its "state").
function gatewaySaid(g){
  const state = (g || {}).state;
  if (state === 'restarted') return T('The gateway was restarted and uses the new list.');
  if (state === 'not_running') return T('The gateway is not running. It uses the new list when it starts.');
  if (state === 'no_docker') return T('Docker is not on this computer. If you run the gateway yourself, restart it so it uses the new list.');
  if (state === 'failed') return T('The gateway could not be restarted. Run docker restart haskap-gateway on the execution computer.');
  return '';
}
