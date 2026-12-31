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
//   the item in the chat (the call goes on small in a corner) and draw. All ink is kept on its
//   anchor (the anchor and where it sits as fractions of the anchor's box), never in page
//   pixels, and laid out again when what it is on is resized or reflows. A slide shows a chat
//   item as a simple diagram, or as the real card (a picture made once) or the plan's graph
//   (vector); ink on a slide lands on the steps and rows measured in those pictures.
//   While a run lives in the conversation, Haskap can also put the run on the stage: its live
//   graph (page/graph.js over GET /api/entry-runs/<id>/graph, read on its own poll: steps move
//   in place, the working one pulses, a click shows the step's details), one of its deliverables
//   rendered as its kind (the chat's own viewer, page/conversation_run.js crShowInto) and its
//   pull request's card (page/run_cards.js crCard, read again every RUN_MS so it changes state
//   in place); ink anchors on the graph's steps (node:) and the deliverable's blocks (block:).
//   What is shown is the chat's own card, and its buttons work as they do there (the same
//   functions, the same questions first); what a card says to Haskap, and "Ask Haskap about it"
//   on a step, is asked of Haskap on the call.
//   The top bar says where the run is ("Running · step 2 of 4", page/conversation_run.js crStatus's words); an approval
//   or run change the person said, which Haskap said back and waits on, shows with Yes and No.
//   What a member does in the workspace shows on its tile, under its name (the call's poll gives
//   the running turn: harness.haskap_agents.activity running): "Reading page/plan.js", "Running
//   the tests", in the Timeline's words (page/new_planner.js NP_TL_WORDS) in place of "Thinking…";
//   a quieter second line while it speaks; "The tests failed" in the failed colour for FAIL_MS;
//   "Waiting for you · <what>" in the warning colour, with the tile's border, while it waits for
//   the person's yes (the Yes and No above answer it). The Chat panel shows each turn's Timeline,
//   with its own folds (npTimeline's o.compact), live at the poll's rate.
// Used by: the page, as one of its parts (harness.ui.server.page_script); page/composer.js starts it from
//   the composer's voice controls (window.HaskapCall.start(conversation id)). Talks to
//   /api/voice/call (harness.voice.call_route) and reads the conversation (/api/agents/c/<id>)
//   and its latest run (/api/entry-runs/<id>, its graph and deliverables).
//
// The microphone is recorded with WebAudio, turned into 16 kHz 16-bit pieces here and sent every
// SEND_MS; the server hears when someone talks (Silero VAD) and turns what was said into text on
// this computer. Each member's reply comes as clips, one per sentence, played in order as they
// arrive; the server is told which clip played. Talking over a member stops its clips at once,
// unless muted. A guest with something in its area raises a hand instead of speaking (its tile's
// state says "Hand raised", nothing else on the screen moves) and speaks when Haskap gives it the
// floor (harness.haskap_agents.floor). Everything said is in the chat (marked spoken, with the voice); Leave ends the
// call and the conversation goes on as chat. Nothing is kept in the browser.
(function () {
  'use strict';
  const RATE = 16000, SEND_MS = 200, POLL_MS = 300, RUN_MS = 2000;
  // How long a failed step is said on its member's tile (ms); a step that ended this short a time
  // ago (s) still shows its words, so the tile does not flick to "Thinking…" between steps.
  const FAIL_MS = 5000, BETWEEN_S = 2;
  const CSS = `
.vcall{position:fixed;inset:0;z-index:70;display:flex;flex-direction:column;background:var(--bg);color:var(--ink);
  padding-inline-start:env(safe-area-inset-left,0px);padding-inline-end:env(safe-area-inset-right,0px);font-size:14px}
.vcall[hidden]{display:none}
.vcall *{box-sizing:border-box}
.vcall button{font:inherit}
.vc-cb,.vc-x,.vc-tabs button,.vc-person button,.vc-share-head button{color:inherit}
.vcall button:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.vc-top{display:flex;align-items:center;gap:10px 12px;padding:10px 16px;border-bottom:1px solid var(--line);flex-wrap:wrap;min-width:0}
.vc-rec{width:9px;height:9px;border-radius:min(50%,var(--r-cap));background:var(--st-completed);flex:none}
.vc-title{font-weight:600;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:min(60vw,520px)}
.vc-time{color:var(--dim);font-size:13px;font-variant-numeric:tabular-nums}
.vc-sp{flex:1}
.vc-pill2{font-size:12px;color:var(--dim);border:1px solid var(--line);border-radius:var(--r-pill,999px);padding:3px 10px;white-space:nowrap}
.vc-body{flex:1;display:flex;min-height:0;position:relative}
.vc-stage{flex:1;min-width:0;display:flex;flex-direction:column;gap:12px;padding:14px;background:var(--panel);position:relative;overflow:auto}
.vc-grid{flex:1;display:grid;gap:12px;grid-template-columns:repeat(auto-fit,minmax(min(100%,240px),1fr));grid-auto-rows:minmax(130px,1fr);min-height:0}
.vc-tile{position:relative;background:var(--raised);border:2px solid var(--line-soft);border-radius:var(--r-card,14px);display:grid;place-items:center;min-height:120px;overflow:hidden;transition:border-color .2s,box-shadow .2s}
.vc-tile.speaking{border-color:var(--accent);box-shadow:0 0 0 4px var(--accent-ring)}
.vc-av{width:clamp(56px,9vw,92px);aspect-ratio:1;border-radius:min(50%,var(--r-cap));display:grid;place-items:center;font-weight:650;font-size:clamp(20px,3vw,32px);
  background:color-mix(in srgb,var(--accent) 16%,var(--raised));color:var(--ink);border:1px solid var(--line)}
.vc-av[data-kind=person]{background:color-mix(in srgb,var(--st-warning) 18%,var(--raised))}
.vc-av .mark{width:62%;height:62%;border-radius:0}
.vc-av[data-kind=guest]{border:2px solid var(--agent-color,var(--line));color:var(--agent-color,var(--ink));background:color-mix(in srgb,var(--agent-color,var(--accent)) 12%,var(--raised))}
.vc-av[data-avatar]{color:transparent;background:var(--agent-avatar) center/cover no-repeat,var(--raised)}
.vc-tile.speaking .vc-av{animation:vcPulse 1.2s ease-out infinite}
@keyframes vcPulse{0%{box-shadow:0 0 0 0 var(--accent-ring)}100%{box-shadow:0 0 0 16px transparent}}
.vc-name{position:absolute;inset-inline-start:10px;bottom:10px;display:flex;align-items:center;gap:7px;max-width:calc(100% - 20px);background:color-mix(in srgb,var(--bg) 82%,transparent);border:1px solid var(--line-soft);padding:3px 9px;border-radius:min(8px,var(--r-cap));font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.vc-name .v{color:var(--dim)}
.vc-state{position:absolute;inset-inline-end:10px;top:10px;font-size:11.5px;color:var(--dim);background:color-mix(in srgb,var(--bg) 82%,transparent);border:1px solid var(--line-soft);padding:2px 8px;border-radius:min(999px,var(--r-cap))}
.vc-tile.hand{border-color:var(--st-warning)}
/* What the member does now, under its name (two rows: the name, then the action with the app's
   working arcs); quieter while it speaks, the failed colour when a step failed, the warning colour
   (and the tile's border) while it waits for the person's yes. In the strip, cut short. */
.vc-name.two{display:grid;grid-template-columns:minmax(0,auto);row-gap:2px;padding-block:4px 5px;padding-inline:9px 10px;white-space:nowrap}
.vc-who{display:flex;align-items:center;gap:7px;min-width:0;overflow:hidden;text-overflow:ellipsis}
.vc-act{display:flex;align-items:center;gap:6px;min-width:0;font-size:12px;color:var(--ink);line-height:1.35}
.vc-act-w{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.vc-act > .ui-twin-mini{flex:none;width:12px;height:12px}
.vc-act > .ui-twin-mini .ui-arc-a{width:12px;height:12px}.vc-act > .ui-twin-mini .ui-arc-b{width:7px;height:7px}
.vc-act > .st-ic{flex:none;width:12px;height:12px}
.vc-act[data-tone=quiet]{color:var(--dim)}
.vc-act[data-tone=bad]{color:var(--st-failed);font-weight:600}
.vc-act[data-tone=wait]{color:var(--st-warning);font-weight:600}
.vc-tile.wait{border-color:var(--st-warning)}
.vc-tile.hand .vc-state{color:var(--ink);border-color:var(--st-warning);display:inline-flex;align-items:center;gap:4px}
.vc-hand-ico{width:13px;height:13px;flex:none;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}
.vc-bars{display:inline-flex;gap:2px;align-items:center;height:12px;flex:none}
.vc-bars i{width:2.5px;height:12px;background:var(--accent);border-radius:min(2px,var(--r-cap));animation:vcBar .8s ease-in-out infinite}
.vc-bars i:nth-child(2){animation-delay:.15s}.vc-bars i:nth-child(3){animation-delay:.3s}
@keyframes vcBar{0%,100%{transform:scaleY(.3)}50%{transform:scaleY(1)}}
.vc-invite-tile{background:transparent;border:2px dashed var(--line);color:var(--dim);cursor:pointer;display:flex;flex-direction:column;gap:6px;justify-content:center;align-items:center;border-radius:var(--r-card,14px);min-height:120px;padding:10px;text-align:center}
.vc-invite-tile small{color:var(--dim)}
.vc-strip{display:flex;gap:10px;overflow-x:auto;flex:none;padding-bottom:2px}
.vc-strip .vc-tile{flex:0 0 150px;height:96px;min-height:0}
.vc-strip .vc-av{width:44px;font-size:16px}
.vc-strip .vc-name{font-size:11.5px;inset-inline-start:6px;bottom:6px}
.vc-strip .vc-state{display:none}
.vc-strip .vc-tile.has-act{place-items:start center;padding-top:7px}
.vc-strip .vc-tile.has-act .vc-av{width:34px;font-size:13px}
.vc-strip .vc-name.two{padding:3px 7px 4px;max-width:calc(100% - 12px)}
.vc-strip .vc-name.two .v{display:none}
.vc-strip .vc-act{font-size:11px;gap:5px}
.vc-share{flex:1;min-height:240px;background:var(--raised);border-radius:var(--r-card,14px);border:1px solid var(--line);display:flex;flex-direction:column;overflow:hidden}
.vc-share-head{display:flex;align-items:center;gap:8px 10px;padding:8px 14px;border-bottom:1px solid var(--line-soft);font-size:12.5px;color:var(--dim);flex-wrap:wrap}
.vc-share-head b{color:var(--ink);font-weight:600}
.vc-share-head button{border:1px solid var(--line);background:transparent;border-radius:min(8px,var(--r-cap));padding:3px 10px;font-size:12px;cursor:pointer;min-height:28px}
.vc-canvas{flex:1;padding:16px;display:grid;align-content:start;gap:12px;overflow:auto;min-height:0}
.vc-pic{max-width:100%;max-height:60vh;justify-self:center;border-radius:min(10px,var(--r-cap));border:1px solid var(--line)}
.vc-cap{align-self:center;max-width:min(820px,100%);background:color-mix(in srgb,var(--bg) 88%,transparent);border:1px solid var(--line-soft);border-radius:min(12px,var(--r-cap));padding:8px 14px;font-size:15px;text-align:center;box-shadow:var(--shadow-sm)}
.vc-cap b{color:var(--link);font-weight:600;margin-inline-end:6px}
.vc-cap:empty{display:none}
.vc-pill{position:absolute;top:14px;left:50%;transform:translateX(-50%);z-index:3;background:var(--raised);border:1px solid var(--line);border-radius:min(999px,var(--r-cap));padding:6px 14px;font-size:12.5px;display:flex;gap:8px;align-items:center;max-width:calc(100% - 28px);box-shadow:var(--shadow-md)}
.vc-pill span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.vc-pill i{width:8px;height:8px;border-radius:min(50%,var(--r-cap));background:var(--st-completed);flex:none}
.vc-pill[hidden]{display:none}
.vc-voices{position:absolute;top:58px;left:50%;transform:translateX(-50%);z-index:4;width:min(560px,calc(100% - 28px));max-height:calc(100% - 80px);overflow:auto;background:var(--raised);border:1px solid var(--line);border-radius:min(14px,var(--r-cap));padding:6px 10px 12px;box-shadow:var(--shadow-md)}
.vc-voices .set-row{border:0}
.vc-voices-x{float:inline-end;margin-block:8px 0;margin-inline:0 6px}
.vc-reqs{display:grid;gap:8px}
.vc-req{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;padding:10px 12px;border:1px solid var(--accent-ring);background:var(--accent-soft);border-radius:min(12px,var(--r-cap))}
.vc-req p{margin:0;flex:1 1 220px;min-width:0}.vc-req small{display:block;color:var(--dim)}
.vc-req-acts{display:flex;gap:8px;flex-wrap:wrap}
.vc-panel{flex:0 0 340px;border-inline-start:1px solid var(--line);background:var(--raised);display:flex;flex-direction:column;min-height:0}
.vc-panel[hidden]{display:none}
.vc-ph{display:flex;align-items:center;gap:8px;padding:10px 14px;border-bottom:1px solid var(--line)}
.vc-ph b{flex:1}
.vc-tabs{display:flex;gap:4px}
.vc-tabs button,.vc-x{border:0;background:transparent;padding:4px 10px;border-radius:min(8px,var(--r-cap));font-size:12.5px;color:var(--dim);cursor:pointer;min-height:28px}
.vc-tabs button[aria-pressed=true]{background:var(--panel);color:var(--ink)}
.vc-msgs{flex:1;overflow:auto;padding:14px;display:flex;flex-direction:column;gap:12px;font-size:13.5px}
.vc-msg{max-width:100%;overflow-wrap:anywhere}
.vc-msg .who{font-weight:600;font-size:12.5px;display:flex;gap:6px;align-items:baseline;flex-wrap:wrap}
.vc-msg .who span{color:var(--dim);font-weight:400;font-size:11.5px}
.vc-msg.you{align-self:flex-end;max-width:85%;background:var(--bubble-me);border-radius:min(12px,var(--r-cap));padding:8px 11px}
.vc-msg .card{margin-top:6px;background:var(--panel);border:1px solid var(--line);border-radius:min(10px,var(--r-cap));padding:8px 10px;font-size:12.5px;color:var(--dim)}
.vc-sys{color:var(--dim);font-size:12px;text-align:center}
/* Each turn's Timeline in the Chat panel (the chat's own, page/new_planner.js npTimeline, compact),
   tighter to fit the panel. */
.vc-msgs .np-tl{margin:4px 0 4px;gap:2px}
.vc-msgs .np-tl-head{font-size:12.5px;min-height:26px;padding-block:3px;padding-inline:2px 6px;gap:6px}
.vc-msgs .np-tl-timer{font-size:12px}
.vc-msgs .np-rail{margin-block:0 2px;margin-inline:7px 0;padding-inline-start:12px}
.vc-msgs .np-step > .np-mk{inset-inline-start:-20px;top:5px}
.vc-msgs .np-step-line{font-size:12.5px;line-height:1.4;padding:2px 5px;gap:5px}
.vc-msgs .np-step-line .ui-chev{margin-top:3px}
.vc-msgs .np-line code{font-size:11.5px;padding:0 4px}
.vc-msgs .np-line .np-tl-m,.vc-msgs .np-line .np-tl-names{font-size:11.5px}
.vc-msgs .np-step-body{font-size:12px;gap:6px;padding:2px 0 6px}
.vc-msgs .np-term{font-size:11px}
.vc-msgs .np-term-head,.vc-msgs .np-term-body,.vc-msgs .np-term-foot{padding:5px 8px}
.vc-msgs .np-term-body{max-height:130px}
.vc-msgs .np-term-foot{font-size:11px}
.vc-msgs .np-step-body .er-diff-lines{max-height:200px;font-size:11px}
.vc-msgs .np-tl-changed{margin-block:0 2px;margin-inline:22px 0}
.vc-msgs .np-tl-chip-btn{white-space:normal;overflow-wrap:anywhere;text-align:start;max-width:100%;line-height:16px;padding:1px 7px}
.vc-msgs .np-tl-failed{padding:5px 8px}
.vc-msg .np-tl + .md{margin-top:2px}
.vc-compose{border-top:1px solid var(--line);padding:10px 12px;display:flex;gap:8px}
.vc-compose input{flex:1;min-width:0;min-height:38px;border:1px solid var(--line);border-radius:min(12px,var(--r-cap));background:var(--panel);color:var(--ink);padding:8px 12px;font:inherit}
.vc-people{flex:1;overflow:auto;padding:8px;display:grid;align-content:start;gap:2px}
.vc-person{display:flex;align-items:center;gap:10px;padding:8px;border-radius:min(10px,var(--r-cap))}
.vc-person .vc-av{width:34px;font-size:13px}
.vc-person .n{flex:1;min-width:0}.vc-person .n div:last-child{font-size:12px;color:var(--dim)}
.vc-person button{border:1px solid var(--line);background:transparent;border-radius:min(8px,var(--r-cap));padding:3px 10px;font-size:12px;cursor:pointer;min-height:28px}
.vc-more{margin:8px;border:1px solid var(--line);border-radius:min(12px,var(--r-cap));background:var(--panel)}
.vc-more>summary{list-style:none;display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;cursor:pointer;font-size:13px;font-weight:500}
.vc-more>summary::-webkit-details-marker{display:none}
.vc-chev{width:14px;height:14px;flex:none;transition:transform .15s;fill:none;stroke:currentColor;stroke-width:1.5}
.vc-more[open] .vc-chev{transform:rotate(180deg)}
.vc-more .vc-person{padding:6px 12px}
.vc-hint{font-size:12px;color:var(--dim);padding:0 12px 10px}
.vc-ctrl{display:flex;align-items:center;justify-content:center;gap:6px;padding:10px 12px calc(10px + env(safe-area-inset-bottom,0px));background:var(--raised);border-top:1px solid var(--line);flex-wrap:wrap}
.vc-cb{display:flex;flex-direction:column;align-items:center;gap:3px;min-width:62px;min-height:44px;padding:6px 8px;border:0;background:transparent;border-radius:min(10px,var(--r-cap));cursor:pointer;font-size:11.5px}
.vc-cb:hover{background:var(--panel)}
.vc-cb svg{width:21px;height:21px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.vc-cb[aria-pressed=true]{background:var(--accent-soft);color:var(--link)}
.vc-cb.off svg{color:var(--st-failed)}
.vc-cb:disabled{opacity:.5;cursor:default}
.vc-gap{flex:0 0 14px}
.vcall .vc-leave{background:var(--st-failed);color:var(--st-on);border:0;border-radius:min(10px,var(--r-cap));padding:10px 18px;font-weight:600;cursor:pointer;min-height:44px}
.vc-wait{flex:1;display:grid;place-items:center;align-content:center;gap:12px;padding:24px;text-align:center;color:var(--dim)}
.vc-wait progress{width:min(320px,80vw);height:6px;accent-color:var(--accent)}
.vc-acts{display:flex;flex-wrap:wrap;gap:10px;justify-content:center}
.vc-canvas{cursor:zoom-in}.vc-canvas.drawing{cursor:default}.vc-shown{display:grid;gap:12px;min-width:0}
/* (As high as what it shows, also where that is more than the stage: the ink lies over all of it.) */
.vc-canvas:has(> .vc-wrap){display:flex;flex-direction:column}.vc-wrap{position:relative;flex:1 0 auto}
.vc-ink{position:absolute;inset:0;width:100%;height:100%;border:0;background:transparent;pointer-events:none;z-index:2}
.vc-canvas.drawing .vc-ink{pointer-events:auto}
.vc-board{min-height:max(360px,100%);border-radius:min(10px,var(--r-cap));background:var(--raised);
  background-image:radial-gradient(color-mix(in srgb,var(--line) 70%,transparent) 1px,transparent 1px);background-size:22px 22px}
.vc-deck{display:block;width:100%;aspect-ratio:16/10;max-height:calc(100vh - 260px);min-height:220px;border:0;border-radius:min(10px,var(--r-cap));background:var(--bg)}
.vc-legend{display:inline-flex;gap:10px;align-items:center;font-size:12px;color:var(--dim)}
.vc-legend i{display:inline-block;width:9px;height:9px;border-radius:min(50%,var(--r-cap));margin-inline-end:4px;vertical-align:middle}
.vc-pages{display:inline-flex;align-items:center;gap:4px;font-size:12px;color:var(--dim)}
.vc-pages button{min-width:28px}
.vc-share-head button[aria-pressed=true]{background:var(--accent-soft);color:var(--link);border-color:var(--accent)}
.vc-present{display:grid;gap:8px}.vc-present .vc-deck{max-height:70vh}
.vc-mini{position:fixed;inset-inline-end:max(16px,env(safe-area-inset-right,0px));top:max(12px,env(safe-area-inset-top,0px));z-index:69;display:flex;align-items:center;gap:10px;
  max-width:calc(100vw - 32px);padding-block:8px;padding-inline:14px 10px;border-radius:min(999px,var(--r-cap));background:var(--raised);color:var(--ink);border:1px solid var(--line);box-shadow:var(--shadow-lg);font-size:13px}
.vc-mini > span:nth-child(2){min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.vc-voice-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px}
.vc-voice-row label{font-weight:500}.vc-voice-row select{min-width:0;max-width:100%;min-height:36px}
.vc-voice-said{flex-basis:100%;font-size:12.5px;color:var(--dim)}.vc-voice-said:empty{display:none}
.vc-run{display:inline-flex;align-items:center;gap:6px;color:var(--ink)}
.vc-run[hidden]{display:none}
.vc-run i{width:8px;height:8px;border-radius:min(50%,var(--r-cap));background:var(--st-running);flex:none}
.vc-run[data-wait] i{background:var(--st-warning)}.vc-run[data-state=ended] i{background:var(--st-completed)}
.vc-run[data-state=stopped] i,.vc-run[data-state=interrupted] i,.vc-run[data-state=not_started] i{background:var(--st-failed)}
.vc-rgraph-wrap{display:grid;gap:8px;min-width:0}
.vc-rgraph-hint{margin:0;color:var(--dim);font-size:12.5px}
.vc-rgraph{position:relative;display:flex;flex-direction:column;height:clamp(260px,calc(100dvh - 380px),600px);min-width:0;border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));overflow:hidden;background:var(--bg)}
.vc-shown .cr-card{margin-top:0}.vc-shown .cr-card-body{max-height:none;overflow:visible}
.vc-pr{min-width:0;background:var(--bg);border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));padding:12px 14px}
@media (max-width:900px){.vc-panel{position:absolute;inset:auto 0 0 0;height:58%;flex:none;border-inline-start:0;border-top:1px solid var(--line);z-index:4;box-shadow:var(--shadow-lg)}}
@media (max-width:560px){.vc-grid{grid-template-columns:minmax(0,1fr) minmax(0,1fr);grid-auto-rows:minmax(110px,1fr)}.vc-cb span{display:none}.vc-cb{min-width:42px;padding:6px 4px}.vc-ctrl{gap:4px;flex-wrap:nowrap}.vc-gap{display:none}.vc-top .vc-pill2+.vc-pill2{display:none}.vc-rgraph{height:clamp(240px,calc(100dvh - 330px),460px)}.vc-strip .vc-tile{flex-basis:110px}.vc-gap{flex-basis:4px}.vc-leave{padding:10px 14px}.vc-title{max-width:52vw}.vc-stage{padding:10px}}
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
  // A small raised hand (stroke drawing in the text colour) for a tile whose guest waits for the floor.
  const handIcon = () => { const s = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    s.setAttribute('viewBox', '0 0 24 24'); s.setAttribute('aria-hidden', 'true'); s.setAttribute('class', 'vc-hand-ico');
    s.innerHTML = '<path d="M8 13V5.5a1.5 1.5 0 0 1 3 0V11m0-6.5V3.5a1.5 1.5 0 0 1 3 0V11m0-6a1.5 1.5 0 0 1 3 0v7m0-4.5a1.5 1.5 0 0 1 3 0V15a7 7 0 0 1-7 7h-1a7 7 0 0 1-5.6-2.8L4.6 15a1.5 1.5 0 0 1 2.4-1.8L8 14.5"/>';
    return s; };
  const call = (path, opts) => (typeof api === 'function' ? api(path, opts) : fetch(path, opts).then(r => r.json()));
  // (What is read again every few seconds: index.html asking.)
  const again = path => call(typeof asking === 'function' ? asking(path) : path);
  const send = body => call('/api/voice/call', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
    .catch(e => { if (e && e.message === 'locked') throw e; return {error: T('Could not reach Haskap. Check it is still running, then try again.')}; });
  const raw = path => (typeof apiRaw === 'function' ? apiRaw(path) : fetch(path));
  function addStyle() { if (document.getElementById('vcall-css')) return; const s = mk('style'); s.id = 'vcall-css'; s.textContent = CSS; document.head.append(s); }
  // An agent's "waiting" is its rest state (ready, hearing the call), so its tile says "Listening";
  // "next" is an agent with words ready while another member has the floor.
  const STATES = {speaking: T('Speaking'), thinking: T('Thinking…'), waiting: T('Listening'), next: T('Up next'), listening: T('Listening'), muted: T('Muted'), hand: T('Hand raised')};

  // ---- what a member does, in a few words for its tile (the Timeline's words, present tense)
  // Commands known by what they are for: [pattern, while it runs, when it failed].
  const COMMANDS = [
    [/(^|[\s/])(pytest|py\.test|jest|vitest|mocha|tox|nox|phpunit|rspec)(\s|$)|\b(npm|pnpm|yarn|bun)\s+(run\s+)?test\b|\bgo\s+test\b|\bcargo\s+(test|nextest)\b|\bmake\s+(test|check)\b|-m\s+(pytest|unittest)\b|\bnode\s+--test\b|\bdotnet\s+test\b|\bmvn\s+test\b|\bgradlew?\s+test\b/, T('Running the tests'), T('The tests failed')],
    [/\b(npm|pnpm|yarn|bun)\s+(install|i|add|ci)\b|\bpip3?\s+install\b|-m\s+pip\s+install\b|\buv\s+(sync|add|pip\s+install)\b|\bpoetry\s+install\b/, T('Installing packages'), T('Installing packages failed')],
    [/\b(npm|pnpm|yarn|bun)\s+run\s+build\b|\bcargo\s+build\b|\bgo\s+build\b|\btsc\b|^make(\s|$)/, T('Building'), T('The build failed')],
    [/(^|[\s/])(ruff|eslint|flake8|pylint|mypy|prettier|black)(\s|$)/, T('Checking the code'), T('The code check failed')]];
  // Returns: the command's first word, without its folder, settings before it (A=1) or a "cd dir &&".
  function firstWord(cmd) {
    let c = String(cmd || '').trim().replace(/^(cd\s+\S+\s*(&&|;)\s*)+/, '');
    c = c.replace(/^([A-Za-z_][A-Za-z0-9_]*=\S*\s+)+/, '');
    return (c.split(/\s+/)[0] || '').split('/').pop();
  }
  // Returns: [while it runs, when it failed] for command cmd: the tests, an install, a build or a
  //   code check in plain words; else "Running <its first word>".
  function commandWords(cmd) {
    const c = String(cmd || '').trim().replace(/^(cd\s+\S+\s*(&&|;)\s*)+/, '');
    for (const [re, ing, bad] of COMMANDS) if (re.test(c)) return [ing, bad];
    const w = firstWord(cmd);
    return w ? [T('Running {command}', {command: w}), T('{command} failed', {command: w})] : [T('Running a command'), T('a command failed')];
  }
  // The kinds whose target is a workspace path: shown as its folder and file.
  const PATHS = new Set(['read', 'list', 'write', 'edit', 'delete', 'extract', 'archive', 'copy_in']);
  const shortPath = p => { const s = String(p || ''); if (/\s|:\/\//.test(s) || !s.includes('/')) return s; return s.split('/').filter(Boolean).slice(-2).join('/'); };
  const tlWords = kind => ((typeof NP_TL_WORDS !== 'undefined' && NP_TL_WORDS[kind]) || null);
  // Returns: what step a of list (its turn's steps) does, as its member's tile says it while it
  //   runs: "Searching for “veil”", "Reading page/ambient_background.js", "Running the tests";
  //   like steps in a row as the Timeline groups them ("Reading 3 files", "Editing 2 files").
  function actionWords(a, list) {
    if (a.kind === 'run') return commandWords(a.target)[0];
    const i = list.indexOf(a);
    let n = 1;
    const same = b => b && (a.group ? b.group === a.group : b.kind === a.kind);
    if (a.group || a.kind === 'edit' || a.kind === 'write') for (let j = i - 1; j >= 0 && same(list[j]); j--) n++;
    if ((a.kind === 'edit' || a.kind === 'write') && (a.files || []).length > n) n = a.files.length;
    const G = typeof NP_TL_GROUPS !== 'undefined' ? NP_TL_GROUPS : {};
    if (n > 1 && a.group && G[a.group]) {
      const [ing, , count] = G[a.group];
      return ing.split('{count}').join(count(n));
    }
    if (n > 1 && (a.kind === 'edit' || a.kind === 'write')) return a.kind === 'edit' ? plural(n, T('Editing {n} file', {n}), T('Editing {n} files', {n}))
      : plural(n, T('Writing {n} file', {n}), T('Writing {n} files', {n}));
    const target = PATHS.has(a.kind) ? shortPath(a.target) : String(a.target || '');
    // (The Timeline's own sentence, its target where the language puts it: page/new_planner.js.)
    if (tlWords(a.kind) || a.tool) return npTlSay(a.kind, a.tool, 'running', target);
    return target ? T('Using a tool {what}', {what: target}) : T('Using a tool');
  }
  // Returns: what a failed (or refused) step a says on its member's tile.
  function failedWords(a) {
    if (a.kind === 'run') { const [ing, bad] = commandWords(a.target); return a.state === 'refused' ? T('Refused: {what}', {what: ing}) : bad; }
    const target = PATHS.has(a.kind) ? shortPath(a.target) : String(a.target || '');
    if (a.state !== 'refused') {
      if (tlWords(a.kind) || a.tool) return npTlSay(a.kind, a.tool, 'failed', target);
      return target ? T('Could not use a tool {what}', {what: target}) : T('Could not use a tool');
    }
    // (Refused: its plain verb, NP_TL_WORDS' last two.)
    const w = tlWords(a.kind) || (a.tool ? npTlWords(a.kind, a.tool) : null);
    const what = w ? (target ? w[6].split('{what}').join(target) : w[7]) : (target ? T('use a tool {what}', {what: target}) : T('use a tool'));
    return T('Refused: {what}', {what});
  }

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
  // What the stage made, for tests and Troubleshooting: how many pictures of cards and graphs it
  // made for slides and how long each took (ms), and how long each new layout of ink took.
  const STATS = {pictures: 0, pictureMs: [], relayouts: 0, relayoutMs: []};
  const keepMs = (list, ms) => { list.push(Math.round(ms * 10) / 10); if (list.length > 50) list.shift(); };

  // ---- anchors: where Haskap's ink goes, by what it names (never coordinates)

  // Returns: how much of box a (left, top, width, height) lies inside box b, 0 to 1.
  function inside(a, b) {
    const w = Math.min(a.left + a.width, b.left + b.width) - Math.max(a.left, b.left);
    const h = Math.min(a.top + a.height, b.top + b.height) - Math.max(a.top, b.top);
    return a.width > 0 && a.height > 0 && w > 0 && h > 0 ? (w * h) / (a.width * a.height) : 0;
  }
  // Returns: the box of a plan step's own line (its entry and what it does), not the lines under it.
  function stepLine(li) {
    const range = document.createRange(); range.setStart(li, 0);
    const block = [...li.childNodes].find(n => n.nodeType === 1 && /^(DIV|P|UL|OL|SECTION|DETAILS)$/.test(n.tagName));
    if (block) range.setEndBefore(block); else range.selectNodeContents(li);
    const line = range.getBoundingClientRect();
    return line.width ? line : li.getBoundingClientRect();
  }
  // Returns: the box of plan node id's card (an entry, or a step's number) in the plan's graph
  //   inside holder (page/plan.js names each step's cards), when it is drawn there and mostly
  //   within the graph's view; else null, or with edge the place at the view's edge nearest to it.
  function graphCard(id, holder, edge) {
    const gbox = holder.querySelector('[data-part=plan-workflow-graph]'); if (!gbox) return null;
    let steps = [], cards = {};
    try { steps = JSON.parse(gbox.dataset.steps || '[]'); cards = JSON.parse(gbox.dataset.cards || '{}'); } catch (e) { return null; }
    const entry = /^\d+$/.test(id) ? steps[Number(id) - 1] : Object.keys(cards).find(k => k.toLowerCase() === id.toLowerCase());
    const view = (gbox.querySelector('.g-canvas') || gbox).getBoundingClientRect();
    const el = cards[entry] && gbox.querySelector('.g-node[data-node="' + window.CSS.escape(cards[entry]) + '"]'), r = el && el.getBoundingClientRect();
    if (!r || r.width <= 4 || r.height <= 4) return null;
    if (edge) {
      const w = Math.min(r.width, 56), h = Math.min(r.height, 56), into = (v, lo, hi) => Math.max(lo + 10, Math.min(v, hi - 10));
      return {left: into(r.left + (r.width - w) / 2, view.left, view.right - w), top: into(r.top + (r.height - h) / 2, view.top, view.bottom - h), width: w, height: h};
    }
    return inside(r, view) >= 0.6 ? r : null;
  }
  // Returns: the box of step id's card (its node id, its entry or name, or its number among the
  //   plan's steps; flow: the run's steps, GET /api/entry-runs/<id>) in the run's live graph
  //   shown in holder, when it is drawn there and mostly within the graph's view; else null.
  function runGraphNode(id, holder, flow) {
    const gbox = holder.querySelector('[data-part=vc-run-graph] .vc-rgraph'); if (!gbox) return null;
    const low = String(id).toLowerCase(), steps = (flow || []).filter(x => x.type !== 'person');
    const step = /^\d+$/.test(low) ? steps[Number(low) - 1]
      : steps.find(x => [x.id, x.entry, x.label].some(v => String(v || '').toLowerCase() === low) || String(x.id || '').toLowerCase().replace(/^s\d+-/, '') === low);
    const nid = window.CSS.escape(step ? step.id : id), view = gbox.getBoundingClientRect();
    let els = [...gbox.querySelectorAll('.g-node[data-node="wf:' + nid + '"]')];
    if (!els.length) els = [...gbox.querySelectorAll('.g-node')].filter(n => ((n.querySelector('.g-title') || {}).textContent || '').trim().toLowerCase() === low);
    for (const el of els) { const r = el.getBoundingClientRect(); if (r.width > 4 && r.height > 4 && inside(r, view) >= 0.6) return r; }
    return null;
  }
  // Returns: the blocks of the deliverable shown in holder, in reading order: each heading,
  //   paragraph, list item, table, picture or code block drawn (none inside another).
  function deliverableBlocks(holder) {
    const body = holder.querySelector('[data-part=vc-deliverable] [data-part=run-shown-body]'); if (!body) return [];
    const all = [...body.querySelectorAll('h1,h2,h3,h4,h5,h6,p,li,pre,table,img,blockquote,figure,video')].filter(x => x.getClientRects().length);
    return all.filter(x => !all.some(o => o !== x && o.contains(x)));
  }
  // Returns: the rows of a change's file f whose line numbers are lo to hi.
  function diffRows(f, lo, hi) {
    return [...f.querySelectorAll('[data-part=entry-run-diff-lines] > div')].filter(r => {
      const ns = r.querySelectorAll('.n'), n = Number((ns[1] && ns[1].textContent) || (ns[0] && ns[0].textContent) || 0);
      return n >= lo && n <= hi; });
  }
  // Returns: the box of a region of box r (what is shown), a slide or the whole of it, or null;
  //   title: the box of a slide's title, when known.
  function regionOf(at, r, title) {
    if (at === 'whole') return {...r, on: ''};
    if (/^slide:\d+$/.test(at)) return {x: r.x + 6, y: r.y + 6, w: r.w - 12, h: r.h - 12, on: ''};
    const m = /^region:(.+)$/.exec(at); if (!m) return null;
    const third = {x: r.w / 3, y: r.h / 3};
    const col = /left/.test(m[1]) ? 0 : /right/.test(m[1]) ? 2 : 1, row = /^top|title/.test(m[1]) ? 0 : /^bottom/.test(m[1]) ? 2 : 1;
    if (m[1] === 'top' || m[1] === 'bottom') return {x: r.x + 12, y: r.y + row * third.y + 8, w: r.w - 24, h: third.y - 16, on: ''};
    if (m[1] === 'left' || m[1] === 'right') return {x: r.x + col * third.x + 8, y: r.y + 12, w: third.x - 16, h: r.h - 24, on: ''};
    if (m[1] === 'title') return title ? {...title, on: 'title'} : {x: r.x + 24, y: r.y + 12, w: r.w - 48, h: Math.min(70, r.h / 7), on: ''};
    return {x: r.x + col * third.x + 8, y: r.y + row * third.y + 8, w: third.x - 16, h: third.y - 16, on: ''};
  }
  // Returns: the box {x, y, w, h, on} of anchor at in the ink layer's own pixels (ctx.wrap's), or
  //   null when what it names is not shown. ctx: {wrap, holder, canvas (the stage's view), deck
  //   (where the slide's title and pictures are in the deck frame), pictures (the deck's, with
  //   their regions), prefer (what it was on before: "graph", "step" or "card")}.
  //   A plan node is its card in the plan's graph while the graph shows it, else its step's line
  //   in the plan card, else (neither shown) the graph's edge nearest to it; lines or a file of a change are the diff's rows; on a slide, the same in
  //   the slide's picture of the graph or the card (their places measured when it was made). A
  //   region of what is shown, a slide; "whole": all that is shown. "on" says which it is.
  function anchorRect(at, ctx) {
    const {wrap, holder} = ctx;
    const box = wrap.getBoundingClientRect();
    const rel = (r, on) => ({x: r.left - box.left, y: r.top - box.top, w: r.width, h: r.height, on: on || ''});
    const deckEl = holder.querySelector('.vc-deck');
    if (deckEl) return deckAnchor(at, ctx, rel(deckEl.getBoundingClientRect()));
    let m = /^node:(.+)$/.exec(at);
    if (m) {
      // The run's live graph: the step's card in it.
      if (holder.querySelector('[data-part=vc-run-graph]')) { const g = runGraphNode(m[1], holder, ctx.flow); return g ? rel(g, 'graph') : null; }
      const items = [...holder.querySelectorAll('[data-part=plan-steps] li[data-entry]')];
      const hit = /^\d+$/.test(m[1]) ? items[Number(m[1]) - 1] : items.find(li => (li.dataset.entry || '').toLowerCase() === m[1].toLowerCase());
      const line = hit ? stepLine(hit) : null, card = graphCard(m[1], holder);
      if (card && line) {
        // Laid out again: on what it was on. First drawn: on the graph, unless the graph is out
        // of the stage's view while the step is in it.
        let on = ctx.prefer;
        if (on !== 'graph' && on !== 'step') { const seen = (ctx.canvas || wrap).getBoundingClientRect(); on = inside(card, seen) >= 0.6 || inside(line, seen) < 0.6 ? 'graph' : 'step'; }
        return on === 'graph' ? rel(card, 'graph') : rel(line, 'step');
      }
      if (card || line) return card ? rel(card, 'graph') : rel(line, 'step');
      // (Its card is out of the graph's view, and its line is not shown: at the graph's edge, towards it.)
      const off = graphCard(m[1], holder, true);
      return off ? {...rel(off, 'graph'), off: true} : null;
    }
    m = /^lines?:(?:(.+):)?(\d+)(?:-(\d+))?$/.exec(at);
    if (m) {
      const files = [...holder.querySelectorAll('[data-part=entry-run-diff-file]')];
      const f = m[1] ? files.find(x => x.dataset.path === m[1]) : files[0];
      const rows = f ? diffRows(f, Number(m[2]), Number(m[3] || m[2])) : [];
      if (!rows.length) return null;
      const r1 = rows[0].getBoundingClientRect(), r2 = rows[rows.length - 1].getBoundingClientRect();
      return rel({left: r1.left, top: r1.top, width: Math.max(r1.width, r2.width), height: r2.bottom - r1.top});
    }
    m = /^file:(.+)$/.exec(at);
    if (m) { const f = [...holder.querySelectorAll('[data-part=entry-run-diff-file]')].find(x => x.dataset.path === m[1]);
      const h = f && f.querySelector('.er-diff-fhead'); return h ? rel(h.getBoundingClientRect()) : null; }
    // A block of the deliverable shown: its nth heading, paragraph, list item, table or picture.
    m = /^block:(\d+)$/.exec(at);
    if (m) { const b = deliverableBlocks(holder)[Number(m[1]) - 1]; return b ? rel(b.getBoundingClientRect()) : null; }
    // A source of a report's Sources card shown (page/sources.js): its row in the list.
    m = /^source:(\d+)$/.exec(at);
    if (m) { const li = holder.querySelector('[data-part=sources-list] li[data-n="' + m[1] + '"]');
      return li ? rel(li.getBoundingClientRect()) : null; }
    return regionOf(at, rel((holder.querySelector('img.vc-pic,.vc-board') || holder).getBoundingClientRect()), null);
  }
  // Returns: the box of anchor at on the deck's slide shown (d: the deck frame's box), or null.
  function deckAnchor(at, ctx, d) {
    const a = ctx.deck || {}, pics = ctx.pictures || {};
    const title = a.title ? {x: d.x + a.title.x, y: d.y + a.title.y, w: a.title.w, h: a.title.h} : null;
    // A region r of the slide's picture of kind and form (its own pixels), in the ink layer's.
    const onPic = (kind, form, r) => {
      const p = (a.pics || []).find(x => x.kind === kind && x.form === form), pic = pics[kind + ' ' + form];
      if (!p || !pic || !r || !pic.w) return null;
      const k = p.w / pic.w;
      return {x: d.x + p.x + r[0] * k, y: d.y + p.y + r[1] * k, w: r[2] * k, h: r[3] * k, on: form};
    };
    const regions = (kind, form) => (pics[kind + ' ' + form] || {}).regions || {};
    let m = /^node:(.+)$/.exec(at);
    if (m) {
      for (const form of ctx.prefer === 'card' ? ['card', 'graph'] : ['graph', 'card']) {
        const r = onPic('plan', form, (regions('plan', form).node || {})[m[1].toLowerCase()]); if (r) return r;
      }
      return null;
    }
    m = /^lines?:(?:(.+):)?(\d+)(?:-(\d+))?$/.exec(at);
    if (m) {
      const lines = regions('change', 'card').lines || [], path = m[1] || (lines[0] && lines[0][0]);
      const lo = Number(m[2]), hi = Number(m[3] || m[2]), rows = lines.filter(l => l[0] === path && l[1] >= lo && l[1] <= hi);
      if (!rows.length) return null;
      const x = Math.min(...rows.map(l => l[2])), y = Math.min(...rows.map(l => l[3]));
      return onPic('change', 'card', [x, y, Math.max(...rows.map(l => l[2] + l[4])) - x, Math.max(...rows.map(l => l[3] + l[5])) - y]);
    }
    m = /^file:(.+)$/.exec(at);
    if (m) return onPic('change', 'card', (regions('change', 'card').file || {})[m[1]]);
    return regionOf(at, d, title);
  }

  // ---- ink kept on its anchor: where an element sits as fractions of its anchor's box
  //
  // Each element's customData.anc: {at, on (what the anchor was on), aw, ah (the anchor's size
  // then), fx, fy (its top left as fractions of the anchor's box), w0, h0, pts0, fs0 (its size,
  // points and font size then)}; with fit, its size follows the box (fw, fh: fractions of it: a
  // circle or box around, an underline); an arrow between two anchors also has to, ton, bw, bh,
  // tx, ty (its end on the other anchor's box). A label on an arrow: {bound, at, aw, fs0}. On a
  // slide everything scales with the slide (u: the anchor's width now over then); elsewhere words
  // keep their size and only move with the anchor.

  let idSeq = 0;
  const newId = () => 'hk' + Math.random().toString(36).slice(2, 9) + (++idSeq).toString(36);
  // Returns: the extent {w, h} of points.
  const extent = pts => ({w: Math.max(...pts.map(p => p[0])) - Math.min(...pts.map(p => p[0])), h: Math.max(...pts.map(p => p[1])) - Math.min(...pts.map(p => p[1]))});
  // Returns: where element e sits on its anchor (spec: {at, on, fit, to, ton}), by rectOf(at, on)
  //   (the anchor's box now), or null when an anchor is not shown.
  function anchorOf(e, spec, rectOf) {
    const a = rectOf(spec.at, spec.on); if (!a) return null;
    const pts = Array.isArray(e.points) && e.points.length ? e.points.map(p => [p[0], p[1]]) : null;
    const size = pts ? extent(pts) : {w: e.width || 0, h: e.height || 0};
    const out = {at: spec.at, on: a.on || '', aw: a.w, ah: a.h, fx: (e.x - a.x) / (a.w || 1), fy: (e.y - a.y) / (a.h || 1),
      w0: size.w, h0: size.h, pts0: pts, fs0: e.fontSize || null};
    if (spec.fit) Object.assign(out, {fit: true, fw: size.w / (a.w || 1), fh: size.h / (a.h || 1)});
    if (spec.to) {
      const b = rectOf(spec.to, spec.ton); if (!b || !pts) return null;
      const last = pts[pts.length - 1];
      Object.assign(out, {to: spec.to, ton: b.on || '', bw: b.w, bh: b.h, tx: (e.x + last[0] - b.x) / (b.w || 1), ty: (e.y + last[1] - b.y) / (b.h || 1)});
    }
    return out;
  }
  // Returns: element e laid out again on its anchor (anc) as shown now, or e as it is when its
  //   anchor is not shown. deck: on a slide (everything scales with it).
  function placeOn(e, anc, rectOf, deck) {
    const a = rectOf(anc.at, anc.on); if (!a) return e;
    const u = deck && anc.aw ? a.w / anc.aw : 1;
    const out = {...e, x: a.x + anc.fx * a.w, y: a.y + anc.fy * a.h, version: (e.version || 1) + 1, versionNonce: Math.floor(Math.random() * 2 ** 31)};
    const pts0 = anc.pts0;
    if (anc.to && pts0) {
      const b = rectOf(anc.to, anc.ton); if (!b) return e;
      const last = pts0[pts0.length - 1], dx = b.x + anc.tx * b.w - out.x, dy = b.y + anc.ty * b.h - out.y;
      out.points = pts0.map(([px, py]) => [Math.abs(last[0]) > 1 ? px * dx / last[0] : px * u, Math.abs(last[1]) > 1 ? py * dy / last[1] : py * u]);
    } else if (anc.fit) {
      const w = anc.fw * a.w, h = anc.fh * a.h;
      if (pts0) out.points = pts0.map(([px, py]) => [anc.w0 ? px * w / anc.w0 : px, anc.h0 ? py * h / anc.h0 : py]);
      else { out.width = w; out.height = h; }
    } else if (pts0) out.points = pts0.map(([px, py]) => [px * u, py * u]);
    else if (e.type !== 'text') { out.width = anc.w0 * u; out.height = anc.h0 * u; }
    if (e.type === 'text') {
      const fs = (anc.fs0 || e.fontSize || 16) * u, k = e.fontSize ? fs / e.fontSize : 1;
      Object.assign(out, {fontSize: fs, width: e.width * k, height: e.height * k}, e.baseline ? {baseline: e.baseline * k} : {});
    }
    if (out.points) { const s = extent(out.points); out.width = s.w; out.height = s.h; }
    return out;
  }
  // Returns: label t of arrow c (as laid out now) at the arrow's middle, its words scaled by u.
  function labelOn(t, c, u) {
    const p = c.points && c.points.length ? c.points : [[0, 0]], n = p.length;
    const mid = n % 2 ? p[(n - 1) / 2] : [(p[n / 2 - 1][0] + p[n / 2][0]) / 2, (p[n / 2 - 1][1] + p[n / 2][1]) / 2];
    const anc = (t.customData && t.customData.anc) || {}, fs = (anc.fs0 || t.fontSize || 14) * u, k = t.fontSize ? fs / t.fontSize : 1;
    const w = t.width * k, h = t.height * k;
    return {...t, fontSize: fs, width: w, height: h, x: c.x + mid[0] - w / 2, y: c.y + mid[1] - h / 2, version: (t.version || 1) + 1};
  }
  // Returns: elements laid out again on their anchors as shown now (labels with their arrows).
  function placeAll(elements, rectOf, deck) {
    const out = elements.map(e => { const anc = e.customData && e.customData.anc; return anc && !anc.bound ? placeOn(e, anc, rectOf, deck) : e; });
    const by = new Map(out.map(e => [e.id, e]));
    return out.map(e => {
      const anc = e.customData && e.customData.anc;
      if (!anc || !anc.bound || !e.containerId || !by.has(e.containerId)) return e;
      const c = by.get(e.containerId), ca = (c.customData && c.customData.anc) || {}, a = deck && ca.aw ? rectOf(ca.at, ca.on) : null;
      return labelOn(e, c, a ? a.w / ca.aw : 1);
    });
  }
  // Returns: "x,y,w,h" of an element, to tell whether it was moved.
  const where = e => [e.x, e.y, e.width, e.height].map(v => Math.round((Number(v) || 0) * 2) / 2).join(',');

  // Returns: {skeletons, anc} of ink action op: the Excalidraw element skeletons of its shape on
  //   its anchors (in color, with a small tag of who drew it), each with its id, and where each
  //   sits on its anchor (anc, by id); null when an anchor is not shown. Placement is fixed by the
  //   anchors' boxes: a circle and a box around, an underline below, a point arrow from the upper
  //   left, an arrow from one anchor's edge to the other's, a label to the right.
  function layoutOp(op, rectOf, color, name) {
    const a = rectOf(op.at, ''); if (!a) return null;
    const b = op.shape === 'arrow' ? rectOf(op.to, '') : null;
    if (op.shape === 'arrow' && !b) return null;
    const pad = 8, style = {strokeColor: color, backgroundColor: 'transparent', strokeWidth: 2, roughness: 1};
    const tag = (x, y) => ({type: 'text', x, y, text: name, fontSize: 12, strokeColor: color});
    const out = [];
    let main = null;
    if (op.shape === 'circle') { out.push(main = {type: 'ellipse', x: a.x - pad * 2, y: a.y - pad, width: a.w + pad * 4, height: a.h + pad * 2, ...style}); out.push(tag(a.x - pad * 2, a.y - pad - 16)); }
    else if (op.shape === 'box') { out.push(main = {type: 'rectangle', x: a.x - pad, y: a.y - pad, width: a.w + pad * 2, height: a.h + pad * 2, ...style}); out.push(tag(a.x - pad, a.y - pad - 16)); }
    else if (op.shape === 'underline') { out.push(main = {type: 'line', x: a.x, y: a.y + a.h + 3, points: [[0, 0], [a.w, 0]], ...style, strokeWidth: 3}); out.push(tag(a.x, a.y + a.h + 6)); }
    else if (op.shape === 'point') { const ex = a.x - 4, ey = a.y + a.h / 2, sx = Math.max(4, ex - 70), sy = Math.max(4, ey - 44);
      out.push({type: 'arrow', x: sx, y: sy, points: [[0, 0], [ex - sx, ey - sy]], endArrowhead: 'arrow', ...style}); out.push(tag(sx, sy - 16)); }
    else if (op.shape === 'label') out.push({type: 'text', x: a.x + a.w + 10, y: a.y + Math.max(0, a.h / 2 - 10), text: op.label + ' · ' + name, fontSize: 16, strokeColor: color});
    else if (op.shape === 'arrow') {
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
      main = {type: 'arrow', x: s.x, y: s.y, points, endArrowhead: 'arrow', ...style};
      if (op.label) main.label = {text: op.label, fontSize: 14, strokeColor: color};
      out.push(main, tag(s.x, s.y - 18));
    }
    if (op.label && op.shape !== 'label' && op.shape !== 'arrow') out.push({type: 'text', x: a.x + a.w + 14, y: a.y, text: op.label, fontSize: 14, strokeColor: color});
    // Each kept on its anchor: the shape around or under it sized by it; the arrow between two
    // anchors from one to the other; the rest (tags, words, a pointer) beside it.
    const at = {...a}, to = b ? {...b} : null;
    const fixed = (x, on) => (x === op.at ? at : x === op.to ? to : rectOf(x, on));
    const anc = {};
    for (const k of out) {
      k.id = newId();
      const spec = {at: op.at, on: a.on, fit: k === main && op.shape !== 'arrow' && op.shape !== 'point', to: k === main && op.shape === 'arrow' ? op.to : '', ton: b ? b.on : ''};
      const where2 = anchorOf(k, spec, fixed);
      if (where2) anc[k.id] = where2;
    }
    return {skeletons: out, anc};
  }

  // ---- pictures of the real cards and the plan's graph, for slides
  //
  // A slide shows an item of the chat as a simple diagram ([[embed plan]]), or as the real thing:
  // the plan's graph as vector ([[embed plan graph]]: its SVG, page/graph.js exportSvg, cleaned in
  // the deck frame), or a picture of the card ([[embed plan card]], change card, run card: the
  // chat's own card drawn out of sight, copied with its styles into an SVG foreignObject and
  // drawn once into a PNG). Each is made once per item and version (and theme), kept in PICTURES:
  // paging, and showing the deck again, use it as made. Where each step, row and file is on it is
  // measured when it is made (its regions, in its own pixels), so ink lands on them on the slide.

  const PICTURES = new Map(), CARD_W = 760, CARD_MAX_H = 1400;
  // Returns: a short hash of text (FNV-1a), for the version of what a picture shows.
  const hash = text => { let h = 0x811c9dc5; const s = String(text); for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193); } return (h >>> 0).toString(36); };
  // The computed styles a card's picture keeps (what draws it), and those its children inherit.
  const LOOK = ('display position top right bottom left float clear z-index box-sizing width height min-width min-height max-width max-height '
    + 'margin-top margin-inline-end margin-bottom margin-inline-start padding-top padding-inline-end padding-bottom padding-inline-start '
    + 'border-top-width border-inline-end-width border-bottom-width border-inline-start-width border-top-style border-inline-end-style border-bottom-style border-inline-start-style '
    + 'border-top-color border-inline-end-color border-bottom-color border-inline-start-color border-start-start-radius border-start-end-radius border-end-end-radius border-end-start-radius '
    + 'overflow-x overflow-y flex-direction flex-wrap flex-grow flex-shrink flex-basis order justify-content align-items align-content align-self justify-items justify-self '
    + 'row-gap column-gap grid-template-columns grid-template-rows grid-auto-flow grid-auto-rows grid-auto-columns grid-column-start grid-column-end grid-row-start grid-row-end '
    + 'vertical-align color font-family font-size font-weight font-style font-variant-numeric line-height letter-spacing word-spacing text-align '
    + 'text-decoration-line text-decoration-color text-decoration-style text-decoration-thickness text-underline-offset text-transform text-indent text-overflow '
    + 'white-space overflow-wrap word-break tab-size list-style-type list-style-position background-color background-image opacity box-shadow visibility '
    + 'transform transform-origin fill stroke stroke-width stroke-linecap stroke-linejoin stroke-dasharray fill-opacity stroke-opacity').split(' ');
  const INHERITED = new Set(('color font-family font-size font-weight font-style font-variant-numeric line-height letter-spacing word-spacing text-align '
    + 'text-transform text-indent white-space overflow-wrap word-break tab-size list-style-type list-style-position visibility fill stroke stroke-width '
    + 'stroke-linecap stroke-linejoin fill-opacity stroke-opacity').split(' '));
  // Tags the browser's own sheet styles (their inherited values are always written).
  const UA = /^(H[1-6]|B|STRONG|SMALL|CODE|PRE|KBD|SAMP|A|BUTTON|INPUT|SELECT|TEXTAREA|SUB|SUP|EM|I|MARK|SUMMARY|TH|DT|LABEL)$/;
  // Returns: a copy of node src for a picture: each element with its computed look inlined (and
  //   nothing it does: no image from elsewhere, no frame), or null for what is not drawn.
  function lookCopy(src, parent) {
    if (src.nodeType === 3) return src.cloneNode(false);
    if (src.nodeType !== 1 || /^(SCRIPT|STYLE|IFRAME|OBJECT|EMBED|VIDEO|AUDIO|CANVAS|TEMPLATE)$/.test(src.tagName)) return null;
    if (src.tagName === 'IMG' && !/^data:image\//.test(src.getAttribute('src') || '')) return null;
    const cs = getComputedStyle(src);
    if (cs.display === 'none') return null;
    const out = src.cloneNode(false);
    for (const a of [...out.attributes]) if (/^on/i.test(a.name) || a.name === 'id' || (a.name === 'href' && src.tagName !== 'A')) out.removeAttribute(a.name);
    if (src.tagName === 'A') out.removeAttribute('href');
    let css = '';
    const always = !parent || UA.test(src.tagName);
    for (const p of LOOK) {
      const v = cs.getPropertyValue(p);
      if (!v || (!always && INHERITED.has(p) && parent.getPropertyValue(p) === v) || (p === 'background-image' && /url\(/.test(v))) continue;
      css += p + ':' + v + ';';
    }
    out.setAttribute('style', css);
    if (src.tagName === 'INPUT' && src.checked) out.setAttribute('checked', '');
    for (const c of src.childNodes) { const k = lookCopy(c, cs); if (k) out.append(k); }
    return out;
  }
  const FONTS = new Map();
  // Returns: the page's @font-face rules for families (lower case), their fonts inlined as data:
  //   addresses (a picture loads nothing), read once each.
  async function fontsFor(families) {
    const out = [];
    for (const fam of families) {
      if (!FONTS.has(fam)) {
        FONTS.set(fam, (async () => {
          const rules = [];
          for (const sheet of document.styleSheets) {
            let list = []; try { list = sheet.cssRules || []; } catch (e) { continue; }
            for (const r of list) {
              if (!(r instanceof CSSFontFaceRule) || r.style.getPropertyValue('font-family').replace(/["']/g, '').trim().toLowerCase() !== fam) continue;
              let css = r.cssText;
              for (const m of [...css.matchAll(/url\(["']?([^"')]+)["']?\)/g)]) {
                if (m[1].startsWith('data:')) continue;
                try {
                  const buf = new Uint8Array(await (await fetch(m[1], {cache: 'force-cache'})).arrayBuffer());
                  let bin = ''; for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode.apply(null, buf.subarray(i, i + 0x8000));
                  css = css.split(m[0]).join('url("data:font/woff2;base64,' + btoa(bin) + '")');
                } catch (e) { css = ''; }
              }
              if (css) rules.push(css);
            }
          }
          return rules.join('\n');
        })());
      }
      out.push(await FONTS.get(fam));
    }
    return out.join('\n');
  }
  const twoFrames = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
  // Returns: {png (a Blob), w, h, regions} of card node: drawn out of sight at CARD_W, measured by
  //   measure(node, box) (its regions, in its own pixels from its top left), copied with its look
  //   into an SVG foreignObject and drawn into a PNG at twice its size; null when the browser did
  //   not draw it.
  async function cardPicture(node, measure) {
    const hold = mk('div'); hold.setAttribute('aria-hidden', 'true'); hold.inert = true;
    hold.style.cssText = 'position:fixed;left:-100000px;top:0;width:' + CARD_W + 'px;pointer-events:none;contain:layout paint';
    node.style.margin = '0'; hold.append(node); document.body.append(hold);
    try {
      await document.fonts.ready; await twoFrames();
      const box = node.getBoundingClientRect(), w = CARD_W, h = Math.min(CARD_MAX_H, Math.ceil(box.height));
      const rect = r => [r.left - box.left, r.top - box.top, r.width, r.height].map(v => Math.round(v * 10) / 10);
      const regions = measure(node, rect, h);
      const copy = lookCopy(node, null);
      copy.style.margin = '0';
      const families = new Set();
      for (const e of [node, ...node.querySelectorAll('*')]) { const f = getComputedStyle(e).fontFamily.split(',')[0].replace(/["']/g, '').trim().toLowerCase(); if (f) families.add(f); }
      const wrap = document.createElementNS('http://www.w3.org/1999/xhtml', 'div');
      wrap.setAttribute('style', 'width:' + w + 'px;height:' + h + 'px;overflow:hidden'); wrap.append(copy);
      const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="' + w + '" height="' + h + '" viewBox="0 0 ' + w + ' ' + h + '"><style>'
        + (await fontsFor([...families].slice(0, 4))).replace(/<\//g, '<\\/') + '</style><foreignObject x="0" y="0" width="' + w + '" height="' + h + '">'
        + new XMLSerializer().serializeToString(wrap) + '</foreignObject></svg>';
      const img = new Image();
      img.src = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
      await img.decode();
      const k = 2, c = document.createElement('canvas'); c.width = w * k; c.height = h * k;
      const ctx = c.getContext('2d'); ctx.scale(k, k); ctx.drawImage(img, 0, 0, w, h);
      const png = await new Promise((res, rej) => { try { c.toBlob(b => (b ? res(b) : rej(new Error('not drawn'))), 'image/png'); } catch (e) { rej(e); } });
      c.width = c.height = 0;
      return {png, w, h, regions};
    } catch (e) { return null; } finally { hold.remove(); }
  }
  // Returns: the regions of a plan card: each step's line, by its entry and by its number.
  function planRegions(node, rect) {
    const out = {node: {}};
    [...node.querySelectorAll('[data-part=plan-steps] li[data-entry]')].forEach((li, i) => {
      const r = rect(stepLine(li)); out.node[String(i + 1)] = r;
      const e = (li.dataset.entry || '').toLowerCase(); if (e && !out.node[e]) out.node[e] = r;
    });
    return out;
  }
  // Returns: the regions of a change's card: each file's head (by its path) and each row (by its
  //   path and line number), those within height h.
  function changeRegions(node, rect, h) {
    const out = {lines: [], file: {}};
    for (const f of node.querySelectorAll('[data-part=entry-run-diff-file]')) {
      const p = f.dataset.path || '', head = f.querySelector('.er-diff-fhead');
      if (head) { const r = rect(head.getBoundingClientRect()); if (r[1] < h) out.file[p] = r; }
      for (const row of f.querySelectorAll('[data-part=entry-run-diff-lines] > div')) {
        const ns = row.querySelectorAll('.n'), n = Number((ns[1] && ns[1].textContent) || (ns[0] && ns[0].textContent) || 0);
        const r = rect(row.getBoundingClientRect()); if (n && r[1] + r[3] <= h) out.lines.push([p, n, ...r]);
      }
    }
    return out;
  }
  // Returns: the workflow a plan's card shows (the one chosen on it, else the first that can run).
  function planFlow(cid, f) {
    const flows = (f && f.workflows) || [], ch = typeof hostPlanChoices === 'object' && hostPlanChoices.get ? hostPlanChoices.get(cid) : null;
    return flows.find(w => ch && w.id === ch.workflow && w.current) || flows.find(w => w.current) || null;
  }
  // Returns: picture key's promise, made by make() once (a failure is not kept, so it is tried
  //   again the next time).
  function picture(key, make) {
    if (!PICTURES.has(key)) {
      const t0 = performance.now();
      const p = make().then(pic => { if (!pic) { PICTURES.delete(key); return null; } STATS.pictures += 1; keepMs(STATS.pictureMs, performance.now() - t0); return pic; },
        () => { PICTURES.delete(key); return null; });
      PICTURES.set(key, p);
      while (PICTURES.size > 24) PICTURES.delete(PICTURES.keys().next().value);
    }
    return PICTURES.get(key);
  }
  // Returns: the picture of the real thing a slide embeds (kind plan, change or run; form card,
  //   or graph for the plan), made once for what it shows now and the theme; null when there is
  //   nothing to show or it could not be drawn (the slide shows the simple diagram).
  async function embedPicture(cid, kind, form, conv, theme) {
    const t = hash(JSON.stringify(theme));
    if (kind === 'plan') {
      const f = await call('/api/agents/c/' + encodeURIComponent(cid) + '/plan').catch(() => null);
      if (!f || f.error || !conv.task) return null;
      if (form === 'graph') {
        const w = planFlow(cid, f); if (!w || !w.graph || !window.HaskapGraph || !window.HaskapGraph.exportSvg) return null;
        return picture(['plan graph', cid, hash(JSON.stringify(w.graph)), t].join(':'), async () => {
          const hold = mk('div'); hold.setAttribute('aria-hidden', 'true');
          hold.style.cssText = 'position:fixed;left:-100000px;top:0;width:960px;height:600px;visibility:hidden;pointer-events:none';
          document.body.append(hold);
          const gk = 'stage-picture-' + cid + '-' + (++idSeq);
          try {
            window.HaskapGraph.mountGraph(hold, w.graph, {key: gk, preview: true, poll: false, fill: true});
            for (let i = 0; i < 100 && !(window.HaskapGraph.state(gk) || {}).bounds; i++) await new Promise(r => setTimeout(r, 30));
            const g = await window.HaskapGraph.exportSvg(gk, {dark: theme.dark});
            if (!g) return null;
            // Each step's card in the drawing: by entry and by number.
            const node = {}, steps = (f.steps || []).map(s => s.entry);
            for (const n of w.workflow.nodes || []) { const b = g.boxes['wf:' + n.id]; if (n.entry && b && !node[n.entry.toLowerCase()]) node[n.entry.toLowerCase()] = b; }
            steps.forEach((e, i) => { if (node[String(e).toLowerCase()]) node[String(i + 1)] = node[String(e).toLowerCase()]; });
            return {svg: g.svg, w: g.width, h: g.height, alt: T('The plan’s workflow graph'), regions: {node}};
          } finally { window.HaskapGraph.unmount(gk); hold.remove(); }
        });
      }
      if (typeof hostPlanCard !== 'function') return null;
      return picture(['plan card', cid, hash(JSON.stringify([f, conv.task, conv.alternatives])), t].join(':'), async () => {
        const card = hostPlanCard(conv, {say: () => {}, scope: 'picture', picture: true}); card.removeAttribute('id');
        await card.filled;
        // What the slide shows of it: the plan, not what is done with it.
        card.querySelectorAll('.plan-acts,[data-part=plan-start-said],[data-part=plan-blocked],[data-part=plan-step-install],[data-part=plan-alternative],[data-part=plan-runs]').forEach(n => n.remove());
        const pic = await cardPicture(card, planRegions);
        return pic && {...pic, alt: T('The proposed plan')};
      });
    }
    const run = (conv.runs || []).slice(-1)[0]; if (!run) return null;
    const rid = encodeURIComponent(run.run_id);
    if (kind === 'change') {
      const ch = await call('/api/entry-runs/' + rid + '/change').catch(() => null);
      const files = (ch && ch.files) || []; if (!files.length || typeof erDiffFile !== 'function') return null;
      return picture(['change card', run.run_id, hash(JSON.stringify(files)), t].join(':'), async () => {
        const box = mk('div'); box.style.cssText = 'display:grid;gap:12px;background:var(--bg);padding:8px;border-radius:min(12px,var(--r-cap))';
        files.forEach(f => box.append(erDiffFile(f)));
        const pic = await cardPicture(box, changeRegions);
        return pic && {...pic, alt: T('The run’s change')};
      });
    }
    const v = await call('/api/entry-runs/' + rid).catch(() => null);
    if (!v || v.error || typeof hostPlanStarted !== 'function') return null;
    return picture(['run card', run.run_id, hash(JSON.stringify([run, v.state, v.status, v.steps, v.deliverables])), t].join(':'), async () => {
      const box = mk('div'); box.style.cssText = 'display:grid;gap:8px;background:var(--bg);padding:8px;border-radius:min(12px,var(--r-cap))';
      box.append(hostPlanStarted(run));
      if (typeof erStatus === 'function') { const line = mk('div', 'er-status'); erStatus(line, v, {steps: {}, all: []}, mk('span'), () => {}); box.append(line); }
      const pic = await cardPicture(box, () => ({}));
      return pic && {...pic, alt: T('The run')};
    });
  }

  // Returns: what a deck's embed marks describe ({plan: {steps}, change: {files}, run, pictures:
  //   {"<kind> <form>": picture}}), read from the conversation (its plan, its latest run and that
  //   run's change) only when it embeds them; theme: the colours the pictures are drawn in.
  async function deckEmbeds(cid, markdown, theme) {
    const marks = [...String(markdown || '').matchAll(/\[\[\s*embed\s+(plan|change|run)(?:\s+(card|graph))?\s*\]\]/gi)].map(m => [m[1].toLowerCase(), (m[2] || '').toLowerCase()]);
    const want = new Set(marks.map(m => m[0]));
    if (!want.size) return {};
    const conv = await call('/api/agents/c/' + encodeURIComponent(cid)).catch(() => null) || {};
    const out = {pictures: {}};
    if (want.has('plan')) out.plan = {steps: (conv.plan || []).map((s, i) => ({n: i + 1, entry: s.entry, does: s.does || ''}))};
    const run = (conv.runs || []).slice(-1)[0];
    if (run && want.has('run')) { const v = await call('/api/entry-runs/' + encodeURIComponent(run.run_id)).catch(() => ({})); out.run = {title: run.workflow || run.run_id, state: v.state || ''}; }
    if (run && want.has('change')) { const ch = await call('/api/entry-runs/' + encodeURIComponent(run.run_id) + '/change').catch(() => ({}));
      out.change = {files: (ch.files || []).map(f => ({path: f.path, added: f.added, removed: f.removed}))}; }
    const forms = [...new Set(marks.filter(m => m[1]).map(m => m[0] + ' ' + m[1]))];
    const made = await Promise.all(forms.map(k => embedPicture(cid, k.split(' ')[0], k.split(' ')[1], conv, theme || {}).catch(() => null)));
    forms.forEach((k, i) => { if (made[i]) out.pictures[k] = made[i]; });
    return out;
  }

  // Presents a deck again, outside a call (a deck card of the chat): its slides in the theme, in
  //   a dialog, paged with its arrows and keys. Returns: the dialog's close.
  function presentDeck(cid, deck) {
    addStyle();
    const open = typeof sheet === 'function' ? sheet(deck.title || T('Slides'), 'wide') : null;
    const body = open ? open.body : document.body;
    const box = mk('div', 'vc-present'); box.dataset.part = 'vc-present';
    const f = mk('iframe', 'vc-deck'); f.setAttribute('sandbox', 'allow-scripts'); f.title = deck.title || T('Slides');
    const said = mk('p', 'dim'); said.setAttribute('role', 'status');
    box.append(f, said); body.append(box);
    const listen = async e => {
      if (e.source !== f.contentWindow || !e.data) return;
      if (e.data.type === 'ready') { const t = Call.prototype.themeVars.call({});
        f.contentWindow.postMessage({type: 'deck', markdown: deck.markdown, slide: 1, vars: t.vars, dark: t.dark, embeds: await deckEmbeds(cid, deck.markdown, t)}, '*'); }
      else if (e.data.type === 'slide') said.textContent = T('Slide {n} of {count}', {n: e.data.slide, count: e.data.total});
    };
    window.addEventListener('message', listen);
    f.src = '/stage-frame/deck.html';
    if (open) { const ok = mk('button', 'primary', T('Close')); ok.type = 'button'; ok.onclick = () => { window.removeEventListener('message', listen); open.close(); }; open.foot.append(ok); }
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
      this.inks = {}; this.pendingOps = {}; this.afterCues = {}; this.drawing = false; this.slideNow = 1;
      // The ink's layout: each scene or layout sent to the ink frame is a generation (layoutGen);
      // where each element was last laid out (placedAt: id -> "x,y,w,h"), to tell the person moved
      // it; the deck's slide as its frame measured it (deckAnchors) and its pictures (deckPictures).
      this.layoutGen = 0; this.placedAt = new Map(); this.deckAnchors = null; this.deckPictures = {};
      this.onMessage = e => this.message(e); window.addEventListener('message', this.onMessage);
      // The page's size or theme changed: the ink is laid out again once it settles (debounced).
      this.onResize = () => { this.relayoutDue = true; clearTimeout(this.fitTimer); this.fitTimer = setTimeout(() => this.refit(), 120); };
      window.addEventListener('resize', this.onResize);
      this.themeWatch = new MutationObserver(this.onResize);
      this.themeWatch.observe(document.documentElement, {attributes: true, attributeFilter: ['data-theme', 'style', 'class']});
      this.chunks = []; this.closed = false; this.caption = null; this.youCaption = null; this.conv = null;
      // The conversation's latest run (runId) and each run read (runViews: GET /api/entry-runs/<id>),
      // read every RUN_MS: the top bar's status, a shown pull request's card, the graph's steps.
      this.runId = ''; this.runViews = {}; this.convAt = 0; this.prSig = ''; this.graphKey = '';
      this.before = document.activeElement;
      this.build();
    }

    // ---- the frame
    build() {
      const root = this.root = mk('div', 'vcall'); root.dataset.part = 'voice-call';
      root.setAttribute('role', 'dialog'); root.setAttribute('aria-modal', 'true'); root.setAttribute('aria-label', T('Voice call'));
      root.tabIndex = -1;
      const top = mk('div', 'vc-top'); top.dataset.part = 'vc-top';
      this.titleEl = mk('span', 'vc-title', T('Voice call')); this.timeEl = mk('span', 'vc-time', '0:00'); this.timeEl.dataset.part = 'vc-timer';
      this.countEl = mk('span', 'vc-pill2', ''); this.countEl.dataset.part = 'vc-count';
      this.ccPill = mk('span', 'vc-pill2', T('Captions on'));
      // Where the conversation's run is, in the run's own words ("Running · step 2 of 4").
      this.runEl = mk('span', 'vc-pill2 vc-run'); this.runEl.dataset.part = 'vc-run-status'; this.runEl.hidden = true;
      const rec = mk('span', 'vc-rec'); rec.setAttribute('aria-hidden', 'true');
      top.append(rec, this.titleEl, this.timeEl, this.runEl, mk('span', 'vc-sp'), this.countEl, this.ccPill);
      const body = mk('div', 'vc-body');
      this.stage = mk('div', 'vc-stage'); this.stage.dataset.part = 'vc-stage';
      this.pill = mk('div', 'vc-pill'); this.pill.hidden = true; this.pill.setAttribute('role', 'status'); this.pill.dataset.part = 'vc-pill';
      this.pill.append(mk('i'), mk('span'));
      this.panelEl = mk('aside', 'vc-panel'); this.panelEl.hidden = true; this.panelEl.dataset.part = 'vc-panel';
      body.append(this.stage, this.panelEl);
      const ctrl = this.ctrl = mk('div', 'vc-ctrl'); ctrl.dataset.part = 'vc-controls';
      const btn = (id, label, ic, fn) => { const b = mk('button', 'vc-cb'); b.type = 'button'; b.dataset.vc = id; b.setAttribute('aria-label', label); b.title = label;
        b.append(icon(ic), mk('span', null, label)); b.onclick = fn; return b; };
      this.muteBtn = btn('mute', T('Mute'), ICONS.mic, () => this.mute(!this.muted)); this.muteBtn.setAttribute('aria-pressed', 'false');
      this.ccBtn = btn('captions', T('Captions'), ICONS.cc, () => { this.captions = !this.captions; this.draw(); }); this.ccBtn.setAttribute('aria-pressed', 'true');
      this.shareBtn = btn('shared', T('Shared'), ICONS.share, () => this.toggleShare()); this.shareBtn.setAttribute('aria-pressed', 'false');
      this.peopleBtn = btn('people', T('People'), ICONS.people, () => this.openPanel(this.panel === 'people' ? null : 'people')); this.peopleBtn.setAttribute('aria-pressed', 'false');
      this.chatBtn = btn('chat', T('Chat'), ICONS.chat, () => this.openPanel(this.panel === 'chat' ? null : 'chat')); this.chatBtn.setAttribute('aria-pressed', 'false');
      const inv = btn('invite', T('Invite'), ICONS.invite, () => this.openPanel('people', true));
      const leave = mk('button', 'vc-leave', T('Leave')); leave.type = 'button'; leave.dataset.vc = 'leave'; leave.onclick = () => this.leave();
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
      w.append(uiInStep(uiLogoLoader(words)));
      if (total) { const p = mk('progress'); p.max = total; p.value = done || 0; w.append(p); }
      this.stage.append(w);
    }

    // Asks before the first call downloads what calls need (the voices, the stage's tools, voice
    //   input's engine when it is missing), or before it tries again after a download failed.
    // Inputs: sp: the server's speech ({state, total, detail}). Returns: whether they said yes
    //   (Not now leaves the call).
    askDownload(sp) {
      this.stage.textContent = '';
      const failed = sp.state === 'failed', w = mk('div', 'vc-wait'); w.dataset.part = 'vc-download'; w.setAttribute('role', failed ? 'alert' : 'region');
      const mb = Math.max(1, Math.round((sp.total || 0) / 1048576));
      if (failed) w.append(mk('div', null, sp.detail || T('The voices could not be installed.')));
      w.append(mk('div', null, T('Your first call downloads the voices and what the stage draws with: about {mb} MB, once.', {mb})));
      const yes = mk('button', 'primary', failed ? T('Try again') : T('Download and start')), no = mk('button', 'ghost', T('Not now'));
      yes.type = no.type = 'button'; yes.dataset.part = 'vc-download-yes'; no.dataset.part = 'vc-download-no';
      const acts = mk('div', 'vc-acts'); acts.append(no, yes); w.append(acts); this.stage.append(w); yes.focus();
      return new Promise(res => { yes.onclick = () => res(true); no.onclick = () => { res(false); this.leave(); }; });
    }

    // ---- starting
    async begin() {
      this.wait(T('Starting the call…'));
      let download = false;
      for (;;) {
        if (this.closed) return;
        const r = await send({op: 'start', c: this.cid, language: '', download}); download = false;
        if (r && r.call) { this.voicesHint = r.voices_hint || ''; this.voicesLang = r.voices_lang || ''; this.accept(r); break; }
        const sp = r && r.speech;
        if (sp && sp.state === 'installing') {
          const mb = n => Math.round((n || 0) / 1048576);
          this.wait(T('Installing the voices for calls, once ({done} of {total} MB). The sound of your voice never leaves this computer.', {done: mb(sp.done), total: mb(sp.total)}), sp.done, sp.total);
          await new Promise(res => setTimeout(res, 1500)); continue;
        }
        if (r && r.kind === 'voices_needed' && sp) {
          if (this.closed || !await this.askDownload(sp)) return;
          this.wait(T('Installing the voices…')); download = true; continue;
        }
        this.stage.textContent = '';
        const w = mk('div', 'vc-wait'); w.dataset.part = 'vc-failed'; w.setAttribute('role', 'alert');
        w.append(mk('div', null, (r && r.error) || T('The call could not start.')));
        this.stage.append(w); return;
      }
      this.tick = setInterval(() => this.drawTime(), 1000);
      this.poller = setInterval(() => this.poll(), POLL_MS);
      this.runTimer = setInterval(() => this.watchRun(), RUN_MS); this.watchRun();
      await this.openMic();
      this.draw();
      // (A call in German, Korean, Arabic, Indonesian or Hebrew with no voices of its language
      // here: their licence, or Hebrew's non-commercial word, and download offered on the call
      // itself; the call speaks with them once they are ready.)
      if (this.voicesLang && typeof voiceSupertonicRow === 'function') this.offerVoices(this.voicesLang);
      else if (this.voicesHint) this.say(this.voicesHint, 10000);
    }

    accept(r) {
      this.view = r.call; this.seq = Math.max(this.seq, r.seq || 0);
      if (r.stage_tools) this.tools = r.stage_tools;
      for (const [k, v] of Object.entries(r.call.inks || {})) if (!(k in this.inks)) this.inks[k] = v.elements || [];
      if (!this.seenSlide) { this.slideNow = r.call.slide || 1; this.seenSlide = true; }
      this.titleEl.textContent = this.view.title || T('Voice call');
      for (const e of r.events || []) this.event(e);
    }

    // ---- the microphone
    async openMic() {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) { this.say(T('This browser cannot use the microphone here. You can type in the chat.')); return; }
      try {
        this.stream = await navigator.mediaDevices.getUserMedia({audio: {channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
      } catch (e) {
        this.say(e && e.name === 'NotAllowedError' ? T('The microphone was not allowed, so the call cannot hear you. You can type in the chat.') : T('The microphone could not be opened. You can type in the chat.'));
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
      this.muteBtn.textContent = ''; this.muteBtn.append(icon(this.muted ? ICONS.micOff : ICONS.mic), mk('span', null, this.muted ? T('Unmute') : T('Mute')));
      this.muteBtn.setAttribute('aria-label', this.muted ? T('Unmute') : T('Mute')); this.muteBtn.title = this.muteBtn.getAttribute('aria-label');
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
      // (With the Chat panel open, the running turn comes whole: its Timeline's diffs and output.)
      const full = this.panel === 'chat';
      const r = await call('/api/voice/call?c=' + encodeURIComponent(this.cid) + '&after=' + this.seq + (full ? '&work=full' : '')).catch(() => null);
      this.polling = false;
      if (!r || this.closed) return;
      if (!r.call) { this.say(T('The call has ended.')); this.close(); return; }
      const parts = v => (v ? [v.members, v.stage, v.requests, v.slide, v.confirm] : null);
      const before = JSON.stringify(parts(this.view));
      this.accept(r);
      // (What each member does changes with time too: a failure is said for FAIL_MS.)
      if (JSON.stringify(parts(this.view)) !== before || this.actsKey() !== this.actsDrawn) this.draw();
      this.liveTurn(r.call.work, full);
      if (this.miniWords) { const t = this.speakerId(), m = (this.view.members || []).find(x => x.id === t);
        this.miniWords.textContent = m && m.kind !== 'person' ? T('On a call · {name} is speaking', {name: m.name}) : T('On a call'); }
    }
    event(e) {
      this.seq = Math.max(this.seq, e.seq || 0);
      if (e.type === 'clip') this.enqueue(e);
      // (A guest cut off while it wrote its reply has no clips to stop: only the pill.)
      else if (e.type === 'barge') { if (e.utterance || !e.member) this.stopPlayback(e.utterance); this.say(e.text, 4000); }
      else if (e.type === 'caption' && e.member === 'you') { this.youCaption = {text: e.text, at: Date.now()}; this.draw(); }
      else if (e.type === 'stage') { if (e.stage) this.layout = 'share'; this.slideNow = 1; }
      else if (e.type === 'page') { this.slideNow = e.slide; this.gotoSlide(e.slide, false); }
      else if (e.type === 'ink_op') this.inkOp(e.key, e.op, e.member);
      else if (e.type === 'ink_clear') { if (e.key === this.inkKey()) this.clearInk(e.member); }
      else if (e.type === 'cue') { if (!e.after || e.after <= this.played) e.cues.forEach(c => this.fire(c, e.member)); else this.afterCues[e.after] = {cues: e.cues, member: e.member, utterance: e.utterance}; }
      else if (e.type === 'notice') this.say(e.text, 6000);
      else if (e.type === 'joined') this.say(T('{name} joined the call', {name: e.name}), 3000);
      else if (e.type === 'left') this.say(T('{name} left the call', {name: e.name}), 3000);
      else if (e.type === 'request') this.say(e.request.text + ' ' + T('Approve it on the stage.'), 5000);
      // An action the person said was done (or not): the run is read again soon.
      else if (e.type === 'acted') { this.convAt = 0; setTimeout(() => this.watchRun(), 400); }
      else if (e.type === 'chat') { if (this.panel === 'chat') this.loadChat(); if (typeof npRefresh === 'function' && npRefresh) npRefresh(); }
      else if (e.type === 'ended') { this.close(); }
    }
    // Shows the card of lang's voices (page/voice_settings.js voiceSupertonicRow, or voiceHebrewRow
    //   for Hebrew) over the stage,
    //   with Close; it closes itself once they are downloaded.
    offerVoices(lang) {
      const card = mk('div', 'vc-voices'); card.dataset.part = 'vc-voices'; card.setAttribute('role', 'region');
      const close = mk('button', 'ghost vc-voices-x', T('Close')); close.type = 'button'; close.dataset.part = 'vc-voices-close';
      close.onclick = () => { card.remove(); window.removeEventListener('haskap-voices-changed', done); };
      const done = () => setTimeout(() => close.onclick(), 2500);
      window.addEventListener('haskap-voices-changed', done);
      card.append(lang === 'he' && typeof voiceHebrewRow === 'function' ? voiceHebrewRow({lang}) : voiceSupertonicRow({lang}), close);
      (this.stage.parentNode || this.root).append(card);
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
    // (A guest's tile has its mark as the chat has it: its color as the ring and its picture in
    // place of its letter: page/agent_marks.js.)
    avatar(m) {
      const a = mk('div', 'vc-av'); a.dataset.kind = m.kind; a.setAttribute('aria-hidden', 'true');
      if (m.kind === 'haskap') a.append(mk('span', 'mark')); else a.textContent = m.initials || (m.name || '?')[0];
      const mark = m.kind === 'guest' ? ((this.view || {}).marks || {})[m.id] : null;
      if (mark && typeof agentColorCss === 'function') {
        if (mark.color) a.style.setProperty('--agent-color', agentColorCss(mark.color));
        if (mark.avatar && typeof agentAvatarOn === 'function') agentAvatarOn(a, m.id, mark.avatar);
      }
      return a;
    }
    // Returns: what member m does now for its tile ({words, tone: "run", "bad" or "wait"}), or
    //   null: waiting for the person's yes (the call's question, which is Haskap's; a request m
    //   asked for; a step of m's turn that waits), a step that failed (for FAIL_MS once seen),
    //   the step running now, or the one that just ended (between steps).
    actionOf(m) {
      const v = this.view || {};
      if (m.kind === 'person') return null;
      if (m.kind === 'haskap' && v.confirm) return {words: T('Waiting for you · {what}', {what: v.confirm.what || v.confirm.text || ''}), tone: 'wait'};
      const req = (v.requests || []).find(r => r.by === m.name);
      if (req) return {words: T('Waiting for you · {what}', {what: req.what || req.text || ''}), tone: 'wait'};
      const w = v.work || {}, t = w.turn, now = Number(w.now) || Date.now() / 1000;
      const mine = t && t.who === m.id ? t.actions || [] : [];
      const waits = mine.filter(a => a.state === 'waiting');
      if (waits.length) return {words: T('Waiting for you · {what}', {what: waits[waits.length - 1].target || ''}), tone: 'wait'};
      // A failure is said once seen, for FAIL_MS from when it ended, then the next step.
      const fails = this.fails || (this.fails = new Map());
      for (const a of mine) if ((a.state === 'failed' || a.state === 'refused') && !fails.has(a.id)) {
        const left = FAIL_MS - (now - Number(a.t1 || now)) * 1000;
        fails.set(a.id, {who: m.id, words: failedWords(a), until: Date.now() + Math.max(0, left)});
      }
      const bad = [...fails.values()].filter(x => x.who === m.id && x.until > Date.now()).pop();
      if (bad) return {words: bad.words, tone: 'bad'};
      const runs = mine.filter(a => a.state === 'running');
      if (runs.length) return {words: actionWords(runs[runs.length - 1], mine), tone: 'run'};
      const last = mine[mine.length - 1];
      if (last && last.state === 'done' && now - Number(last.t1 || 0) < BETWEEN_S) return {words: actionWords(last, mine), tone: 'run'};
      return null;
    }
    tile(m) {
      const speaking = this.speakerId() === m.id;
      const t = mk('div', 'vc-tile' + (speaking ? ' speaking' : '')); t.dataset.member = m.id; t.dataset.part = 'vc-tile';
      const st = speaking ? 'speaking' : (m.kind === 'person' ? (this.muted ? 'muted' : 'listening') : (m.state === 'speaking' ? 'next' : m.state));
      // What it does now: its own line under the name, in place of "Thinking…" (quieter under
      // "Speaking", which stays the tile's state).
      const act = st === 'hand' ? null : this.actionOf(m);
      const label = [m.name];
      if (speaking) label.push(T('speaking')); else if (st === 'hand') label.push(T('hand raised'));
      const name = mk('span', 'vc-name'), who = act ? mk('span', 'vc-who') : name;
      if (speaking) who.append(bars());
      who.append(document.createTextNode(m.name)); if (m.voice_name) who.append(mk('span', 'v', '· ' + m.voice_name));
      if (act) {
        const tone = speaking && act.tone === 'run' ? 'quiet' : act.tone;
        const line = mk('span', 'vc-act'); line.dataset.part = 'vc-action'; line.dataset.tone = tone; line.title = act.words;
        const H = window.HaskapStatus;
        const ic = act.tone === 'bad' ? (H ? H.icon('failed', T('Failed')) : null) : act.tone === 'wait' ? (H ? H.icon('waiting', T('Waiting for you')) : null)
          : (typeof uiWorkingArcs === 'function' ? uiWorkingArcs() : null);
        if (ic) line.append(ic);
        line.append(mk('span', 'vc-act-w', act.words));
        name.classList.add('two'); name.append(who, line);
        t.classList.add('has-act'); t.dataset.act = act.tone;
        if (act.tone === 'wait') t.classList.add('wait');
        label.push(act.words.charAt(0).toLowerCase() + act.words.slice(1));
      }
      t.setAttribute('aria-label', label.join(', '));
      // A raised hand: the tile's state pill says so, with a small hand (nothing else moves).
      const pill = mk('span', 'vc-state', STATES[st] || T('Listening'));
      if (st === 'hand') { t.classList.add('hand'); t.dataset.state = 'hand'; pill.dataset.part = 'vc-hand'; pill.prepend(handIcon()); }
      t.append(this.avatar(m));
      if (!act || speaking) t.append(pill);
      t.append(name);
      return t;
    }
    // Returns: what each member does now, as one key (drawn again when it changes).
    actsKey() { return JSON.stringify(((this.view || {}).members || []).map(m => this.actionOf(m))); }
    draw() {
      if (!this.view) return;
      const v = this.view, members = v.members || [];
      this.actsDrawn = this.actsKey();
      this.drawTime();
      this.countEl.textContent = T('{n} on the call', {n: members.length});
      this.ccPill.hidden = !this.captions;
      const stage = this.stage;
      const keep = this.layout === 'share' ? this.shareBox() : null;
      for (const ch of [...stage.children]) if (ch !== keep) ch.remove();
      if (keep && keep.parentNode !== stage) stage.append(keep);
      const put = n => (keep ? stage.insertBefore(n, keep) : stage.append(n));
      put(this.pill);
      if ((v.requests || []).length || v.confirm) {
        const box = mk('div', 'vc-reqs'); box.dataset.part = 'vc-requests';
        if (v.confirm) {
          // What Haskap said back of an action the person said: Yes or No here, as said aloud.
          const c = v.confirm, r = mk('div', 'vc-req'); r.dataset.part = 'vc-confirm'; r.dataset.confirm = c.id;
          const p = mk('p', null, c.text); p.append(mk('small', null, T('Say yes or no, or choose here.')));
          const yes = mk('button', 'primary', T('Yes')); yes.type = 'button'; yes.dataset.vc = 'confirm-yes';
          const no = mk('button', 'ghost', T('No')); no.type = 'button'; no.dataset.vc = 'confirm-no';
          const answer = async ok => { yes.disabled = no.disabled = true; const out = await send({op: 'confirm', c: this.cid, id: c.id, yes: ok});
            if (out && out.error) this.say(out.error, 6000); this.poll(); };
          yes.onclick = () => answer(true); no.onclick = () => answer(false);
          const acts = mk('span', 'vc-req-acts'); acts.append(yes, no);
          r.append(p, acts); box.append(r);
        }
        for (const q of v.requests) {
          const r = mk('div', 'vc-req'); r.dataset.request = q.id; const p = mk('p', null, q.text);
          if (q.why) p.append(mk('small', null, q.why));
          const yes = mk('button', 'primary', T('Approve')); yes.type = 'button'; yes.dataset.vc = 'approve';
          const no = mk('button', 'ghost', T('Not now')); no.type = 'button'; no.dataset.vc = 'decline';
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
        inv.append(icon(ICONS.invite), mk('span', null, T('Invite')), mk('small', null, T('or say “invite the Reviewer”')));
        inv.querySelector('svg').setAttribute('style', 'width:22px;height:22px;fill:none;stroke:currentColor;stroke-width:1.7');
        inv.onclick = () => this.openPanel('people', true);
        grid.append(inv); stage.append(grid);
      }
      const cap = mk('div', 'vc-cap'); cap.dataset.part = 'vc-caption'; cap.setAttribute('aria-live', 'polite');
      const you = this.youCaption && Date.now() - this.youCaption.at < 5000 && !this.playing ? {name: T('You'), text: this.youCaption.text} : null;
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
      const ref = st.ref || st.run_id || st.file || st.answer || '';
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
        canvas.onclick = e => {
          if (this.drawing) return;
          // (A press on a control of what is shown is that control's.)
          if (e.target.closest && e.target.closest('a,button,input,select,textarea,label,summary,[role=button],[role=menu],[data-part=vc-run-graph]')) return;
          const s2 = this.view && this.view.stage; if (s2 && s2.kind !== 'board') this.openInChat(s2); };
        const wrap = this.wrap = mk('div', 'vc-wrap'); wrap.dataset.part = 'vc-wrap';
        this.holder = mk('div', 'vc-holder');
        const ink = this.inkFrame = mk('iframe', 'vc-ink'); ink.dataset.part = 'vc-ink';
        ink.setAttribute('sandbox', 'allow-scripts'); ink.title = T('Ink'); ink.setAttribute('aria-hidden', 'true');
        this.inkReady = false;
        if (this.tools && this.tools.state === 'ready') ink.src = '/stage-frame/ink.html';
        wrap.append(this.holder, ink); canvas.append(wrap); box.append(this.head, canvas);
        // What is shown reflows (a card at another width, a graph drawn): its ink follows.
        if (window.ResizeObserver) { this.reflow = new ResizeObserver(() => this.scheduleRelayout()); this.reflow.observe(this.holder); this.reflow.observe(wrap); }
      }
      if (this.tools && this.tools.state === 'ready' && !this.inkFrame.getAttribute('src')) this.inkFrame.src = '/stage-frame/ink.html';
      // Shown for the first time without its tools: they install now (the page follows them).
      if (this.tools && this.tools.state === 'not_installed' && !this.askedTools) { this.askedTools = true; send({op: 'stage_tools', c: this.cid}); }
      if (this.tools && this.tools.state === 'ready' && this.deckFrame && !this.deckFrame.getAttribute('src')) { this.deckFrame.src = '/stage-frame/deck.html'; [...this.holder.querySelectorAll('.dim')].forEach(n => n.remove()); }
      this.box.dataset.kind = st ? st.kind : 'board';
      this.drawHead(st);
      const ckey = st ? JSON.stringify([st.kind, st.run_id, st.file, st.answer, st.deck, st.dv, st.share]) : 'board';
      if (this.contentKey !== ckey) { this.contentKey = ckey; this.setDrawing(false); this.renderContent(st); }
      this.showInk();
      return this.box;
    }
    drawHead(st) {
      const head = this.head; head.textContent = '';
      const btn = (label, part, fn, title) => { const b = mk('button', null, label); b.type = 'button'; b.dataset.vc = part; b.onclick = fn; if (title) b.title = title; return b; };
      const who = mk('span');
      if (st) who.append(...tParts(T('{name} is showing: {title}', {title: st.title || ''}), {name: mk('b', null, st.by || 'Haskap')}));
      else who.append(mk('b', null, T('The board')), document.createTextNode(' · ' + T('nothing is shown; draw here')));
      head.append(who);
      const by = new Set((this.inks[this.inkKey()] || []).map(e => (e.customData && e.customData.member) || 'you'));
      if (by.size) {
        const lg = mk('span', 'vc-legend'); lg.dataset.part = 'vc-legend';
        for (const m of by) { const x = mk('span'); const dot = mk('i'); dot.style.background = this.inkColor(m); x.append(dot, document.createTextNode(m === 'haskap' ? 'Haskap' : T('You'))); lg.append(x); }
        head.append(lg);
      }
      head.append(mk('span', 'vc-sp'));
      if (st && st.kind === 'deck') {
        const pg = mk('span', 'vc-pages'); pg.dataset.part = 'vc-pages';
        const n = this.slideNow || 1, total = st.slides || 1;
        // From the slide shown when pressed (two quick presses page twice).
        const back = btn('‹', 'slide-back', e => { e.stopPropagation(); this.page((this.slideNow || 1) - 1); }, T('Previous slide')); back.disabled = n <= 1;
        const fwd = btn('›', 'slide-next', e => { e.stopPropagation(); this.page((this.slideNow || 1) + 1); }, T('Next slide')); fwd.disabled = n >= total;
        back.setAttribute('aria-label', T('Previous slide')); fwd.setAttribute('aria-label', T('Next slide'));
        const at = mk('span', null, T('{n} of {count}', {n, count: total})); at.dataset.part = 'vc-slide';
        pg.append(back, at, fwd); head.append(pg);
      }
      const ready = this.tools && this.tools.state === 'ready';
      const draw = btn(this.drawing ? T('Done') : T('Draw'), 'draw', e => { e.stopPropagation(); this.setDrawing(!this.drawing); },
        ready ? T('Draw on what is shown') : ((this.tools && this.tools.detail) || T('The drawing tools are installing')));
      draw.setAttribute('aria-pressed', String(this.drawing)); draw.disabled = !ready || !this.inkReady; head.append(draw);
      if (st && st.kind !== 'board') head.append(btn(T('Open in chat'), 'open-in-chat', e => { e.stopPropagation(); this.openInChat(st); }));
      if (st) head.append(btn(T('Stop showing'), 'stop-share', e => { e.stopPropagation(); send({op: 'unshare', c: this.cid}).then(() => this.poll()); }));
      head.append(btn(T('Full screen'), 'full', e => { e.stopPropagation(); if (document.fullscreenElement) document.exitFullscreen().catch(() => {}); else if (this.box.requestFullscreen) this.box.requestFullscreen().catch(() => {}); }));
    }
    setDrawing(on) {
      this.drawing = !!on;
      if (this.canvasEl) this.canvasEl.classList.toggle('drawing', this.drawing);
      this.postInk({type: 'mode', draw: this.drawing, color: this.inkColor('you')});
      if (this.head) this.drawHead((this.view && this.view.stage) || null);
    }
    postInk(m) { if (this.inkReady && this.inkFrame && this.inkFrame.contentWindow) this.inkFrame.contentWindow.postMessage(m, '*'); }
    postDeck(m) { if (this.deckFrame && this.deckFrame.contentWindow) this.deckFrame.contentWindow.postMessage(m, '*'); }
    // Shows the ink of what is shown now (its layer's elements, then Haskap's actions that waited,
    // then all of it laid out on its anchors as they are now).
    showInk() {
      const key = this.inkKey();
      if (!this.inkReady || this.inkShown === key) return;
      this.inkShown = key;
      this.postInk({type: 'scene', key, elements: this.inks[key] || [], gen: ++this.layoutGen});
      setTimeout(() => { this.applyPending(); this.scheduleRelayout(0); }, 400);
    }
    // Returns: whether what layer key is drawn on is shown and laid out (an item drawn and settled,
    //   a deck's slide measured by its frame), so its anchors can be found.
    laidOut(key) {
      if (!this.box || key !== this.inkKey() || !this.inkReady || this.inkShown !== key || this.readyKey !== this.contentKey) return false;
      return !key.startsWith('deck:') || !!(this.deckAnchors && this.deckAnchors.slide === this.slideNow);
    }
    // Returns: what anchors are found in now (anchorRect's ctx); prefer: what one was on.
    anchorCtx() { const st = this.view && this.view.stage;
      return {wrap: this.wrap, holder: this.holder, canvas: this.canvasEl, deck: this.deckAnchors, pictures: this.deckPictures,
        flow: ((st && st.run_id && this.runViews[st.run_id]) || {}).flow || []}; }
    // Returns: rectOf(at, on), the box of an anchor as shown now, each found once (cache).
    rects() {
      const ctx = this.anchorCtx(), seen = new Map();
      return (at, on) => { const k = at + '|' + (on || ''); if (!seen.has(k)) seen.set(k, anchorRect(at, {...ctx, prefer: on || ''})); return seen.get(k); };
    }
    // The page's size or theme changed: the frames are told the theme; the ink is laid out again
    // (and a deck's pictures drawn again in a new theme).
    refit() {
      if (!this.box) { this.relayoutDue = false; return; }
      const t = this.themeVars();
      this.postInk({type: 'theme', dark: t.dark, vars: t.vars}); this.postDeck({type: 'theme', vars: t.vars});
      const tk = JSON.stringify(t);
      if (this.deckTheme && this.deckTheme !== tk && this.deckFrame) this.loadDeck();
      this.scheduleRelayout(0);
    }
    // Lays the ink out again soon (ms from now; again once the page settles), at most once a burst
    // of resizes and reflows.
    scheduleRelayout(ms) {
      this.relayoutDue = true;
      clearTimeout(this.relayoutTimer); clearTimeout(this.settleTimer);
      this.relayoutTimer = setTimeout(() => {
        this.relayoutDue = false; this.relayout();
        // A graph fits itself to its new size a moment later: once more when it has.
        this.settleTimer = setTimeout(() => this.relayout(), 450);
      }, ms == null ? 120 : ms);
    }
    // Lays out the ink of what is shown again on its anchors as they are now: each element from
    // where it sits on its anchor (customData.anc), never from page pixels. Elements not yet kept
    // on an anchor (ink brought back from the server, a stroke just drawn) are put on one first.
    relayout() {
      const key = this.inkKey();
      if (!this.laidOut(key)) return;
      const els = this.inks[key] || []; if (!els.length) return;
      const t0 = performance.now();
      const rectOf = this.rects();
      const kept = this.keepOnAnchors(els, rectOf);
      const out = placeAll(kept, rectOf, key.startsWith('deck:'));
      const moved = out.filter((e, i) => where(e) !== where(els[i]) || kept[i] !== els[i]);
      this.inks[key] = out;
      for (const e of out) this.placedAt.set(e.id, where(e));
      if (moved.length) this.postInk({type: 'place', key, elements: moved, gen: ++this.layoutGen});
      STATS.relayouts += 1; keepMs(STATS.relayoutMs, performance.now() - t0);
    }
    // Returns: elements, each kept on an anchor: one not yet on one is put on the anchor under its
    //   middle (pickAnchor); one the person moved is kept on its anchor where it is now.
    keepOnAnchors(elements, rectOf) {
      return elements.map(e => {
        const cd = e.customData || {}, anc = cd.anc;
        if (anc && anc.bound) return e;
        if (anc && (!this.placedAt.has(e.id) || this.placedAt.get(e.id) === where(e))) return e;
        const spec = anc ? {at: anc.at, on: anc.on, fit: anc.fit, to: anc.to, ton: anc.ton} : this.pickAnchor(e, rectOf);
        const next = spec && anchorOf(e, spec, rectOf);
        return next ? {...e, customData: {...cd, anc: next}} : e;
      });
    }
    // Returns: {at, on} of the anchor element e sits on: the smallest named part of what is shown
    //   under its middle (a plan step or its card in the graph, a row or a file of the change, a
    //   step, row or file in a slide's picture), else the whole of what is shown.
    pickAnchor(e, rectOf) {
      const pts = Array.isArray(e.points) && e.points.length ? e.points : null, s = pts ? extent(pts) : {w: e.width || 0, h: e.height || 0};
      const x0 = pts ? Math.min(...pts.map(p => p[0])) : 0, y0 = pts ? Math.min(...pts.map(p => p[1])) : 0;
      const c = {x: e.x + x0 + s.w / 2, y: e.y + y0 + s.h / 2};
      const names = [];
      for (const li of this.holder.querySelectorAll('[data-part=plan-steps] li[data-entry]')) names.push(['node:' + li.dataset.entry, 'step'], ['node:' + li.dataset.entry, 'graph']);
      for (const g of this.holder.querySelectorAll('[data-part=plan-workflow-graph]')) for (const e of new Set(JSON.parse(g.dataset.steps || '[]'))) names.push(['node:' + e, 'graph']);
      for (const f of this.holder.querySelectorAll('[data-part=entry-run-diff-file]')) {
        names.push(['file:' + f.dataset.path, '']);
        const box = this.wrap.getBoundingClientRect();
        for (const row of f.querySelectorAll('[data-part=entry-run-diff-lines] > div')) {
          const r = row.getBoundingClientRect();
          if (c.y < r.top - box.top || c.y > r.bottom - box.top) continue;
          const ns = row.querySelectorAll('.n'), n = (ns[1] && ns[1].textContent) || (ns[0] && ns[0].textContent) || '';
          if (/^\d+$/.test(n.trim())) names.push(['line:' + f.dataset.path + ':' + n.trim(), '']);
        }
      }
      // The run's graph: each step's card; a deliverable: each of its blocks.
      for (const n of this.holder.querySelectorAll('[data-part=vc-run-graph] .g-node[data-node^="wf:"]')) names.push(['node:' + n.dataset.node.slice(3), 'graph']);
      deliverableBlocks(this.holder).forEach((b, i) => names.push(['block:' + (i + 1), '']));
      for (const [k, pic] of Object.entries(this.deckPictures || {})) {
        const rg = pic.regions || {};
        for (const id of Object.keys(rg.node || {})) if (!/^\d+$/.test(id)) names.push(['node:' + id, k.split(' ')[1]]);
        for (const l of rg.lines || []) names.push(['line:' + l[0] + ':' + l[1], 'card']);
      }
      let best = null;
      for (const [at, on] of names) {
        const r = rectOf(at, on);
        if (!r || r.off || (on && r.on !== on) || c.x < r.x || c.x > r.x + r.w || c.y < r.y || c.y > r.y + r.h) continue;
        if (!best || r.w * r.h < best.area) best = {at, on: r.on, area: r.w * r.h};
      }
      return best ? {at: best.at, on: best.on} : {at: 'whole', on: ''};
    }
    // Lays out Haskap's ink actions that waited for the layer shown now and its content.
    applyPending() {
      const key = this.inkKey();
      if (!this.laidOut(key)) return;
      const waiting = this.pendingOps[key] || []; delete this.pendingOps[key];
      waiting.forEach(w => this.inkOp(key, w.op, w.member));
    }
    // Messages from the frames (only theirs).
    message(e) {
      const m = e.data || {};
      if (this.inkFrame && e.source === this.inkFrame.contentWindow) {
        if (m.type === 'ready') { this.inkReady = true; const t = this.themeVars(); this.postInk({type: 'theme', dark: t.dark, vars: t.vars}); this.inkShown = ''; setTimeout(() => { this.showInk(); this.drawHead((this.view && this.view.stage) || null); }, 50); }
        else if (m.type === 'changed' && typeof m.key === 'string' && Array.isArray(m.elements)) {
          // Drawn on the layout the page last sent (none since, none due): what is new or moved is
          // kept on its anchor now, and the frame is given where each sits.
          let els = m.elements;
          if (Number(m.gen) === this.layoutGen && !this.relayoutDue && this.laidOut(m.key)) {
            const kept = this.keepOnAnchors(els, this.rects());
            const fresh = kept.filter((x, i) => x !== els[i]);
            els = kept;
            for (const x of els) this.placedAt.set(x.id, where(x));
            if (fresh.length) this.postInk({type: 'place', key: m.key, elements: fresh, gen: this.layoutGen});
          }
          this.inks[m.key] = els;
          send({op: 'ink', c: this.cid, key: m.key, elements: els, png: typeof m.png === 'string' ? m.png : ''});
          if (this.head) this.drawHead((this.view && this.view.stage) || null);
        }
      } else if (this.deckFrame && e.source === this.deckFrame.contentWindow) {
        if (m.type === 'ready') this.loadDeck();
        else if (m.type === 'slide' && Number(m.slide)) {
          // Only the person's paging there pages the deck; a report of another slide than the
          // one shown is one sent before the page's last paging reached the frame: not kept.
          if (!m.moved && Number(m.slide) !== this.slideNow) return;
          const t = m.title || null, ok = b => b && [b.x, b.y, b.w, b.h].every(Number.isFinite);
          const was = JSON.stringify(this.deckAnchors);
          this.deckAnchors = {slide: Number(m.slide), title: ok(t) ? {x: t.x, y: t.y, w: t.w, h: t.h} : null,
            pics: (Array.isArray(m.pics) ? m.pics : []).filter(ok).map(p => ({kind: String(p.kind), form: String(p.form), x: p.x, y: p.y, w: p.w, h: p.h}))};
          if (m.slide !== this.slideNow) this.page(m.slide);
          else { this.applyPending(); if (JSON.stringify(this.deckAnchors) !== was) this.scheduleRelayout(0); }
        }
      }
    }
    // The content layer: the item drawn by the chat's own renderers (its buttons work as in the
    // chat), the deck frame, or the blank board.
    renderContent(st) {
      this.unmountGraph(); this.prSig = ''; this.prNote = ''; if (this.prSay) this.prSay.textContent = '';
      const holder = this.holder; holder.textContent = ''; this.deckFrame = null; this.deckAnchors = null; this.deckPictures = {}; this.deckTheme = '';
      if (this.canvasEl) this.canvasEl.scrollTop = 0;
      if (!st || st.kind === 'board' || st.kind === 'deck') this.readyKey = this.contentKey;
      if (!st || st.kind === 'board') { const b = mk('div', 'vc-board'); b.dataset.part = 'vc-board'; holder.append(b); return; }
      if (st.kind === 'deck') {
        const f = this.deckFrame = mk('iframe', 'vc-deck'); f.dataset.part = 'vc-deck'; f.title = st.title || T('Slides');
        f.setAttribute('sandbox', 'allow-scripts'); holder.append(f);
        if (this.tools && this.tools.state === 'ready') f.src = '/stage-frame/deck.html';
        else holder.append(uiLogoLoader((this.tools && this.tools.detail) || T('The slide tools are installing…')));
        return;
      }
      // Its buttons and links do what they do in the chat, through the same functions; one that
      // opens something in the chat (a run's panel, a page) shows the call small in the corner.
      const node = mk('div', 'vc-shown'); holder.append(node);
      node.addEventListener('click', e => {
        if (!e.target.closest || !e.target.closest('a,button,[role=button],[role=menuitem]')) return;
        // (Only when nothing showed or restored the call since the press: a press that minimized
        // it itself, then Back to the call, leaves it whole.)
        const was = this.chatPlace(), seq = this.miniSeq;
        setTimeout(() => { if (!this.closed && seq === this.miniSeq && !this.root.hidden && this.chatPlace() !== was) this.minimize(true); }, 250);
      }, true);
      this.render(node, st, this.contentKey);
    }
    // Sends the deck shown to its frame, with what its embeds describe (the pictures of real cards
    // and the plan's graph made once, in the theme).
    async loadDeck() {
      const st = this.view && this.view.stage; if (!st || st.kind !== 'deck') return;
      const key = this.contentKey, t = this.themeVars();
      this.deckTheme = JSON.stringify(t);
      const embeds = await deckEmbeds(this.cid, st.markdown, t);
      if (key !== this.contentKey) return;
      this.deckPictures = embeds.pictures || {};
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
    // Haskap's ink action op on layer key: laid out on its anchors in what is shown now (each
    // element kept on its anchor), or kept until that layer is shown and laid out.
    inkOp(key, op, member) {
      if (!this.laidOut(key)) { (this.pendingOps[key] = this.pendingOps[key] || []).push({op, member}); return; }
      const made = layoutOp(op, this.rects(), this.inkColor(member), member === 'haskap' ? 'Haskap' : 'You');
      if (!made) { this.say(T('Haskap pointed at {what}, which is not shown.', {what: op.at}), 4000); return; }
      this.postInk({type: 'add', key, skeletons: made.skeletons, anc: made.anc, member});
    }
    // Returns: where the chat behind the call is (its address and the run panel open beside it),
    // to tell whether a press on the stage opened something there.
    chatPlace() {
      return location.hash + '|' + (typeof wsPanel !== 'undefined' && wsPanel ? ((wsRunShown() || {}).rid || '') + ':' + wsPanel.tab : '');
    }
    // Says text to Haskap on the call (as if typed in the call's chat): a card's words for Haskap
    // ("Use alternative 2 instead", "Tell me about the tests step") are answered aloud.
    async sayToHaskap(text) {
      const r = await send({op: 'typed', c: this.cid, text});
      if (r && r.error) this.say(r.error, 6000); else this.say(T('Asked Haskap: {text}', {text}), 4000);
    }
    // Gives the stage's copy of a card ids and radio groups of its own (the chat's card keeps its
    // own), now and each time something is drawn in it: whichever of the two is drawn first or
    // again, no id is on the page twice. (Its graph's ids are the graph's own already.)
    ownIds(card) {
      const own = v => (v.endsWith('-stage') ? v : v + '-stage');
      const name = () => {
        for (const e of card.querySelectorAll('[id]')) if (!e.closest('[data-part=plan-workflow-graph]')) e.id = own(e.id);
        for (const r of card.querySelectorAll('input[type=radio][name]')) r.name = own(r.name);
        for (const k of ['aria-labelledby', 'aria-describedby'])
          for (const e of [card, ...card.querySelectorAll('[' + k + ']')])
            if (e.hasAttribute(k) && !e.closest('[data-part=plan-workflow-graph]')) e.setAttribute(k, e.getAttribute(k).split(/\s+/).filter(Boolean).map(own).join(' '));
      };
      name(); new MutationObserver(name).observe(card, {childList: true, subtree: true});
    }
    // Draws item st into node with the chat's own renderers (the Proposed plan card with its graph
    // and alternatives, page/plan.js, its graph its own: scope "stage"; a run as its chat line and
    // status, a change file by file, page/entry_run.js; a Library file's card, page/library.js;
    // the run's graph, a deliverable, the pull request card). Their buttons work as in the chat,
    // through the same functions and with the same questions first: what a card says to Haskap is
    // said to Haskap on the call, and what opens in the chat opens there (the call goes small).
    async render(node, st, key) {
      node.dataset.part = 'vc-shown'; node.append(uiAreaLoader());
      const current = () => this.contentKey === key;
      const conv = await call('/api/agents/c/' + encodeURIComponent(this.cid)).catch(() => null);
      if (!current()) return;
      const out = [];
      if ((st.kind === 'plan' || st.kind === 'options') && conv && conv.task && typeof hostPlanCard === 'function') {
        const card = hostPlanCard(conv, {say: t => this.sayToHaskap(t), scope: 'stage'}); card.removeAttribute('id'); out.push(card);
        this.ownIds(card);
        if (st.kind === 'options') setTimeout(() => { const alt = node.querySelector('[data-part=plan-alternative]'); if (alt) alt.scrollIntoView({block: 'center'}); }, 1200);
      } else if (st.kind === 'run') {
        const r = ((conv && conv.runs) || []).find(x => x.run_id === st.run_id);
        if (r && typeof hostPlanStarted === 'function') out.push(hostPlanStarted(r));
        const v = await call('/api/entry-runs/' + encodeURIComponent(st.run_id)).catch(() => null);
        if (v && !v.error && typeof erStatus === 'function') {
          // Its status with Pause, Resume and Stop, as on the run's own page; read again after a press.
          const line = mk('div', 'er-status'), said = mk('span', 'cr-said'); said.setAttribute('role', 'status'); said.dataset.part = 'vc-run-said';
          const draw = w => { erStatus(line, w, {steps: {}, all: []}, said, again); };
          const again = () => setTimeout(async () => { const w = await call('/api/entry-runs/' + encodeURIComponent(st.run_id)).catch(() => null);
            if (w && !w.error && this.contentKey === key) { draw(w); this.scheduleRelayout(0); } }, 400);
          draw(v); out.push(line);
        }
        else out.push(mk('div', null, T('The run is starting.')));
      } else if (st.kind === 'change') {
        const r = await call('/api/entry-runs/' + encodeURIComponent(st.run_id) + '/change').catch(() => ({}));
        const files = r.files || [];
        if (files.length && typeof erDiffFile === 'function') files.forEach(f => out.push(erDiffFile(f)));
        else out.push(mk('div', null, r.why || T('It changed no file yet.')));
      } else if (st.kind === 'sources') {
        // A report's Sources card, as the chat draws it (page/sources.js).
        const card = ((conv && conv.answers) || []).find(x => x.id === st.answer);
        if (card && typeof hostSourcesCard === 'function') out.push(hostSourcesCard(card, {}));
        else out.push(mk('div', null, T('That report is not here any more.')));
      } else if (st.kind === 'file') {
        if (st.image) {
          const r = await raw('/api/voice/call/file?c=' + encodeURIComponent(this.cid)).catch(() => null);
          if (r && r.ok) { const img = mk('img', 'vc-pic'); img.alt = st.name || T('A picture from the Library'); img.src = URL.createObjectURL(await r.blob()); out.push(img); }
        }
        const lib = await call('/api/library/items?search=' + encodeURIComponent(st.name || '')).catch(() => null);
        const item = ((lib && lib.items) || []).find(x => x.id === st.file);
        const lib2 = item && typeof libraryCard === 'function' ? libraryCard(item) : null;
        // (Its tick selects files on the Library page; the stage is not that page.)
        if (lib2) lib2.querySelectorAll('.lib-check').forEach(x => x.remove());
        out.push(lib2 || mk('div', null, (st.name || '') + (st.label ? ' · ' + st.label : '')));
      }
      else if (st.kind === 'graph') {
        // The run's live graph, as its Workflow draws it (its own poll moves its steps).
        const v = await call('/api/entry-runs/' + encodeURIComponent(st.run_id)).catch(() => null);
        if (!current()) return;
        if (v && !v.error) this.runViews[st.run_id] = v;
        out.push(this.runGraph(st));
      } else if (st.kind === 'deliverable') {
        // One of the run's deliverables in the chat's own viewer (a document formatted, a diff,
        // slides, pictures), whole.
        const card = mk('div', 'cr-card'); card.dataset.part = 'vc-deliverable'; card.dataset.dv = st.dv || '';
        const head = mk('div', 'cr-card-head'), meta = mk('span', 'dim', [st.dkind, st.version ? T('version {version}', {version: st.version}) : ''].filter(Boolean).join(' · '));
        head.append(mk('b', null, st.name || st.title || ''), meta);
        const body = mk('div', 'cr-card-body'); body.dataset.part = 'run-shown-body';
        card.append(head, body);
        if (typeof crShowInto === 'function') card.filled = uiWait(body, crShowInto(body, meta, {run_id: st.run_id, id: st.dv}))
          .catch(e => { body.append(mk('p', 'dim', T('It can’t be shown here: {error}', {error: (e && e.message) || e}))); });
        else body.append(mk('p', 'dim', T('It can’t be shown here. Open it in the chat.')));
        out.push(card);
      } else if (st.kind === 'pr') {
        // The pull request's card, as Haskap's last card in the chat draws it; read again every
        // RUN_MS, so its state changes here in place.
        const v = await call('/api/entry-runs/' + encodeURIComponent(st.run_id)).catch(() => null);
        if (!current()) return;
        const box = mk('div', 'vc-pr'); box.dataset.part = 'vc-pr';
        if (v && !v.error) { this.runViews[st.run_id] = v; this.fillPr(box, v); }
        else box.append(mk('p', null, T('The run can’t be read right now. Its card is in the chat.')));
        out.push(box);
      }
      if (!out.length) out.push(mk('div', null, st.title || ''));
      if (!current()) return;
      node.replaceChildren(...out);
      for (const n of out) if (n.mount) n.mount();
      // Haskap's ink waits for what it is laid out on (a plan card filled, its graph settled).
      const card = out.find(n => n.filled);
      await Promise.race([card ? card.filled : null, new Promise(r => setTimeout(r, 3000))]);
      setTimeout(() => { if (current()) { this.readyKey = key; this.applyPending(); this.scheduleRelayout(0); } }, 500);
    }
    // Returns: the run's live graph for stage item st (page/graph.js over the run's graph route,
    // polled by the graph itself; a step's click shows its details; Watch its output opens the
    // run's Activity in the chat showing that step only; Ask Haskap about it asks Haskap on the
    // call, answered aloud).
    // Its filled promise ends once the graph is laid out (Haskap's ink waits for it).
    runGraph(st) {
      const wrap = mk('div', 'vc-rgraph-wrap'); wrap.dataset.part = 'vc-run-graph'; wrap.dataset.run = st.run_id;
      wrap.append(mk('p', 'vc-rgraph-hint', T('Click a step for its details and what it is doing now.')));
      const box = mk('div', 'vc-rgraph'); wrap.append(box);
      wrap.addEventListener('click', e => e.stopPropagation());
      if (!window.HaskapGraph) { box.append(mk('p', 'dim', T('The graph can’t be drawn here. Open it in the chat.'))); return wrap; }
      const key = this.graphKey = 'vc-run-graph-' + st.run_id + '-' + (st.share || '');
      const zone = typeof VIEWER_ZONE !== 'undefined' && VIEWER_ZONE ? {'X-Haskap-Time-Zone': VIEWER_ZONE} : {};
      // Mounted once it is on the page (the graph measures its room as it is drawn).
      wrap.mount = () => {
        const g = window.HaskapGraph.mountGraph(box, '/api/entry-runs/' + encodeURIComponent(st.run_id) + '/graph',
          {key, preview: false, poll: true, fill: true,
            watchStep: s => this.watchStep(st.run_id, s),
            askAbout: s => this.sayToHaskap(s.text),
            headers: () => Object.assign({'X-Haskap-Session': typeof SESSION === 'string' ? SESSION : ''}, zone)});
        wrap.filled = (async () => {
          for (let i = 0; i < 150 && !((window.HaskapGraph.state(key) || {}).bounds); i++) await new Promise(r => setTimeout(r, 40));
          await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
          if (document.contains(g.host)) g.fit();
        })();
      };
      return wrap;
    }
    unmountGraph() { if (this.graphKey && window.HaskapGraph) window.HaskapGraph.unmount(this.graphKey); this.graphKey = ''; }
    // Returns: what of run v a pull request card shows that can change (its stage and state).
    prKey(v) { return JSON.stringify([v.finish, v.state, v.busy, v.decision, v.failure, v.budget]); }
    // Opens run rid's Activity beside the chat showing step s's output only (Watch its output, as
    // the graph's in Workflow: page/conversation_run.js), the call small in the corner.
    watchStep(rid, s) {
      this.openRunPanel('activity', rid);
      setTimeout(() => { if (typeof wsOpen === 'function' && wsPanel) wsOpen('activity', {node: s.node, name: s.name}); }, 300);
    }
    // Fills box with run v's card (page/run_cards.js crCard): the finish card and its pull request,
    // its buttons the chat's own (Approve, Merge, Fix it, Show me, See the change...): what it says
    // stays in its status line, a press reads the run again, a panel opens beside the chat.
    fillPr(box, v) {
      if (!this.prSay) { this.prSay = mk('span'); this.prSay.setAttribute('role', 'status'); this.prSay.dataset.part = 'vc-pr-said'; }
      const ctx = {say: this.prSay, again: () => setTimeout(() => this.refreshPr(v.run_id), 400),
        select: name => this.openRunPanel(name, v.run_id),
        getNote: () => this.prNote || '', setNote: n => { this.prNote = n; }};
      const card = typeof crCard === 'function' ? crCard(v, ctx) : null;
      box.dataset.stage = (v.finish && v.finish.stage) || '';
      box.replaceChildren(card || mk('p', null, T('The run isn’t at its end yet, so there’s no pull request to show.')));
      this.prSig = this.prKey(v);
    }
    // Reads run rid again and draws the pull request card shown when it changed.
    async refreshPr(rid) {
      const v = await call('/api/entry-runs/' + encodeURIComponent(rid)).catch(() => null);
      if (!v || v.error || this.closed) return;
      this.runViews[rid] = v;
      const st = this.view && this.view.stage, box = this.holder && this.holder.querySelector('[data-part=vc-pr]');
      if (st && st.kind === 'pr' && st.run_id === rid && box && this.prKey(v) !== this.prSig) { this.fillPr(box, v); this.scheduleRelayout(0); }
    }
    // Reads the conversation's latest run (and the run shown on the stage) every RUN_MS: the top
    // bar's status, and a shown pull request's card changed in place.
    async watchRun() {
      if (this.closed || this.watching) return;
      this.watching = true;
      try {
        if (!this.convAt || Date.now() - this.convAt > 5000) {
          this.convAt = Date.now();
          const c = await again('/api/agents/c/' + encodeURIComponent(this.cid)).catch(() => null);
          if (c && !c.error) { const runs = (c.runs || []).filter(r => r && r.run_id); this.runId = runs.length ? runs[runs.length - 1].run_id : ''; }
        }
        const st = this.view && this.view.stage;
        const shown = st && ['graph', 'deliverable', 'pr'].includes(st.kind) ? st.run_id : '';
        for (const rid of [...new Set([this.runId, shown].filter(Boolean))]) {
          const v = await again('/api/entry-runs/' + encodeURIComponent(rid)).catch(() => null);
          if (this.closed) return;
          if (v && !v.error) this.runViews[rid] = v;
        }
        this.drawRun();
        const now = this.view && this.view.stage;
        if (now && now.kind === 'pr' && this.holder && this.readyKey === this.contentKey) {
          const v = this.runViews[now.run_id], box = this.holder.querySelector('[data-part=vc-pr]');
          if (v && box && this.prKey(v) !== this.prSig) { this.fillPr(box, v); this.scheduleRelayout(0); }
        }
      } finally { this.watching = false; }
    }
    // The top bar's run status: its words (page/conversation_run.js crStatus), amber while
    // the run waits for the person; hidden while the conversation has no run.
    drawRun() {
      const v = this.runId && this.runViews[this.runId], e = this.runEl;
      if (!v) { e.hidden = true; return; }
      const pr = v.progress || {}, live = ['running', 'starting', 'waiting', 'paused'].includes(v.state);
      const words = (v.asking || []).length || (v.state === 'running' && v.plan_asked) ? T('Waiting for your answer') : (typeof entryRunStateWords === 'function' ? entryRunStateWords(v.state, v.outcome) : v.state);
      const text = words + (live && pr.n && pr.of ? ' · ' + T('step {n} of {count}', {n: pr.n, count: pr.of}) : '');
      e.hidden = false; e.dataset.state = v.state || '';
      if (v.state === 'waiting' || v.state === 'paused' || (v.asking || []).length || v.plan_asked || v.browser_approval) e.dataset.wait = '1'; else delete e.dataset.wait;
      if (e.textContent !== text) { const dot = mk('i'); dot.setAttribute('aria-hidden', 'true'); e.replaceChildren(dot, document.createTextNode(text)); e.title = T('The run: {state}', {state: text}); }
    }
    // Opens panel name of run rid beside the conversation's chat (the call goes on, small).
    openRunPanel(name, rid, dv) {
      this.minimize(true);
      setTimeout(() => { if (typeof crOpenPanel === 'function') crOpenPanel(this.cid, name, rid, dv); }, 50);
    }
    // Opens share st in the chat: the call goes on, small, in the corner; the conversation shows
    // the item (the plan card, the run's line, the run's page, the Library).
    openInChat(st) {
      if (st.kind === 'graph' || st.kind === 'deliverable') { this.openRunPanel(st.kind === 'graph' ? 'workflow' : 'deliverables', st.run_id, st.kind === 'deliverable' ? st.dv : undefined); return; }
      this.minimize(true);
      const go = () => {
        let el2 = null;
        if (st.kind === 'plan') el2 = document.getElementById('plan-card');
        else if (st.kind === 'options') el2 = document.querySelector('#plan-card [data-part=plan-alternative]') || document.getElementById('plan-card');
        else if (st.kind === 'run' || st.kind === 'change') el2 = [...document.querySelectorAll('[data-part=plan-started][data-run="' + window.CSS.escape(st.run_id || '') + '"]')].pop();
        else if (st.kind === 'pr') el2 = document.querySelector('[data-part=run-state-card]');
        else if (st.kind === 'sources') el2 = document.querySelector('[data-part=np-messages] [data-part=sources-card][data-answer="' + window.CSS.escape(st.answer || '') + '"]');
        if (el2 && typeof hostPlanReveal === 'function') hostPlanReveal(el2);
        if (el2) { el2.scrollIntoView({block: 'center', behavior: 'smooth'}); return; }
        if ((st.kind === 'run' || st.kind === 'change' || st.kind === 'pr') && typeof open === 'function') open('entryrun', st.run_id);
        else if (st.kind === 'file' && typeof open === 'function') open('library');
      };
      setTimeout(go, 50);
    }
    // Shows the call small in a corner (true) or whole again (false); it goes on either way.
    minimize(on) {
      this.miniSeq = (this.miniSeq || 0) + 1;     // each time it is shown small or whole again
      this.root.hidden = !!on;
      if (on && !this.mini) {
        const m = this.mini = mk('div', 'vc-mini'); m.dataset.part = 'vc-mini'; m.setAttribute('role', 'region'); m.setAttribute('aria-label', T('Voice call'));
        const dot = mk('span', 'vc-rec'); dot.setAttribute('aria-hidden', 'true');
        this.miniWords = mk('span', null, T('On a call'));
        const back = mk('button', 'primary', T('Back to the call')); back.type = 'button'; back.dataset.vc = 'back';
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
      const head = mk('div', 'vc-ph'); head.append(mk('b', null, which === 'chat' ? T('Chat') : T('People')));
      const tabs = mk('div', 'vc-tabs'); tabs.setAttribute('role', 'group'); tabs.setAttribute('aria-label', T('Panel'));
      for (const [id, label] of [['chat', T('Chat')], ['people', T('People')]]) { const b = mk('button', null, label); b.type = 'button'; b.dataset.tab = id; b.setAttribute('aria-pressed', String(id === which)); b.onclick = () => this.openPanel(id); tabs.append(b); }
      const x = mk('button', 'vc-x', '×'); x.type = 'button'; x.setAttribute('aria-label', T('Close the panel')); x.onclick = () => this.openPanel(null);
      head.append(tabs, x); p.append(head);
      if (which === 'chat') {
        this.msgsEl = mk('div', 'vc-msgs'); this.msgsEl.dataset.part = 'vc-chat'; p.append(this.msgsEl);
        const form = mk('form', 'vc-compose'); const input = mk('input'); input.type = 'text'; input.placeholder = T('Type while the call goes on…'); input.setAttribute('aria-label', T('Message'));
        input.dataset.part = 'vc-type';
        const go = mk('button', 'primary', T('Send')); go.type = 'submit';
        form.onsubmit = async e => { e.preventDefault(); const t = input.value.trim(); if (!t) return; input.value = '';
          const r = await send({op: 'typed', c: this.cid, text: t}); if (r && r.error) this.say(r.error); };
        form.append(input, go); p.append(form);
        this.loadChat();
      } else { this.peopleEl = mk('div', 'vc-people'); this.peopleEl.dataset.part = 'vc-people'; p.append(this.peopleEl); this.drawPeople(); }
      this.draw();
    }
    // Returns: turn t's Timeline as the Chat panel shows it (the chat's own, compact), or null.
    timeline(t) {
      if (typeof npTimeline !== 'function') return null;
      try { return npTimeline(this.cid, t, {compact: true}); } catch (e) { return null; }
    }
    // Returns: a message of its own for turn t, whose message is not in the chat (yet): its name and
    //   its Timeline (the turn running now, or one that ended without a message); null when it has
    //   no Timeline.
    turnBubble(t) {
      const tl = this.timeline(t); if (!tl) return null;
      const d = mk('div', 'vc-msg'); d.dataset.who = t.who === 'haskap' ? 'planner' : 'guest'; d.dataset.part = 'vc-turn';
      d.dataset.turn = t.id; d.dataset.at = String(t.t0 || 0);
      d.append(mk('div', 'who', t.name || 'Haskap'), tl);
      return d;
    }
    // The running turn as the call's poll gave it (work: {turn, now}; full: with its diffs and
    //   output): its Timeline in the Chat panel drawn again when it changed; when a turn ended, the
    //   chat is read again (its Timeline as recorded).
    liveTurn(w, full) {
      const t = w && w.turn;
      try { npTlClock(w); } catch (e) { /* the chat's clock is not on this page */ }
      const before = this.liveId || '';
      this.liveId = t ? t.id : '';
      if (this.panel !== 'chat' || !this.msgsEl) return;
      if (before && before !== this.liveId) { this.liveSig = ''; this.loadChat(); return; }
      if (!t || !full) return;
      const sig = JSON.stringify(t);
      if (sig === this.liveSig) return;
      this.liveSig = sig;
      const box = this.msgsEl, atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40;
      const old = box.querySelector('[data-part=np-timeline][data-turn="' + window.CSS.escape(t.id) + '"]');
      if (old) { const tl = this.timeline(t); if (tl) old.replaceWith(tl); }
      else { const b = this.turnBubble(t); if (b) box.append(b); }
      if (atEnd) box.scrollTop = box.scrollHeight;
    }
    async loadChat() {
      const v = await call('/api/agents/c/' + encodeURIComponent(this.cid)).catch(() => null);
      if (!v || !this.msgsEl || this.panel !== 'chat') return;
      this.conv = v;
      try { npTlClock(v.activity); } catch (e) { /* as above */ }
      // What each turn did (v.activity, as the chat reads it), drawn in the first message of Haskap
      // or a guest that carries the turn's id; a turn with none gets a message of its own.
      const turns = new Map(((v.activity || {}).turns || []).map(t => [t.id, t]));
      const placed = new Set();
      const box = this.msgsEl; const atEnd = box.scrollHeight - box.scrollTop - box.clientHeight < 40; box.textContent = '';
      const shown = (v.messages || []).slice(-80);
      for (const m of shown) {
        // Haskap's quiet line about its workspace is said by the turn's Timeline when there is one.
        if (m.who === 'system' && m.workspace && m.turn && ((turns.get(m.turn) || {}).actions || []).length) continue;
        if (m.who === 'system' && !m.shared) { const s = mk('div', 'vc-sys', m.text); s.dataset.at = String(m.at || 0); box.append(s); continue; }
        if (m.who === 'card' || m.stop) continue;
        const d = mk('div', 'vc-msg' + (m.who === 'person' ? ' you' : '')); d.dataset.who = m.who; d.dataset.at = String(m.at || 0);
        if (m.who !== 'person' || m.spoken) {
          const who = mk('div', 'who', m.who === 'person' ? T('You') : m.who === 'system' ? (m.shared && m.shared.by) || '' : m.who === 'guest' ? (m.name || '') : 'Haskap');
          who.append(mk('span', null, m.shared ? T('shared') : m.spoken ? T('spoken') + (m.voice ? ' · ' + m.voice : '') : T('typed')));
          d.append(who);
        }
        const t = m.turn && turns.get(m.turn);
        if (t && !placed.has(t.id) && ['planner', 'guest', 'sources', 'haskap'].includes(m.who)) {
          const tl = this.timeline(t); if (tl) { placed.add(t.id); d.append(tl); }
        }
        if (m.shared) { const c = mk('div', 'card', T('Shared: {title}', {title: m.shared.title || ''})); d.append(c); }
        else if (m.text) d.append(typeof md === 'function' ? md(m.text || '') : mk('div', null, m.text || ''));
        box.append(d);
      }
      // A turn not drawn in a message: where it happened among them, the running one at the end.
      const first = shown.length ? Number(shown[0].at || 0) : 0;
      for (const t of turns.values()) {
        if (placed.has(t.id) || !(t.actions || []).length || (t.state !== 'working' && Number(t.t0 || 0) < first)) continue;
        const b = this.turnBubble(t); if (!b) continue;
        const after = t.state === 'working' ? null : [...box.children].find(n => Number(n.dataset.at || 0) > Number(t.t0 || 0));
        if (after) box.insertBefore(b, after); else box.append(b);
      }
      const live = [...turns.values()].find(t => t.state === 'working');
      this.liveSig = live ? JSON.stringify(live) : '';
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
        const n = mk('div', 'n'); n.append(mk('div', null, m.name), mk('div', null, m.voice_name ? T('voice {name}', {name: m.voice_name}) : T('your microphone')));
        r.append(this.avatar(m), n);
        if (this.speakerId() === m.id) r.append(bars());
        if (m.kind === 'guest') { const b = mk('button', null, T('Remove')); b.type = 'button'; b.dataset.vc = 'remove';
          b.onclick = async () => { b.disabled = true; const out = await send({op: 'remove', c: this.cid, guest: m.id}); if (out && out.error) this.say(out.error); this.poll(); }; r.append(b); }
        rows.push(r);
      }
      const more = mk('details', 'vc-more'); more.dataset.part = 'vc-invite'; more.open = !!open;
      const sum = mk('summary'); sum.append(mk('span', null, T('Invite someone')), chevron()); more.append(sum);
      const here = new Set((this.view.members || []).map(m => m.id));
      const left = this.joiners.filter(j => !here.has(j.id));
      for (const j of left) {
        const r = mk('div', 'vc-person'); const n = mk('div', 'n'); n.append(mk('div', null, j.name), mk('div', null, j.does || ''));
        const b = mk('button', null, T('Invite')); b.type = 'button'; b.dataset.vc = 'invite'; b.dataset.guest = j.id;
        b.onclick = async () => { b.disabled = true; const out = await send({op: 'invite', c: this.cid, guest: j.id}); if (out && out.error) this.say(out.error); this.poll(); };
        r.append(n, b); more.append(r);
      }
      more.append(mk('div', 'vc-hint', left.length ? T('Or say “invite the Reviewer”. Each one joins with a voice of its own.') : T('Everyone who can join is on the call.')));
      box.replaceChildren(...rows, more);
    }

    // ---- leaving
    async leave() {
      const r = await send({op: 'leave', c: this.cid});
      if (r && r.error && r.kind !== 'no_call') { this.say(r.error); }
      this.close();
    }
    close() {
      if (this.closed) return;
      this.closed = true;
      clearInterval(this.tick); clearInterval(this.poller); clearInterval(this.sender); clearInterval(this.runTimer); this.unmountGraph();
      try { if (this.proc) this.proc.onaudioprocess = null; } catch (e) { /* gone */ }
      if (this.stream) this.stream.getTracks().forEach(t => t.stop());
      for (const c of [this.mic, this.player]) if (c && c.state !== 'closed') c.close().catch(() => {});
      window.removeEventListener('message', this.onMessage); window.removeEventListener('resize', this.onResize);
      if (this.themeWatch) this.themeWatch.disconnect();
      if (this.reflow) this.reflow.disconnect();
      clearTimeout(this.relayoutTimer); clearTimeout(this.settleTimer); clearTimeout(this.fitTimer);
      this.root.remove();
      if (this.mini) { this.mini.remove(); this.mini = null; }
      if (current === this) current = null;
      if (typeof npRefresh === 'function' && npRefresh) npRefresh();
      if (this.before && document.contains(this.before) && this.before.focus) this.before.focus();
    }
  }

  // Returns: the "Haskap's voice" row for Settings' Voice card: the voices as a select (saved on
  //   change as voice.haskap_voice, {source, voice}) and Listen (a sample said on this computer;
  //   without the voices it says their size and offers the download, and says the sample once
  //   they are here). Settings places it; nothing else does.
  function haskapVoiceRow() {
    addStyle();
    const row = mk('div', 'vc-voice-row'); row.dataset.part = 'haskap-voice';
    const sel = mk('select'); sel.id = 'haskap-voice-' + Math.random().toString(36).slice(2, 7);
    const label = mk('label', null, T('Haskap’s voice')); label.htmlFor = sel.id;
    const listen = mk('button', 'ghost', T('Listen')); listen.type = 'button'; listen.dataset.part = 'haskap-voice-listen';
    const said = mk('span', 'vc-voice-said'); said.setAttribute('role', 'status');
    const voices = body => call('/api/voice/voices', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      .catch(() => ({error: T('Could not reach Haskap. Check it is still running, then try again.')}));
    // (Filled again when the voices change: German, Korean, Arabic and Indonesian ones downloaded or turned off.)
    const fill = () => call('/api/voice/voices').then(d => {
      sel.replaceChildren();
      for (const v of (d && d.voices) || []) { const o = mk('option', null, v.name + (v.sounds ? ' · ' + v.sounds : '')); o.value = v.id; sel.append(o); }
      if (d && d.haskap_voice) sel.value = d.haskap_voice.voice;
    }).catch(() => { said.textContent = T('The voices could not be read.'); });
    fill();
    window.addEventListener('haskap-voices-changed', () => { if (document.contains(row)) fill(); });
    sel.onchange = async () => { const r = await voices({op: 'haskap_voice', voice: sel.value, source: 'local'});
      said.textContent = r.error || T('Haskap speaks with {name} on calls.', {name: r.name}); };
    const mb = n => Math.round((n || 0) / 1048576);
    listen.onclick = async () => sample(false);
    const sample = async download => {
      listen.disabled = true; uiSay(said, T('Saying a sample on this computer…'));
      let r = await voices({op: 'listen', voice: sel.value, download});
      while (r && r.speech && r.speech.state === 'installing' && document.contains(row)) {
        uiSay(said, T('Installing the voices first ({done} of {total} MB)…', {done: mb(r.speech.done), total: mb(r.speech.total)}));
        await new Promise(res => setTimeout(res, 1500));
        r = await voices({op: 'listen', voice: sel.value});
      }
      listen.disabled = false;
      if (r && r.kind === 'voices_needed' && r.speech) {
        const get = mk('button', 'ghost', r.speech.state === 'failed' ? T('Try again') : T('Download')); get.type = 'button'; get.dataset.part = 'haskap-voice-download';
        get.onclick = () => sample(true);
        said.replaceChildren(r.speech.state === 'failed' ? (r.error || '') : T('The voices are not here yet: about {mb} MB, downloaded once.', {mb: mb(r.speech.total)}), ' ', get); return;
      }
      if (!r || !r.audio) { said.textContent = (r && r.error) || T('It could not be said.'); return; }
      // Played with WebAudio (the page's rules load no media from data: addresses).
      try {
        const bin = atob(r.audio), bytes = new Uint8Array(bin.length);
        for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
        const Ctx = window.AudioContext || window.webkitAudioContext, ctx = new Ctx();
        const node = ctx.createBufferSource(); node.buffer = await ctx.decodeAudioData(bytes.buffer);
        node.connect(ctx.destination); node.onended = () => ctx.close().catch(() => {}); node.start();
        said.textContent = '';
      } catch (e) { said.textContent = T('The browser did not play it.'); }
    };
    row.append(label, sel, listen, said);
    return row;
  }

  window.HaskapCall = {start, current: () => current, haskapVoiceRow, presentDeck,
    // For tests and Troubleshooting: the slides' pictures made and the ink's layouts, with times;
    // a picture of card node as a slide gets it (kind plan or change: with its regions).
    stats: () => JSON.parse(JSON.stringify(STATS)),
    cardPicture: (node, kind) => cardPicture(node, kind === 'plan' ? planRegions : kind === 'change' ? changeRegions : () => ({})),
    // For tests and Troubleshooting: where anchor at is on what the stage shows now ({x, y, w, h,
    // on} in the ink layer's pixels, as Haskap's ink is laid out on it), or null when not shown.
    anchor: at => { const c = current; if (!c || !c.wrap || !c.holder) return null;
      const r = anchorRect(String(at || ''), {...c.anchorCtx(), prefer: ''}); return r ? {x: r.x, y: r.y, w: r.w, h: r.h, on: r.on} : null; }};
})();
