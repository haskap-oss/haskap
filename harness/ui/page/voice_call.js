// harness/ui/page/voice_call.js
// Purpose: The voice call of a conversation with Haskap, in the Teams style the owner approved:
//   one call in three layouts (Gallery: a tile per member; Sharing: what a member shows fills the
//   stage and the tiles move to a strip; the Chat panel beside the call, with a People tab), a
//   top bar (title, timer, how many are on the call), a bottom bar (Mute, Captions, Shared,
//   People, Chat, Invite, Leave), the speaker's ring and sound bars, captions that name the
//   speaker, the pill when the person talks over a member, and the actions a member asks the
//   person to approve. Drawn with the page's theme tokens (every theme, light and dark).
//   Sharing: one share on the stage at a time, drawn by the chat's own renderers and only to look
//   at; a guest that wants to share raises its hand (a badge on its tile: "wants to show: ...",
//   with Show it / Not now when the person approves shares; "go ahead" and "not now" said work
//   too); who approves is the call's setting (People: Haskap approves, Ask me, Anyone can share);
//   later shares wait in order ("Next: ..."); the person can stop a share or show the plan
//   instead; a tap on the stage opens the item in the chat, the call going on small in a corner.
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
.vc-pointer{justify-self:center;font-size:12.5px;color:var(--link);display:flex;align-items:center;gap:6px}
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
.vc-tile.hand{border-color:var(--st-warning)}
.vc-hand{position:absolute;left:8px;right:8px;top:8px;display:flex;flex-wrap:wrap;align-items:center;gap:6px;padding:5px 8px;border-radius:10px;
  background:color-mix(in srgb,var(--st-warning) 14%,var(--raised));border:1px solid color-mix(in srgb,var(--st-warning) 45%,var(--line));font-size:12px;z-index:1}
