// harness/ui/page/device_certs.js
// Purpose: Settings, Access & devices, Devices: the HTTPS gateway lets in only a device with one
//   of Haskap's device certificates (mutual TLS, harness.access.device_certs). The card lists
//   them (name, made, expires, last seen) with Revoke for each, and Add a device: the owner names
//   the device and says what it is (iPhone or iPad, Android, computer); Haskap makes ONE file for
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

// Add a device, in a pop-up: its name and what it is, then its one file to download, the file's
// password (shown only now) and one line on installing it and opening the address.
function addDevice(d, redraw, certs){
  const s = setPop(T('Add a device'), {part: 'access-cert-pop'});
  const taken = new Set((certs || []).filter(c => c.state !== 'revoked').map(c => c.name));
  let guess = T('My phone'), i = 2;
  while (taken.has(guess)) guess = T('My phone') + ' ' + i++;
  const name = el('input'); name.type = 'text'; name.maxLength = 60; name.autocomplete = 'off'; name.spellcheck = false; name.value = guess;
  let kind = 'iphone';
  const seg = el('div', 'set-seg'); seg.id = 'access-cert-kind'; seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', T('What it is'));
  for (const [k, label] of [['iphone', T('iPhone or iPad')], ['android', T('Android')], ['computer', T('Computer')]]) {
    const b = el('button', null, label); b.type = 'button'; b.id = 'access-cert-kind-' + k; b.setAttribute('aria-pressed', String(k === kind));
    b.onclick = () => { kind = k; for (const x of seg.children) x.setAttribute('aria-pressed', String(x === b)); };
    seg.append(b);
  }
  const msg = setStatus('access-cert-said');
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = s.close;
  const make = el('button', 'primary', T('Make its file')); make.type = 'button'; make.id = 'access-cert-go';
  make.onclick = async () => { make.disabled = true; msg.textContent = '';
    const r = await post('/api/access/device-cert', {name: name.value, kind}).catch(reachError);
    if (!r.ok) { make.disabled = false; msg.textContent = r.error || ''; name.focus(); return; }
    showMadeCert(s, r, redraw, kind, d); };
  name.onkeydown = e => { if (e.key === 'Enter') make.click(); };
  s.body.append(field('access-cert-name', T('Device name'), name), seg, msg);
  s.foot.append(cancel, make);
  name.focus(); name.select();
}

// Shows the made file in pop-up s: Download, its password (shown only here) and one line for
// kind on installing it and opening d's address. Done draws the page again.
function showMadeCert(s, r, redraw, kind, d){
  const bytes = Uint8Array.from(atob(r.file || r.p12), ch => ch.charCodeAt(0));
  const type = /\.mobileconfig$/.test(r.filename) ? 'application/x-apple-aspen-config' : 'application/x-pkcs12';
  const url = URL.createObjectURL(new Blob([bytes], {type}));
  const dl = el('a', 'button primary', T('Download {file}', {file: r.filename})); dl.href = url; dl.download = r.filename; dl.id = 'access-cert-download';
  const pw = el('code', 'set-mono', r.password); pw.id = 'access-cert-password'; pw.style.marginInlineEnd = '10px';
  const address = (d && d.origin) || '';
  const how = {
    iphone: T('On the iPhone or iPad, open the file and install it in Settings with this password. Then turn on “Haskap gateway” in Settings > General > About > Certificate Trust Settings, and open {address}.', {address}),
    android: T('On the Android device, install the file in Settings > Security > Encryption & credentials > Install a certificate > VPN & app user certificate, with this password. Then open {address} in Chrome.', {address}),
    computer: T('On the computer, open the file and import it with this password. Then open {address}.', {address})}[kind] || '';
  const pwRow = el('div', 'set-actions'); pwRow.append(pw, copyBtn(r.password));
  const line = el('p', null, how); line.id = 'access-cert-how';
  const far = ((d && d.gateway) || {}).anywhere ? ((d.gateway.extra) || []) : [];
  if (far.length) line.append(' ' + T('From anywhere: {address}.', {address: far.join(', ')}));
  s.body.replaceChildren(el('div', 'set-actions'), pwRow, line,
    el('p', 'dim', T('Delete the file once it is installed: with its password it opens the sign-in page.')));
  s.body.firstChild.append(dl);
  if (r.wireguard) {
    // From anywhere through Haskap's WireGuard: the device's tunnel, as a QR code for the
    // WireGuard app (shown only now), or as a file.
    const box = el('div', 'access-wg'); box.id = 'access-cert-wireguard';
    box.append(el('p', null, T('From anywhere: scan this in the WireGuard app on the device.')));
    if (r.wireguard.qr) { const img = el('img'); img.src = r.wireguard.qr; img.alt = T('WireGuard QR code'); img.width = 220; img.height = 220; box.append(img); }
    const wurl = URL.createObjectURL(new Blob([r.wireguard.config], {type: 'text/plain'}));
    const wf = el('a', 'link small', T('Download {file}', {file: 'haskap-wg.conf'})); wf.href = wurl; wf.download = 'haskap-wg.conf';
    box.append(el('br'), wf);
    s.body.insertBefore(box, s.body.lastChild);
  }
  s.foot.replaceChildren();
  const done = el('button', null, T('Done')); done.type = 'button'; done.id = 'access-cert-done';
  done.onclick = () => { URL.revokeObjectURL(url); s.close(); redraw(); };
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
