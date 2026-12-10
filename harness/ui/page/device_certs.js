// harness/ui/page/device_certs.js
// Purpose: Settings, Access & devices, Device certificates: the HTTPS gateway lets in only a
//   device with one of Haskap's device certificates (mutual TLS, harness.access.device_certs).
//   The card lists them (name, made, expires, last seen) with Revoke for each, and Make a
//   certificate for a device: the owner names the device, Haskap makes its key and certificate
//   and offers them once as a .p12 file with a one-time password, then how to import it on each
//   kind of device. Making and revoking are for a browser on the execution computer, connected
//   directly (POST /api/access/device-cert, /api/access/device-cert/revoke); the server checks it.
// Used by: drawAccess in index.html (Settings, Access & devices); Turn on opens quickDeviceCert
//   when no device has a certificate yet.

// Returns: the Device certificates card for Access & devices answer d; redraw draws the page again.
function drawDeviceCerts(d, redraw){
  const certs = d.device_certs || [];
  const card = setCard(T('Device certificates'),
    T('A certificate is a small file that proves a device is yours. Only devices with one can open Haskap from outside, and you still sign in.'),
    'access-certs');
  const list = el('div', 'set-list'); list.id = 'access-cert-list'; card.append(list);
  const shown = certs.filter(c => c.state !== 'revoked');
  for (const c of shown) {
    const facts = [T('made {when}', {when: recorded(c.made)})];
    facts.push(c.state === 'expired' ? T('expired {when}', {when: recorded(c.expires)}) : T('expires {when}', {when: recorded(c.expires)}));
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
  const revoked = certs.length - shown.length;
  const lead = shown.length ? '' : T('No device has a certificate yet.');
  const more = revoked ? T('{n} revoked', {n: revoked}) : '';
  if (d.local) {
    const make = el('button', null, shown.length ? T('Make a certificate for a device') : T('Another device…')); make.type = 'button'; make.id = 'access-cert-make';
    make.onclick = () => makeDeviceCert(d, redraw);
    // (The first one, in one press: most people want their phone, with the usual settings.)
    const quick = shown.length ? null : el('button', 'primary', T('Make one for my phone'));
    if (quick) { quick.type = 'button'; quick.id = 'access-cert-quick'; quick.onclick = () => quickDeviceCert(d, redraw, certs); }
    card.append(setRow(null, [lead, more].filter(Boolean).join(' · ') || null, ...(quick ? [quick] : []), make));
  } else {
    const why = platformText(T('Only a browser on the execution computer, connected to it directly, can make or revoke device certificates.'));
    const p = el('p', 'set-d', [lead, more, why].filter(Boolean).join(' · ')); p.id = 'access-cert-local'; card.append(p);
  }
  return card;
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

// Makes a certificate for the person's phone in one press, with the usual settings (named "My
// phone", or "My phone 2" when that name is taken by one of ``certs``; the current encryption),
// and shows it as Make a certificate for a device does once made.
function quickDeviceCert(d, redraw, certs){
  const taken = new Set((certs || []).map(c => c.name));
  const base = T('My phone');
  let name = base, i = 2;
  while (taken.has(name)) name = base + ' ' + i++;
  const s = setPop(T('Make a certificate for a device'), {part: 'access-cert-pop', wide: true});
  const msg = setStatus('access-cert-said'); msg.textContent = T('Making it…'); s.body.append(msg);
  post('/api/access/device-cert', {name, legacy: false}).catch(reachError).then(r => {
    if (!r.ok) { msg.textContent = r.error || T('That did not work.');
      const close = el('button', null, T('Close')); close.type = 'button'; close.onclick = s.close; s.foot.append(close); return; }
    showMadeCert(s, r, redraw, true, d);
    s.body.append(el('p', 'dim', T('If it won’t import on an older iPhone or iPad (before iOS 18), use Another device… and choose the older encryption.')));
  });
}

// Make a certificate for a device, in a pop-up: the device's name (and the older encryption for an
// older iPhone, iPad or Mac), then the .p12 file to download, its one-time password and how to
// import it. why: a line said first (the gateway cannot start without a certificate).
function makeDeviceCert(d, redraw, why){
  const s = setPop(T('Make a certificate for a device'), {part: 'access-cert-pop', wide: true});
  if (why) { const w = el('p', 'set-d', why); w.id = 'access-cert-why'; s.body.append(w); }
  s.body.append(el('p', null, T('Make one certificate for each device that opens Haskap through the gateway: your phone, a tablet, another computer. It lasts {days} days.', {days: d.device_cert_days || 730})));
  const name = el('input'); name.type = 'text'; name.maxLength = 60; name.autocomplete = 'off'; name.spellcheck = false;
  name.placeholder = T('For example, Alex’s phone');
  const old = el('input'); old.type = 'checkbox';
  const oldLab = el('label', 'check'); oldLab.append(old, ' ' + T('For an iPhone or iPad before iOS 18, or a Mac before macOS 15 (older encryption)'));
  old.id = 'access-cert-legacy';
  const msg = setStatus('access-cert-said');
  const cancel = el('button', null, T('Cancel')); cancel.type = 'button'; cancel.onclick = s.close;
  const make = el('button', 'primary', T('Make the certificate')); make.type = 'button'; make.id = 'access-cert-go';
  make.onclick = async () => { make.disabled = true; msg.textContent = '';
    const r = await post('/api/access/device-cert', {name: name.value, legacy: old.checked}).catch(reachError);
    if (!r.ok) { make.disabled = false; msg.textContent = r.error || ''; name.focus(); return; }
    showMadeCert(s, r, redraw, false, d); };
  name.onkeydown = e => { if (e.key === 'Enter') make.click(); };
  s.body.append(field('access-cert-name', T('Device name'), name), oldLab, msg);
  s.foot.append(cancel, make);
  name.focus();
}

// Shows the made certificate in pop-up s: the .p12 file to download, its one-time password (shown
// only here) and how to import it on each kind of device (a phone's only, with phone), then where
// the device goes next: the address to open while the gateway runs (Access & devices answer d),
// else Turn on under Open Haskap from another device. Done draws the page again.
function showMadeCert(s, r, redraw, phone, d){
  const bytes = Uint8Array.from(atob(r.p12), ch => ch.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], {type: 'application/x-pkcs12'}));
  const dl = el('a', 'button primary', T('Download {file}', {file: r.filename})); dl.href = url; dl.download = r.filename; dl.id = 'access-cert-download';
  const pw = el('code', 'set-mono', r.password); pw.id = 'access-cert-password'; pw.style.marginInlineEnd = '10px';
  const steps = [
    [el('div', null, T('Download the file and copy it to the device.')), dl],
    [el('div', null, T('Its password, shown only now:')), pw, copyBtn(r.password)],
    [el('div', null, T('Import it on the device with that password:')), importHelp(phone)],
    [el('div', null, (d && d.enabled && (d.gateway || {}).container === 'running')
      ? T('Open {address} on the device. When the browser asks which certificate to use, choose “{name}”. Then sign in as usual.', {address: d.origin, name: r.cert.name})
      : T('Then press Turn on under Open Haskap from another device, and follow its steps there. When the browser asks which certificate to use, choose “{name}”.', {name: r.cert.name}))],
    [el('div', null, T('Delete the file wherever you copied it. Whoever has the file and its password can reach the sign-in page.'))]];
  s.body.replaceChildren(el('p', null, T('The certificate for {name} is ready. It lasts until {when}.', {name: r.cert.name, when: recorded(r.cert.expires)})),
    setSteps(steps));
  const said = gatewaySaid(r.gateway);
  if (said) s.body.append(el('p', 'dim', said));
  s.foot.replaceChildren();
  const done = el('button', null, T('Done')); done.type = 'button'; done.id = 'access-cert-done';
  done.onclick = () => { URL.revokeObjectURL(url); s.close(); redraw(); };
  s.foot.append(done);
}