.vc-hand-words{display:flex;align-items:center;gap:6px;min-width:0;flex:1 1 120px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.vc-hand-words svg{width:15px;height:15px;flex:none;fill:none;stroke:var(--st-warning);stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.vc-hand-acts{display:flex;gap:6px}.vc-hand-acts button{min-height:28px;padding:2px 10px;font-size:12px}
.vc-tile.hand .vc-state{display:none}
.vc-strip .vc-tile.hand{flex-basis:230px}
.vc-strip .vc-hand{top:4px;left:4px;right:4px;padding:3px 6px}.vc-strip .vc-hand-acts button{padding:1px 6px}
.vc-next{font-size:12px;color:var(--dim)}
.vc-canvas{cursor:zoom-in}.vc-shown{display:grid;gap:12px;min-width:0}
.vc-policy{display:grid;gap:6px;margin:4px 8px 8px;font-size:12.5px;color:var(--dim)}.vc-policy select{min-height:36px}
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
    hand: ['M8 13V6.5a1.5 1.5 0 0 1 3 0V12', 'M11 11V4.5a1.5 1.5 0 0 1 3 0V11', 'M14 11V5.5a1.5 1.5 0 0 1 3 0V13', 'M17 9.5a1.5 1.5 0 0 1 3 0V15a6 6 0 0 1-6 6h-1.5a6 6 0 0 1-4.6-2.2L4.6 15.6a1.6 1.6 0 0 1 2.4-2.1L8 14.6'],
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
      const item = {id: e.id, member: e.member, name: e.name, text: e.text, utterance: e.utterance, buf: null};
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
      const buf = await item.load;
      if (this.playing !== item) return;
      const done = () => { if (this.playing !== item) return; this.playing = null; this.played = Math.max(this.played, item.id); this.pump(); };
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
      const parts = v => (v ? [v.members, v.stage, v.requests, v.hands, v.queue, v.policy] : null);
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
      else if (e.type === 'stage') { if (e.stage) this.layout = 'share'; else if (this.layout === 'share') this.layout = 'gallery'; }
      else if (e.type === 'notice') this.say(e.text, 6000);
      else if (e.type === 'joined') this.say(e.name + ' joined the call', 3000);
      else if (e.type === 'left') this.say(e.name + ' left the call', 3000);
      else if (e.type === 'request') this.say(e.request.text + ' Approve it on the stage.', 5000);
      else if (e.type === 'hand' && this.view && this.view.policy === 'ask') this.say(e.hand.name + ' wants to show ' + e.hand.title + '. Say “go ahead” or “not now”.', 6000);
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
      const hand = (this.view.hands || []).find(h => h.member === m.id);
      if (hand) {
        t.classList.add('hand');
        const b = mk('div', 'vc-hand'); b.dataset.part = 'vc-hand'; b.dataset.hand = hand.id;
        const line = mk('span', 'vc-hand-words'); line.append(icon(ICONS.hand), document.createTextNode('wants to show: ' + hand.title));
        line.title = m.name + ' wants to show: ' + hand.title; b.append(line);
        if (this.view.policy === 'ask') {
          const answer = async ok => { b.querySelectorAll('button').forEach(x => { x.disabled = true; });
            const out = await send({op: 'hand', c: this.cid, hand: hand.id, approve: ok}); if (out && out.error) this.say(out.error); this.poll(); };
          const yes = mk('button', 'primary', 'Show it'); yes.type = 'button'; yes.dataset.vc = 'hand-approve'; yes.onclick = e => { e.stopPropagation(); answer(true); };
          const no = mk('button', 'ghost', 'Not now'); no.type = 'button'; no.dataset.vc = 'hand-decline'; no.onclick = e => { e.stopPropagation(); answer(false); };
          const row = mk('span', 'vc-hand-acts'); row.append(yes, no); b.append(row);
        }
        t.append(b);
        t.setAttribute('aria-label', t.getAttribute('aria-label') + ', wants to show ' + hand.title);
      }
      return t;
    }
    draw() {
      if (!this.view) return;
      const v = this.view, members = v.members || [];
      this.drawTime();
      this.countEl.textContent = members.length + ' on the call';
      this.ccPill.hidden = !this.captions;
      if (this.layout === 'share' && !v.stage) this.layout = 'gallery';
      const stage = this.stage; stage.textContent = ''; stage.append(this.pill);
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
        stage.append(box);
      }
      if (this.layout === 'share' && v.stage) {
        const strip = mk('div', 'vc-strip'); strip.dataset.part = 'vc-strip'; members.forEach(m => strip.append(this.tile(m)));
        stage.append(strip, this.shareView(v.stage));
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
    // One share at a time, drawn by the chat's own renderers (the Proposed plan card with its
    // graph and alternatives, page/plan.js; a run as its chat line and status, a change file by
    // file, page/entry_run.js; a Library file's card, page/library.js), and only to look at: the
    // drawing is inert, and a tap on it opens the item in the chat (the call goes on, small, in
    // the corner), where what it does goes through the conversation's own approval.
    toggleShare() {
      if (this.view && this.view.stage) { this.layout = this.layout === 'share' ? 'gallery' : 'share'; this.draw(); return; }
      this.takeOver();
    }
    // The person shows the plan, taking the stage over from whoever shares.
    takeOver() {
      send({op: 'share', c: this.cid, what: 'plan'}).then(r => { if (r && r.error) this.say(r.error); else { this.layout = 'share'; this.poll(); } });
    }
    stageKey(st) { return JSON.stringify([st.kind, st.run_id, st.file, st.share, st.at]); }
    shareView(st) {
      const box = mk('div', 'vc-share'); box.dataset.part = 'vc-share'; box.dataset.kind = st.kind;
      const head = mk('div', 'vc-share-head'); const who = mk('span');
      who.append(mk('b', null, st.by || ''), document.createTextNode((st.by === 'You' ? ' are' : ' is') + ' showing: ' + (st.title || '')));
      const btn = (label, part, fn) => { const b = mk('button', null, label); b.type = 'button'; b.dataset.vc = part; b.onclick = fn; return b; };
      head.append(who, mk('span', 'vc-sp'));
      const next = (this.view.queue || [])[0];
      if (next) { const n = mk('span', 'vc-next', 'Next: ' + next.name + ', ' + next.title); n.dataset.part = 'vc-next'; head.append(n); }
      head.append(btn('Open in chat', 'open-in-chat', () => this.openInChat(st)));
      if (st.member !== 'you') head.append(btn('Show the plan instead', 'take-over', () => this.takeOver()));
      head.append(btn(st.member === 'you' ? 'Stop sharing' : 'Stop showing', 'stop-share', () => send({op: 'unshare', c: this.cid}).then(() => this.poll())));
      head.append(btn('Full screen', 'full', () => { if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); else if (box.requestFullscreen) box.requestFullscreen().catch(() => {}); }));
      const canvas = mk('div', 'vc-canvas'); canvas.dataset.part = 'vc-canvas';
      canvas.title = 'Open it in the chat'; canvas.onclick = () => this.openInChat(st);
      box.append(head, canvas);
      if (st.point && (st.kind === 'plan' || st.kind === 'options')) {
        const p = mk('div', 'vc-pointer'); p.dataset.part = 'vc-pointer';
        const step = (st.steps || []).find(x => String(x.n) === String(st.point) || x.entry.toLowerCase() === String(st.point).toLowerCase());
        p.append(document.createTextNode('● ' + (st.by || '') + ' is pointing at '), mk('b', null, step ? step.entry : String(st.point)));
        canvas.append(p);
      }
      // The drawing is kept while the same share is on the stage (a graph keeps its state).
      const key = this.stageKey(st);
      if (!this.drawn || this.drawn.key !== key) { this.drawn = {key, node: mk('div', 'vc-shown')}; this.drawn.node.inert = true; this.render(this.drawn.node, st, key); }
      canvas.append(this.drawn.node);
      return box;
    }
    // Draws share st into node with the chat's renderers (inert: display only).
    async render(node, st, key) {
      node.dataset.part = 'vc-shown'; node.append(mk('div', 'dim', 'Loading…'));
      const current = () => this.drawn && this.drawn.key === key;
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
      if (current()) node.replaceChildren(...out);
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
      const pol = mk('label', 'vc-policy'); pol.dataset.part = 'vc-policy';
      const sel = mk('select'); sel.setAttribute('aria-label', 'Who approves a share');
      for (const [id, words] of [['haskap', 'Haskap approves'], ['ask', 'Ask me'], ['anyone', 'Anyone can share']]) { const o = mk('option', null, words); o.value = id; sel.append(o); }
      sel.value = this.view.policy || 'haskap';
      sel.onchange = async () => { const out = await send({op: 'share_policy', c: this.cid, policy: sel.value}); if (out && out.error) this.say(out.error); this.poll(); };
      pol.append(mk('span', null, 'When a guest wants to show something'), sel);
      box.replaceChildren(...rows, more, pol);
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

  window.HaskapCall = {start, current: () => current, haskapVoiceRow};
})();
