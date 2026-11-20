// harness/ui/page/voice_call.js
// Purpose: The voice call of a conversation with Haskap, in the Teams style the owner approved:
//   one call in three layouts (Gallery: a tile per member; Sharing: what a member shows fills the
//   stage and the tiles move to a strip; the Chat panel beside the call, with a People tab), a
//   top bar (title, timer, how many are on the call), a bottom bar (Mute, Captions, Shared,
//   People, Chat, Invite, Leave), the speaker's ring and sound bars, captions that name the
//   speaker, the pill when the person talks over a member, and the actions a member asks the
//   person to approve. Drawn with the page's theme tokens (every theme, light and dark).
//   The stage: Haskap is its only presenter. One thing is shown at a time (the content layer: an
//   item drawn by the chat's own renderers, a reveal.js deck, or the blank board), and Haskap's
//   ink (Excalidraw, a transparent layer over it, page/../stage_frame) is kept with what it was
//   drawn on: each item and each slide its own. Haskap's ink comes as anchors and is laid out
//   here (layoutOp), in its colour with its name; its cue marks fire as the sentence after them
//   starts to play, and a barge-in drops the ones not reached. The person can page, stop, open
//   the item in the chat (the call goes on small in a corner) and draw.
// Used by: inlined into the page by harness.ui.server.page_bytes; page/composer.js starts it from
//   the composer's voice controls (window.HaskapCall.start(conversation id)). Talks to
//   /api/voice/call (harness.voice.call_route) and reads the conversation (/api/agents/c/<id>).
//
// The microphone is recorded with WebAudio, turned into 16 kHz 16-bit pieces here and sent every
// SEND_MS; the server hears when someone talks (Silero VAD) and turns what was said into text on
// this computer. Each member's reply comes as clips, one per sentence, played in order as they
// arrive; the server is told which clip played. Talking over a member stops its clips at once,
// unless muted. Everything said is in the chat (marked spoken, with the voice); Leave ends the
// call and the conversation goes on as chat. Nothing is kept in the browser.
(function () {
  'use strict';
  const RATE = 16000, SEND_MS = 200, POLL_MS = 300;
  const CSS = `
.vcall{position:fixed;inset:0;z-index:70;display:flex;flex-direction:column;background:var(--bg);color:var(--ink);
  padding-left:env(safe-area-inset-left,0px);padding-right:env(safe-area-inset-right,0px);font-size:14px}
.vcall[hidden]{display:none}
.vcall *{box-sizing:border-box}
.vcall button{font:inherit}
.vc-cb,.vc-x,.vc-tabs button,.vc-person button,.vc-share-head button{color:inherit}
.vcall button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.vc-top{display:flex;align-items:center;gap:10px 12px;padding:10px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap;min-width:0}
.vc-rec{width:9px;height:9px;border-radius:50%;background:var(--st-completed);flex:none}
.vc-title{font-weight:600;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:min(60vw,520px)}
.vc-time{color:var(--dim);font-size:13px;font-variant-numeric:tabular-nums}
.vc-sp{flex:1}
.vc-pill2{font-size:12px;color:var(--dim);border:1px solid var(--line);border-radius:var(--r-pill,999px);padding:3px 10px;white-space:nowrap}
.vc-body{flex:1;display:flex;min-height:0;position:relative}
.vc-stage{flex:1;min-width:0;display:flex;flex-direction:column;gap:12px;padding:14px;background:var(--panel);position:relative;overflow:auto}
.vc-grid{flex:1;display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));grid-auto-rows:minmax(130px,1fr);min-height:0}
.vc-tile{position:relative;background:var(--raised);border:2px solid var(--line-soft);border-radius:var(--r-card,14px);display:grid;place-items:center;min-height:120px;overflow:hidden;transition:border-color .2s,box-shadow .2s}
.vc-tile.speaking{border-color:var(--accent);box-shadow:0 0 0 4px var(--accent-ring)}
.vc-av{width:clamp(56px,9vw,92px);aspect-ratio:1;border-radius:50%;display:grid;place-items:center;font-weight:650;font-size:clamp(20px,3vw,32px);
  background:color-mix(in srgb,var(--accent) 16%,var(--raised));color:var(--ink);border:1px solid var(--line)}
.vc-av[data-kind=person]{background:color-mix(in srgb,var(--st-warning) 18%,var(--raised))}
.vc-av .mark{width:62%;height:62%;border-radius:0}
.vc-tile.speaking .vc-av{animation:vcPulse 1.2s ease-out infinite}
@keyframes vcPulse{0%{box-shadow:0 0 0 0 var(--accent-ring)}100%{box-shadow:0 0 0 16px transparent}}
.vc-name{position:absolute;left:10px;bottom:10px;display:flex;align-items:center;gap:7px;max-width:calc(100% - 20px);background:color-mix(in srgb,var(--bg) 82%,transparent);border:1px solid var(--line-soft);padding:3px 9px;border-radius:8px;font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.vc-name .v{color:var(--dim)}
.vc-state{position:absolute;right:10px;top:10px;font-size:11.5px;color:var(--dim);background:color-mix(in srgb,var(--bg) 82%,transparent);border:1px solid var(--line-soft);padding:2px 8px;border-radius:999px}
.vc-bars{display:inline-flex;gap:2px;align-items:center;height:12px;flex:none}
.vc-bars i{width:2.5px;height:12px;background:var(--accent);border-radius:2px;animation:vcBar .8s ease-in-out infinite}
.vc-bars i:nth-child(2){animation-delay:.15s}.vc-bars i:nth-child(3){animation-delay:.3s}
@keyframes vcBar{0%,100%{transform:scaleY(.3)}50%{transform:scaleY(1)}}
.vc-invite-tile{background:transparent;border:2px dashed var(--line);color:var(--dim);cursor:pointer;display:flex;flex-direction:column;gap:6px;justify-content:center;align-items:center;border-radius:var(--r-card,14px);min-height:120px;padding:10px;text-align:center}
.vc-invite-tile small{color:var(--dim)}
.vc-strip{display:flex;gap:10px;overflow-x:auto;flex:none;padding-bottom:2px}
.vc-strip .vc-tile{flex:0 0 150px;height:96px;min-height:0}
.vc-strip .vc-av{width:44px;font-size:16px}
.vc-strip .vc-name{font-size:11.5px;left:6px;bottom:6px}
.vc-strip .vc-state{display:none}
.vc-share{flex:1;min-height:240px;background:var(--raised);border-radius:var(--r-card,14px);border:1px solid var(--line);display:flex;flex-direction:column;overflow:hidden}
.vc-share-head{display:flex;align-items:center;gap:8px 10px;padding:8px 14px;border-bottom:1px solid var(--line-soft);font-size:12.5px;color:var(--dim);flex-wrap:wrap}
.vc-share-head b{color:var(--ink);font-weight:600}
.vc-share-head button{border:1px solid var(--line);background:transparent;border-radius:8px;padding:3px 10px;font-size:12px;cursor:pointer;min-height:28px}
.vc-canvas{flex:1;padding:16px;display:grid;align-content:start;gap:12px;overflow:auto;min-height:0}
.vc-pic{max-width:100%;max-height:60vh;justify-self:center;border-radius:10px;border:1px solid var(--line)}
.vc-cap{align-self:center;max-width:min(820px,100%);background:color-mix(in srgb,var(--bg) 88%,transparent);border:1px solid var(--line-soft);border-radius:12px;padding:8px 14px;font-size:15px;text-align:center;box-shadow:var(--shadow-sm)}
.vc-cap b{color:var(--link);font-weight:600;margin-right:6px}
.vc-cap:empty{display:none}
.vc-pill{position:absolute;top:14px;left:50%;transform:translateX(-50%);z-index:3;background:var(--raised);border:1px solid var(--line);border-radius:999px;padding:6px 14px;font-size:12.5px;display:flex;gap:8px;align-items:center;max-width:calc(100% - 28px);box-shadow:var(--shadow-md)}
.vc-pill span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.vc-pill i{width:8px;height:8px;border-radius:50%;background:var(--st-completed);flex:none}
.vc-pill[hidden]{display:none}
.vc-reqs{display:grid;gap:8px}
.vc-req{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;padding:10px 12px;border:1px solid var(--accent-ring);background:var(--accent-soft);border-radius:12px}
.vc-req p{margin:0;flex:1 1 220px;min-width:0}.vc-req small{display:block;color:var(--dim)}
.vc-panel{flex:0 0 340px;border-left:1px solid var(--line);background:var(--raised);display:flex;flex-direction:column;min-height:0}
.vc-panel[hidden]{display:none}
.vc-ph{display:flex;align-items:center;gap:8px;padding:10px 14px;border-bottom:1px solid var(--line)}
.vc-ph b{flex:1}
.vc-tabs{display:flex;gap:4px}
.vc-tabs button,.vc-x{border:0;background:transparent;padding:4px 10px;border-radius:8px;font-size:12.5px;color:var(--dim);cursor:pointer;min-height:28px}
.vc-tabs button[aria-pressed=true]{background:var(--panel);color:var(--ink)}
.vc-msgs{flex:1;overflow:auto;padding:14px;display:flex;flex-direction:column;gap:12px;font-size:13.5px}
.vc-msg{max-width:100%;overflow-wrap:anywhere}
.vc-msg .who{font-weight:600;font-size:12.5px;display:flex;gap:6px;align-items:baseline;flex-wrap:wrap}
.vc-msg .who span{color:var(--dim);font-weight:400;font-size:11.5px}
.vc-msg.you{align-self:flex-end;max-width:85%;background:var(--bubble-me);border-radius:12px;padding:8px 11px}
.vc-msg .card{margin-top:6px;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:8px 10px;font-size:12.5px;color:var(--dim)}
.vc-sys{color:var(--dim);font-size:12px;text-align:center}
.vc-compose{border-top:1px solid var(--line);padding:10px 12px;display:flex;gap:8px}
.vc-compose input{flex:1;min-width:0;min-height:38px;border:1px solid var(--line);border-radius:12px;background:var(--panel);color:var(--ink);padding:8px 12px;font:inherit}
.vc-people{flex:1;overflow:auto;padding:8px;display:grid;align-content:start;gap:2px}
.vc-person{display:flex;align-items:center;gap:10px;padding:8px;border-radius:10px}
.vc-person .vc-av{width:34px;font-size:13px}
.vc-person .n{flex:1;min-width:0}.vc-person .n div:last-child{font-size:12px;color:var(--dim)}
.vc-person button{border:1px solid var(--line);background:transparent;border-radius:8px;padding:3px 10px;font-size:12px;cursor:pointer;min-height:28px}
.vc-more{margin:8px;border:1px solid var(--line);border-radius:12px;background:var(--panel)}
.vc-more>summary{list-style:none;display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;cursor:pointer;font-size:13px;font-weight:500}
.vc-more>summary::-webkit-details-marker{display:none}
.vc-chev{width:14px;height:14px;flex:none;transition:transform .15s;fill:none;stroke:currentColor;stroke-width:1.5}
.vc-more[open] .vc-chev{transform:rotate(180deg)}
.vc-more .vc-person{padding:6px 12px}
.vc-hint{font-size:12px;color:var(--dim);padding:0 12px 10px}
.vc-ctrl{display:flex;align-items:center;justify-content:center;gap:6px;padding:10px 12px calc(10px + env(safe-area-inset-bottom,0px));background:var(--raised);border-top:1px solid var(--line);flex-wrap:wrap}
.vc-cb{display:flex;flex-direction:column;align-items:center;gap:3px;min-width:62px;min-height:44px;padding:6px 8px;border:0;background:transparent;border-radius:10px;cursor:pointer;font-size:11.5px}
.vc-cb:hover{background:var(--panel)}
.vc-cb svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.vc-cb[aria-pressed=true]{background:var(--accent-soft);color:var(--link)}
.vc-cb.off svg{color:var(--st-failed)}
.vc-cb:disabled{opacity:.5;cursor:default}
.vc-gap{flex:0 0 14px}
.vcall .vc-leave{background:var(--st-failed);color:var(--st-on);border:0;border-radius:10px;padding:10px 18px;font-weight:600;cursor:pointer;min-height:44px}
.vc-wait{flex:1;display:grid;place-items:center;align-content:center;gap:12px;padding:24px;text-align:center;color:var(--dim)}
.vc-wait progress{width:min(320px,80vw)}
.vc-canvas{cursor:zoom-in}.vc-canvas.drawing{cursor:default}.vc-shown{display:grid;gap:12px;min-width:0}
.vc-wrap{position:relative;min-height:100%}
.vc-ink{position:absolute;inset:0;width:100%;height:100%;border:0;background:transparent;pointer-events:none;z-index:2}
.vc-canvas.drawing .vc-ink{pointer-events:auto}
.vc-board{min-height:max(360px,100%);border-radius:10px;background:var(--raised);
  background-image:radial-gradient(color-mix(in srgb,var(--line) 70%,transparent) 1px,transparent 1px);background-size:22px 22px}
.vc-deck{display:block;width:100%;aspect-ratio:16/10;max-height:calc(100vh - 260px);min-height:220px;border:0;border-radius:10px;background:var(--bg)}
.vc-legend{display:inline-flex;gap:10px;align-items:center;font-size:12px;color:var(--dim)}
.vc-legend i{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:4px;vertical-align:middle}
.vc-pages{display:inline-flex;align-items:center;gap:4px;font-size:12px;color:var(--dim)}
.vc-pages button{min-width:28px}
.vc-share-head button[aria-pressed=true]{background:var(--accent-soft);color:var(--link);border-color:var(--accent)}
.vc-present{display:grid;gap:8px}.vc-present .vc-deck{max-height:70vh}
.vc-mini{position:fixed;right:max(16px,env(safe-area-inset-right,0px));top:max(12px,env(safe-area-inset-top,0px));z-index:69;display:flex;align-items:center;gap:10px;
  max-width:calc(100vw - 32px);padding:8px 10px 8px 14px;border-radius:999px;background:var(--raised);color:var(--ink);border:1px solid var(--line);box-shadow:var(--shadow-lg);font-size:13px}
.vc-mini > span:nth-child(2){min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.vc-voice-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px}
.vc-voice-row label{font-weight:500}.vc-voice-row select{min-width:0;max-width:100%;min-height:36px}
.vc-voice-said{flex-basis:100%;font-size:12.5px;color:var(--dim)}.vc-voice-said:empty{display:none}
@media (max-width:900px){.vc-panel{position:absolute;inset:auto 0 0 0;height:58%;flex:none;border-left:0;border-top:1px solid var(--line);z-index:4;box-shadow:var(--shadow-lg)}}
@media (max-width:560px){.vc-grid{grid-template-columns:minmax(0,1fr) minmax(0,1fr);grid-auto-rows:minmax(110px,1fr)}.vc-cb span{display:none}.vc-cb{min-width:42px;padding:6px 4px}.vc-ctrl{gap:4px;flex-wrap:nowrap}.vc-gap{display:none}.vc-top .vc-pill2+.vc-pill2{display:none}.vc-strip .vc-tile{flex-basis:110px}.vc-gap{flex-basis:4px}.vc-leave{padding:10px 14px}.vc-title{max-width:52vw}.vc-stage{padding:10px}}
@media (prefers-reduced-motion:reduce){.vc-bars i,.vc-tile.speaking .vc-av{animation:none}}`;

  const SVG = 'http://www.w3.org/2000/svg';
  const ICONS = {
    mic: ['M9 6a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0Z', 'M5 11a7 7 0 0 0 14 0', 'M12 18v3'],
    micOff: ['M4 4l16 16', 'M9 5a3 3 0 0 1 6 0v5', 'M5 11a7 7 0 0 0 11 5.5', 'M12 18v3'],
    cc: ['M3 7a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z', 'M10 10.5a2 2 0 1 0 0 3', 'M17 10.5a2 2 0 1 0 0 3'],
    share: ['M3 6a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z', 'M8 21h8', 'M12 17v4', 'M12 13V8', 'M9.5 10.5 12 8l2.5 2.5'],
    people: ['M9 11.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z', 'M3 20c0-3.5 3-6 6-6s6 2.5 6 6', 'M16 4.5a3.5 3.5 0 0 1 0 7', 'M18 14c2 .7 3 2.6 3 6'],
    chat: ['M4 5h16v11H9l-5 4Z'],
    invite: ['M9 11.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7Z', 'M3 20c0-3.5 3-6 6-6s6 2.5 6 6', 'M18 8v6', 'M15 11h6'],
  };
  const mk = (tag, cls, text) => { const n = document.createElement(tag); if (cls) n.className = cls; if (text != null) n.textContent = text; return n; };
  function icon(paths, cls) {
    const sv = document.createElementNS(SVG, 'svg'); sv.setAttribute('viewBox', '0 0 24 24'); sv.setAttribute('aria-hidden', 'true');
    if (cls) sv.setAttribute('class', cls);
    for (const d of paths) { const p = document.createElementNS(SVG, 'path'); p.setAttribute('d', d); sv.append(p); }
    return sv;
  }
  const chevron = () => { const sv = icon(['m4 6 4 4 4-4'], 'vc-chev'); sv.setAttribute('viewBox', '0 0 16 16'); return sv; };
  const bars = () => { const b = mk('span', 'vc-bars'); b.setAttribute('aria-hidden', 'true'); b.append(mk('i'), mk('i'), mk('i')); return b; };
  const call = (path, opts) => (typeof api === 'function' ? api(path, opts) : fetch(path, opts).then(r => r.json()));
  const send = body => call('/api/voice/call', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
    .catch(e => { if (e && e.message === 'locked') throw e; return {error: 'Could not reach Haskap. Check it is still running, then try again.'}; });
  const raw = path => (typeof apiRaw === 'function' ? apiRaw(path) : fetch(path));
  function addStyle() { if (document.getElementById('vcall-css')) return; const s = mk('style'); s.id = 'vcall-css'; s.textContent = CSS; document.head.append(s); }
  const STATES = {speaking: 'Speaking', thinking: 'Thinking…', waiting: 'Waiting', listening: 'Listening', muted: 'Muted'};

  // Returns: samples (Float32, mono) as 16-bit little-endian PCM bytes in base64.
  function pcm64(samples) {
    const bytes = new Uint8Array(samples.length * 2), v = new DataView(bytes.buffer);
    for (let i = 0; i < samples.length; i++) { const x = Math.max(-1, Math.min(1, samples[i])); v.setInt16(i * 2, x < 0 ? x * 0x8000 : x * 0x7fff, true); }
    let s = ''; for (let i = 0; i < bytes.length; i += 0x8000) s += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
    return btoa(s);
  }
  // Returns: chunks (Float32 at rate) joined and resampled to RATE.
  function to16k(chunks, rate) {
    if (window.HaskapVoice && window.HaskapVoice._resample) return window.HaskapVoice._resample(chunks, rate);
    let n = 0; chunks.forEach(c => { n += c.length; });
    const all = new Float32Array(n); let o = 0; chunks.forEach(c => { all.set(c, o); o += c.length; });
    if (rate === RATE) return all;
    const ratio = rate / RATE, out = new Float32Array(Math.floor(n / ratio));
    for (let i = 0; i < out.length; i++) { const a = Math.floor(i * ratio), b = Math.max(a + 1, Math.floor((i + 1) * ratio)); let s = 0; for (let j = a; j < b && j < n; j++) s += all[j]; out[i] = s / (b - a); }
    return out;
  }

  let current = null;

  // Returns: the rectangle of anchor at inside wrap (in its own pixels: where the ink frame
  //   draws), or null when what it names is not shown: a plan node (its step in the plan card),
  //   lines or a file of a change (the diff's rows), a region of what is shown, a slide.
  function anchorRect(at, wrap, holder, deckTitle) {
    const box = wrap.getBoundingClientRect();
    const rel = r => ({x: r.left - box.left, y: r.top - box.top, w: r.width, h: r.height});
    const whole = (holder.querySelector('img.vc-pic,.vc-deck,.vc-board') || holder).getBoundingClientRect();
    let m = /^node:(.+)$/.exec(at);
    if (m) {
      const items = [...holder.querySelectorAll('[data-part=plan-steps] li')];
      const hit = /^\d+$/.test(m[1]) ? items[Number(m[1]) - 1] : items.find(li => (li.dataset.entry || '').toLowerCase() === m[1].toLowerCase());
      if (!hit) return null;
      // The step's own line (its entry and what it does), not the lines under it.
      const range = document.createRange(); range.setStart(hit, 0);
      const block = [...hit.childNodes].find(n => n.nodeType === 1 && /^(DIV|P|UL|OL|SECTION|DETAILS)$/.test(n.tagName));
      if (block) range.setEndBefore(block); else range.selectNodeContents(hit);
      const line = range.getBoundingClientRect();
      return rel(line.width ? line : hit.getBoundingClientRect());
    }
    m = /^lines?:(?:(.+):)?(\d+)(?:-(\d+))?$/.exec(at);
    if (m) {
      const files = [...holder.querySelectorAll('[data-part=entry-run-diff-file]')];
      const f = m[1] ? files.find(x => x.dataset.path === m[1]) : files[0];
      if (!f) return null;
      const a = Number(m[2]), b = Number(m[3] || m[2]);
      const rows = [...f.querySelectorAll('[data-part=entry-run-diff-lines] > div')].filter(r => {
        const ns = r.querySelectorAll('.n'), n = Number((ns[1] && ns[1].textContent) || (ns[0] && ns[0].textContent) || 0);
        return n >= a && n <= b; });
      if (!rows.length) return null;
      const r1 = rows[0].getBoundingClientRect(), r2 = rows[rows.length - 1].getBoundingClientRect();
      return rel({left: r1.left, top: r1.top, width: Math.max(r1.width, r2.width), height: r2.bottom - r1.top});
    }
    m = /^file:(.+)$/.exec(at);
    if (m) { const f = [...holder.querySelectorAll('[data-part=entry-run-diff-file]')].find(x => x.dataset.path === m[1]);
      const h = f && f.querySelector('.er-diff-fhead'); return h ? rel(h.getBoundingClientRect()) : null; }
    // A source of the Researcher's Sources card shown (page/sources.js): its row in the list.
    m = /^source:(\d+)$/.exec(at);
    if (m) { const li = holder.querySelector('[data-part=sources-list] li[data-n="' + m[1] + '"]');
      return li ? rel(li.getBoundingClientRect()) : null; }
    const r = rel(whole);
    m = /^region:(.+)$/.exec(at);
    if (m) {
      const third = {x: r.w / 3, y: r.h / 3};
      const col = /left/.test(m[1]) ? 0 : /right/.test(m[1]) ? 2 : 1, row = /^top|title/.test(m[1]) ? 0 : /^bottom/.test(m[1]) ? 2 : 1;
      if (m[1] === 'top' || m[1] === 'bottom') return {x: r.x + 12, y: r.y + row * third.y + 8, w: r.w - 24, h: third.y - 16};
      if (m[1] === 'left' || m[1] === 'right') return {x: r.x + col * third.x + 8, y: r.y + 12, w: third.x - 16, h: r.h - 24};
      if (m[1] === 'title') {
        // A slide's title as its frame measured it; elsewhere the top of what is shown.
        const deck = holder.querySelector('.vc-deck');
        if (deck && deckTitle) { const d = rel(deck.getBoundingClientRect()); return {x: d.x + deckTitle.x, y: d.y + deckTitle.y, w: deckTitle.w, h: deckTitle.h}; }
        return {x: r.x + 24, y: r.y + 12, w: r.w - 48, h: Math.min(70, r.h / 7)};
      }
      return {x: r.x + col * third.x + 8, y: r.y + row * third.y + 8, w: third.x - 16, h: third.y - 16};
    }
    if (/^slide:\d+$/.test(at)) return {x: r.x + 6, y: r.y + 6, w: r.w - 12, h: r.h - 12};
    return null;
  }

  // Returns: the Excalidraw element skeletons of ink action op (shape on its anchors), in color,
  //   with a small tag of who drew it; null when an anchor is not shown. Placement is fixed by the
  //   anchors' rectangles: a circle and a box around, an underline below, a point arrow from the
  //   upper left, an arrow from one anchor's edge to the other's, a label to the right.
  function layoutOp(op, wrap, holder, color, name, deckTitle) {
    const a = anchorRect(op.at, wrap, holder, deckTitle); if (!a) return null;
    const pad = 8, style = {strokeColor: color, backgroundColor: 'transparent', strokeWidth: 2, roughness: 1};
    const tag = (x, y) => ({type: 'text', x, y, text: name, fontSize: 12, strokeColor: color});
    const out = [];
    if (op.shape === 'circle') { out.push({type: 'ellipse', x: a.x - pad * 2, y: a.y - pad, width: a.w + pad * 4, height: a.h + pad * 2, ...style}); out.push(tag(a.x - pad * 2, a.y - pad - 16)); }
    else if (op.shape === 'box') { out.push({type: 'rectangle', x: a.x - pad, y: a.y - pad, width: a.w + pad * 2, height: a.h + pad * 2, ...style}); out.push(tag(a.x - pad, a.y - pad - 16)); }
    else if (op.shape === 'underline') { out.push({type: 'line', x: a.x, y: a.y + a.h + 3, points: [[0, 0], [a.w, 0]], ...style, strokeWidth: 3}); out.push(tag(a.x, a.y + a.h + 6)); }
    else if (op.shape === 'point') { const ex = a.x - 4, ey = a.y + a.h / 2, sx = Math.max(4, ex - 70), sy = Math.max(4, ey - 44);
      out.push({type: 'arrow', x: sx, y: sy, points: [[0, 0], [ex - sx, ey - sy]], endArrowhead: 'arrow', ...style}); out.push(tag(sx, sy - 16)); }
    else if (op.shape === 'label') out.push({type: 'text', x: a.x + a.w + 10, y: a.y + Math.max(0, a.h / 2 - 10), text: op.label + ' · ' + name, fontSize: 16, strokeColor: color});
    else if (op.shape === 'arrow') {
      const b = anchorRect(op.to, wrap, holder, deckTitle); if (!b) return null;
      const ac = {x: a.x + a.w / 2, y: a.y + a.h / 2}, bc = {x: b.x + b.w / 2, y: b.y + b.h / 2};
      // Side by side: from the edge of one to the edge of the other. One above the other (a
      // plan's steps): a bend out to the left, from one's start to the other's.
      const across = Math.abs(bc.x - ac.x) * a.h > Math.abs(bc.y - ac.y) * a.w;
      let s, points;
      if (across) {
        s = {x: bc.x > ac.x ? a.x + a.w + 4 : a.x - 4, y: ac.y};
        const e = {x: bc.x > ac.x ? b.x - 4 : b.x + b.w + 4, y: bc.y};
        points = [[0, 0], [e.x - s.x, e.y - s.y]];
      } else {
        s = {x: a.x - 6, y: ac.y};
        const e = {x: b.x - 6, y: bc.y};
        points = [[0, 0], [Math.min(0, e.x - s.x) - 36, (e.y - s.y) / 2], [e.x - s.x, e.y - s.y]];
      }
      const arrow = {type: 'arrow', x: s.x, y: s.y, points, endArrowhead: 'arrow', ...style};
      if (op.label) arrow.label = {text: op.label, fontSize: 14, strokeColor: color};
      out.push(arrow, tag(s.x, s.y - 18));
    }
    if (op.label && op.shape !== 'label' && op.shape !== 'arrow') out.push({type: 'text', x: a.x + a.w + 14, y: a.y, text: op.label, fontSize: 14, strokeColor: color});
    return out;
  }

  // Returns: what a deck's embed marks describe ({plan: {steps}, change: {files}, run}), read from
  //   the conversation (its plan, its latest run and that run's change) only when it embeds them.
  async function deckEmbeds(cid, markdown) {
    const want = new Set([...String(markdown || '').matchAll(/\[\[\s*embed\s+(plan|change|run)\s*\]\]/gi)].map(m => m[1].toLowerCase()));
    if (!want.size) return {};
    const conv = await call('/api/agents/c/' + encodeURIComponent(cid)).catch(() => null) || {};
    const out = {};
    if (want.has('plan')) out.plan = {steps: (conv.plan || []).map((s, i) => ({n: i + 1, entry: s.entry, does: s.does || ''}))};
    const run = (conv.runs || []).slice(-1)[0];
    if (run && want.has('run')) { const v = await call('/api/entry-runs/' + encodeURIComponent(run.run_id)).catch(() => ({})); out.run = {title: run.workflow || run.run_id, state: v.state || ''}; }
    if (run && want.has('change')) { const ch = await call('/api/entry-runs/' + encodeURIComponent(run.run_id) + '/change').catch(() => ({}));
      out.change = {files: (ch.files || []).map(f => ({path: f.path, added: f.added, removed: f.removed}))}; }
    return out;
  }

  // Presents a deck again, outside a call (a deck card of the chat): its slides in the theme, in
  //   a dialog, paged with its arrows and keys. Returns: the dialog's close.
  function presentDeck(cid, deck) {
    addStyle();
    const open = typeof sheet === 'function' ? sheet(deck.title || 'Slides', 'wide') : null;
    const body = open ? open.body : document.body;
    const box = mk('div', 'vc-present'); box.dataset.part = 'vc-present';
    const f = mk('iframe', 'vc-deck'); f.setAttribute('sandbox', 'allow-scripts'); f.title = deck.title || 'Slides';
    const said = mk('p', 'dim'); said.setAttribute('role', 'status');
    box.append(f, said); body.append(box);
    const listen = async e => {
      if (e.source !== f.contentWindow || !e.data) return;
      if (e.data.type === 'ready') { const t = Call.prototype.themeVars.call({});
        f.contentWindow.postMessage({type: 'deck', markdown: deck.markdown, slide: 1, vars: t.vars, dark: t.dark, embeds: await deckEmbeds(cid, deck.markdown)}, '*'); }
      else if (e.data.type === 'slide') said.textContent = 'Slide ' + e.data.slide + ' of ' + e.data.total;
    };
    window.addEventListener('message', listen);
    f.src = '/stage-frame/deck.html';
    if (open) { const ok = mk('button', 'primary', 'Close'); ok.type = 'button'; ok.onclick = () => { window.removeEventListener('message', listen); open.close(); }; open.foot.append(ok); }
    return () => { window.removeEventListener('message', listen); if (open) open.close(); };
  }

  // Opens the call of conversation cid (starting it on the server), or the one already open.
  async function start(cid) {
    if (!cid) return null;
    if (current && current.cid === cid) { current.root.focus(); return current; }
    if (current) current.close();
    addStyle();
    current = new Call(cid);
    await current.begin();
    return current;
  }

  class Call {
    constructor(cid) {
      this.cid = cid; this.seq = 0; this.view = null; this.layout = 'gallery'; this.panel = null; this.captions = true;
      this.muted = false; this.queue = []; this.playing = null; this.played = 0; this.dropped = new Set();
      this.inks = {}; this.pendingOps = {}; this.afterCues = {}; this.drawing = false; this.slideNow = 1; this.inkWidth = {};
      this.onMessage = e => this.message(e); window.addEventListener('message', this.onMessage);
      this.onResize = () => { clearTimeout(this.fitTimer); this.fitTimer = setTimeout(() => this.refit(), 150); };
      window.addEventListener('resize', this.onResize);
      this.themeWatch = new MutationObserver(this.onResize);
      this.themeWatch.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme', 'style', 'class']});
      this.chunks = []; this.closed = false; this.caption = null; this.youCaption = null; this.conv = null;
      this.before = document.activeElement;
      this.build();
    }

    // ---- the frame
    build() {
      const root = this.root = mk('div', 'vcall'); root.dataset.part = 'voice-call';
      root.setAttribute('role', 'dialog'); root.setAttribute('aria-modal', 'true'); root.setAttribute('aria-label', 'Voice call');
      root.tabIndex = -1;
      const top = mk('div', 'vc-top'); top.dataset.part = 'vc-top';
      this.titleEl = mk('span', 'vc-title', 'Voice call'); this.timeEl = mk('span', 'vc-time', '0:00'); this.timeEl.dataset.part = 'vc-timer';
      this.countEl = mk('span', 'vc-pill2', ''); this.countEl.dataset.part = 'vc-count';
      this.ccPill = mk('span', 'vc-pill2', 'Captions on');
      const rec = mk('span', 'vc-rec'); rec.setAttribute('aria-hidden', 'true');
      top.append(rec, this.titleEl, this.timeEl, mk('span', 'vc-sp'), this.countEl, this.ccPill);
      const body = mk('div', 'vc-body');
      this.stage = mk('div', 'vc-stage'); this.stage.dataset.part = 'vc-stage';
      this.pill = mk('div', 'vc-pill'); this.pill.hidden = true; this.pill.setAttribute('role', 'status'); this.pill.dataset.part = 'vc-pill';
      this.pill.append(mk('i'), mk('span'));
      this.panelEl = mk('aside', 'vc-panel'); this.panelEl.hidden = true; this.panelEl.dataset.part = 'vc-panel';
      body.append(this.stage, this.panelEl);
      const ctrl = this.ctrl = mk('div', 'vc-ctrl'); ctrl.dataset.part = 'vc-controls';
      const btn = (id, label, ic, fn) => { const b = mk('button', 'vc-cb'); b.type = 'button'; b.dataset.vc = id; b.setAttribute('aria-label', label); b.title = label;
        b.append(icon(ic), mk('span', null, label)); b.onclick = fn; return b; };
      this.muteBtn = btn('mute', 'Mute', ICONS.mic, () => this.mute(!this.muted)); this.muteBtn.setAttribute('aria-pressed', 'false');
      this.ccBtn = btn('captions', 'Captions', ICONS.cc, () => { this.captions = !this.captions; this.draw(); }); this.ccBtn.setAttribute('aria-pressed', 'true');
      this.shareBtn = btn('shared', 'Shared', ICONS.share, () => this.toggleShare()); this.shareBtn.setAttribute('aria-pressed', 'false');
      this.peopleBtn = btn('people', 'People', ICONS.people, () => this.openPanel(this.panel === 'people' ? null : 'people')); this.peopleBtn.setAttribute('aria-pressed', 'false');
      this.chatBtn = btn('chat', 'Chat', ICONS.chat, () => this.openPanel(this.panel === 'chat' ? null : 'chat')); this.chatBtn.setAttribute('aria-pressed', 'false');
      const inv = btn('invite', 'Invite', ICONS.invite, () => this.openPanel('people', true));
      const leave = mk('button', 'vc-leave', 'Leave'); leave.type = 'button'; leave.dataset.vc = 'leave'; leave.onclick = () => this.leave();
      ctrl.append(this.muteBtn, this.ccBtn, this.shareBtn, mk('span', 'vc-gap'), this.peopleBtn, this.chatBtn, inv, mk('span', 'vc-gap'), leave);
      root.append(top, body, ctrl);
      root.addEventListener('keydown', e => {
        if (e.key === 'Escape' && this.panel) { e.preventDefault(); this.openPanel(null); return; }
        if (e.key !== 'Tab') return;
        const f = [...root.querySelectorAll('button,input,select,textarea,a[href],summary')].filter(x => !x.disabled && x.getClientRects().length);
        if (!f.length) return;
        if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
      });
      document.body.append(root); root.focus();
    }

    wait(words, done, total) {
      this.stage.textContent = '';
      const w = mk('div', 'vc-wait'); w.dataset.part = 'vc-waiting'; w.setAttribute('role', 'status');
      w.append(mk('div', null, words));
      if (total) { const p = mk('progress'); p.max = total; p.value = done || 0; w.append(p); }
      this.stage.append(w);
    }

    // ---- starting
    async begin() {
      this.wait('Starting the call…');
      for (;;) {
        if (this.closed) return;
        const r = await send({op: 'start', c: this.cid});
        if (r && r.call) { this.accept(r); break; }
        const sp = r && r.speech;
        if (sp && sp.state === 'installing') {
          const mb = n => Math.round((n || 0) / 1048576);
          this.wait('Installing the voices for calls, once (' + mb(sp.done) + ' of ' + mb(sp.total) + ' MB). Nothing you say leaves this computer.', sp.done, sp.total);
          await new Promise(res => setTimeout(res, 1500)); continue;
        }
        this.stage.textContent = '';
        const w = mk('div', 'vc-wait'); w.dataset.part = 'vc-failed'; w.setAttribute('role', 'alert');
        w.append(mk('div', null, (r && r.error) || 'The call could not start.'));
        this.stage.append(w); return;
      }
      this.tick = setInterval(() => this.drawTime(), 1000);
      this.poller = setInterval(() => this.poll(), POLL_MS);
      await this.openMic();
      this.draw();
    }

    accept(r) {
      this.view = r.call; this.seq = Math.max(this.seq, r.seq || 0);
      if (r.stage_tools) this.tools = r.stage_tools;
      for (const [k, v] of Object.entries(r.call.inks || {})) if (!(k in this.inks)) this.inks[k] = v.elements || [];
      if (!this.seenSlide) { this.slideNow = r.call.slide || 1; this.seenSlide = true; }
      this.titleEl.textContent = this.view.title || 'Voice call';
      for (const e of r.events || []) this.event(e);
    }

    // ---- the microphone
    async openMic() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { this.say('This browser cannot use the microphone here. You can type in the chat.'); return; }
      try {
        this.stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
      } catch (e) {
        this.say(e && e.name === 'NotAllowedError' ? 'The microphone was not allowed, so the call cannot hear you. You can type in the chat.' : 'The microphone could not be opened. You can type in the chat.');
        return;
      }
      const Ctx = window.AudioContext || window.webkitAudioContext;
      this.mic = new Ctx();
      const src = this.mic.createMediaStreamSource(this.stream);
      const proc = this.proc = this.mic.createScriptProcessor(2048, 1, 1);
      proc.onaudioprocess = e => { if (!this.muted) this.chunks.push(new Float32Array(e.inputBuffer.getChannelData(0))); };
      const silent = this.mic.createGain(); silent.gain.value = 0;
      src.connect(proc); proc.connect(silent); silent.connect(this.mic.destination);
      this.sender = setInterval(() => this.flush(), SEND_MS);
    }
    async flush() {
      if (this.closed || this.sending) return;
      const chunks = this.chunks; this.chunks = [];
      if (this.muted || !chunks.length) { if (this.played !== this.told) { this.told = this.played; send({op: 'played', c: this.cid, played: this.played}); } return; }
      const pcm = pcm64(to16k(chunks, this.mic.sampleRate));
      this.sending = true; this.told = this.played;
      const r = await send({op: 'audio', c: this.cid, pcm, playing: this.playing ? this.playing.id : 0, played: this.played});
      this.sending = false;
      if (r && r.barge) this.stopPlayback();
    }
    mute(on) {
      this.muted = !!on; this.chunks = [];
      this.muteBtn.setAttribute('aria-pressed', String(this.muted)); this.muteBtn.classList.toggle('off', this.muted);
      this.muteBtn.textContent = ''; this.muteBtn.append(icon(this.muted ? ICONS.micOff : ICONS.mic), mk('span', null, this.muted ? 'Unmute' : 'Mute'));
      this.muteBtn.setAttribute('aria-label', this.muted ? 'Unmute' : 'Mute'); this.muteBtn.title = this.muteBtn.getAttribute('aria-label');
      send({op: 'mute', c: this.cid, on: this.muted});
    }

    // ---- playing what members say
    out() { if (!this.player) { const Ctx = window.AudioContext || window.webkitAudioContext; this.player = new Ctx(); } if (this.player.state === 'suspended') this.player.resume().catch(() => {}); return this.player; }
    enqueue(e) {
      const item = {id: e.id, member: e.member, name: e.name, text: e.text, utterance: e.utterance, buf: null, cues: e.cues || []};
      item.load = raw('/api/voice/call/clip?c=' + encodeURIComponent(this.cid) + '&n=' + e.id)
        .then(r => (r.ok ? r.arrayBuffer() : null)).then(b => (b ? this.out().decodeAudioData(b) : null)).catch(() => null);
      this.queue.push(item); this.pump();
    }
    async pump() {
      if (this.playing || this.closed) return;
      const item = this.queue.shift(); if (!item) return;
      if (this.dropped.has(item.utterance)) { this.played = Math.max(this.played, item.id); this.pump(); return; }
      this.playing = item;
      this.caption = {name: item.name, text: item.text, member: item.member}; this.draw();
      for (const c of item.cues) this.fire(c, item.member);
      const buf = await item.load;
      if (this.playing !== item) return;
      const done = () => { if (this.playing !== item) return; this.playing = null; this.played = Math.max(this.played, item.id);
        const after = this.afterCues[item.id]; delete this.afterCues[item.id]; if (after) after.cues.forEach(c => this.fire(c, after.member)); this.pump(); };
      if (!buf) { setTimeout(done, 300); return; }
      const ctx = this.out(), node = ctx.createBufferSource(); node.buffer = buf; node.connect(ctx.destination);
      node.onended = done; item.node = node; node.start();
    }
    stopPlayback(utterance) {
      const p = this.playing;
      if (utterance) this.dropped.add(utterance); else if (p) this.dropped.add(p.utterance);
      for (const q of this.queue) if (!utterance || q.utterance === utterance) this.dropped.add(q.utterance);
      if (p && (!utterance || p.utterance === utterance)) { try { if (p.node) { p.node.onended = null; p.node.stop(); } } catch (e) { /* stopped */ }
        this.playing = null; this.played = Math.max(this.played, p.id); }
      this.queue = this.queue.filter(q => !this.dropped.has(q.utterance));
      for (const [id, a] of Object.entries(this.afterCues)) if (this.dropped.has(a.utterance)) delete this.afterCues[id];
      this.caption = null; this.draw(); this.pump();
    }

    // ---- following the call
    async poll() {
      if (this.closed || this.polling) return;
      this.polling = true;
      const r = await call('/api/voice/call?c=' + encodeURIComponent(this.cid) + '&after=' + this.seq).catch(() => null);
      this.polling = false;
      if (!r || this.closed) return;
      if (!r.call) { this.say('The call has ended.'); this.close(); return; }
      const parts = v => (v ? [v.members, v.stage, v.requests, v.slide] : null);
      const before = JSON.stringify(parts(this.view));
      this.accept(r);
      if (JSON.stringify(parts(this.view)) !== before) this.draw();
      if (this.miniWords) { const t = this.speakerId(), m = (this.view.members || []).find(x => x.id === t);
        this.miniWords.textContent = m && m.kind !== 'person' ? 'On a call · ' + m.name + ' is speaking' : 'On a call'; }
    }
    event(e) {
      this.seq = Math.max(this.seq, e.seq || 0);
      if (e.type === 'clip') this.enqueue(e);
      else if (e.type === 'barge') { this.stopPlayback(e.utterance); this.say(e.text, 4000); }
      else if (e.type === 'caption' && e.member === 'you') { this.youCaption = {text: e.text, at: Date.now()}; this.draw(); }
      else if (e.type === 'stage') { if (e.stage) this.layout = 'share'; this.slideNow = 1; }
      else if (e.type === 'page') { this.slideNow = e.slide; this.gotoSlide(e.slide, false); }
      else if (e.type === 'ink_op') this.inkOp(e.key, e.op, e.member);
      else if (e.type === 'ink_clear') { if (e.key === this.inkKey()) this.clearInk(e.member); }
      else if (e.type === 'cue') { if (!e.after || e.after <= this.played) e.cues.forEach(c => this.fire(c, e.member)); else this.afterCues[e.after] = {cues: e.cues, member: e.member, utterance: e.utterance}; }
      else if (e.type === 'notice') this.say(e.text, 6000);
      else if (e.type === 'joined') this.say(e.name + ' joined the call', 3000);
      else if (e.type === 'left') this.say(e.name + ' left the call', 3000);
      else if (e.type === 'request') this.say(e.request.text + ' Approve it on the stage.', 5000);
      else if (e.type === 'chat') { if (this.panel === 'chat') this.loadChat(); if (typeof npRefresh === 'function' && npRefresh) npRefresh(); }
      else if (e.type === 'ended') { this.close(); }
    }
    say(text, ms) {
      this.pill.querySelector('span').textContent = text; this.pill.hidden = false;
      clearTimeout(this.pillTimer); this.pillTimer = setTimeout(() => { this.pill.hidden = true; }, ms || 5000);
    }

    // ---- drawing
    drawTime() {
      if (!this.view) return;
      const s = Math.max(0, Math.floor(Date.now() / 1000 - this.view.started)), m = Math.floor(s / 60);
      this.timeEl.textContent = (m >= 60 ? Math.floor(m / 60) + ':' + String(m % 60).padStart(2, '0') : m) + ':' + String(s % 60).padStart(2, '0');
    }
    // Returns: who speaks now: the member whose clip plays (or, between its clips, whose turn is
    //   being said), else the person while the call hears them.
    speakerId() {
      if (this.playing) return this.playing.member;
      const t = this.view && this.view.talk;
      if (t && !this.dropped.has(t.utterance) && this.queue.some(q => q.utterance === t.utterance)) return t.member;
      return this.view && this.view.members.find(m => m.kind === 'person' && m.state === 'speaking') ? 'you' : '';
    }
    avatar(m) {
      const a = mk('div', 'vc-av'); a.dataset.kind = m.kind; a.setAttribute('aria-hidden', 'true');
      if (m.kind === 'haskap') a.append(mk('span', 'mark')); else a.textContent = m.initials || (m.name || '?')[0];
      return a;
    }
    tile(m) {
      const speaking = this.speakerId() === m.id;
      const t = mk('div', 'vc-tile' + (speaking ? ' speaking' : '')); t.dataset.member = m.id; t.dataset.part = 'vc-tile';
      t.setAttribute('aria-label', m.name + (speaking ? ', speaking' : ''));
      const st = speaking ? 'speaking' : (m.kind === 'person' ? (this.muted ? 'muted' : 'listening') : (m.state === 'speaking' ? 'waiting' : m.state));
      const name = mk('span', 'vc-name'); if (speaking) name.append(bars());
      name.append(document.createTextNode(m.name)); if (m.voice_name) name.append(mk('span', 'v', '· ' + m.voice_name));
      t.append(this.avatar(m), mk('span', 'vc-state', STATES[st] || 'Waiting'), name);
      return t;
    }
    draw() {
      return t;
    }
    draw() {
      if (!this.view) return;
      const v = this.view, members = v.members || [];
      this.drawTime();
      this.countEl.textContent = members.length + ' on the call';
      this.ccPill.hidden = !this.captions;
      const stage = this.stage;
      const keep = this.layout === 'share' ? this.shareBox() : null;
      for (const ch of [...stage.children]) if (ch !== keep) ch.remove();
      if (keep && keep.parentNode !== stage) stage.append(keep);
      const put = n => (keep ? stage.insertBefore(n, keep) : stage.append(n));
      put(this.pill);
      if ((v.requests || []).length) {
        const box = mk('div', 'vc-reqs'); box.dataset.part = 'vc-requests';
        for (const q of v.requests) {
          const r = mk('div', 'vc-req'); r.dataset.request = q.id; const p = mk('p', null, q.text);
          if (q.why) p.append(mk('small', null, q.why));
          const yes = mk('button', 'primary', 'Approve'); yes.type = 'button'; yes.dataset.vc = 'approve';
          const no = mk('button', 'ghost', 'Not now'); no.type = 'button'; no.dataset.vc = 'decline';
          const decide = async ok => { yes.disabled = no.disabled = true; const out = await send({op: 'decide', c: this.cid, request: q.id, approve: ok});
            if (out && out.error) this.say(out.error, 7000); this.poll(); };
          yes.onclick = () => decide(true); no.onclick = () => decide(false);
          r.append(p, yes, no); box.append(r);
        }
        put(box);
      }
      if (keep) {
        const strip = mk('div', 'vc-strip'); strip.dataset.part = 'vc-strip'; members.forEach(m => strip.append(this.tile(m)));
        put(strip);
      } else {
        const grid = mk('div', 'vc-grid'); grid.dataset.part = 'vc-grid'; members.forEach(m => grid.append(this.tile(m)));
        const inv = mk('button', 'vc-invite-tile'); inv.type = 'button'; inv.dataset.vc = 'invite-tile';
        inv.append(icon(ICONS.invite), mk('span', null, 'Invite'), mk('small', null, 'or say “invite the Reviewer”'));
        inv.querySelector('svg').setAttribute('style', 'width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.7');
        inv.onclick = () => this.openPanel('people', true);
        grid.append(inv); stage.append(grid);
      }
      const cap = mk('div', 'vc-cap'); cap.dataset.part = 'vc-caption'; cap.setAttribute('aria-live', 'polite');
      const you = this.youCaption && Date.now() - this.youCaption.at < 5000 && !this.playing ? {name: 'You', text: this.youCaption.text} : null;
      const c = this.caption && this.playing ? this.caption : you;
      if (this.captions && c) { cap.append(mk('b', null, c.name)); cap.append(document.createTextNode(c.text)); }
      stage.append(cap);
      this.shareBtn.setAttribute('aria-pressed', String(this.layout === 'share'));
      this.peopleBtn.setAttribute('aria-pressed', String(this.panel === 'people'));
      this.chatBtn.setAttribute('aria-pressed', String(this.panel === 'chat'));
      this.ccBtn.setAttribute('aria-pressed', String(this.captions));
      if (this.panel === 'people') this.drawPeople();
    }

    // ---- the stage
    toggleShare() { this.layout = this.layout === 'share' ? 'gallery' : 'share'; if (this.layout !== 'share') this.setDrawing(false); this.draw(); }
    // Returns: the key of the ink layer over what is shown (as the server keys it).
    inkKey(st, slide) {
      st = st === undefined ? (this.view && this.view.stage) : st;
      if (!st || st.kind === 'board') return 'board';
      if (st.kind === 'deck') return 'deck:' + st.deck + ':' + (slide || this.slideNow || 1);
      const ref = st.run_id || st.file || st.answer || '';
      return st.kind + (ref ? ':' + ref : '');
    }
    // The theme's colours for the frames (they read no style of this page).
    themeVars() {
      const cs = getComputedStyle(document.documentElement), get = n => cs.getPropertyValue(n).trim();
      const vars = {'--hk-bg': get('--bg'), '--hk-ink': get('--ink'), '--hk-accent': get('--accent'), '--hk-panel': get('--panel'),
        '--hk-raised': get('--raised'), '--hk-line': get('--line'), '--hk-dim': get('--dim'), '--hk-font': getComputedStyle(document.body).fontFamily};
      const probe = mk('div'); probe.style.color = vars['--hk-bg']; document.body.append(probe);
      const rgb = (getComputedStyle(probe).color.match(/[\d.]+/g) || [255, 255, 255]).slice(0, 3).map(Number); probe.remove();
      return {vars, dark: (0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]) < 128};
    }
    // Returns: a member's ink colour: Haskap's the theme's accent, the person's the theme's warning.
    inkColor(member) {
      const cs = getComputedStyle(document.documentElement);
      return (member === 'haskap' ? cs.getPropertyValue('--accent') : cs.getPropertyValue('--st-warning')).trim() || '#c2410c';
    }
    // The share box: its head (who shows what, the ink's legend, the slide, Draw, Open in chat,
    // Stop showing, Full screen) and its canvas: the content, with the ink frame over it. The box
    // and the ink frame stay while the stage is shown; only the content changes with the item.
    shareBox() {
      const st = (this.view && this.view.stage) || null;
      if (!this.box) {
        const box = this.box = mk('div', 'vc-share'); box.dataset.part = 'vc-share';
        this.head = mk('div', 'vc-share-head');
        const canvas = this.canvasEl = mk('div', 'vc-canvas'); canvas.dataset.part = 'vc-canvas';
        canvas.onclick = () => { if (!this.drawing) { const s2 = this.view && this.view.stage; if (s2 && s2.kind !== 'board') this.openInChat(s2); } };
        const wrap = this.wrap = mk('div', 'vc-wrap'); wrap.dataset.part = 'vc-wrap';
        this.holder = mk('div', 'vc-holder');
        const ink = this.inkFrame = mk('iframe', 'vc-ink'); ink.dataset.part = 'vc-ink';
        ink.setAttribute('sandbox', 'allow-scripts'); ink.title = 'Ink'; ink.setAttribute('aria-hidden', 'true');
        this.inkReady = false;
        if (this.tools && this.tools.state === 'ready') ink.src = '/stage-frame/ink.html';
        wrap.append(this.holder, ink); canvas.append(wrap); box.append(this.head, canvas);
      }
      if (this.tools && this.tools.state === 'ready' && !this.inkFrame.getAttribute('src')) this.inkFrame.src = '/stage-frame/ink.html';
      // Shown for the first time without its tools: they install now (the page follows them).
      if (this.tools && this.tools.state === 'not_installed' && !this.askedTools) { this.askedTools = true; send({op: 'stage_tools', c: this.cid}); }
      if (this.tools && this.tools.state === 'ready' && this.deckFrame && !this.deckFrame.getAttribute('src')) { this.deckFrame.src = '/stage-frame/deck.html'; [...this.holder.querySelectorAll('.dim')].forEach(n => n.remove()); }
      this.box.dataset.kind = st ? st.kind : 'board';
      this.drawHead(st);
      const ckey = st ? JSON.stringify([st.kind, st.run_id, st.file, st.answer, st.deck, st.share]) : 'board';
      if (this.contentKey !== ckey) { this.contentKey = ckey; this.setDrawing(false); this.renderContent(st); }
      this.showInk();
      return this.box;
    }
    drawHead(st) {
      const head = this.head; head.textContent = '';
      const btn = (label, part, fn, title) => { const b = mk('button', null, label); b.type = 'button'; b.dataset.vc = part; b.onclick = fn; if (title) b.title = title; return b; };
      const who = mk('span');
      if (st) who.append(mk('b', null, st.by || 'Haskap'), document.createTextNode(' is showing: ' + (st.title || '')));
      else who.append(mk('b', null, 'The board'), document.createTextNode(' · nothing is shown; draw here'));
      head.append(who);
      const by = new Set((this.inks[this.inkKey()] || []).map(e => (e.customData && e.customData.member) || 'you'));
      if (by.size) {
        const lg = mk('span', 'vc-legend'); lg.dataset.part = 'vc-legend';
        for (const m of by) { const x = mk('span'); const dot = mk('i'); dot.style.background = this.inkColor(m); x.append(dot, document.createTextNode(m === 'haskap' ? 'Haskap' : 'You')); lg.append(x); }
        head.append(lg);
      }
      head.append(mk('span', 'vc-sp'));
      if (st && st.kind === 'deck') {
        const pg = mk('span', 'vc-pages'); pg.dataset.part = 'vc-pages';
        const n = this.slideNow || 1, total = st.slides || 1;
        const back = btn('‹', 'slide-back', e => { e.stopPropagation(); this.page(n - 1); }, 'Previous slide'); back.disabled = n <= 1;
        const fwd = btn('›', 'slide-next', e => { e.stopPropagation(); this.page(n + 1); }, 'Next slide'); fwd.disabled = n >= total;
        back.setAttribute('aria-label', 'Previous slide'); fwd.setAttribute('aria-label', 'Next slide');
        const at = mk('span', null, n + ' of ' + total); at.dataset.part = 'vc-slide';
        pg.append(back, at, fwd); head.append(pg);
      }
      const ready = this.tools && this.tools.state === 'ready';
      const draw = btn(this.drawing ? 'Done' : 'Draw', 'draw', e => { e.stopPropagation(); this.setDrawing(!this.drawing); },
        ready ? 'Draw on what is shown' : ((this.tools && this.tools.detail) || 'The drawing tools are installing'));
      draw.setAttribute('aria-pressed', String(this.drawing)); draw.disabled = !ready || !this.inkReady; head.append(draw);
      if (st && st.kind !== 'board') head.append(btn('Open in chat', 'open-in-chat', e => { e.stopPropagation(); this.openInChat(st); }));
      if (st) head.append(btn('Stop showing', 'stop-share', e => { e.stopPropagation(); send({op: 'unshare', c: this.cid}).then(() => this.poll()); }));
      head.append(btn('Full screen', 'full', e => { e.stopPropagation(); if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); else if (this.box.requestFullscreen) this.box.requestFullscreen().catch(() => {}); }));
    }
    setDrawing(on) {
      this.drawing = !!on;
      if (this.canvasEl) this.canvasEl.classList.toggle('drawing', this.drawing);
      this.postInk({type: 'mode', draw: this.drawing, color: this.inkColor('you')});
      if (this.head) this.drawHead((this.view && this.view.stage) || null);
    }
    postInk(m) { if (this.inkReady && this.inkFrame && this.inkFrame.contentWindow) this.inkFrame.contentWindow.postMessage(m, '*'); }
    postDeck(m) { if (this.deckFrame && this.deckFrame.contentWindow) this.deckFrame.contentWindow.postMessage(m, '*'); }
    // Shows the ink of what is shown now (its layer's elements, then Haskap's actions that waited).
    showInk() {
      const key = this.inkKey();
      if (!this.inkReady || this.inkShown === key) return;
      this.inkShown = key;
      this.postInk({type: 'scene', key, elements: this.inks[key] || [], zoom: this.zoomOf(key)});
      setTimeout(() => this.applyPending(), 400);
    }
    // Returns: how much layer key is scaled now: the width it is shown at over the width it was
    //   drawn at (a deck scales with its frame; the ink with it).
    zoomOf(key) {
      const w = this.wrap ? this.wrap.getBoundingClientRect().width : 0, at = this.inkWidth[key];
      return w && at ? Math.max(0.2, Math.min(4, w / at)) : 1;
    }
    // The page's size or theme changed: the frames are told.
    refit() {
      if (!this.box) return;
      const key = this.inkKey();
      this.postInk({type: 'zoom', key, zoom: this.zoomOf(key)});
      const t = this.themeVars();
      this.postInk({type: 'theme', dark: t.dark, vars: t.vars}); this.postDeck({type: 'theme', vars: t.vars});
    }
    // Lays out Haskap's ink actions that waited for the layer shown now and its content.
    applyPending() {
      const key = this.inkKey();
      if (!this.inkReady || this.inkShown !== key || this.readyKey !== this.contentKey) return;
      const waiting = this.pendingOps[key] || []; delete this.pendingOps[key];
      waiting.forEach(w => this.inkOp(key, w.op, w.member));
    }
    // Messages from the frames (only theirs).
    message(e) {
      const m = e.data || {};
      if (this.inkFrame && e.source === this.inkFrame.contentWindow) {
        if (m.type === 'ready') { this.inkReady = true; const t = this.themeVars(); this.postInk({type: 'theme', dark: t.dark, vars: t.vars}); this.inkShown = ''; setTimeout(() => { this.showInk(); this.drawHead((this.view && this.view.stage) || null); }, 50); }
        else if (m.type === 'changed' && typeof m.key === 'string' && Array.isArray(m.elements)) {
          this.inks[m.key] = m.elements;
          if (!this.inkWidth[m.key] && this.wrap) this.inkWidth[m.key] = this.wrap.getBoundingClientRect().width / (Number(m.zoom) || 1);
          send({op: 'ink', c: this.cid, key: m.key, elements: m.elements, png: typeof m.png === 'string' ? m.png : ''});
          if (this.head) this.drawHead((this.view && this.view.stage) || null);
        }
      } else if (this.deckFrame && e.source === this.deckFrame.contentWindow) {
        if (m.type === 'ready') this.loadDeck();
        else if (m.type === 'slide' && Number(m.slide)) {
          const t = m.title || null;
          this.deckTitle = t && [t.x, t.y, t.w, t.h].every(Number.isFinite) ? {x: t.x, y: t.y, w: t.w, h: t.h} : null;
          if (m.slide !== this.slideNow) this.page(m.slide);
        }
      }
    }
    // The content layer: the item drawn by the chat's own renderers (inert: to look at), the
    // deck frame, or the blank board.
    renderContent(st) {
      const holder = this.holder; holder.textContent = ''; this.deckFrame = null;
      if (!st || st.kind === 'board' || st.kind === 'deck') this.readyKey = this.contentKey;
      if (!st || st.kind === 'board') { const b = mk('div', 'vc-board'); b.dataset.part = 'vc-board'; holder.append(b); return; }
      if (st.kind === 'deck') {
        const f = this.deckFrame = mk('iframe', 'vc-deck'); f.dataset.part = 'vc-deck'; f.title = st.title || 'Slides';
        f.setAttribute('sandbox', 'allow-scripts'); holder.append(f);
        if (this.tools && this.tools.state === 'ready') f.src = '/stage-frame/deck.html';
        else holder.append(mk('div', 'dim', (this.tools && this.tools.detail) || 'The slide tools are installing…'));
        return;
      }
      const node = mk('div', 'vc-shown'); node.inert = true; holder.append(node);
      this.render(node, st, this.contentKey);
    }
    // Sends the deck shown to its frame, with what its embeds describe.
    async loadDeck() {
      const st = this.view && this.view.stage; if (!st || st.kind !== 'deck') return;
      const embeds = await deckEmbeds(this.cid, st.markdown);
      const t = this.themeVars();
      this.postDeck({type: 'deck', markdown: st.markdown, slide: this.slideNow || 1, vars: t.vars, dark: t.dark, embeds});
    }
    gotoSlide(n, tell) {
      const st = this.view && this.view.stage; if (!st || st.kind !== 'deck') return;
      n = Math.max(1, Math.min(st.slides || 1, Number(n) || 1));
      this.slideNow = n; this.postDeck({type: 'goto', slide: n});
      if (tell) send({op: 'page', c: this.cid, slide: n, cue: true});
      if (this.box) { this.drawHead(st); this.showInk(); }
    }
    // The person pages the deck.
    page(n) { const st = this.view && this.view.stage; if (!st || st.kind !== 'deck') return; this.gotoSlide(n, true); }
    // A cue of a member's speech, as its sentence starts to play (guests have none).
    fire(c, member) {
      if (!c || member !== 'haskap') return;
      if (c.do === 'slide') this.gotoSlide(c.slide, true);
      else if (c.do === 'clear') this.clearInk(member);
      else if (c.do === 'ink') { this.layout = 'share'; this.draw(); this.inkOp(this.inkKey(), c, member); }
    }
    clearInk(member) { this.postInk({type: 'clear', key: this.inkKey(), member}); }
    // Haskap's ink action op on layer key: laid out on its anchors in what is shown now, or kept
    // until that layer is shown.
    inkOp(key, op, member) {
      if (!this.box || key !== this.inkKey() || !this.inkReady || this.inkShown !== key || this.readyKey !== this.contentKey) {
        (this.pendingOps[key] = this.pendingOps[key] || []).push({op, member}); return; }
      const skeletons = layoutOp(op, this.wrap, this.holder, this.inkColor(member), member === 'haskap' ? 'Haskap' : 'You', this.deckTitle);
      if (!skeletons) { this.say('Haskap pointed at ' + op.at + ', which is not shown.', 4000); return; }
      const z = this.zoomOf(key);
      if (!this.inkWidth[key] && this.wrap) this.inkWidth[key] = this.wrap.getBoundingClientRect().width;
      if (z !== 1) for (const k of skeletons) { k.x /= z; k.y /= z; if (k.width) k.width /= z; if (k.height) k.height /= z; if (k.points) k.points = k.points.map(([a, b]) => [a / z, b / z]); }
      this.postInk({type: 'add', key, skeletons, member});
    }
    // Draws item st into node with the chat's own renderers (the Proposed plan card with its graph
    // and alternatives, page/plan.js; a run as its chat line and status, a change file by file,
    // page/entry_run.js; a Library file's card, page/library.js), inert: to look at only.
    async render(node, st, key) {
      node.dataset.part = 'vc-shown'; node.append(mk('div', 'dim', 'Loading…'));
      const current = () => this.contentKey === key;
      const conv = await call('/api/agents/c/' + encodeURIComponent(this.cid)).catch(() => null);
      if (!current()) return;
      const out = [];
      if ((st.kind === 'plan' || st.kind === 'options') && conv && conv.task && typeof hostPlanCard === 'function') {
        const card = hostPlanCard(conv, {say: () => {}}); card.removeAttribute('id'); out.push(card);
        if (st.kind === 'options') setTimeout(() => { const alt = node.querySelector('[data-part=plan-alternative]'); if (alt) alt.scrollIntoView({block: 'center'}); }, 1200);
      } else if (st.kind === 'run') {
        const r = ((conv && conv.runs) || []).find(x => x.run_id === st.run_id);
        if (r && typeof hostPlanStarted === 'function') out.push(hostPlanStarted(r));
        const v = await call('/api/entry-runs/' + encodeURIComponent(st.run_id)).catch(() => null);
        if (v && !v.error && typeof erStatus === 'function') { const line = mk('div', 'er-status'); erStatus(line, v, {steps: {}, all: []}, mk('span'), () => {}); out.push(line); }
        else out.push(mk('div', null, 'The run is starting.'));
      } else if (st.kind === 'change') {
        const r = await call('/api/entry-runs/' + encodeURIComponent(st.run_id) + '/change').catch(() => ({}));
        const files = r.files || [];
        if (files.length && typeof erDiffFile === 'function') files.forEach(f => out.push(erDiffFile(f)));
        else out.push(mk('div', null, r.why || 'It changed no file yet.'));
      } else if (st.kind === 'sources') {
        // The Researcher's Sources card, as the chat draws it (page/sources.js).
        const card = ((conv && conv.answers) || []).find(x => x.id === st.answer);
        if (card && typeof hostSourcesCard === 'function') out.push(hostSourcesCard(card, {inert: true}));
        else out.push(mk('div', null, 'The Researcher’s answer is not here any more.'));
      } else if (st.kind === 'file') {
        if (st.image) {
          const r = await raw('/api/voice/call/file?c=' + encodeURIComponent(this.cid)).catch(() => null);
          if (r && r.ok) { const img = mk('img', 'vc-pic'); img.alt = st.name || 'A picture from the Library'; img.src = URL.createObjectURL(await r.blob()); out.push(img); }
        }
        const lib = await call('/api/library/items?search=' + encodeURIComponent(st.name || '')).catch(() => null);
        const item = ((lib && lib.items) || []).find(x => x.id === st.file);
        out.push(item && typeof libraryCard === 'function' ? libraryCard(item) : mk('div', null, (st.name || '') + (st.label ? ' · ' + st.label : '')));
      }
      if (!out.length) out.push(mk('div', null, st.title || ''));
      if (!current()) return;
      node.replaceChildren(...out);
      // Haskap's ink waits for what it is laid out on (a graph settles first).
      setTimeout(() => { if (current()) { this.readyKey = key; this.applyPending(); } }, 500);
    }
    // Opens share st in the chat: the call goes on, small, in the corner; the conversation shows
    // the item (the plan card, the run's line, the run's page, the Library).
    openInChat(st) {
      this.minimize(true);
      const go = () => {
        let el2 = null;
        if (st.kind === 'plan') el2 = document.getElementById('plan-card');
        else if (st.kind === 'options') el2 = document.querySelector('#plan-card [data-part=plan-alternative]') || document.getElementById('plan-card');
        else if (st.kind === 'run' || st.kind === 'change') el2 = document.querySelector('[data-part=plan-started][data-run="' + CSS.escape(st.run_id || '') + '"]');
        else if (st.kind === 'sources') el2 = document.querySelector('[data-part=np-messages] [data-part=sources-card][data-answer="' + CSS.escape(st.answer || '') + '"]');
        if (el2) { el2.scrollIntoView({block: 'center', behavior: 'smooth'}); return; }
        if ((st.kind === 'run' || st.kind === 'change') && typeof open === 'function') open('entryrun', st.run_id);
        else if (st.kind === 'file' && typeof open === 'function') open('library');
      };
      setTimeout(go, 50);
    }
    // Shows the call small in a corner (true) or whole again (false); it goes on either way.
    minimize(on) {
      this.root.hidden = !!on;
      if (on && !this.mini) {
        const m = this.mini = mk('div', 'vc-mini'); m.dataset.part = 'vc-mini'; m.setAttribute('role', 'region'); m.setAttribute('aria-label', 'Voice call');
        const dot = mk('span', 'vc-rec'); dot.setAttribute('aria-hidden', 'true');
        this.miniWords = mk('span', null, 'On a call');
        const back = mk('button', 'primary', 'Back to the call'); back.type = 'button'; back.dataset.vc = 'back';
        back.onclick = () => this.minimize(false);
        m.append(dot, this.miniWords, back); document.body.append(m);
      }
      if (!on && this.mini) { this.mini.remove(); this.mini = null; this.root.focus(); }
    }

    // ---- the side panel: Chat and People
    openPanel(which, invite) {
      this.panel = which; this.inviteOpen = !!invite;
      const p = this.panelEl; p.textContent = ''; p.hidden = !which;
      if (!which) { this.draw(); return; }
      const head = mk('div', 'vc-ph'); head.append(mk('b', null, which === 'chat' ? 'Chat' : 'People'));
      const tabs = mk('div', 'vc-tabs'); tabs.setAttribute('role', 'group'); tabs.setAttribute('aria-label', 'Panel');
      for (const [id, label] of [['chat', 'Chat'], ['people', 'People']]) { const b = mk('button', null, label); b.type = 'button'; b.dataset.tab = id; b.setAttribute('aria-pressed', String(id === which)); b.onclick = () => this.openPanel(id); tabs.append(b); }
      const x = mk('button', 'vc-x', '×'); x.type = 'button'; x.setAttribute('aria-label', 'Close the panel'); x.onclick = () => this.openPanel(null);
      head.append(tabs, x); p.append(head);
      if (which === 'chat') {
        this.msgsEl = mk('div', 'vc-msgs'); this.msgsEl.dataset.part = 'vc-chat'; p.append(this.msgsEl);
        const form = mk('form', 'vc-compose'); const input = mk('input'); input.type = 'text'; input.placeholder = 'Type while the call goes on…'; input.setAttribute('aria-label', 'Message');
        input.dataset.part = 'vc-type';
        const go = mk('button', 'primary', 'Send'); go.type = 'submit';
        form.onsubmit = async e => { e.preventDefault(); const t = input.value.trim(); if (!t) return; input.value = '';
          const r = await send({op: 'typed', c: this.cid, text: t}); if (r && r.error) this.say(r.error); };
        form.append(input, go); p.append(form);
        this.loadChat();
      } else { this.peopleEl = mk('div', 'vc-people'); this.peopleEl.dataset.part = 'vc-people'; p.append(this.peopleEl); this.drawPeople(); }
      this.draw();
    }
    async loadChat() {
      const v = await call('/api/agents/c/' + encodeURIComponent(this.cid)).catch(() => null);
      if (!v || !this.msgsEl || this.panel !== 'chat') return;
      this.conv = v;
      const box = this.msgsEl; const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40; box.textContent = '';
      for (const m of (v.messages || []).slice(-80)) {
        if (m.who === 'system' && !m.shared) { box.append(mk('div', 'vc-sys', m.text)); continue; }
        if (m.who === 'card' || m.stop) continue;
        const d = mk('div', 'vc-msg' + (m.who === 'person' ? ' you' : '')); d.dataset.who = m.who;
        if (m.who !== 'person' || m.spoken) {
          const who = mk('div', 'who', m.who === 'person' ? 'You' : m.who === 'system' ? (m.shared && m.shared.by) || '' : m.who === 'guest' ? (m.name || '') : 'Haskap');
          who.append(mk('span', null, m.shared ? 'shared' : m.spoken ? 'spoken' + (m.voice ? ' · ' + m.voice : '') : 'typed'));
          d.append(who);
        }
        if (m.shared) { const c = mk('div', 'card', 'Shared: ' + (m.shared.title || '')); d.append(c); }
        else d.append(typeof md === 'function' ? md(m.text || '') : mk('div', null, m.text || ''));
        box.append(d);
      }
      if (atEnd) box.scrollTop = box.scrollHeight;
    }
    async drawPeople() {
      const box = this.peopleEl; if (!box || !this.view) return;
      const mine = this.peopleSeq = (this.peopleSeq || 0) + 1;
      const was = box.querySelector('details');
      const open = was ? was.open : this.inviteOpen;
      if (!this.joiners) this.joiners = await call('/api/agents/joiners').then(d => (d && d.agents) || []).catch(() => []);
      // A later drawing (the call changed meanwhile) draws it instead.
      if (mine !== this.peopleSeq || this.peopleEl !== box || !this.view) return;
      const rows = [];
      for (const m of this.view.members || []) {
        const r = mk('div', 'vc-person'); r.dataset.member = m.id;
        const n = mk('div', 'n'); n.append(mk('div', null, m.name), mk('div', null, m.voice_name ? 'voice ' + m.voice_name : 'your microphone'));
        r.append(this.avatar(m), n);
        if (this.speakerId() === m.id) r.append(bars());
        if (m.kind === 'guest') { const b = mk('button', null, 'Remove'); b.type = 'button'; b.dataset.vc = 'remove';
          b.onclick = async () => { b.disabled = true; const out = await send({op: 'remove', c: this.cid, guest: m.id}); if (out && out.error) this.say(out.error); this.poll(); }; r.append(b); }
        rows.push(r);
      }
      const more = mk('details', 'vc-more'); more.dataset.part = 'vc-invite'; more.open = !!open;
      const sum = mk('summary'); sum.append(mk('span', null, 'Invite someone'), chevron()); more.append(sum);
      const here = new Set((this.view.members || []).map(m => m.id));
      const left = this.joiners.filter(j => !here.has(j.id));
      for (const j of left) {
        const r = mk('div', 'vc-person'); const n = mk('div', 'n'); n.append(mk('div', null, j.name), mk('div', null, j.does || ''));
        const b = mk('button', null, 'Invite'); b.type = 'button'; b.dataset.vc = 'invite'; b.dataset.guest = j.id;
        b.onclick = async () => { b.disabled = true; const out = await send({op: 'invite', c: this.cid, guest: j.id}); if (out && out.error) this.say(out.error); this.poll(); };
        r.append(n, b); more.append(r);
      }
      more.append(mk('div', 'vc-hint', left.length ? 'Or say “invite the Reviewer”. Each one joins with a voice of its own.' : 'Everyone who can join is on the call.'));
      box.replaceChildren(...rows, more);
    }

    // ---- leaving
    async leave() {
      const r = await send({op: 'leave', c: this.cid});
      if (r && r.error && !/no call/i.test(r.error)) { this.say(r.error); }
      this.close();
    }
    close() {
      if (this.closed) return;
      this.closed = true;
      clearInterval(this.tick); clearInterval(this.poller); clearInterval(this.sender);
      try { if (this.proc) this.proc.onaudioprocess = null; } catch (e) { /* gone */ }
      if (this.stream) this.stream.getTracks().forEach(t => t.stop());
      for (const c of [this.mic, this.player]) if (c && c.state !== 'closed') c.close().catch(() => {});
      window.removeEventListener('message', this.onMessage); window.removeEventListener('resize', this.onResize);
      if (this.themeWatch) this.themeWatch.disconnect();
      this.root.remove();
      if (this.mini) { this.mini.remove(); this.mini = null; }
      if (current === this) current = null;
      if (typeof npRefresh === 'function' && npRefresh) npRefresh();
      if (this.before && document.contains(this.before) && this.before.focus) this.before.focus();
    }
  }

  // Returns: the "Haskap's voice" row for Settings' Voice card: the voices as a select (saved on
  //   change as voice.haskap_voice, {source, voice}) and Listen (a sample said on this computer;
  //   the voices install first when they are not yet). Settings places it; nothing else does.
  function haskapVoiceRow() {
    addStyle();
    const row = mk('div', 'vc-voice-row'); row.dataset.part = 'haskap-voice';
    const sel = mk('select'); sel.id = 'haskap-voice-' + Math.random().toString(36).slice(2, 7);
    const label = mk('label', null, 'Haskap’s voice'); label.htmlFor = sel.id;
    const listen = mk('button', 'ghost', 'Listen'); listen.type = 'button'; listen.dataset.part = 'haskap-voice-listen';
    const said = mk('span', 'vc-voice-said'); said.setAttribute('role', 'status');
    const voices = body => call('/api/voice/voices', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      .catch(() => ({error: 'Could not reach Haskap. Check it is still running, then try again.'}));
    call('/api/voice/voices').then(d => {
      for (const v of (d && d.voices) || []) { const o = mk('option', null, v.name + (v.sounds ? ' · ' + v.sounds : '')); o.value = v.id; sel.append(o); }
      if (d && d.haskap_voice) sel.value = d.haskap_voice.voice;
    }).catch(() => { said.textContent = 'The voices could not be read.'; });
    sel.onchange = async () => { const r = await voices({op: 'haskap_voice', voice: sel.value, source: 'local'});
      said.textContent = r.error || ('Haskap speaks with ' + r.name + ' on calls.'); };
    listen.onclick = async () => {
      listen.disabled = true; said.textContent = 'Saying a sample on this computer…';
      const r = await voices({op: 'listen', voice: sel.value}); listen.disabled = false;
      const sp = r && r.speech;
      if (sp && sp.state === 'installing') { said.textContent = 'Installing the voices first (' + Math.round((sp.done || 0) / 1048576) + ' of ' + Math.round((sp.total || 0) / 1048576) + ' MB). Try again in a moment.'; return; }
      if (!r || !r.audio) { said.textContent = (r && r.error) || 'It could not be said.'; return; }
      // Played with WebAudio (the page's rules load no media from data: addresses).
      try {
        const bin = atob(r.audio), bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const Ctx = window.AudioContext || window.webkitAudioContext, ctx = new Ctx();
        const node = ctx.createBufferSource(); node.buffer = await ctx.decodeAudioData(bytes.buffer);
        node.connect(ctx.destination); node.onended = () => ctx.close().catch(() => {}); node.start();
        said.textContent = '';
      } catch (e) { said.textContent = 'The browser did not play it.'; }
    };
    row.append(label, sel, listen, said);
    return row;
  }

  window.HaskapCall = {start, current: () => current, haskapVoiceRow, presentDeck};
})();