// Returns: short import steps for each kind of device, as a list.
// phone: only a phone's (iPhone or iPad, Android), for a certificate made for a phone.
function importHelp(phone){
  const ul = el('ul', 'access-cert-import'); ul.dataset.part = 'access-cert-import';
  for (const [who, how] of [
    [T('iPhone or iPad'), T('Open the file (AirDrop, Mail or Files), then in Settings tap Profile Downloaded, Install, and enter the password. Safari offers it at the address.')],
    [T('Android'), T('Settings > Security > Encryption & credentials > Install a certificate > VPN & app user certificate (names vary), pick the file and enter the password. Chrome then asks which certificate to use.')],
    [T('Mac'), T('Double-click the file, add it to the login keychain and enter the password. Safari and Chrome use it.')],
    [T('Windows'), T('Double-click the file, choose Current User, enter the password and let Windows choose the store. Edge and Chrome use it.')],
    [T('Linux'), T('In Chrome: Settings > Privacy and security > Security > Manage certificates > Your certificates > Import.')],
    [T('Firefox (any system)'), T('Settings > Privacy & Security > Certificates > View Certificates > Your Certificates > Import.')]].slice(0, phone ? 2 : 6)) {
    const li = el('li'); li.append(el('strong', null, who + ': '), how); ul.append(li);
  }
  return ul;
}
