// harness/ui/page/new_planner.js
// Purpose: Conversations with Haskap and their group chat (harness.haskap_agents), the
//   conversation box's plan flow: #planner lists the conversations and starts one; #planner/<id>
//   is one conversation: its messages, with system lines for who joins and leaves, Haskap's
//   invitations and a rejected survey; every question for you in one panel above the chat box
//   (npAskPanel: Haskap's before a plan, and those its run's entries and agents ask, each page
//   tagged with who asks and the step; numbered answers and a typed Other on every question,
//   ‹ n of N ›, × to reject Haskap's, no skipping; Send and voice off while it is open; Haskap's
//   answers posted together as your message, an entry's at once to it), the run of its plan,
//   which lives here (page/conversation_run.js: its workflow, quiet notes, what Haskap
//   showed and proposed), the Proposed plan card (page/plan.js hostPlanChat, one for each version of the
//   plan, where it was proposed: one document of the goal, the
//   steps, the workflow and its graph, one line of how it runs from your answers, the modifiers
//   for this run and Start run), agents brought in by @mention or Haskap and their replies (they
//   stay: the "In this chat" button at the start of the top bar, in every conversation, with their marks,
//   lists Haskap and each agent with its model and Remove, whether others may join and how many, and
//   Spread models, npHere; an agent's words say when it joined in by itself; quiet lines say when one stopped to let you speak or left), a chat box that takes voice (with Stop
//   while a turn runs), a turn that did not finish said plainly with its retry (a plan's usage
//   limit and when it resets, the conversation's model requests or spending limit, your Stop), a
//   guest that could not answer with its own retry (at a plan's limit: when it resets, in your
//   time), what the conversation started from (attached files, a workflow of yours), and an
//   agent Haskap proposed, with Save agent (New agent
//   on Agent profiles opens a new conversation for that: npStartAgent; New workflow:
//   npStartWorkflow; both open with Haskap's own first message, npOpeningInto, and may come with a
//   skill pack chosen in the Catalog; Ask Haskap to use it: npAskToUse); what Haskap and each
//   guest did in a turn, as a Timeline inside the message it led to (npTimeline, from the view's
//   activity: "Worked for 34 s · 9 actions", its failures, refusals and changed files staying in view,
//   opening to each step, like steps grouped with their names in view, a running command's tail and
//   an edit's diff); while an agent works, Haskap or another, the one same line at the end of the
//   chat (npWorkLine: its mark, its name, what it does now, its timer), pressed to see its steps;
//   and Haskap's own workspace, with its Workspace button and panel (Activity, Files,
//   Changes), its work there said as quiet lines among the messages where a turn has no
//   Timeline (page/workspace_panel.js wsDraw, wsNote).
// Used by: index.html (render: renderNewPlanner; the conversation box opens a conversation here
//   after its first message, when Haskap's model is on a plan); reads and writes
//   /api/agents (harness.ui.agents_routes, harness.ui.plan_runs). A turn runs on the server in
//   the background; this page follows it by reading the conversation again every NP_POLL_MS while
//   "speaking" is true, every NP_DRAFT_POLL_MS while a reply is being written ("drafts": each
//   reply so far, drawn as it is written: npDraftBubble).

// How the agents working at once are drawn; how many may work is not limited. An agent that works alone
// shows its latest NP_WORK_STEPS finished steps under its line; from NP_WORK_FOLD agents on they are one
// line together, each a press away; replies written at the same time show their latest NP_DRAFT_LINES
// lines each until they are done.
const NP_WORK_STEPS = 3, NP_WORK_FOLD = 4, NP_DRAFT_LINES = 4;
const NEWPLAN_CSS = `
.np-page{display:grid;gap:16px;width:100%}.np-lead{color:var(--dim);margin:0}
.np-form{display:grid;gap:8px}.np-form textarea{min-height:70px;width:100%}.np-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.np-list{list-style:none;margin:0;padding:0;display:grid;gap:6px}.np-list a{display:block;padding:8px 10px;border:1px solid var(--line);border-radius:var(--r-box);text-decoration:none;color:inherit}
.np-msgs{display:grid;gap:10px}.np-msg{border-radius:var(--r-box);padding:8px 12px;background:var(--raised);border:1px solid var(--line-soft)}
.np-msg[data-who=person]{background:var(--panel)}.np-msg[data-who=haskap]{background:transparent;border-style:dashed;color:var(--dim);font-size:13px}
.np-who{font-size:12px;color:var(--dim);margin-bottom:3px}
/* An @mention in a message: @you (an agent asking for you) bold in the accent colour, another
   agent's @name bold; a message that asks you says so by its name ("Critic · asks you"). Its
   question itself, asked with ask_you, is in the question panel above the chat box. */
.np-at{font-weight:600;color:var(--ink);unicode-bidi:plaintext}
.np-at-you{font-weight:700;color:var(--accent)}
.np-asks-you{color:var(--accent);font-weight:600}
.np-tr-toggle{background:none;border:0;padding:2px 0;margin-top:4px;font:inherit;font-size:11.5px;color:var(--dim);text-decoration:underline;text-underline-offset:2px;cursor:pointer}
.np-tr-toggle:hover{color:var(--ink)}
.np-msgs > .np-msg[data-who=shared]{background:var(--raised);border:1px solid var(--line);border-inline-start:3px solid var(--accent)}
.np-ink-pic{display:block;max-width:100%;max-height:260px;border-radius:min(10px,var(--r-cap));border:1px solid var(--line-soft)}
.np-deck-md{white-space:pre-wrap;font-size:12.5px;max-height:220px;overflow:auto;background:var(--code);color:var(--code-ink);border-radius:min(8px,var(--r-cap));padding:8px}
.np-shared-card{background:var(--panel);border:1px solid var(--line-soft);border-radius:min(10px,var(--r-cap));padding:8px 10px;font-size:13px;color:var(--dim)}
.np-q{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;display:grid;gap:8px;background:var(--raised)}
.np-q h3{margin:0;font-size:15px}
.np-opt{display:grid;text-align:start;gap:2px;padding:8px 10px}.np-opt small{color:var(--dim)}
.np-box{display:grid;gap:6px}.np-box textarea{width:100%;min-height:60px}
.np-problem{color:var(--st-failed)}
/* A step the turn did again and got done (npTlCorrected): said quietly, never as a failure. */
.np-step[data-state=corrected] .np-line{color:var(--dim)}
/* A problem in the chat: what happened, in the failed colour, and the one thing to do about it. */
.np-problem-line{display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:6px 10px;margin:4px 0;text-align:center;color:var(--st-failed);font-size:13px}
.np-problem-line > .dim{color:var(--dim)}
/* The agents working now, Haskap or another, a line each at the end of the chat (npWorkLine): its mark
   where a message's is, its name, what it does and for how long; pressed, its steps below it. */
.np-work{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:minmax(0,1fr);gap:2px;min-width:0}
.np-work-one{min-width:0}
.np-work-line{display:flex;align-items:center;justify-content:flex-start;gap:8px;width:max-content;max-width:100%;min-height:34px;height:auto;margin:0;padding-block:2px;padding-inline:0 8px;border:0;border-radius:min(8px,var(--r-cap));background:transparent;color:var(--dim);font:inherit;font-size:13px;font-weight:400;line-height:1.4;text-align:start;min-width:0}
button.np-work-line{cursor:pointer}button.np-work-line:hover{background:var(--accent-soft)}
.np-work-line > .np-here-mark{width:22px;height:22px;margin-inline:4px 6px}
.np-work-line > b{flex:none;max-width:40%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--ink);font-weight:600}
.np-work-line > .np-line{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.np-work-line > :is(.np-tl-timer,.np-tl-attn,.ui-chev,.st-ic,.ui-twin-mini){flex:none}
.np-work-line > .ui-chev{width:12px;height:12px}
:is(.np-work-line,.np-tl-head,.np-who) > .ui-twin-mini{width:14px;height:14px}:is(.np-work-line,.np-tl-head,.np-who) > .ui-twin-mini .ui-arc-a{width:14px;height:14px}:is(.np-work-line,.np-tl-head,.np-who) > .ui-twin-mini .ui-arc-b{width:9px;height:9px}
.np-who > .ui-twin-mini{margin-inline:6px 4px}
.np-work-steps{margin-inline-start:40px;min-width:0}.np-work-steps .np-step > .np-mk{background:var(--bg)}
/* From NP_WORK_FOLD agents on, one line for all of them, their marks overlapping as in the top bar. */
.np-work-marks{display:inline-flex;align-items:center;flex:none;margin-inline:4px 6px}.np-work-marks > *{box-shadow:0 0 0 1.5px var(--bg)}.np-work-marks > * + *{margin-inline-start:-5px}
/* Replies written at once each keep one height, showing their latest lines, so nothing jumps. */
.np-draft-held{contain:size layout}.np-draft-held > :first-child,.np-draft-held > :first-child > :first-child{margin-top:0}.np-draft-held > :last-child,.np-draft-held > :last-child > :last-child{margin-bottom:0}
.np-draft-steady{overflow:hidden;min-height:calc(${NP_DRAFT_LINES} * 1lh)}.np-draft-steady[data-over]{-webkit-mask-image:linear-gradient(transparent,#000 1.4lh);mask-image:linear-gradient(transparent,#000 1.4lh)}
.np-msgs > .np-msg[data-part=np-draft]:has(> .np-draft-steady){width:100%}
.np-work-soon{margin-block:0;margin-inline:40px 0;min-height:34px;align-items:center}
@media (max-width:640px){.np-work-line{min-height:44px}.np-work-steps{margin-inline-start:10px}.np-work-soon{margin-inline-start:4px}}
/* The helpers an agent asked: a line each under what it says it does, opening to what it found. */
.np-helpers{list-style:none;margin:4px 0 2px;padding:0;display:grid;gap:2px;min-width:0}
.np-helper{min-width:0;font-size:12.5px}
.np-helper-line{display:flex;align-items:center;justify-content:flex-start;gap:7px;width:100%;min-height:28px;padding:2px 4px;border:0;border-radius:min(6px,var(--r-cap));background:transparent;color:var(--ink);font:inherit;text-align:start}
.np-helper-line:hover{background:var(--accent-soft)}
.np-helper-line > .np-line{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.np-helper-line b{font-weight:600}.np-helper-line > .np-mk{flex:none;display:inline-grid;place-items:center;width:14px;height:14px}
.np-helper-line .ui-twin-mini{width:12px;height:12px;flex:none}.np-helper-line .ui-twin-mini .ui-arc-a{width:12px;height:12px}.np-helper-line .ui-twin-mini .ui-arc-b{width:8px;height:8px}
.np-helper-peek{color:var(--dim)}.np-helper-peek::before{content:'· '}
.np-mk-wait{width:8px;height:8px;box-sizing:border-box;border-radius:50%;border:1.5px solid var(--dim)}
.np-helper-body{display:grid;gap:6px;margin:2px 0 8px;padding-inline-start:26px;min-width:0;overflow-wrap:anywhere;font-size:13px}
.np-helper-body p,.np-helper-body ul,.np-helper-body ol{margin:0}.np-helper-body .md > :first-child{margin-top:0}.np-helper-body .md > :last-child{margin-bottom:0}
.np-helper-ev{padding-inline-start:18px;display:grid;gap:2px}.np-helper-limits{color:var(--dim)}
.np-helper-src{display:flex;flex-wrap:wrap;gap:4px 14px}.np-helper-steps{padding-inline-start:18px;color:var(--dim);font-size:12px}
@media (max-width:640px){.np-helper-line{min-height:44px}}
.np-agent{border:1px solid var(--line);border-radius:var(--r-card);padding:12px;display:grid;gap:8px;background:var(--raised)}
.np-agent h3{margin:0;font-size:15px}.np-agent dl{display:grid;grid-template-columns:max-content 1fr;gap:6px 14px;margin:0}
.np-agent dt{color:var(--dim)}.np-agent dd{margin:0;white-space:pre-wrap;overflow-wrap:anywhere;min-width:0}
/* Who said what, at a glance (the mockup's group chat): you on the right; Haskap and guests on the
   left, each with its round mark and its name above its words. */
.np-msgs > .np-msg{justify-self:start;max-width:min(680px,88%);min-width:0;overflow-wrap:anywhere}
.np-msgs > .np-msg[data-who=person]{justify-self:end;background:var(--bubble-me);border-color:transparent;border-start-start-radius:min(16px,var(--r-cap));border-start-end-radius:min(16px,var(--r-cap));border-end-end-radius:min(4px,var(--r-cap));border-end-start-radius:min(16px,var(--r-cap))}
.np-msgs > .np-msg[data-who=person] > .np-who{display:none}
.np-msgs > .np-msg[data-who=planner],.np-msgs > .np-msg[data-who=guest],.np-msgs > .np-msg[data-who=card]{position:relative;margin-inline-start:40px;max-width:min(680px,calc(88% - 40px));background:var(--raised);border:1px solid var(--line);border-start-start-radius:min(4px,var(--r-cap));border-start-end-radius:min(16px,var(--r-cap));border-end-end-radius:min(16px,var(--r-cap));border-end-start-radius:min(16px,var(--r-cap))}
/* Each agent's color (harness.haskap_agents.colors): its hue mixed with the theme's ink, so it
   reads in light and dark themes alike; an agent's message, mark and chip take it (--agent-color). */
:root{--ac-amber:color-mix(in oklab,#e5b000 72%,var(--ink));--ac-teal:color-mix(in oklab,#0d9488 72%,var(--ink));
  --ac-violet:color-mix(in oklab,#7c3aed 72%,var(--ink));--ac-rose:color-mix(in oklab,#e11d48 72%,var(--ink));
  --ac-sky:color-mix(in oklab,#0284c7 72%,var(--ink));--ac-green:color-mix(in oklab,#16a34a 72%,var(--ink));
  --ac-orange:color-mix(in oklab,#ea580c 72%,var(--ink));--ac-fuchsia:color-mix(in oklab,#c026d3 72%,var(--ink))}
.np-msgs > .np-msg[data-who=guest],.np-msgs > .np-msg[data-who=card]{border-inline-start:3px solid var(--agent-color,var(--st-warning))}
.np-msgs > .np-msg[data-mark]::before{content:attr(data-mark);position:absolute;inset-inline-start:-40px;top:0;width:30px;height:30px;box-sizing:border-box;border-radius:min(50%,var(--r-cap));display:grid;place-items:center;font-size:11.5px;font-weight:700;background:var(--accent-fill);color:var(--on-accent)}
.np-msgs > .np-msg[data-logo]::before{background:var(--raised) url("/assets/haskap-oss.svg") center/90% auto no-repeat;box-shadow:inset 0 0 0 1px var(--line)}
.np-msgs > .np-msg[data-who=guest]::before,.np-msgs > .np-msg[data-who=card]::before{background:var(--panel);color:var(--agent-color,var(--st-warning));border:1.5px solid var(--agent-color,var(--st-warning))}
/* An agent's picture in its mark, in place of its letter; its color stays as the ring. */
.np-msgs > .np-msg[data-avatar]::before{content:'';background:var(--agent-avatar) center/cover no-repeat,var(--panel);border-width:2px}
/* A long conversation (npLong): the messages far from what is on the screen are neither laid out nor
   painted until they come near it, each keeping the height it had (or about has) meanwhile. Their
   marks stand outside their boxes. Such a message is missing for a screen reader, so only where the
   desktop app says that none is in use (policy.cjs readerScript); a browser does not tell. */
[data-no-reader] .np-msgs[data-long] > .np-msg:nth-last-child(n+31){content-visibility:auto;contain-intrinsic-size:auto 640px auto var(--np-high,120px);overflow-clip-margin:48px}
@media print{[data-no-reader] .np-msgs[data-long] > .np-msg{content-visibility:visible!important}}
.np-notice{display:flex;align-items:center;gap:12px;margin:6px 0;color:var(--dim);font-size:12.5px;text-align:center}
.np-notice::before,.np-notice::after{content:'';flex:1;height:1px;background:var(--line)}
.np-quiet{margin:0;text-align:center;color:var(--dim);font-size:12.5px;line-height:1.5}
.np-quiet-model{text-decoration:underline dotted;text-underline-offset:3px;cursor:help}
/* An agent asking to speak (in Ask mode): a quiet line with its two answers. */
.np-ask{display:flex;align-items:center;justify-content:center;flex-wrap:wrap;gap:8px 10px;margin:4px 0;font-size:13px;color:var(--ink)}
.np-ask > .np-ask-words{font-weight:600}
.np-ask > .dim{font-size:12.5px}
/* Haskap's suggestion of a chat of its own for another goal, and what came along to one. */
.np-new-chat{flex-direction:column;text-align:center;padding:12px;border:1px solid var(--line);border-radius:var(--r-card)}
.np-new-chat .np-carried{width:100%}
.np-new-chat-row{display:flex;flex-wrap:wrap;justify-content:center;gap:8px}
.np-carried > summary{cursor:pointer;font-size:12.5px;color:var(--dim)}
.np-carried-body{margin-top:6px;font-size:13px;text-align:start;overflow-wrap:anywhere}
.np-new-chat > .np-problem-line:empty{display:none}
.np-from-chat{font-size:12.5px;margin-bottom:8px}
/* Who's here: a button at the start of the top bar, across from Workspace, with each agent's mark
   overlapping the one before and how many there are (quiet while Haskap is alone); its panel says each
   one's name and model, then who may join and Spread models. */
.hdr .np-here{display:inline-flex;align-items:center;gap:8px;min-height:32px;padding:0 11px 0 7px;white-space:nowrap;flex:none}
[dir=rtl] .hdr .np-here{padding:0 7px 0 11px}
.np-here[hidden]{display:none}
.np-here[aria-expanded=true]{background:var(--accent-soft);border-color:var(--accent-ring)}
.np-here-marks{display:inline-flex;align-items:center}
.np-here-marks > *{box-shadow:0 0 0 1.5px var(--bg)}.np-here-marks > * + *{margin-inline-start:-3px}
.np-here-mark{display:inline-grid;place-items:center;width:20px;height:20px;flex:none;border-radius:min(50%,var(--r-cap));font-size:11px;font-weight:700;background:var(--panel);color:var(--agent-color,var(--st-warning));border:1.5px solid var(--agent-color,var(--st-warning));box-sizing:border-box}
.np-here-mark[data-agent=haskap]{border:0;background:url("/assets/haskap-oss.svg") center/contain no-repeat}
.np-here-mark[data-avatar]{color:transparent;background:var(--agent-avatar) center/cover no-repeat,var(--panel)}
.np-here-mark[data-more]{color:var(--dim);border-color:var(--line);font-size:10px}
.np-here-list{list-style:none;margin:0;padding:0;display:grid;gap:2px}
.np-here-list li{display:grid;grid-template-columns:20px minmax(0,1fr) auto;gap:0 10px;align-items:center;min-height:44px}
.np-here-list li + li{border-top:1px solid var(--line-soft)}
.np-here-list b{font-weight:600;overflow-wrap:anywhere}.np-here-list .dim{display:block;font-size:12.5px;overflow-wrap:anywhere}
.hdr .np-here[data-alone]:not([aria-expanded=true]){border-color:transparent;background:none;box-shadow:none;color:var(--dim);font-weight:500}
.hdr .np-here[data-alone]:hover{background:var(--line-soft);color:var(--ink)}
.np-here-set{display:grid;margin-top:8px;border-top:1px solid var(--line)}
.np-here-row{display:flex;align-items:center;gap:10px;min-height:52px}
.np-here-row + .np-here-row{border-top:1px solid var(--line-soft)}
.np-here-about{flex:1;min-width:0}.np-here-name{display:flex;align-items:center;font-weight:600;overflow-wrap:anywhere}
.np-here-about .dim{display:block;font-size:12.5px;overflow-wrap:anywhere}
.np-here-knot{display:inline-flex;flex:none;width:14px;height:14px;margin-inline-end:6px}
.np-here-knot svg{display:block;width:100%;height:100%;overflow:visible}
.np-here-knot path{fill:none;stroke:currentColor;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.np-here-step{display:inline-flex;flex:none;gap:4px}
.np-here-step > button{width:32px;min-width:32px;height:32px;min-height:32px;margin:0;padding:0;display:grid;place-items:center;font-size:16px;line-height:1}
.np-here-set > .np-problem-line{margin:4px 0 0}.np-here-set > .np-problem-line:empty{display:none}
@media (max-width:640px){.hdr .np-here{min-height:44px;margin-inline-start:4px}.np-here-words{display:none}.np-here-list button{min-height:40px}}
/* The quiet line about an agent not used in a while: its words, then Remove and Keep. Not a
   message: nothing in it is told to Haskap or the agents. */
/* An agent not used for a while: asked as every ask in the chat is (.np-ask). */
/* Haskap's questions, above the box: the question in the display face, numbered rows with a line
   between them, Other as a row of its own. */
.np-survey{border:1px solid var(--line);border-radius:min(14px,var(--r-cap));background:var(--raised);box-shadow:var(--shadow-md);padding:10px;margin-bottom:8px;display:grid;gap:2px}
.np-survey-head{display:flex;align-items:center;gap:10px;justify-content:space-between;padding:2px 4px 8px}
.np-survey-head b{flex:1;font-family:"Instrument Serif",Georgia,serif;font-weight:400;font-size:18px;color:var(--ink)}
.np-survey-more{white-space:pre-line;overflow-wrap:anywhere;max-height:30vh;overflow-y:auto;padding:0 4px 10px;color:var(--dim);font-size:13.5px;line-height:1.5}
.np-survey-nav{display:inline-flex;align-items:center;gap:6px;flex:none;color:var(--dim);font-size:12.5px;white-space:nowrap}
.np-survey-nav button{min-height:24px;width:24px;min-width:24px;padding:0;border:0;background:transparent;color:var(--dim);font-size:16px;border-radius:min(6px,var(--r-cap))}
.np-survey-nav button:not(:disabled):hover{background:var(--accent-soft);color:var(--link)}
.np-survey-nav button:disabled{opacity:.35}
.np-survey-body{display:grid;gap:2px}
.np-survey-opt{display:flex;justify-content:flex-start;width:100%;gap:12px;align-items:center;text-align:start;min-height:42px;padding:4px 6px;border:0;border-top:1px solid var(--line-soft);border-radius:0;background:transparent;color:var(--ink);font:inherit;font-size:14px;font-weight:400;cursor:pointer}
.np-survey-opt:hover,.np-survey-opt[aria-pressed=true]{background:var(--accent-soft)}
.np-survey-opt small{display:block;color:var(--dim);font-size:12.5px}
.np-survey-num{display:inline-grid;place-items:center;flex:none;width:22px;height:22px;border-radius:min(6px,var(--r-cap));background:var(--panel);color:var(--link);font-size:12px;font-weight:600;font-variant-numeric:tabular-nums}
.np-survey-other{display:flex;gap:12px;align-items:center;min-height:42px;padding:0 6px;border-top:1px solid var(--line-soft);cursor:text}
.np-survey-other:hover,.np-survey-other:focus-within{background:var(--accent-soft)}
.np-survey .np-survey-other input{flex:1;min-width:0;border:0;border-radius:0;background:transparent;height:40px;padding:0;font-size:14px;color:var(--ink);box-shadow:none;outline:none}
.np-survey-keys{color:var(--faint);font-size:11.5px;padding:6px 4px 0;text-align:center}
/* Who asks, and for which step: a tag at the top of each page of the panel. */
.np-ask-who{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;padding:2px 4px 4px;font-size:12.5px;color:var(--dim)}
.np-ask-tag{padding:2px 8px;border-radius:min(999px,var(--r-cap));background:var(--accent-soft);color:var(--link);font-weight:600}
@media (max-width:640px){.np-agent dl{grid-template-columns:1fr}}
/* What an agent did in a turn (the Timeline), one line at the top of its message, opening to a rail of
   its steps; failures, refusals and changed files stay in view under the line. */
.np-tl{display:grid;grid-template-columns:minmax(0,1fr);gap:4px;margin:0 0 6px;min-width:0}
.np-tl-head{display:flex;align-items:flex-start;justify-content:flex-start;gap:8px;flex-wrap:nowrap;min-height:30px;height:auto;padding-block:5px;padding-inline:4px 8px;border:0;background:transparent;color:var(--dim);font:inherit;font-size:13px;font-weight:400;line-height:1.4;border-radius:min(8px,var(--r-cap));text-align:start;justify-self:start;max-width:100%;min-width:0}
.np-tl-head > .ui-chev,.np-tl-head > .st-ic,.np-tl-head > .ui-twin-mini{flex:none;margin-top:2px}
.np-tl-head > .np-tl-words{flex:0 1 auto;min-width:0;overflow-wrap:anywhere}
button.np-tl-head{cursor:pointer}
button.np-tl-head:hover{background:var(--accent-soft);color:var(--ink)}
.np-tl-head .np-tl-t{color:var(--ink);font-weight:500}
.np-tl-attn{color:var(--st-warning);font-weight:600}.np-tl-attn[data-tone=bad]{color:var(--st-failed)}
.np-tl-timer{font-variant-numeric:tabular-nums;color:var(--dim);font-size:12.5px}
.np-rail{list-style:none;margin-block:0 2px;margin-inline:10px 0;padding-block:0;padding-inline:14px 0;border-inline-start:2px solid var(--line);display:grid;grid-template-columns:minmax(0,1fr);gap:2px;min-width:0}
.np-rail.np-rail-attn{border-inline-start-color:transparent}
.np-step{position:relative;min-width:0}
.np-step > .np-mk{position:absolute;inset-inline-start:-22px;top:6px;width:14px;height:14px;display:grid;place-items:center;background:var(--raised)}
.np-step > .np-mk .st-ic{width:12px;height:12px}
.np-step > .np-mk .ui-twin-mini{width:14px;height:14px}
.np-step > .np-mk .ui-twin-mini .ui-arc-a{width:14px;height:14px}.np-step > .np-mk .ui-twin-mini .ui-arc-b{width:9px;height:9px}
.np-step-line{display:flex;width:100%;min-height:0;height:auto;align-items:flex-start;justify-content:flex-start;flex-wrap:nowrap;gap:6px;padding:3px 6px;margin-inline-start:-6px;border:0;background:transparent;font:inherit;font-size:13.5px;font-weight:400;line-height:1.45;color:var(--dim);cursor:default;border-radius:min(6px,var(--r-cap));text-align:start;min-width:0}
.np-step-line[aria-expanded]{cursor:pointer}
.np-step-line[aria-expanded]:hover{background:var(--accent-soft)}
.np-step-line .ui-chev{flex:none;width:12px;height:12px;margin-top:4px}
.np-step-line .np-chev-space{width:12px;flex:none}
.np-step[data-state=running] .np-tl-t{color:var(--link)}
.np-line{display:block;flex:1 1 auto;min-width:0;overflow-wrap:anywhere}
.np-line > :is(.np-tl-m,.np-tl-names,.np-tl-timer,.np-tl-chip){margin-inline-start:2px}
.np-line code{font-family:var(--mono);font-size:12.5px;background:var(--code);color:var(--code-ink);padding:1px 5px;border-radius:min(5px,var(--r-cap));box-decoration-break:clone;-webkit-box-decoration-break:clone}
.np-line .np-tl-t{color:var(--ink);font-weight:500}
.np-line .np-tl-m{color:var(--dim);font-size:12.5px}
.np-line .np-tl-names{color:var(--dim);font-size:12.5px;font-family:var(--mono)}
.np-line[data-state=failed] .np-tl-m{color:var(--st-failed)}
.np-tl-who{font-size:11.5px;color:var(--dim);border:1px solid var(--line);border-radius:min(999px,var(--r-cap));padding:0 7px;line-height:18px;background:var(--panel);white-space:nowrap}
.np-tl-chip{display:inline-flex;align-items:center;padding:0 7px;border-radius:min(999px,var(--r-cap));border:1px solid var(--line);font-size:11.5px;color:var(--dim);background:var(--panel);line-height:18px;white-space:nowrap}
.np-tl-chip[data-tone=add]{color:var(--st-completed)}.np-tl-chip[data-tone=del]{color:var(--st-failed)}
.np-tl-chip[data-tone=new]{color:var(--st-completed);border-color:color-mix(in srgb,var(--st-completed) 45%,var(--line))}
.np-tl-chip[data-tone=changed]{color:var(--link);border-color:var(--accent-ring)}
.np-tl-chip[data-tone=deleted]{color:var(--st-failed)}
.np-step-body{padding:2px 0 8px;min-width:0;display:grid;grid-template-columns:minmax(0,1fr);gap:8px;font-size:13px}
.np-step-body p{margin:0}
.np-step-kids{list-style:none;margin:2px 0 4px;padding-block:0;padding-inline:12px 0;display:grid;grid-template-columns:minmax(0,1fr);gap:1px;border-inline-start:1px dashed var(--line);min-width:0}
.np-step-kids .np-step > .np-mk{inset-inline-start:-19px;top:6px;width:10px;height:10px}
.np-step-kids .np-step > .np-mk .st-ic{width:9px;height:9px}
.np-tl-refused{border-inline-start:3px solid var(--st-warning);padding:6px 10px;background:color-mix(in srgb,var(--st-warning) 9%,transparent);border-start-start-radius:0;border-start-end-radius:min(8px,var(--r-cap));border-end-end-radius:min(8px,var(--r-cap));border-end-start-radius:0;overflow-wrap:anywhere}
.np-tl-failed{border-inline-start:3px solid var(--st-failed);padding:6px 10px;background:color-mix(in srgb,var(--st-failed) 8%,transparent);border-start-start-radius:0;border-start-end-radius:min(8px,var(--r-cap));border-end-end-radius:min(8px,var(--r-cap));border-end-start-radius:0;overflow-wrap:anywhere}
.np-term{border-radius:min(8px,var(--r-cap));background:var(--code);color:var(--code-ink);font-family:var(--mono);font-size:12px;line-height:1.5;min-width:0;overflow:hidden}
.np-term-head{display:flex;gap:8px;align-items:center;padding:6px 10px;border-bottom:1px solid color-mix(in srgb,var(--code-ink) 14%,transparent);flex-wrap:wrap}
button.np-term-head{width:100%;justify-content:flex-start;border:0;background:none;color:inherit;font:inherit;text-align:start;cursor:pointer;min-height:34px;scroll-margin-top:50px}button.np-term-head[aria-expanded=true]{border-bottom:1px solid color-mix(in srgb,var(--code-ink) 14%,transparent)}
.np-term-head .np-term-cmd{flex:1;min-width:0;overflow-wrap:anywhere}
.np-term-body{margin:0;padding:6px 10px;max-height:200px;overflow:auto;white-space:pre-wrap;overflow-wrap:anywhere;font:inherit}
.np-term-body .np-term-err{color:var(--st-failed)}
.np-term-body .np-term-more{opacity:.7;font-style:italic}
.np-term-foot{display:flex;gap:6px 10px;flex-wrap:wrap;align-items:center;padding:6px 10px;border-top:1px solid color-mix(in srgb,var(--code-ink) 14%,transparent);font-family:Geist,system-ui,sans-serif;font-size:12px;opacity:.9}
.np-term-foot button{min-height:0;height:auto;padding:0;font-size:12px}
.np-term-foot .ui-twin-mini{width:14px;height:14px}.np-term-foot .ui-twin-mini .ui-arc-a{width:14px;height:14px}.np-term-foot .ui-twin-mini .ui-arc-b{width:9px;height:9px}
.np-exit{padding:0 7px;border-radius:min(999px,var(--r-cap));font-size:11.5px;font-weight:600;line-height:18px;font-family:Geist,system-ui,sans-serif;white-space:nowrap}
.np-exit[data-ok=true]{background:color-mix(in srgb,var(--st-completed) 22%,transparent);color:var(--st-completed)}
.np-exit[data-ok=false]{background:color-mix(in srgb,var(--st-failed) 22%,transparent);color:var(--st-failed)}
.np-exit[data-ok=run]{background:color-mix(in srgb,var(--link) 18%,transparent);color:var(--link)}
.np-tl-rows{list-style:none;margin:0;padding:0;display:grid;gap:2px;min-width:0}
.np-tl-rows li{display:flex;gap:8px;align-items:baseline;flex-wrap:wrap;padding:3px 0;border-bottom:1px solid var(--line-soft);min-width:0;overflow-wrap:anywhere}
.np-tl-rows li:last-child{border-bottom:0}
.np-tl-rows .np-tl-site{margin-inline-start:auto;color:var(--dim);font-size:12px}
.np-step-body .er-diff-file{margin:0}
.np-step-body .er-diff-lines{max-height:260px;overflow:auto}
.np-tl-changed{display:flex;flex-wrap:wrap;gap:4px 6px;align-items:center;margin-block:0 4px;margin-inline:32px 0}
.np-tl-changed .np-tl-m{color:var(--dim);font-size:12.5px}
.np-tl-chip-btn{min-height:0;height:auto;cursor:pointer;font-family:var(--mono);font-size:11.5px}
.np-tl-chip-btn:hover{background:var(--accent-soft)}
@media (max-width:640px){
  /* Haskap's and the guests' messages take the whole width (the name above says who), so a rail,
     a terminal or a diff has room. */
  .np-msgs > .np-msg[data-who=planner],.np-msgs > .np-msg[data-who=guest]{margin-inline-start:0;max-width:100%}
  .np-msgs > .np-msg[data-who=planner]::before,.np-msgs > .np-msg[data-who=guest]::before{display:none}
  .np-rail{margin-inline-start:4px}.np-tl-changed{margin-inline-start:0}}
`;
(() => { const s = document.createElement('style'); s.id = 'newplan-css'; s.textContent = NEWPLAN_CSS; document.head.append(s); })();

// How often a running turn is followed, in milliseconds; and a conversation with agents in it
// while nothing runs.
const NP_POLL_MS = 2000;
const NP_AGENTS_POLL_MS = 30000;
// How often while a reply is being written (v.drafts), so it reads as it is written.
const NP_DRAFT_POLL_MS = 700;
// A crew's conversation, read again this often (teammates' messages, page/crews.js).
const NP_CREW_POLL_MS = 2500;
// What each open conversation with Haskap last read (GET /api/agents/c/<id>), by id: the composer
// is its chat box (index.html updateComposer: Send, or Stop while it speaks).
const agentViews = new Map();
// Reads the open conversation again now (set by renderAgentConversation; the composer calls it
// after sending or stopping).
let npRefresh = null;
// Conversations whose next message is the change Adjust plan asked for (the composer says so).
const npAdjusting = new Set();
// What the next new conversation is started for: 'agent' after New agent (the composer says so,
// and its first message asks Haskap to make an agent), 'edit_agent' after Edit with Haskap (with
// npNewAgent, the agent to change, and its name), 'workflow' after New workflow, 'entry' after New
// entry (the Catalog's Custom tab); '' otherwise. index.html updateComposer clears
// them once another page opens.
let npNewIntent = '', npNewAgent = {id: '', name: ''};
// The skill pack chosen in the Catalog for the next new conversation (its "Make an agent with it"
// or "Add to a workflow"), by entry id; '' otherwise. Cleared with npNewIntent.
let npNewPack = '';
// Haskap's opening shown on the new conversation's page: {intent, pack} it was assembled for, or
// null (GET /api/agents/opening; npOpeningInto).
let npOpening = null;

// New agent (Agents & workflows): agents are made through Haskap, never in a form. Opens a new
// conversation with Haskap's own first message (npOpeningInto); the person's first message
// describes the agent; Haskap asks what it needs and proposes it. With an agent of the person's
// ({id, name}: Edit with Haskap in its View agent), the conversation starts from that agent as
// saved, and Haskap proposes its changes, saved as a new version. With {pack} (a skill pack's
// "Make an agent with it" in the Catalog), the opening names that pack and its suggestions use it.
function npStartAgent(agent){
  npNewIntent = agent && agent.id ? 'edit_agent' : 'agent';
  npNewAgent = agent && agent.id ? {id: agent.id, name: agent.name || ''} : {id: '', name: ''};
  npNewPack = agent && agent.pack ? String(agent.pack) : '';
  open('none');
  if (typeof updateComposer === 'function') updateComposer();
  const box = $('#input'); if (box) box.focus();
}

// New workflow (Agents & workflows' Workflows tab, or a skill pack's "Add to a workflow" with
// {pack}): a new conversation with Haskap's own first message about workflows; Haskap plans one
// from catalog entries and skills, kept on the Workflows tab.
function npStartWorkflow(opts){
  npNewIntent = 'workflow'; npNewAgent = {id: '', name: ''};
  npNewPack = opts && opts.pack ? String(opts.pack) : '';
  open('none');
  if (typeof updateComposer === 'function') updateComposer();
  const box = $('#input'); if (box) box.focus();
}

// New entry (the Catalog's Custom tab, page/custom_entries.js ceNew): a new conversation with Haskap's own
// first message about custom entries; the person gives an idea, a folder or a GitHub link, and Haskap shows
// the card that starts making it (ceMakeCard).
function npStartEntry(){
  npNewIntent = 'entry'; npNewAgent = {id: '', name: ''}; npNewPack = '';
  open('none');
  if (typeof updateComposer === 'function') updateComposer();
  const box = $('#input'); if (box) box.focus();
}

// "Ask Haskap to use it" (a skill pack in the Catalog): a new conversation with "Use <name> to "
// typed in the box and the cursor at its end; nothing is sent. A draft already in the box is kept,
// the words put after it on a line of their own.
function npAskToUse(name){
  npNewIntent = ''; npNewAgent = {id: '', name: ''}; npNewPack = '';
  open('none');
  const box = $('#input'); if (!box) return;
  const words = 'Use ' + name + ' to ';
  const had = box.value.replace(/\s+$/, '');
  box.value = had ? had + '\n\n' + words : words;
  box.dispatchEvent(new Event('input', {bubbles: true}));
  box.focus();
  box.setSelectionRange(box.value.length, box.value.length);
}

// Whether the new conversation's page shows Haskap's opening for the intent now (the composer
// sends opening: true, and the server keeps it as the first message).
function npOpeningShown(){
  return !!(npOpening && npOpening.intent === npNewIntent && npOpening.pack === npNewPack
    && document.querySelector('#thread [data-part=np-opening] [data-part=np-opening-text]'));
}

// Haskap's own first message on the new conversation's page, for New agent, New workflow and New entry
// (npNewIntent 'agent', 'workflow' or 'entry'): put into box (the thread) as a Haskap message (its
// logo, "Haskap" above it), never as the person's. Its words, examples included, come whole from
// GET /api/agents/opening, which the server assembles from the catalog and the repository's file
// names with no model call (scripted: drawn at once, no typing dots). The person's reply is the
// conversation's next message; from there it is a normal conversation. Returns: whether it drew one.
function npOpeningInto(box){
  const intent = typeof npNewIntent === 'string' ? npNewIntent : '';
  if (intent !== 'agent' && intent !== 'workflow' && intent !== 'entry') { npOpening = null; return false; }
  const pack = npNewPack;
  npOpening = {intent, pack};
  // The conversation's own page and message (npMessage), so nothing changes when the person replies.
  const page = el('div', 'np-page'), msgs = el('div', 'np-msgs'); msgs.dataset.part = 'np-opening'; msgs.setAttribute('aria-live', 'polite');
  page.append(msgs); box.append(page);
  const failed = words => msgs.append(el('p', 'np-problem', words));
  const q = '/api/agents/opening?for=' + intent + (pack ? '&pack=' + encodeURIComponent(pack) : '');
  uiWait(msgs, api(q)).then(o => {
    if (!msgs.isConnected || npNewIntent !== intent || npNewPack !== pack) return;
    if (!o || o.error) { failed((o && o.error) || T('Haskap could not open this.')); return; }
    // The whole message, examples included, drawn as any message of Haskap's (Markdown).
    const m = npMessage({who: 'planner', text: o.text || ''}, null); m.querySelector('.md').dataset.part = 'np-opening-text';
    msgs.append(m);
  }).catch(e => { if (msgs.isConnected && e.message !== 'locked') failed(T('Haskap could not open this: {error}', {error: e.message})); });
  return true;
}

// The agent Haskap proposed (v.agent: {version, fields, tools, skills, saved, edit_of}): the same
// card as on Agents & workflows, without its maker, with Save agent and Change it while it is
// proposed and View agent and View details working here (page/myagents.js awProposedCard); once
// saved, "✓ Saved · Open in Agents & workflows". Changes to an agent of the person's (edit_of:
// Edit with Haskap) are "Proposed changes", saved as its new version, its limits kept as they
// are. Returns the element.
function npAgent(cid, v, refresh){
  return awProposedCard(cid, v, refresh);
}

// A text box with voice input (page/voice.js) that remembers whether its text came from speech.
// Returns {box (the element), input, spoken () (true when voice put text in), clear ()}.
function npBox(placeholder){
  const box = el('div', 'np-box'), input = el('textarea'); input.placeholder = placeholder; input.rows = 2;
  let spoken = false, voice = null;
  const bar = el('div', 'np-row');
  if (window.HaskapVoice) { voice = window.HaskapVoice.attach(input, {onText: () => { spoken = true; }}); bar.append(voice.el); }
  box.append(input, bar);
  return {box, input, bar, spoken: () => spoken, clear: () => { input.value = ''; spoken = false; }};
}

// Follows a job that starts a conversation until it has an id, then opens it.
async function npFollowJob(job, out){
  for (;;) {
    const j = await api('/api/agents/job/' + encodeURIComponent(job)).catch(e => reachError(e));
    if (j.state === 'done' && j.id) { open('planner', j.id); return; }
    if (j.state === 'failed' || j.error) { out.textContent = ''; out.append(el('p', 'np-problem', j.error || T('It could not start.'))); return; }
    await new Promise(r => setTimeout(r, NP_POLL_MS));
    if (view.kind !== 'planner') return;
  }
}

// #planner: what Haskap does, a form to start a conversation (request, connection, voice), and
// the conversations so far.
async function renderNewPlanner(id){
  if (id) return renderAgentConversation(id);
  const mine = renderSeq;
  $('#title').textContent = '';
  const page = el('div', 'np-page'); page.dataset.part = 'new-planner';
  page.append(el('h2', null, T('Plan with Haskap')),
    el('p', 'np-lead', T('Haskap runs on your plan’s own client. It asks at most five questions, proposes a task and a plan made only of catalog entries, with the workflow that runs it, and you can invite guests such as the Critic. Start the plan and it runs on the LangGraph host under Haskap’s controls. The conversation box plans here too when Haskap’s model is on a plan.')));
  $('#thread').append(page);
  let o;
  try { o = await uiWait(page, api('/api/agents')); } catch (e) { if (e.message !== 'locked') page.append(el('div', 'problem', T('Could not load: {error}', {error: e.message}))); return; }
  if (mine !== renderSeq) return;
  const form = el('section', 'np-form'); form.dataset.part = 'new-planner-form';
  const b = npBox(T('What do you want done?'));
  const sel = el('select'); sel.id = 'np-connection'; sel.setAttribute('aria-label', T('Connection'));
  for (const c of o.connections || []) { const opt = el('option', null, c); opt.value = c; sel.append(opt); }
  const go = el('button', 'primary', T('Start')); go.type = 'button'; go.id = 'np-start';
  const out = el('div');
  if (!(o.connections || []).length) { go.disabled = true; out.append(el('p', 'dim', T('Connect a model in Settings, Models first.'))); }
  b.bar.append(sel, go);
  go.onclick = async () => {
    if (!b.input.value.trim()) { b.input.focus(); return; }
    go.disabled = true; out.textContent = ''; out.append(uiWorkingLine('p', T('Haskap is reading your request…')));
    const r = await post('/api/agents/planner', {request: b.input.value, connection: sel.value, spoken: b.spoken()}).catch(e => reachError(e));
    if (!r.job) { go.disabled = false; out.textContent = ''; out.append(el('p', 'np-problem', r.error || T('It could not start.'))); return; }
    // The conversation is made at once (its first turn runs on): opened now, it follows the turn.
    if (r.id) open('planner', r.id); else npFollowJob(r.job, out);
  };
  form.append(el('h3', null, T('Start')), b.box, out);
  page.append(form);
  const rows = o.planner || [];
  if (rows.length) {
    const ul = el('ul', 'np-list'); ul.dataset.part = 'np-planner-list';
    for (const r of rows) { const a = el('a', null, r.title || r.id); a.href = '#planner/' + r.id; a.onclick = e => { e.preventDefault(); open('planner', r.id); }; const li = el('li'); li.append(a); ul.append(li); }
    page.append(el('h3', null, T('Conversations with Haskap')), ul);
  }
}

// One message of the conversation: who said it, and its text (Markdown drawn safely by md()).
// An agent asking the person first (harness.haskap_agents.acting: in Ask mode): "Critic has something to add" with Let it speak and Not now, or Haskap asking to reply to
// the agents' points; once answered, what was answered. Returns the line.
// An agent offered for the chat, as one card: Haskap's suggestion outside Full auto (planner
// invite_guest), its reason and Invite, which brings it in asked that; or, in Ask mode, an agent whose
// area the talk reached (m.suggest.join: harness.haskap_agents.places), "Critic would like to join" with
// Let it in and Not now. Both are POST /invite with suggested: true (Not now: yes: false). Answered,
// or the agent here already, the card stays without its buttons, saying what was chosen.
function npSuggest(cid, m, v, refresh){
  const s = m.suggest || {}, d = el('div', 'np-ask'); d.dataset.part = s.join ? 'np-join' : 'np-suggest'; d.setAttribute('role', 'group');
  const words = s.join ? T('{name} would like to join', {name: s.name || ''}) : T('Haskap suggests inviting {name}', {name: s.name || ''});
  d.setAttribute('aria-label', words); d.append(el('span', 'np-ask-words', words));
  if (s.why) d.append(el('span', 'dim', s.why));
  const row = (v.suggestions || []).find(x => s.id ? x.id === s.id : x.guest === s.guest && x.taken) || {};
  if (s.join && (row.taken || row.passed)) { d.append(el('span', 'dim', row.taken ? T('You said yes.') : T('You said not now.'))); return d; }
  if (row.taken || (v.guests || []).some(g => g.id === s.guest)) return d;
  const send = yes => async () => {
    for (const b of d.querySelectorAll('button')) b.disabled = true;
    const r = await post('/api/agents/c/' + cid + '/invite', {guest: s.guest, suggested: true, ...(yes ? {} : {yes: false})})
      .catch(() => ({error: T('Could not reach Haskap.')}));
    if (r && r.error) { for (const b of d.querySelectorAll('button')) b.disabled = false; d.append(el('span', 'np-problem-line', r.error)); return; }
    refresh();
  };
  const go = el('button', s.join ? 'small primary' : 'small', s.join ? T('Let it in') : T('Invite')); go.type = 'button'; go.dataset.part = s.join ? 'np-join-yes' : 'np-suggest-invite'; go.onclick = send(true);
  d.append(go);
  if (s.join) { const no = el('button', 'small ghost', T('Not now')); no.type = 'button'; no.dataset.part = 'np-join-no'; no.onclick = send(false); d.append(no); }
  return d;
}

// Haskap's suggestion of a chat of its own for another goal (harness.haskap_agents.new_chat), shown
// in every approval mode: why, what the new chat would start with, and the person's choice: Start
// the new chat (opened at once) or Keep it in this chat (Haskap goes on with it here). Once
// answered, what was chosen, with a link to the chat started.
function npNewChat(cid, m, v, refresh){
  const s = (v.new_chats || []).find(x => x.id === m.new_chat) || {};
  const d = el('div', 'np-ask np-new-chat'); d.dataset.part = 'np-new-chat'; d.setAttribute('role', 'group');
  const words = T('Haskap suggests a new chat: {title}', {title: s.title || ''}); d.setAttribute('aria-label', words);
  d.append(el('span', 'np-ask-words', words), el('span', 'dim', s.why || ''));
  if (s.state === 'started') { const a = el('a', null, T('Open the new chat')); a.href = '#planner/' + s.chat; a.dataset.part = 'np-new-chat-open';
    a.onclick = e => { e.preventDefault(); open('planner', s.chat); }; d.append(a); return d; }
  if (s.state === 'kept') { d.append(el('span', 'dim', T('You kept it in this chat.'))); return d; }
  d.append(npCarried(T('What it starts with'), s.request, s, cid + ':' + s.id));
  const row = el('div', 'np-new-chat-row'), said = el('span', 'np-problem-line'); said.setAttribute('role', 'alert');
  const send = start => async () => {
    for (const b of row.querySelectorAll('button')) b.disabled = true; said.textContent = '';
    const r = await post('/api/agents/c/' + cid + '/new-chat', {suggestion: s.id, start}).catch(e => reachError(e));
    if (!r.accepted) { for (const b of row.querySelectorAll('button')) b.disabled = false; said.textContent = r.error || T('Not sent.'); return; }
    if (r.id) open('planner', r.id); else refresh();
  };
  const go = el('button', 'small primary', T('Start the new chat')); go.type = 'button'; go.dataset.part = 'np-new-chat-start'; go.onclick = send(true);
  const no = el('button', 'small ghost', T('Keep it in this chat')); no.type = 'button'; no.dataset.part = 'np-new-chat-keep'; no.onclick = send(false);
  row.append(go, no); d.append(row, said);
  return d;
}

// A schedule Haskap proposes for a saved workflow (harness.haskap_agents.schedule_workflow): when it
// runs, on what, and the person's choice: Schedule it or Not now. Once answered, or set by Haskap in
// Full auto, what became of it, with a link to it on the Workflows tab.
function npSchedule(cid, m, v, refresh){
  const s = (v.schedules || []).find(x => x.id === m.schedule) || {rule: {every: 'cron', cron: ''}};
  const d = el('div', 'np-ask np-new-chat'); d.dataset.part = 'np-schedule'; d.setAttribute('role', 'group');
  const words = s.state === 'set' ? T('“{name}” runs by itself', {name: s.name || ''}) : T('Run “{name}” by itself?', {name: s.name || ''}); d.setAttribute('aria-label', words);
  d.append(el('span', 'np-ask-words', words), el('span', null, wfsRuleWords(s.rule)),
    el('span', 'dim', [...Object.entries(s.inputs || {}).map(([k, x]) => k + ': ' + x), s.project_name, s.model_name,
      s.model ? T('at most {limit} a run', {limit: money(s.max_usd)}) : ''].filter(Boolean).join(' · ')));
  if (s.state === 'refused') { d.append(el('span', 'dim', T('You chose not now.'))); return d; }
  const see = () => rcLink(T('See it in Workflows'), '', () => awOpenWorkflow(null, s.schedule), 'np-schedule-open');
  if (s.state === 'set') { d.append(see()); return d; }
  d.append(wfsRunning('span'));
  const asks = wfsAsks(s.confirm); if (asks) d.append(asks);
  if (s.changed) d.append(el('span', 'np-problem-line', T('What it asks you to confirm has changed. Read it, then try again.')));
  const row = el('div', 'np-new-chat-row'), said = el('span', 'np-problem-line'); said.setAttribute('role', 'alert');
  const send = yes => async () => {
    for (const b of row.querySelectorAll('button')) b.disabled = true; said.textContent = '';
    const r = await post('/api/agents/c/' + cid + '/schedule', {schedule: s.id, yes, confirmed: wfsRead(s.confirm)}).catch(e => reachError(e));
    if (!r.ok) { for (const b of row.querySelectorAll('button')) b.disabled = false; said.textContent = sentence(r.error || T('Not sent.')); return; }
    refresh();
  };
  const go = el('button', 'small primary', T('Schedule it')); go.type = 'button'; go.dataset.part = 'np-schedule-yes'; go.onclick = send(true);
  const no = el('button', 'small ghost', T('Not now')); no.type = 'button'; no.dataset.part = 'np-schedule-no'; no.onclick = send(false);
  row.append(go, no); d.append(row, said);
  return d;
}

// What goes along to a chat started from another, folded under label: its first message (request,
// "" where it is in the chat already), Haskap's brief and the names of the files. Opened, it stays
// open (by key) when the conversation is drawn again.
const npCarriedOpen = new Set();
function npCarried(label, request, from, key){
  const x = el('details', 'np-carried'), body = el('div', 'np-carried-body'); x.dataset.part = 'np-carried';
  x.open = npCarriedOpen.has(key); x.ontoggle = () => { if (x.isConnected) npCarriedOpen[x.open ? 'add' : 'delete'](key); };
  if (request) body.append(el('p', null, request));
  body.append(md(from.brief || ''));
  if ((from.files || []).length) body.append(el('p', 'dim', T('Files: {names}', {names: from.files.join(', ')})));
  x.append(el('summary', null, label), body);
  return x;
}

function npAsk(cid, m, refresh){
  const a = m.asks || {}, d = el('div', 'np-ask'); d.dataset.part = 'np-ask'; d.dataset.ask = a.id || '';
  d.setAttribute('role', 'group');
  const haskap = a.kind === 'haskap', talk = a.kind === 'discuss';
  // (A discussion of the agents, in Full auto, still going after many replies: whether they go on,
  // groupchat._turns. A check-in, not a limit.)
  const words = haskap ? T('Haskap can reply to {names} and revise the plan', {names: (a.names || []).join(', ')})
    : talk ? T('The agents are still discussing')
    : T('{name} has something to add', {name: a.name || ''});
  d.setAttribute('aria-label', words);
  d.append(el('span', 'np-ask-words', words));
  if (a.answer != null) { d.append(el('span', 'dim', a.answer === 'yes' ? T('You said yes.') : T('You said not now.'))); return d; }
  const send = yes => async () => {
    for (const b of d.querySelectorAll('button')) b.disabled = true;
    const r = await post('/api/agents/c/' + cid + '/allow', {ask: a.id, yes}).catch(e => reachError(e));
    if (!r.accepted) { for (const b of d.querySelectorAll('button')) b.disabled = false; d.append(el('span', 'np-problem', r.error || T('Not sent.'))); return; }
    refresh();
  };
  const go = el('button', 'small primary', haskap ? T('Let Haskap reply') : talk ? T('Let them go on') : T('Let it speak')); go.type = 'button'; go.dataset.part = 'np-ask-yes'; go.onclick = send(true);
  const no = el('button', 'small ghost', talk ? T('That’s enough') : T('Not now')); no.type = 'button'; no.dataset.part = 'np-ask-no'; no.onclick = send(false);
  d.append(go, no);
  return d;
}

// From this many messages on, those far from the screen wait to be drawn (.np-msgs[data-long]).
const NP_LONG = 60;
// Each message of msgs with what tells it apart across redraws: hostPlanKey, and which of those with the same it is.
function* npKeyed(msgs){
  const nth = new Map();
  for (const k of msgs.children) if (k.classList.contains('np-msg')) {
    const key = [k.dataset.hold || '', k.dataset.at, k.dataset.part, k.dataset.who].join('|'), n = nth.get(key) || 0;
    nth.set(key, n + 1); yield [key + '|' + n, k];
  }
}
// Notes in highs how high the inside of each message is that a long chat has drawn, before it is drawn again.
function npHighs(msgs, highs){
  if (!msgs || !('long' in msgs.dataset)) return;
  for (const [key, k] of npKeyed(msgs)) {
    // (Any piece of it: your own message keeps its name hidden.)
    if (![...k.children].some(x => x.checkVisibility && x.checkVisibility({contentVisibilityAuto: true}))) continue;
    const s = getComputedStyle(k), px = name => parseFloat(s[name]) || 0;
    highs.set(key, k.getBoundingClientRect().height - px('paddingTop') - px('paddingBottom') - px('borderTopWidth') - px('borderBottomWidth'));
  }
}
// Makes a chat of many messages draw only those near the screen: the others get the height they
// had, or about the one their words take, so that the scrollbar is right and nothing read moves.
function npLong(msgs, highs){
  if (msgs.children.length <= NP_LONG) return;
  msgs.dataset.long = '';
  for (const [key, k] of npKeyed(msgs)) {
    const high = highs.get(key);
    k.style.setProperty('--np-high', (high || Math.round(20 + npAbout(k))) + 'px');
  }
}
// About how high message k's words are, in pixels: about 88 letters a line, and room around each piece of it.
function npAbout(k){
  let high = 0;
  for (const part of k.children) for (const p of part.classList.contains('md') ? part.children : [part]) {
    const words = p.tagName === 'DETAILS' ? (p.firstElementChild || p).textContent : p.textContent;
    high += p.tagName === 'PRE' ? 24 + 18 * words.split('\n').length : 8 + 21 * Math.ceil(words.length / 88);
  }
  return high;
}

// Returns: message m of view v, drawn.
function npMessage(m, v){
  // A system line: who joined or left, whom Haskap invited, a rejected survey.
  // Something a member showed on a voice call's stage (harness.voice.call): a card.
  if (m.who === 'system' && m.shared) { const d = el('div', 'np-msg'); d.dataset.who = 'shared'; d.dataset.part = 'np-shared';
    d.append(el('div', 'np-who', (m.shared.by || '') + ' · ' + T('shared on the call')), el('div', 'np-shared-card', T('Shared: {title}', {title: m.shared.title || ''}))); return d; }
  // A deck Haskap presented on a call: its title, its outline, and Present (again, here).
  if (m.who === 'system' && m.deck) { const k = m.deck, d = el('div', 'np-msg'); d.dataset.who = 'shared'; d.dataset.part = 'np-deck';
    d.append(el('div', 'np-who', (k.by || 'Haskap') + ' · ' + T('presented on the call')));
    const c = el('div', 'np-shared-card'); const slides = k.slides || 1;
    c.append(el('b', null, k.title || T('Slides')), ' · ' + plural(slides, T('{n} slide', {n: slides}), T('{n} slides', {n: slides})));
    const more = el('details'); more.append(el('summary', null, T('Its outline')), el('pre', 'np-deck-md', k.markdown || ''));
    const go = el('button', 'ghost small', T('Present')); go.type = 'button'; go.dataset.part = 'np-deck-present';
    go.onclick = () => { if (window.HaskapCall && window.HaskapCall.presentDeck) window.HaskapCall.presentDeck((typeof view !== 'undefined' && view && view.id) || '', k); };
    d.append(c, more, go); return d; }
  // Ink drawn on the stage of a call: a picture of it.
  if (m.who === 'system' && m.ink) { const d = el('div', 'np-msg'); d.dataset.who = 'shared'; d.dataset.part = 'np-ink';
    d.append(el('div', 'np-who', m.text || T('Ink')));
    if (/^data:image\/png;base64,/.test(m.ink.png || '')) { const img = el('img', 'np-ink-pic'); img.src = m.ink.png; img.alt = m.text || T('Ink'); d.append(img); }
    else d.append(el('div', 'np-shared-card', T('{n} marks', {n: m.ink.count || 0})));
    return d; }
  // Haskap's work in its own workspace: a quiet line (page/workspace_panel.js).
  if (m.who === 'system' && m.workspace && typeof wsNote === 'function') return wsNote(m);
  // An agent coming, going or changing model: one quiet line, its model's reason a tip on it
  // ("Critic joined · GPT-6.1-Sol").
  if (m.who === 'system' && m.guest && !m.search) {
    const n = el('div', 'np-quiet'); n.setAttribute('role', 'status'); n.dataset.part = 'np-notice';
    const words = m.join && m.name ? T('{name} joined', {name: m.name}) : (m.text || '');
    n.append(el('span', null, words));
    if (m.join && m.model) {
      const mdl = el('span', 'np-quiet-model', m.model);
      const why = String(m.why || '').replace(/^spread:\s*/, '');
      if (why) { mdl.title = why[0].toUpperCase() + why.slice(1); mdl.tabIndex = 0; mdl.setAttribute('aria-label', m.model + '. ' + mdl.title); }
      n.append(' · ', mdl);
    }
    return n;
  }
  // Haskap opened or closed the chat to other agents, or changed its places (Full auto): said each time.
  if (m.who === 'system' && m.join_change) {
    const c = m.join_change, n = el('div', 'np-quiet'); n.setAttribute('role', 'status'); n.dataset.part = 'np-join-change';
    n.append(el('span', null, c.said === 'opened' ? T('Haskap opened this chat to other agents') : c.said === 'closed' ? T('Haskap closed this chat to other agents')
      : T('Haskap set this chat’s places for agents to {n}', {n: c.places})));
    return n;
  }
  // The chat's lines, each kind with one look: a chapter of the conversation (a voice call starting
  // or ending) is a divider; an install that failed is a problem; a request made on a voice call is
  // an ask, answered on the call; anything else said for you to know is a quiet note.
  if (m.who === 'system' && m.call) { const n = el('div', 'np-notice'); n.setAttribute('role', 'separator'); n.dataset.part = 'np-notice';
    n.append(el('span', null, m.text || '')); return n; }
  if (m.who === 'system' && m.install === 'failed') { const n = el('div', 'np-problem-line'); n.setAttribute('role', 'status'); n.dataset.part = 'np-notice';
    n.append(el('span', null, m.text || '')); return n; }
  if (m.who === 'system' && m.request) { const n = el('div', 'np-ask'); n.setAttribute('role', 'status'); n.dataset.part = 'np-notice';
    n.append(el('span', 'np-ask-words', m.text || ''), el('span', 'dim', T('Answer it on the call.'))); return n; }
  if (m.who === 'system') { const n = el('div', 'np-quiet'); n.setAttribute('role', 'status'); n.dataset.part = 'np-notice';
    n.append(el('span', null, m.text || '')); return n; }
  const d = el('div', 'np-msg'); d.dataset.who = m.who;
  // A teammate's message in a crew (page/crews.js): on the left, by their name and initials.
  const mate = typeof crewMate === 'function' ? crewMate(m) : null;
  if (mate) { d.dataset.who = 'teammate'; d.dataset.mark = mate.mark; d.dataset.tone = mate.tone; }
  // A guest speaks by its name, as anyone in the conversation does: no tag, no verdict badge.
  // A guest's verdict card names its guest on the card (card.name), not on the message.
  // (A teammate's own agent, on your copy of their crew's conversation: "Ray's Reviewer".)
  const who = mate ? mate.name : {person: T('You'), planner: 'Haskap', guest: m.agent_name || m.name || '', card: m.name || (m.card || {}).name || '',
    haskap: 'Haskap'}[m.who] || m.who;
  // Its round mark beside the words (drawn by the CSS): Haskap's logo for Haskap, a guest's
  // first letter.
  if (m.who === 'planner') { d.dataset.mark = ''; d.dataset.logo = ''; }
  else if (m.who === 'guest' || m.who === 'card') d.dataset.mark = (who || '?')[0].toUpperCase();
  // An agent of the group chat that joined in by itself, because something landed in its area,
  // says so.
  const doing = m.who === 'guest' && m.joined_in ? ' · ' + T('joined in (it saw something in its area)') : '';
  // Said on a voice call: marked spoken, with the voice that said it.
  const said = m.who === 'card' ? ((m.card || {}).summary || '') : (m.text || '');
  // A teammate's message (or, on your copy of a crew, what the host's Haskap said) translated
  // into your language by your Haskap (harness.crews.translate): shown translated, with its
  // original a click away.
  if (m.translated && m.who !== 'card') {
    let body = md(m.translated); body.dataset.part = 'np-translated';
    const tog = el('button', 'np-tr-toggle', T('Translated · Show original')); tog.type = 'button'; tog.dataset.part = 'np-tr-toggle';
    tog.setAttribute('aria-pressed', 'false');
    tog.onclick = () => { const orig = tog.getAttribute('aria-pressed') !== 'true';
      const next = md(orig ? said : m.translated); next.dataset.part = orig ? 'np-original' : 'np-translated';
      body.replaceWith(next); body = next; tog.setAttribute('aria-pressed', String(orig));
      tog.textContent = orig ? T('Original · Show translation') : T('Translated · Show original'); };
    d.append(el('div', 'np-who', who + doing + (m.spoken ? ' · ' + T('spoken') + (m.voice ? ' · ' + m.voice : '') : '')), body, tog);
  } else d.append(el('div', 'np-who', who + doing + (m.spoken ? ' · ' + T('spoken') + (m.voice ? ' · ' + m.voice : '') : '')), md(said));
  // Its @mentions stand out: an agent's @you (it asks for you) most of all, said by its name.
  const body = d.querySelector(':scope > .md');
  if (body && npAtMentions(body, (((v || {}).here || {}).agents || []).map(a => a.name)) && (m.who === 'guest' || m.who === 'card')) {
    d.dataset.asksYou = '';
    const head = d.querySelector(':scope > .np-who');
    if (head) { const a = el('span', 'np-asks-you', ' · ' + T('asks you')); a.dataset.part = 'np-asks-you'; head.append(a); }
  }
  if ((m.files || []).length) { const f = el('div', 'dim', T('Attached: {files}', {files: m.files.join(', ')})); f.dataset.part = 'np-files'; d.append(f); }
  const copy = typeof crewAgentCopy === 'function' ? crewAgentCopy(m) : null;
  if (copy) d.append(copy);
  // A message of yours in a crew someone else hosts, not taken by their Haskap yet.
  if (m.sending) { d.dataset.sending = '1'; const s = el('div', 'crew-sending'); uiSay(s, T('Sending…')); s.setAttribute('role', 'status'); d.append(s); }
  // Your own message in a crew, which the others get without what looked like a secret (harness/ui/agents_routes.py).
  if (m.left_out) { const s = el('div', 'crew-sending', T('Something here looks like a secret, so your teammates get this message without it.')); s.dataset.part = 'crew-left-out'; d.append(s); }
  return d;
}

// Marks the @mentions in rendered words node (md's output; code and links left as written): @you
// in the accent colour (np-at-you), another @ name bold (np-at): one word of letters and digits of any
// language, dashes and underscores (harness.haskap_agents.handles), or the full name of one of names, the
// agents here ("@Security Reviewer"). Returns: whether it holds @you.
function npAtMentions(node, names){
  let you = false;
  const long = (names || []).filter(n => /\s/.test(n)).sort((a, b) => b.length - a.length)
    .map(n => n.trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&').replace(/\s+/g, '\\s+') + '(?![\\p{L}\\p{N}\\p{M}_-])');
  const re = new RegExp('(^|[^\\p{L}\\p{N}\\p{M}_@])(@(?:' + [...long, '[\\p{L}\\p{N}\\p{M}_-]*[\\p{L}\\p{N}][\\p{L}\\p{N}\\p{M}_-]*'].join('|') + '))', 'giu');
  const walk = document.createTreeWalker(node, NodeFilter.SHOW_TEXT, {acceptNode: t =>
    t.parentElement && t.parentElement.closest('code, pre, a, .np-at, .np-at-you') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT});
  const texts = []; for (let t = walk.nextNode(); t; t = walk.nextNode()) { re.lastIndex = 0; if (re.test(t.data)) texts.push(t); }
  for (const t of texts) {
    const frag = document.createDocumentFragment(); re.lastIndex = 0;
    let at = 0, mm;
    while ((mm = re.exec(t.data))) {
      const start = mm.index + mm[1].length;
      frag.append(t.data.slice(at, start));
      const isYou = mm[2].toLowerCase() === '@you';
      if (isYou) you = true;
      const sp = el('span', isYou ? 'np-at-you' : 'np-at', mm[2]); sp.dataset.part = isYou ? 'np-at-you' : 'np-at';
      frag.append(sp); at = start + mm[2].length;
    }
    frag.append(t.data.slice(at)); t.replaceWith(frag);
  }
  return you;
}

// A cited report an agent had made: its Sources card (page/sources.js), by the name and mark of the
// agent that asked for it, its card found in the conversation's answers (v.answers) by the message's id.
function npSources(m, v){
  const d = el('div', 'np-msg'), own = !m.guest || m.guest === 'haskap'; d.dataset.part = 'np-sources';
  d.dataset.who = own ? 'planner' : 'guest'; if (own) { d.dataset.mark = ''; d.dataset.logo = ''; } else d.dataset.mark = (m.name || '?')[0].toUpperCase();
  const c = ((v && v.answers) || []).find(x => x.id === m.answer) || {status: 'answered', answer: m.text || ''};
  d.append(el('div', 'np-who', (m.name || 'Haskap') + (m.spoken ? ' · ' + T('spoken') : '')),
    typeof hostSourcesCard === 'function' ? hostSourcesCard(c) : md(m.text || ''));
  return d;
}

// ------------------------------------------------------------------ the Timeline
// What Haskap and its guests did in a turn (v.activity, harness.haskap_agents.activity), inside
// the message the turn led to: while it works, "Working 0:24 · 11 actions" and each step on a rail
// (present-tense words while it runs, past tense once done; like steps in a row as one, "Read 5
// files", their names in view); a running command shows its live tail and an edit its diff.
// When the turn ends it folds to one line ("Worked for 52 s · read 5 files, ran 1 command · 1
// refused"), its failures and refusals staying open under it and the files it changed as chips
// that open the Workspace panel's Changes tab (page/workspace_panel.js). A step waiting for the
// person's yes (a voice call's question) says "Waiting for your yes: ..." and stays in view too.
// The voice call's Chat panel draws it compact (npTimeline's o.compact: page/voice_call.js).

// Each kind of step's words, as whole sentences with {what} where its target goes (a file, a query, a
// command), so each language puts it where its own word order does: [while it runs, once done,
// failed] with a target, the same three without one, then its plain verb with and without a
// target (after "Refused:").
const NP_TL_WORDS = {
  read: [T('Reading {what}'), T('Read {what}'), T('Could not read {what}'), T('Reading'), T('Read'), T('Could not read'), T('read {what}'), T('read')], list: [T('Listing {what}'), T('Listed {what}'), T('Could not list {what}'), T('Listing'), T('Listed'), T('Could not list'), T('list {what}'), T('list')], search: [T('Searching for {what}'), T('Searched for {what}'), T('Could not search for {what}'), T('Searching for'), T('Searched for'), T('Could not search for'), T('search for {what}'), T('search for')],
  query: [T('Querying {what}'), T('Queried {what}'), T('Could not query {what}'), T('Querying'), T('Queried'), T('Could not query'), T('query {what}'), T('query')], archive: [T('Looking inside {what}'), T('Looked inside {what}'), T('Could not look inside {what}'), T('Looking inside'), T('Looked inside'), T('Could not look inside'), T('look inside {what}'), T('look inside')],
  write: [T('Writing {what}'), T('Wrote {what}'), T('Could not write {what}'), T('Writing'), T('Wrote'), T('Could not write'), T('write {what}'), T('write')], edit: [T('Editing {what}'), T('Edited {what}'), T('Could not edit {what}'), T('Editing'), T('Edited'), T('Could not edit'), T('edit {what}'), T('edit')], delete: [T('Deleting {what}'), T('Deleted {what}'), T('Could not delete {what}'), T('Deleting'), T('Deleted'), T('Could not delete'), T('delete {what}'), T('delete')],
  copy_in: [T('Copying {what}'), T('Copied {what}'), T('Could not copy {what}'), T('Copying'), T('Copied'), T('Could not copy'), T('copy {what}'), T('copy')], extract: [T('Extracting {what}'), T('Extracted {what}'), T('Could not extract {what}'), T('Extracting'), T('Extracted'), T('Could not extract'), T('extract {what}'), T('extract')], run: [T('Running {what}'), T('Ran {what}'), T('Could not run {what}'), T('Running'), T('Ran'), T('Could not run'), T('run {what}'), T('run')],
  give: [T('Giving the next run {what}'), T('Gave the next run {what}'), T('Could not give the next run {what}'), T('Giving the next run'), T('Gave the next run'), T('Could not give the next run'), T('give the next run {what}'), T('give the next run')],
  list_entries: [T('Listing {what}'), T('Listed {what}'), T('Could not list {what}'), T('Listing'), T('Listed'), T('Could not list'), T('list {what}'), T('list')], read_entry: [T('Reading entry {what}'), T('Read entry {what}'), T('Could not read entry {what}'), T('Reading entry'), T('Read entry'), T('Could not read entry'), T('read entry {what}'), T('read entry')],
  search_tools: [T('Searching tools for {what}'), T('Searched tools for {what}'), T('Could not search tools for {what}'), T('Searching tools for'), T('Searched tools for'), T('Could not search tools for'), T('search tools for {what}'), T('search tools for')], list_agents: [T('Listing {what}'), T('Listed {what}'), T('Could not list {what}'), T('Listing'), T('Listed'), T('Could not list'), T('list {what}'), T('list')],
  list_machines: [T('Listing {what}'), T('Listed {what}'), T('Could not list {what}'), T('Listing'), T('Listed'), T('Could not list'), T('list {what}'), T('list')], check_fit: [T('Checking fit of {what}'), T('Checked fit of {what}'), T('Could not check fit of {what}'), T('Checking fit of'), T('Checked fit of'), T('Could not check fit of'), T('check fit of {what}'), T('check fit of')],
  library: [T('Looking in your Library for {what}'), T('Looked in your Library for {what}'), T('Could not look in your Library for {what}'), T('Looking in your Library for'), T('Looked in your Library for'), T('Could not look in your Library for'), T('look in your Library for {what}'), T('look in your Library for')],
  memory: [T('Searching the conversation for {what}'), T('Searched the conversation for {what}'), T('Could not search the conversation for {what}'), T('Searching the conversation for'), T('Searched the conversation for'), T('Could not search the conversation for'), T('search the conversation for {what}'), T('search the conversation for')],
  web_search: [T('Searching the web for {what}'), T('Searched the web for {what}'), T('Could not search the web for {what}'), T('Searching the web for'), T('Searched the web for'), T('Could not search the web for'), T('search the web for {what}'), T('search the web for')], read_page: [T('Reading {what}'), T('Read {what}'), T('Could not read {what}'), T('Reading'), T('Read'), T('Could not read'), T('read {what}'), T('read')],
  deep_research: [T('Starting research on {what}'), T('Started research on {what}'), T('Could not start research on {what}'), T('Starting research on'), T('Started research on'), T('Could not start research on'), T('start research on {what}'), T('start research on')],
  ask_questions: [T('Asking you {what}'), T('Asked you {what}'), T('Could not ask you {what}'), T('Asking you'), T('Asked you'), T('Could not ask you'), T('ask you {what}'), T('ask you')], propose_task: [T('Writing the plan {what}'), T('Proposed the plan {what}'), T('Could not propose the plan {what}'), T('Writing the plan'), T('Proposed the plan'), T('Could not propose the plan'), T('propose the plan {what}'), T('propose the plan')],
  propose_workflow: [T('Proposing a workflow {what}'), T('Proposed a workflow {what}'), T('Could not propose a workflow {what}'), T('Proposing a workflow'), T('Proposed a workflow'), T('Could not propose a workflow'), T('propose a workflow {what}'), T('propose a workflow')], invite_guest: [T('Inviting {what}'), T('Invited {what}'), T('Could not invite {what}'), T('Inviting'), T('Invited'), T('Could not invite'), T('invite {what}'), T('invite')],
  propose_agent: [T('Proposing the agent {what}'), T('Proposed the agent {what}'), T('Could not propose the agent {what}'), T('Proposing the agent'), T('Proposed the agent'), T('Could not propose the agent'), T('propose the agent {what}'), T('propose the agent')],
  remember: [T('Remembering what you asked {what}'), T('Remembered what you asked {what}'), T('Could not remember what you asked {what}'), T('Remembering what you asked'), T('Remembered what you asked'), T('Could not remember what you asked'), T('remember what you asked {what}'), T('remember what you asked')],
  give_verdict: [T('Giving its verdict: {what}'), T('Gave its verdict: {what}'), T('Could not give its verdict: {what}'), T('Giving its verdict:'), T('Gave its verdict:'), T('Could not give its verdict:'), T('give its verdict: {what}'), T('give its verdict:')],
  standing: [T('Updating your standing requests {what}'), T('Updated your standing requests {what}'), T('Could not update your standing requests {what}'), T('Updating your standing requests'), T('Updated your standing requests'), T('Could not update your standing requests'), T('update your standing requests {what}'), T('update your standing requests')],
  show_deliverable: [T('Showing a deliverable {what}'), T('Showed a deliverable {what}'), T('Could not show a deliverable {what}'), T('Showing a deliverable'), T('Showed a deliverable'), T('Could not show a deliverable'), T('show a deliverable {what}'), T('show a deliverable')],
  propose_change: [T('Proposing a change to the run {what}'), T('Proposed a change to the run {what}'), T('Could not propose a change to the run {what}'), T('Proposing a change to the run'), T('Proposed a change to the run'), T('Could not propose a change to the run'), T('propose a change to the run {what}'), T('propose a change to the run')],
  tell_step: [T('Passing your note to a step {what}'), T('Passed your note to a step {what}'), T('Could not pass your note to a step {what}'), T('Passing your note to a step'), T('Passed your note to a step'), T('Could not pass your note to a step'), T('pass your note to a step {what}'), T('pass your note to a step')],
  wait_install: [T('Waiting for {what} to install'), T('Installed {what}'), T('Could not install {what}'), T('Waiting for an install'), T('Installed'), T('Could not install'), T('wait for {what} to install'), T('wait for an install')],
  // Helpers it asked (harness.haskap_agents.helpers): each is drawn under the step (npHelpers).
  ask_helpers: [T('Asking {what}'), T('Asked {what}'), T('Could not ask {what}'), T('Asking helpers'), T('Asked helpers'), T('Could not ask helpers'), T('ask {what}'), T('ask helpers')],
  // One of the person's custom entries it had do something (harness.haskap_agents.entry_tools).
  custom_entry: [T('Using {tool}', {tool: '{what}'}), T('Used {tool}', {tool: '{what}'}), T('Could not use {tool}', {tool: '{what}'}), T('Looking at your custom entries'), T('Looked at your custom entries'), T('Could not look at your custom entries'), T('use {tool}', {tool: '{what}'}), T('look at your custom entries')],
  // Its model failed, so it moved to the next on its list (harness.haskap_agents.groupchat.on_backups).
  model_switch: [T('Moving to another model: {what}'), T('Moved to another model: {what}'), T('Could not move to another model: {what}'), T('Moving to another model'), T('Moved to another model'), T('Could not move to another model'), T('move to another model: {what}'), T('move to another model')],
  ask_yes: [T('Asking for your yes: {what}'), T('Asked for your yes: {what}'), T('Could not ask for your yes: {what}'), T('Asking for your yes:'), T('Asked for your yes:'), T('Could not ask for your yes:'), T('ask for your yes: {what}'), T('ask for your yes:')]};
// Like steps in a row shown as one: [while, done] as whole sentences with {count} where how many
// goes, then how many in words ("5 files").
const NP_TL_GROUPS = {read: [T('Reading {count}'), T('Read {count}'), n => plural(n, T('{n} file', {n}), T('{n} files', {n}))],
  look: [T('Looking in the catalog · {count}'), T('Looked in the catalog · {count}'), n => plural(n, T('{n} lookup', {n}), T('{n} lookups', {n}))],
  web: [T('Searching the web · {count}'), T('Searched the web · {count}'), n => plural(n, T('{n} step', {n}), T('{n} steps', {n}))]};
// Returns: the step words of kind (NP_TL_WORDS), or a tool's own when its kind has none.
const npTlWords = (kind, tool) => NP_TL_WORDS[kind] || [T('Using {tool} {what}', {tool}), T('Used {tool} {what}', {tool}),
  T('Could not use {tool} {what}', {tool}), T('Using {tool}', {tool}), T('Used {tool}', {tool}), T('Could not use {tool}', {tool}),
  T('use {tool} {what}', {tool}), T('use {tool}', {tool})];
// Returns: a sentence of step words with its {what} as node (an element or text): its parts in
//   order, without empty ones.
const npTlParts = (sentence, node) => String(sentence).split('{what}').flatMap((s, i) => i ? [node, s] : [s]).filter(x => x !== '');
// Returns: the words of step kind (tool) in state ('running', 'done', 'failed'), with target
//   (text) where they put it, as text.
function npTlSay(kind, tool, state, target){
  const w = npTlWords(kind, tool), i = state === 'running' ? 0 : state === 'failed' ? 2 : 1;
  return target ? w[i].split('{what}').join(String(target)) : w[i + 3];
}
// The folded line's words for each kind, for how many (n) of it there were.
const NP_TL_SUM = {read: n => plural(n, T('read {n} file', {n}), T('read {n} files', {n})),
  search: n => n === 1 ? T('searched once') : T('searched {n} times', {n}),
  query: n => plural(n, T('queried {n} table', {n}), T('queried {n} tables', {n})),
  run: n => plural(n, T('ran {n} command', {n}), T('ran {n} commands', {n})),
  write: n => plural(n, T('wrote {n} file', {n}), T('wrote {n} files', {n})),
  edit: n => plural(n, T('edited {n} file', {n}), T('edited {n} files', {n})),
  delete: n => plural(n, T('deleted {n} item', {n}), T('deleted {n} items', {n})),
  copy_in: n => plural(n, T('copied in {n} file', {n}), T('copied in {n} files', {n})),
  extract: n => plural(n, T('extracted {n} archive', {n}), T('extracted {n} archives', {n})),
  archive: n => plural(n, T('looked inside {n} archive', {n}), T('looked inside {n} archives', {n})),
  web_search: n => n === 1 ? T('searched the web once') : T('searched the web {n} times', {n}),
  read_page: n => plural(n, T('read {n} page', {n}), T('read {n} pages', {n})),
  look: n => n === 1 ? T('looked in the catalog once') : T('looked in the catalog {n} times', {n}),
  library: n => n === 1 ? T('looked in your Library once') : T('looked in your Library {n} times', {n}),
  memory: n => n === 1 ? T('searched the conversation once') : T('searched the conversation {n} times', {n}),
  give: n => plural(n, T('gave the next run {n} file set', {n}), T('gave the next run {n} file sets', {n}))};
// How many helpers a step asked, in words.
const npHelperCount = a => { const n = (a.helpers || []).length; return n ? plural(n, T('{n} helper', {n}), T('{n} helpers', {n})) : ''; };
const NP_TL_OWN = {ask_questions: T('asked you questions'), propose_task: T('proposed a plan'), propose_workflow: T('proposed a workflow'),
  invite_guest: T('invited a guest'), ask_helpers: T('asked helpers'), propose_agent: T('proposed an agent'),
  remember: T('remembered what you asked'), give_verdict: T('gave its verdict'),
  deep_research: T('started research'), standing: T('updated your standing requests'),
  show_deliverable: T('showed a deliverable'), propose_change: T('proposed a change'), tell_step: T('passed on your note'),
  custom_entry: T('used a custom entry'), ask_yes: T('asked for your yes'), wait_install: T('waited for an install')};
const NP_TL_LOOK = new Set(['list_entries', 'read_entry', 'search_tools', 'list_agents', 'list_machines', 'check_fit']);

// Which steps and turns are open (by key), as the person left them; a key not here takes its default.
const npTlOpen = new Map();
// Seconds this browser's clock is behind the server's (v.activity.now), so timers agree with it.
let npTlSkew = 0;
// Takes the time a conversation's activity (or a call's work) was read at, w.now, for it: once each, for an answer that
// is the one the page has (index.html ASKED_AGAIN) is given again as it came.
const npTlRead = new WeakSet();
function npTlClock(w){ if (w && w.now && !npTlRead.has(w)) { npTlRead.add(w); npTlSkew = w.now - Date.now() / 1000; } }
const npTlNow = () => Date.now() / 1000 + npTlSkew;
// How many actions, in words: "6 actions".
const npActions = n => plural(n, T('{n} action', {n}), T('{n} actions', {n}));
// A clock for a running step ("0:24") and a span of seconds in words ("52 s", "1 min 4 s").
const npClock = s => { s = Math.max(0, Math.floor(s)); return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0'); };
function npDur(s){ s = Math.max(0, Math.round(s)); if (s < 60) return T('{n} s', {n: s}); const m = Math.floor(s / 60), r = s % 60; return r ? T('{m} min {s} s', {m, s: r}) : T('{m} min', {m}); }
// A live timer since epoch seconds t0, ticked by npTlTick.
function npTimer(t0){ const t = el('span', 'np-tl-timer', npClock(npTlNow() - Number(t0 || 0))); t.dataset.t0 = String(t0 || 0); t.dataset.part = 'np-tl-timer'; npTlWake(); return t; }
// Ticks the live timers every half second while any is on the page and the page shows; no timer
// runs otherwise (npTimer and the page coming back start it again).
let npTlTimer = 0;
function npTlTick(){
  npTlTimer = 0; if (document.hidden) return;
  const timers = document.querySelectorAll('.np-tl-timer[data-t0]');
  for (const t of timers) t.textContent = npClock(npTlNow() - Number(t.dataset.t0));
  if (timers.length) npTlTimer = setTimeout(npTlTick, 500);
}
function npTlWake(){ if (!npTlTimer && !document.hidden) npTlTimer = setTimeout(npTlTick, 500); }
document.addEventListener('visibilitychange', npTlWake);

// A step's mark: the small arcs while it runs, else its state's mark from page/status.js.
// Actions of one turn as shown: a step that failed or was refused and that the same turn then did
// again and got done (a plan sent back to be fixed) is "corrected":
// said in its own words, with a quiet mark, and not counted as a failure of the turn.
function npTlCorrected(actions){
  const acts = actions || [];
  return acts.map((a, i) => (a.state === 'failed' || a.state === 'refused')
    && acts.slice(i + 1).some(b => b.tool === a.tool && b.state === 'done') ? {...a, state: 'corrected'} : a);
}
function npTlMark(state){
  if (state === 'running') { const a = uiWorkingArcs(); a.setAttribute('role', 'img'); a.setAttribute('aria-label', T('Running')); a.removeAttribute('aria-hidden'); return a; }
  const H = window.HaskapStatus;
  const word = {done: T('Done'), failed: T('Failed'), refused: T('Refused'), waiting: T('Waiting for you'), stopped: T('Stopped'), corrected: T('Tried again')}[state] || T('Done');
  return H ? H.icon({done: 'completed', failed: 'failed', refused: 'blocked', waiting: 'waiting', stopped: 'stopped', corrected: 'skipped'}[state] || 'completed', word) : el('span', 'st-ic');
}
// A finished turn's mark, for its folded line: a turn that failed, one that was stopped, one that
// went on to its end though `failed` of its steps failed (a warning, never the check), or done.
function npTlTurnMark(state, failed){
  if (state === 'failed' || state === 'stopped' || !failed) return npTlMark(state === 'failed' || state === 'stopped' ? state : 'done');
  const H = window.HaskapStatus;
  return H ? H.icon('warning', plural(failed, T('Done, but {n} step failed', {n: failed}), T('Done, but {n} steps failed', {n: failed}))) : el('span', 'st-ic');
}
// The page's chevron (page/settings_kit.js uiChevron), or a space where a step has nothing to open.
const npTlChev = () => typeof uiChevron === 'function' ? uiChevron() : el('span', 'np-chev-space');

// One step's line: what it does or did, to what, then a few words of its result (or its timer).
// A step waiting for the person's yes (a voice call's question) says so: "Waiting for your yes: ...".
// bare: a running step without its timer (npTlNowSaid's line has the turn's).
function npTlLine(a, bare){
  // (Who its helpers were, once they answered.)
  if (a.kind === 'ask_helpers') a = {...a, target: npHelperCount(a), meta: a.state === 'running' ? '' : (a.helpers || []).map(h => h.name).join(', ')};
  const p = el('span', 'np-line'); p.dataset.state = a.state;
  const w = npTlWords(a.kind, a.tool), has = !!a.target;
  // (One sentence, its target where the language puts it: NP_TL_WORDS.)
  const said = a.state === 'waiting' ? (has ? T('Waiting for your yes: {what}') : T('Waiting for your yes:'))
    : a.state === 'refused' ? (has ? T('Refused: {what}') : T('Refused:'))
    : a.state === 'failed' || a.state === 'corrected' ? (a.kind === 'run' ? (has ? T('Failed: {what}') : T('Failed:')) : has ? w[2] : w[5])
    : a.state === 'running' ? (has ? w[0] : w[3]) : (has ? w[1] : w[4]);
  const target = has ? (a.code ? el('code', null, a.target) : el('span', 'np-tl-t', a.target)) : null;
  for (const x of npTlParts(said, target)) p.append(typeof x === 'string' ? document.createTextNode(x) : x);
  // (A running step's few words: how far an install it waits for is, "40%".)
  if (a.state === 'running') { if (a.meta) p.append(' ', el('span', 'np-tl-m', a.meta)); if (!bare) p.append(' ', npTimer(a.t0)); }
  else if (a.state !== 'waiting') {
    const d = a.diff;
    if (d && a.kind === 'edit' && (d.added || d.removed)) {
      const add = el('span', 'np-tl-chip', '+' + d.added); add.dataset.tone = 'add';
      const del = el('span', 'np-tl-chip', '−' + d.removed); del.dataset.tone = 'del'; p.append(' ', add, ' ', del);
    }
    if (a.meta && a.state !== 'refused') p.append(' ', el('span', 'np-tl-m', a.meta));
  }
  return p;
}
// Whether a step opens by itself: a command while it runs, the helpers asked (a line each), an edit's
// diff, a failure or a refusal.
const npTlOpensItself = a => (a.kind === 'run' && a.state === 'running') || a.kind === 'ask_helpers' || (a.kind === 'edit' && a.state === 'done' && a.diff) || a.state === 'failed' || a.state === 'refused';

// A command's terminal: its command, its exit, its output's tail (live while it runs), and where the
// whole of it is kept. cid: the conversation (Open in Workspace opens Activity's Commands).
// (fold: {open, key, toggle()}: its line is a button that opens and folds what it printed.)
function npTerm(cid, a, fold){
  const box = el('div', 'np-term'); box.dataset.part = 'np-term';
  const head = el(fold ? 'button' : 'div', 'np-term-head');
  if (fold) { head.type = 'button'; head.dataset.part = 'term-fold'; head.dataset.key = fold.key; head.setAttribute('aria-expanded', String(fold.open)); head.onclick = fold.toggle; head.append(uiChevron()); } head.append(el('span', 'np-term-cmd', '$ ' + (a.target || '')));
  const o = a.out || {};
  const ex = el('span', 'np-exit'); ex.dataset.part = 'np-exit';
  ex.dataset.ok = a.state === 'running' ? 'run' : a.state === 'refused' ? 'false' : String(o.code === 0 && !o.timed_out);
  ex.textContent = a.state === 'running' ? T('running') : a.state === 'refused' ? T('not run') : o.timed_out ? T('time limit') : o.code == null ? T('ended') : T('exit {code}', {code: o.code});
  head.append(ex); box.append(head);
  if (a.state === 'refused' || (fold && !fold.open)) return box;
  const body = el('pre', 'np-term-body'); body.dataset.part = 'np-term-body';
  const lines = o.lines || [];
  if (o.more) body.append(el('span', 'np-term-more', (o.total ? T('… {n} earlier lines', {n: (o.total - lines.length).toLocaleString(viewerLocale())}) : T('… earlier lines')) + '\n'));
  for (const l of lines) { if (l.startsWith('!')) body.append(el('span', 'np-term-err', l.slice(1) + '\n')); else body.append(l + '\n'); }
  if (!lines.length) { const w = el('span', 'np-term-more'); uiSay(w, a.state === 'running' ? T('Waiting for its first output…') : T('It printed nothing.')); body.append(w); }
  box.append(body);
  const foot = el('div', 'np-term-foot');
  if (a.state === 'running') foot.append(uiWorkingArcs(), T('Running · no network · writes only the workspace') + ' · ', npTimer(a.t0));
  else {
    if (o.saved) foot.append(T('The whole output ({n} lines) is kept in {path}.', {n: (o.total || lines.length).toLocaleString(viewerLocale()), path: o.saved}));
    else if (a.meta) foot.append(a.meta);
    if (cid && typeof wsOpen === 'function') { const b = el('button', 'link small', T('Open in Workspace')); b.type = 'button'; b.dataset.part = 'np-term-open'; b.onclick = () => wsOpen('activity', {pick: a.id, commands: true}); foot.append(b); }
  }
  box.append(foot);
  requestAnimationFrame(() => { body.scrollTop = body.scrollHeight; });
  return box;
}
// An edit's diff (page/entry_run.js erDiffFile), with the whole of it on demand when it was cut.
// (fold: as erDiffFile's {open, key, toggle}.)
function npTlDiff(cid, a, fold = {}){
  const d = a.diff || {};
  if (d.status === 'removed') { const n = d.files || 1;
    const p = el('p', 'dim', plural(n, T('{n} file deleted for good: the workspace keeps no copies.', {n}), T('{n} files deleted for good: the workspace keeps no copies.', {n}))); p.dataset.part = 'np-tl-deleted'; return p; }
  if (typeof erDiffFile !== 'function') return null;
  const wrap = el('div'); wrap.dataset.part = 'np-tl-diff';
  wrap.append(erDiffFile({binary: false, ...d, status: d.status === 'added' ? 'added' : 'changed'}, fold));
  if (d.cut && d.whole && cid && fold.open !== false) {
    const b = el('button', 'ghost small', T('Show the whole change')); b.type = 'button'; b.dataset.part = 'np-tl-whole';
    b.onclick = async () => { b.disabled = true;
      const r = await api('/api/agents/c/' + encodeURIComponent(cid) + '/workspace/diff?action=' + encodeURIComponent(a.id)).catch(e => ({error: e.message}));
      if (r && r.diff) { wrap.textContent = ''; wrap.append(erDiffFile({binary: false, ...r.diff, status: d.status === 'added' ? 'added' : 'changed'}, fold)); }
      else { b.disabled = false; b.after(el('span', 'np-problem', ' ' + ((r && r.error) || T('It could not be read.')))); } };
    wrap.append(b);
  }
  return wrap;
}
// What a step shows when open (null when it has nothing more than its line).
function npTlDetail(cid, a){
  if (a.state === 'waiting') return null;   // nothing has happened yet: only its line
  const box = el('div', 'np-step-body'); box.dataset.part = 'np-step-body';
  if (a.state === 'refused') { const r = el('div', 'np-tl-refused'); r.dataset.part = 'np-tl-refused';
    r.append(el('p', null, a.why || T('Haskap’s controls said no.'))); r.append(el('p', 'dim', a.kind === 'run' ? T('It was not run, and nothing was sent anywhere.') : T('Nothing was changed or sent.'))); box.append(r); }
  else if (a.state === 'failed' && a.why) { const f = el('p', 'np-tl-failed', a.why); f.dataset.part = 'np-tl-failed'; box.append(f); }
  if (a.kind === 'run' && a.state !== 'refused') box.append(npTerm(cid, a));
  if ((a.helpers || []).length) box.append(npHelpers(a));
  if (a.diff && a.state === 'done') { const d = npTlDiff(cid, a); if (d) box.append(d); }
  if ((a.results || []).length) { const ul = el('ul', 'np-tl-rows'); for (const r of a.results) { const li = el('li'); li.append(el('span', null, r.title || ''), el('span', 'np-tl-site', r.site || '')); ul.append(li); } box.append(ul); }
  if ((a.left || []).length) box.append(el('p', 'np-tl-attn', T('Left out: {list}.', {list: a.left.join('; ')})));
  return box.childNodes.length ? box : null;
}

// The helpers a step asked (a.helpers: harness.haskap_agents.helpers), a line each: its
// perspective, what it does now with its timer, then how long it took; a line opens to its
// question, what it found, what that rests on, what stays uncertain and the pages it used.
function npHelpers(a){
  const ul = el('ul', 'np-helpers'); ul.dataset.part = 'np-helpers'; ul.setAttribute('aria-label', T('Helpers'));
  for (const h of a.helpers || []) ul.append(npHelper(h));
  return ul;
}
function npHelper(h){
  const li = el('li', 'np-helper'); li.dataset.part = 'np-helper'; li.dataset.state = h.state;
  const key = 'helper:' + h.id, open = !!npTlOpen.get(key), steps = (h.steps || []).filter(x => x.kind !== 'report');
  const b = el('button', 'np-helper-line'); b.type = 'button'; b.setAttribute('aria-expanded', String(open));
  const said = el('span', 'np-line'); said.append(el('b', null, h.name || ''));
  const now = [...steps].reverse().find(x => x.state === 'running'), meta = w => said.append(' ', el('span', 'np-tl-m', w));
  if (h.state === 'waiting') meta(T('Waiting its turn'));
  else if (h.state === 'running') { meta(now ? npTlSay(now.kind, now.tool, 'running', now.target) : T('Thinking…')); said.append(' ', npTimer(h.t0)); }
  else if (h.state === 'failed') meta(T('gave no answer'));
  else if (h.state === 'stopped') meta(T('stopped'));
  else meta([steps.length ? npActions(steps.length) : '', h.t0 && h.t1 ? npDur(h.t1 - h.t0) : ''].filter(Boolean).join(' · '));
  // (What it found, beside its name while it is folded.)
  if (h.state === 'done' && h.finding && !open) said.append(' ', el('span', 'np-helper-peek', h.finding));
  const mk = el('span', 'np-mk');
  // (Waiting for others to finish: nothing for the person to do, so no "waiting for you" mark.)
  if (h.state === 'waiting') mk.append(el('span', 'np-mk-wait')); else mk.append(npTlMark(h.state));
  b.append(npTlChev(), mk, said); b.onclick = () => { npTlOpen.set(key, !open); li.replaceWith(npHelper(h)); };
  li.append(b);
  if (!open) return li;
  const body = el('div', 'np-helper-body'); body.dataset.part = 'np-helper-body';
  body.append(el('p', 'dim', h.question || ''));
  if (h.why) body.append(el('p', 'np-tl-failed', h.why));
  if (h.finding) { const f = md(h.finding); f.dataset.part = 'np-helper-finding'; body.append(f); }
  if ((h.evidence || []).length) { const ev = el('ul', 'np-helper-ev'); for (const e of h.evidence) ev.append(el('li', null, e)); body.append(ev); }
  if (h.limits) body.append(el('p', 'np-helper-limits', T('Not certain: {what}', {what: h.limits})));
  const srcs = (h.sources || []).filter(x => /^https?:\/\//i.test(x.url || ''));
  if (srcs.length) {
    const l = el('p', 'np-helper-src'); l.dataset.part = 'np-helper-sources';
    for (const x of srcs) { const k = el('a', null, x.title || x.site || x.url); k.href = x.url; k.target = '_blank'; k.rel = 'noopener noreferrer'; k.title = x.site || x.url; l.append(k); }
    body.append(l);
  }
  if (steps.length) { const ol = el('ol', 'np-helper-steps'); for (const x of steps) ol.append(el('li', null, npTlSay(x.kind, x.tool, x.state, x.target))); body.append(ol); }
  li.append(body);
  return li;
}

// One step on the rail. opts: {cid, key (where its open state is kept), who (the agent's name, shown
// in the panel), calm (a few steps under a working line: none opens by itself but one that failed or
// was refused)}. Returns the list item.
function npTlStep(a, opts){
  const li = el('li', 'np-step'); li.dataset.state = a.state; li.dataset.part = 'np-step'; li.dataset.kind = a.kind;
  if (a.preparing) li.dataset.preparing = '';
  const mk = el('span', 'np-mk'); mk.append(npTlMark(a.state)); li.append(mk);
  const b = el('button', 'np-step-line'); b.type = 'button';
  if (opts.who) b.append(el('span', 'np-tl-who', a.name || ''));
  b.append(npTlLine(a));
  const key = (opts.key || '') + a.id;
  const dt = npTlDetail(opts.cid, a);
  if (dt) {
    const open = npTlOpen.has(key) ? npTlOpen.get(key) : npTlOpensItself(a) && (!opts.calm || a.state === 'failed' || a.state === 'refused');
    b.setAttribute('aria-expanded', String(open)); b.prepend(npTlChev());
    b.onclick = () => { npTlOpen.set(key, !open); li.replaceWith(npTlStep(a, opts)); };
    li.append(b); if (open) li.append(dt);
  } else { b.prepend(el('span', 'np-chev-space')); li.append(b); }
  return li;
}
// Like steps in a row: [{a}] or [{g, list}] (two or more reads, catalog lookups, web steps).
function npTlGroups(actions){
  const out = [];
  for (const a of actions) {
    const last = out[out.length - 1];
    if (a.group && last && last.g === a.group) last.list.push(a);
    else out.push(a.group ? {g: a.group, list: [a]} : {a});
  }
  return out.map(x => x.g && x.list.length === 1 ? {a: x.list[0]} : x);
}
// A group of like steps: "Read 5 files" with their names always in view; open, each of them.
function npTlGroup(g, opts){
  const going = g.list.some(a => a.state === 'running'), bad = g.list.some(a => a.state === 'failed' || a.state === 'refused');
  const li = el('li', 'np-step'); li.dataset.state = going ? 'running' : 'done'; li.dataset.part = 'np-step-group';
  const mk = el('span', 'np-mk'); mk.append(npTlMark(going ? 'running' : bad ? 'failed' : 'done')); li.append(mk);
  const key = (opts.key || '') + 'g' + g.list[0].id;
  const open = npTlOpen.has(key) ? npTlOpen.get(key) : false;
  const b = el('button', 'np-step-line'); b.type = 'button'; b.setAttribute('aria-expanded', String(open));
  const [ing, ed, count] = NP_TL_GROUPS[g.g];
  const p = el('span', 'np-line'); p.dataset.state = going ? 'running' : 'done';
  p.append(el('span', 'np-tl-t', (going ? ing : ed).split('{count}').join(count(g.list.length))));
  const names = g.list.map(a => g.g === 'read' ? String(a.target || '').split('/').pop() : String(a.target || '').replace(/^“|”$/g, '')).join(', ');
  const n = el('span', 'np-tl-names', names); n.dataset.part = 'np-tl-names'; p.append(' ', n);
  if (going) p.append(' ', npTimer(g.list[0].t0));
  b.append(npTlChev(), p); b.onclick = () => { npTlOpen.set(key, !open); li.replaceWith(npTlGroup(g, opts)); };
  li.append(b);
  if (open) { const kids = el('ol', 'np-step-kids'); for (const a of g.list) kids.append(npTlStep(a, opts)); li.append(kids); }
  return li;
}
// A rail of steps (like ones grouped). Returns the list.
function npTlRail(actions, opts){
  const ol = el('ol', 'np-rail'); ol.setAttribute('aria-label', T('What it did')); ol.dataset.part = 'np-rail';
  for (const x of npTlGroups(actions)) ol.append(x.g ? npTlGroup(x, opts) : npTlStep(x.a, opts));
  return ol;
}
// What a turn did in a few words: "Read 5 files, ran 1 command, wrote 1 file and 2 more".
function npTlSummary(actions){
  const n = new Map(), own = [];
  // (A refused step did not happen: the fold says it apart.)
  for (const a of actions.filter(x => x.state !== 'refused')) {
    if (NP_TL_OWN[a.kind]) { if (!own.includes(NP_TL_OWN[a.kind])) own.push(NP_TL_OWN[a.kind]); continue; }
    const k = NP_TL_LOOK.has(a.kind) ? 'look' : a.kind;
    if (!NP_TL_SUM[k]) continue;
    n.set(k, (n.get(k) || 0) + 1);
  }
  const parts = [...n.entries()].map(([k, c]) => NP_TL_SUM[k](c));
  parts.push(...own);
  if (!parts.length) return npActions(actions.length);
  const s = parts.length > 4 ? T('{items} and {n} more', {items: parts.slice(0, 4).join(', '), n: parts.length - 4}) : parts.join(', ');
  return s[0].toUpperCase() + s.slice(1);
}
// The steps whose result is the message itself (a guest's verdict): a done turn that only did
// these shows no Timeline, which would only repeat the message.
const NP_TL_SELF = new Set(['give_verdict']);
// The step a running turn's model is writing now (t.preparing: activity.preparing, a call whose
// arguments it writes, a whole plan taking a minute), as a running step on its rail; none when its
// runtime cannot tell, or when the turn is not running.
const npTlPreparing = t => t.state === 'working' && t.preparing && t.preparing.tool
  ? {id: 'prep-' + t.id, tool: t.preparing.tool, kind: t.preparing.kind || 'tool', state: 'running', t0: t.preparing.t0 || t.t0, target: '', preparing: true} : null;
// Turn t's steps as they are shown: its failed tries put right left out (npTlCorrected), the one its
// model writes now last, and the plan it proposed still being written until the turn is over: it is
// shown then (page/plan.js hostPlanWaits).
function npTlActs(t){
  const prep = npTlPreparing(t), acts = npTlCorrected(t.actions).concat(prep ? [prep] : []);
  if (t.state !== 'working' || acts.some(a => a.state === 'running' || a.state === 'waiting')) return acts;
  const k = acts.map(a => a.kind === 'propose_task' && a.state === 'done').lastIndexOf(true);
  return k < 0 ? acts : acts.map((a, i) => i === k ? {...a, state: 'running'} : a);
}
// The step running turn t is on: one that waits for the person, else the last one running; or null.
const npTlNowOf = acts => acts.find(a => a.state === 'waiting') || acts.findLast(a => a.state === 'running') || null;
// What a running turn does now (its steps acts), in words with no timer: its step, else idle (what
// it does with no step running: "Thinking…", its dots stepping). Returns the element.
function npTlNowSaid(acts, idle){
  const now = npTlNowOf(acts); if (now) return npTlLine(now, true);
  const w = uiWorkingLine('span', idle || T('Thinking…')); w.querySelector('[data-part=working-arcs]')?.remove();
  const p = el('span', 'np-line'); p.append(...w.childNodes); return p;
}
// How many of the steps acts were refused and failed, as the words put after a turn's line.
function npTlTrouble(acts){
  const n = state => acts.filter(a => a.state === state).length, out = [];
  if (n('refused')) { const r = el('span', 'np-tl-attn', ' · ' + T('{n} refused', {n: n('refused')})); r.dataset.part = 'np-tl-refused-count'; out.push(r); }
  if (n('failed')) { const f = el('span', 'np-tl-attn', ' · ' + T('{n} failed', {n: n('failed')})); f.dataset.tone = 'bad'; f.dataset.part = 'np-tl-failed-count'; out.push(f); }
  return out;
}
// A turn's Timeline (t: a turn of v.activity, whoever's), for the top of its message; null when it did
// nothing. One line: "Worked for 34 s · 9 actions" with what was refused or failed, or while it still
// runs (its reply is being written, or in a voice call's Chat panel, page/voice_call.js) what it does
// now, its timer and its actions; it opens to every step. What failed, was refused or waits for the
// person, and the files it changed, stay in view under it. o.compact: the voice call's copy, which
// keeps its own folds; o.idle: what a running turn with no step running does.
function npTimeline(cid, t, o){
  const compact = !!(o && o.compact), live = t.state === 'working';
  const acts = npTlActs(t);
  if (!live && acts.every(a => NP_TL_SELF.has(a.kind) && a.state === 'done')) return null;
  const box = el('div', 'np-tl'); box.dataset.part = 'np-timeline'; box.dataset.turn = t.id; box.dataset.state = live ? 'working' : 'done';
  if (compact) box.dataset.compact = '';
  const key = cid + (compact ? ':tlc:' : ':tl:') + t.id, open = !!npTlOpen.get(key);
  const helped = npHelperCount({helpers: acts.flatMap(a => a.helpers || [])}), n = acts.filter(a => !a.preparing).length;
  const head = el('button', 'np-tl-head'); head.type = 'button'; head.setAttribute('aria-expanded', String(open)); head.dataset.part = 'np-tl-head';
  const words = el('span', 'np-tl-words'), count = [n ? npActions(n) : '', helped].filter(Boolean).map(x => ' · ' + x).join('');
  let mark;
  // (What it waits for is said under it, in view.)
  if (acts.some(a => a.state === 'waiting')) { words.append(el('span', 'np-tl-t', T('Waiting for you')), count); mark = npTlMark('waiting'); }
  else if (live) { words.append(...npTlNowSaid(acts, (o && o.idle) || T('Working')).childNodes, ' ', npTimer(t.t0), count); mark = uiWorkingArcs(); }
  else { const time = npDur((t.t1 || t.t0) - t.t0), stopped = t.state === 'stopped' || t.state === 'failed';
    words.append((stopped ? T('Stopped after {time}', {time}) : T('Worked for {time}', {time})) + count);
    mark = npTlTurnMark(t.state, acts.filter(a => a.state === 'failed').length); }
  words.append(...npTlTrouble(acts));
  head.append(npTlChev(), mark, words);
  head.onclick = () => { npTlOpen.set(key, !open); const nb = npTimeline(cid, t, o); if (nb) box.replaceWith(nb); };
  box.append(head);
  const opts = {cid, key: cid + (compact ? ':c:' : ':')};
  if (open) box.append(npTlRail(acts, opts));
  else {
    const keep = acts.filter(x => ['refused', 'failed', 'waiting'].includes(x.state));
    if (keep.length) {
      const ol = el('ol', 'np-rail np-rail-attn'); ol.dataset.part = 'np-tl-attention';
      for (const a of keep) ol.append(npTlStep(a, opts));
      box.append(ol);
    }
  }
  // Folded, what it changed stays in view: each file a chip that opens its change.
  // (Two files whose names are secrets have one and the same name here: each keeps its own chip.)
  const changed = [], seen = new Set();
  for (const a of acts) for (const f of (a.state === 'done' && ['write', 'edit', 'delete'].includes(a.kind) ? a.files || [] : [])) {
    const k = (f.path.includes('[redacted') ? a.id + ':' : '') + f.path + ':' + f.change; if (seen.has(k)) continue; seen.add(k); changed.push([a, f]); }
  if (!open && !live && changed.length) {
    const row = el('div', 'np-tl-changed'); row.dataset.part = 'np-tl-changed';
    row.append(el('span', 'np-tl-m', T('Changed in the workspace:')));
    for (const [a, f] of changed) {
      const d = a.diff || {};
      const words = f.path + ' · ' + (f.change === 'new' ? T('new') : f.change === 'deleted' ? T('deleted') : (d.added || d.removed ? '+' + (d.added || 0) + ' −' + (d.removed || 0) : T('changed')));
      const c = el('button', 'np-tl-chip np-tl-chip-btn', words); c.type = 'button'; c.dataset.tone = f.change; c.dataset.part = 'np-tl-file';
      c.title = T('Show this change in the Workspace');
      c.onclick = () => { if (typeof wsOpen === 'function') wsOpen('changes', {pick: a.id}); };
      row.append(c);
    }
    box.append(row);
  }
  return box;
}
// Gives element node agent ``id``'s color (v.here.colors: harness.haskap_agents.colors), for its
// mark and its message's edge. Haskap keeps its own look.
// Its picture too (v.here.avatars: its version), drawn in its mark in place of its letter.
function npTint(node, id, v){
  const here = (v || {}).here || {}, key = (here.colors || {})[id];
  if (id === 'haskap') return;
  if (key) { node.style.setProperty('--agent-color', agentColorCss(key)); node.dataset.color = key; }
  const ver = (here.avatars || {})[id];
  if (ver && typeof agentAvatarOn === 'function') agentAvatarOn(node, id, ver);
}

// An agent working now (t: a running turn of view v, Haskap's or another's, all alike): one line, its
// mark, its name, what it does now and the turn's timer; pressed, every step of it. o.recent (it works
// alone): its latest few steps are under it until then, with the helpers it asked, a line each. Returns
// the list item.
function npWorkLine(cid, t, v, o = {}){
  const li = el('li', 'np-work-one'), acts = npTlActs(t), now = npTlNowOf(acts), key = cid + ':tl:' + t.id;
  const open = acts.length > 0 && !!npTlOpen.get(key);
  li.dataset.part = 'np-agent-working'; li.dataset.agent = t.who; li.dataset.turn = t.id; li.dataset.state = now && now.state === 'waiting' ? 'waiting' : 'working';
  const b = el(acts.length ? 'button' : 'div', 'np-work-line'), said = npTlNowSaid(acts);
  b.dataset.part = 'np-work-line';
  // (A long step, a question asked of an engine, is cut to the line; the whole of it on hover.)
  said.title = said.textContent.trim();
  b.append(npHereMark({id: t.who, name: t.name}, v), el('b', null, t.name || 'Haskap'), li.dataset.state === 'waiting' ? npTlMark('waiting') : uiWorkingArcs(),
    said, npTimer(t.t0), ...npTlTrouble(acts));
  li.append(b);
  if (!acts.length) { b.setAttribute('role', 'status'); return li; }
  b.type = 'button'; b.setAttribute('aria-expanded', String(open)); b.append(npTlChev());
  b.onclick = () => { npTlOpen.set(key, !open); li.replaceWith(npWorkLine(cid, t, v, o)); };
  const steps = el('div', 'np-work-steps'), opts = {cid, key: cid + ':'};
  if (open) steps.append(npTlRail(acts, opts));
  else if (o.recent) {
    const ol = el('ol', 'np-rail'); ol.dataset.part = 'np-work-recent'; ol.setAttribute('aria-label', T('What it did'));
    for (const x of npTlGroups(acts.filter(a => a !== now)).slice(-NP_WORK_STEPS)) ol.append(x.g ? npTlGroup(x, opts) : npTlStep(x.a, {...opts, calm: true}));
    if (ol.childElementCount) steps.append(ol);
    if (now && (now.helpers || []).length) steps.append(npHelpers(now));
  }
  if (steps.childElementCount) li.append(steps);
  return li;
}

// The lines of the agents working now (turns: running turns of view v, in the order they began), alone:
// whether it is the only one at work. With fold, one line for all of them, "5 agents working" with their
// marks, which opens to each one's; an agent that waits for the person, or whose last step failed, keeps
// its own line in view. Returns the list, or null when there is none.
function npWorkLines(cid, turns, v, {alone, fold}){
  if (!turns.length) return null;
  const ul = el('ul', 'np-work'); ul.dataset.part = 'np-work'; ul.dataset.turn = 'work'; ul.setAttribute('aria-label', T('Working now'));
  const line = t => npWorkLine(cid, t, v, {recent: alone});
  if (!fold) { ul.append(...turns.map(line)); return ul; }
  const key = cid + ':work', open = !!npTlOpen.get(key), li = el('li', 'np-work-one'), b = el('button', 'np-work-line');
  li.dataset.part = 'np-work-all'; b.type = 'button'; b.dataset.part = 'np-work-all-line'; b.setAttribute('aria-expanded', String(open));
  const marks = el('span', 'np-work-marks'); marks.setAttribute('aria-hidden', 'true'); marks.append(...npHereMarks(turns.map(t => ({id: t.who, name: t.name})), v));
  b.append(marks, uiWorkingArcs(), el('span', 'np-line', plural(turns.length, T('{n} agent working', {n: turns.length}), T('{n} agents working', {n: turns.length}))), npTlChev());
  b.onclick = () => { npTlOpen.set(key, !open); ul.replaceWith(npWorkLines(cid, turns, v, {alone, fold})); };
  li.append(b); ul.append(li, ...turns.filter(t => open || npWorkNeeds(npTlActs(t))).map(line));
  return ul;
}
// Whether a working agent's steps acts ask for a look: one waits for the person, or the last one failed
// or was refused.
const npWorkNeeds = acts => acts.some(a => a.state === 'waiting') || ['failed', 'refused'].includes((acts[acts.length - 1] || {}).state);

// A reply being written comes in a burst with each read (every NP_DRAFT_POLL_MS): its new words
// are let out evenly until the next read is due, so they flow in rather than jump a few lines at a
// time. By draft key (conversation and who writes): {full: the text read, shown: how many of its
// characters are out, rate: characters a millisecond, at: when shown was last moved on}. A text
// that does not go on from what is out (a new model response) starts again from nothing. Only
// what is drawn is paced: the text read and the finished message are as the server gives them.
const npDraftPaced = new Map();
let npDraftTimer = 0;
// How long until the drafts' next characters, in milliseconds: NP_DRAFT_TICK_MS, or longer on a computer that needs
// long to draw them in a long chat (eight times as long as it needs, so most of its time stays free).
const NP_DRAFT_TICK_MS = 50;
let npDraftWait = NP_DRAFT_TICK_MS;
// Moves draft p's shown characters on to time now (ms).
function npDraftStep(p, now){ p.shown = Math.min(p.full.length, p.shown + p.rate * (now - p.at)); p.at = now; }
// Returns: the part of draft key's text (full, as just read) to draw now.
function npDraftPace(key, full){
  const now = performance.now();
  let p = npDraftPaced.get(key);
  if (p) npDraftStep(p, now);
  if (!p || !full.startsWith(p.full.slice(0, Math.floor(p.shown)))) p = {full: '', shown: 0, rate: 0, at: now};
  if (full !== p.full) { p.full = full; p.rate = Math.max(0, full.length - p.shown) / NP_DRAFT_POLL_MS; }
  npDraftPaced.set(key, p);
  if (!npDraftTimer) npDraftTimer = setTimeout(npDraftTick, npDraftWait);
  return full.slice(0, Math.floor(p.shown));
}
// Keeps the words of a reply being written (node) the size they have until they need more or less, another paragraph, or the chat another width,
// so the browser lays out these words again and not a whole long chat. on: more of them come at once; else they go back
// to the size they have by themselves.
const npDraftHeld = new WeakMap(), npDraftFull = new WeakMap();
function npDraftHold(node, on){
  const s = node.style, d = node.parentNode, first = node.firstElementChild, last = node.lastElementChild;
  if (node.classList.contains('np-draft-steady') || !first) return;
  const wide = d.parentNode ? d.parentNode.clientWidth : 0, now = [wide, node.childElementCount, first.tagName, last.tagName].join();
  if (npDraftHeld.has(node)) {
    if (on && npDraftHeld.get(node) === now && node.scrollHeight <= node.clientHeight + 1 && node.scrollWidth <= node.clientWidth
      && last.getBoundingClientRect().bottom > node.getBoundingClientRect().bottom - 2) return;
    npDraftHeld.delete(node); node.classList.remove('np-draft-held'); s.width = s.height = s.margin = '';
  }
  if (!on) return;
  // (Held, its first and last paragraph's margins are no longer the bubble's: they are given as its own.)
  // (One narrower than it may be follows its words.)
  let full = npDraftFull.get(d);
  if (!full || full.wide !== wide) { d.style.width = '100%'; npDraftFull.set(d, full = {wide, is: d.getBoundingClientRect().width}); d.style.width = ''; }
  const at = node.getBoundingClientRect(), out = d.getBoundingClientRect(), look = getComputedStyle(d);
  if (out.width < full.is - 0.5) return;
  const over = node.previousElementSibling ? node.previousElementSibling.getBoundingClientRect().bottom : out.top + parseFloat(look.paddingTop) + parseFloat(look.borderTopWidth);
  const under = node.nextElementSibling ? node.nextElementSibling.getBoundingClientRect().top : out.bottom - parseFloat(look.paddingBottom) - parseFloat(look.borderBottomWidth);
  npDraftHeld.set(node, now); node.classList.add('np-draft-held');
  s.width = at.width + 'px'; s.height = at.height + 'px'; s.margin = Math.max(0, at.top - over) + 'px 0 ' + Math.max(0, under - at.bottom) + 'px';
}
// Draws each draft on the page with its next characters, every npDraftWait while one has more to show.
function npDraftTick(){
  npDraftTimer = 0;
  const now = performance.now(); let more = false;
  for (const node of document.querySelectorAll('[data-draft-key]')) {
    const p = npDraftPaced.get(node.dataset.draftKey); if (!p) continue;
    const before = Math.floor(p.shown); npDraftStep(p, now);
    const going = p.shown < p.full.length;
    if (Math.floor(p.shown) !== before) { node.replaceChildren(...md(p.full.slice(0, Math.floor(p.shown))).childNodes); npDraftHold(node, going); npDraftLatest(node); }
    if (going) more = true;
  }
  if (more) npDraftTimer = setTimeout(npDraftTick, npDraftWait);
  // (The browser lays out and paints it after the frame's callbacks, before the next task.)
  const took = performance.now() - now;
  requestAnimationFrame(() => { const at = performance.now();
    setTimeout(() => { npDraftWait = Math.min(NP_DRAFT_POLL_MS / 2, Math.max(NP_DRAFT_TICK_MS, 8 * (took + performance.now() - at))); }, 0); });
}

// An agent's reply while it is written (t: its running turn; text: its draft, plain text; key: its draft
// key, for npDraftPace), Haskap's or another's: drawn as its finished message is (npMessage: its mark,
// its name, md's text-only rendering, never HTML), tinted with its colour, with what it did so far on
// the line where the finished message says it, so the message takes its place without a jump; one that
// did nothing but write has its arcs and timer beside its name. high: others write too, so it keeps one
// height, this many pixels (0: NP_DRAFT_LINES lines), showing its latest lines. Returns the element.
function npDraftBubble(cid, t, text, v, key, high){
  const d = npMessage({who: t.who === 'haskap' ? 'planner' : 'guest', guest: t.who, name: t.name || '', text: npDraftPace(key, text)});
  npTint(d, t.who, v);
  d.dataset.part = 'np-draft'; d.dataset.agent = t.who; d.setAttribute('aria-busy', 'true');
  const words = d.querySelector(':scope > .md'), by = d.querySelector(':scope > .np-who'); if (words) words.dataset.draftKey = key;
  if (words && high != null) { words.classList.add('np-draft-steady'); words.style.height = high ? high + 'px' : 'calc(' + NP_DRAFT_LINES + ' * 1lh)'; }
  d.dataset.hold = 'turn:' + t.id;
  if (npTlActs(t).some(a => !NP_TL_SELF.has(a.kind))) by.after(npTimeline(cid, t, {idle: T('Writing its reply…')}));
  else by.append(uiWorkingArcs(), npTimer(t.t0));
  return d;
}

// Brings a draft's words node that keeps one height to its latest lines.
function npDraftLatest(node){
  if (!node.classList.contains('np-draft-steady')) return;
  node.toggleAttribute('data-over', node.scrollHeight > node.clientHeight + 1); node.scrollTop = node.scrollHeight;
}

// A bubble of its own for a turn of Haskap's that ended without a message it could sit in (nothing of it
// is left unsaid). Returns the element.
function npTurnBubble(cid, t){
  const d = el('div', 'np-msg'); d.dataset.who = t.who === 'haskap' ? 'planner' : 'guest'; d.dataset.part = 'np-turn';
  if (t.who === 'haskap') { d.dataset.mark = ''; d.dataset.logo = ''; } else d.dataset.mark = (t.name || '?')[0].toUpperCase();
  d.append(el('div', 'np-who', t.name || 'Haskap'));
  const tl = npTimeline(cid, t); if (tl) d.append(tl);
  d.dataset.at = String(t.t0 || 0);
  return d;
}

// The open question: its text, each option as a button (the recommended one first and marked,
// with why), and a note sent with the choice.
function npQuestion(cid, q, refresh){
  const sec = el('section', 'np-q'); sec.dataset.part = 'np-question';
  sec.append(el('h3', null, T('Question {n}: {question}', {n: q.n, question: q.question})));
  const note = el('input'); note.type = 'text'; note.placeholder = T('Add a note (optional)'); note.setAttribute('aria-label', T('Note'));
  (q.options || []).forEach((o, i) => {
    const b = el('button', i === (q.recommended || 0) ? 'primary np-opt' : 'ghost np-opt'); b.type = 'button'; b.dataset.choice = String(i);
    b.append(el('b', null, i === (q.recommended || 0) ? T('{label} (recommended)', {label: o.label}) : o.label));
    if (o.detail) b.append(el('small', null, o.detail));
    b.onclick = async () => { for (const x of sec.querySelectorAll('button')) x.disabled = true;
      const r = await post('/api/agents/c/' + cid + '/answer', {choice: i, note: note.value}).catch(e => reachError(e));
      if (!r.accepted) sec.append(el('p', 'np-problem', r.error || T('Not sent.'))); refresh(); };
    sec.append(b);
  });
  if (q.why_recommended) sec.append(el('p', 'dim', T('Why the recommended one: {why}', {why: q.why_recommended})));
  sec.append(note);
  return sec;
}

// A guest's card that says it could not answer (c, a card of v.cards): at a plan's usage limit, when
// the limit resets (in this browser's own time) and what to do, as Haskap's own stop says it;
// Retry (POST /api/agents/c/<id>/retry-guest {card}; nothing is sent while the limit still stands)
// and, for a limit with no reset time, Try again (one attempt allowed, then the retry). Returns the
// element.
function npGuestRetry(cid, c, refresh){
  const box = el('div', 'np-problem-line'); box.dataset.part = 'np-guest-retry';
  const t = c.stop || {};
  if (t.kind === 'plan_limit' && t.reset_at) { const w = el('span', 'dim', T('Resets {when}.', {when: whenText(new Date(t.reset_at * 1000).toISOString())})); w.dataset.part = 'np-guest-reset'; box.append(w); }
  if (t.recovery) box.append(el('span', 'dim', t.recovery));
  const said = el('span');
  const retry = el('button', 'ghost small', T('Retry')); retry.type = 'button'; retry.dataset.part = 'np-guest-retry-button';
  retry.onclick = async () => { retry.disabled = true; uiButtonWait(retry, T('Starting…'));
    const r = await post('/api/agents/c/' + cid + '/retry-guest', {card: c.id}).catch(e => reachError(e));
    if (!r.accepted) { retry.disabled = false; retry.textContent = T('Retry'); said.textContent = r.error || T('Not sent.'); return; }
    setTimeout(refresh, 200); };
  const held = (c.limit_now || {}).limit;
  if (t.kind === 'plan_limit' && held && held.unknown_reset && typeof tryAgain === 'function') {
    const ta = tryAgain(c.limit_now.route, c.limit_now.route_name, held, {id: 'guest-try-again-' + c.id, cls: 'ghost small',
      after: async res => { if (res && res.ok) retry.click(); }});
    if (ta) box.append(ta);
  }
  box.append(retry, said);
  return box;
}

// A turn that did not finish, v.stop (harness.haskap_agents.conversation._stop): what happened, when
// a plan's limit resets (in this browser's own time), what to do, and the one action that fits:
// Retry this saved message (POST /api/agents/c/<id>/retry; nothing is sent while the limit still
// stands), Try again on a limit with no reset time (one attempt allowed, then the retry), Approve
// the larger budget at the request allowance (POST .../approve-more), Reconnect, or Agent profiles.
// Returns the element (#failed-turn).
function npStop(cid, v, refresh){
  const t = v.stop;
  const m = el('div', 'np-stop'); m.id = 'failed-turn'; m.dataset.state = t.kind;
  const box = el('div', 'turn-error'); box.setAttribute('role', 'status'); box.dataset.part = 'turn-failure';
  box.append(el('b', null, t.error));
  if (t.kind === 'plan_limit' && t.reset_at) {
    const when = el('div', 'dim', T('Resets {when}.', {when: whenText(new Date(t.reset_at * 1000).toISOString())})); when.id = 'plan-reset';
    box.append(when);
  }
  box.append(el('div', null, t.recovery));
  const row = el('div', 'row turn-error-actions'), said = el('div');
  // Sends one action (retry or approve-more) and follows the turn it starts.
  const act = (btn, what, label) => async () => {
    btn.disabled = true; uiButtonWait(btn, T('Starting…'));
    const r = await post('/api/agents/c/' + cid + '/' + what, {}).catch(e => reachError(e));
    if (!r.accepted) { btn.disabled = false; btn.textContent = label; said.textContent = ''; said.append(el('p', 'np-problem', r.error || T('Not sent.'))); return; }
    setTimeout(refresh, 200);
  };
  if (t.kind === 'plan_auth') {
    const go = el('button', 'primary', T('Reconnect {name}', {name: t.route_name || T('the plan')})); go.type = 'button'; go.id = 'manage-key';
    go.onclick = () => open('settings', 'models', t.card || ''); row.append(go);
  }
  if (t.kind === 'plan_limit') {
    const prof = el('button', 'ghost', T('Change its models')); prof.type = 'button'; prof.id = 'open-planner-profile';
    // Its View agent in Agents & workflows, with its model menu open (page/myagents.js).
    prof.onclick = () => awOpenAgent('haskap', {model: true}); row.append(prof);
  }
  let retry;
  if (t.kind === 'planning_requests' || t.kind === 'planning_spend') {
    retry = el('button', 'primary', T('Approve the larger budget')); retry.type = 'button'; retry.dataset.part = 'planning-approve';
    retry.onclick = act(retry, 'approve-more', T('Approve the larger budget'));
  } else {
    retry = el('button', null, T('Retry this saved message')); retry.type = 'button'; retry.id = 'retry-turn';
    retry.onclick = act(retry, 'retry', T('Retry this saved message'));
  }
  // A limit with no reset time: Try again allows one attempt (nothing is sent by the click), then retries.
  const held = (v.limit_now || {}).limit;
  if (t.kind === 'plan_limit' && held && held.unknown_reset && typeof tryAgain === 'function') {
    const ta = tryAgain(v.limit_now.route, v.limit_now.route_name, held, {id: 'turn-try-again', cls: 'primary',
      after: async res => { if (res && res.ok) retry.click(); }});
    if (ta) row.append(ta);
  }
  row.append(retry, el('span', 'dim', T('Your message is kept and not sent twice.')));
  box.append(row, said);
  m.append(box);
  return m;
}

// The question panel's place in each list of pages, by its key (a conversation's id, or a run's
// page): {i (the page shown), answers (Haskap's answers so far, by page key), done (pages of a
// run answered here, by key), sig (the pages it was drawn for)}.
const npAsks = new Map();
// Each conversation's refresh (renderAgentConversation), for the panel drawn from a run's read.
const npAskRefresh = new Map();

// Haskap's open questions before a plan (v.surveys' last, neither answered nor rejected) as
// question-panel pages: tagged "Haskap asks"; answered together (the last answer posts them all,
// POST /api/agents/c/<id>/survey, which Haskap reads as your message); × rejects them (POST
// .../survey-reject: a system line, then Haskap asks what was wrong).
function npSurveyPages(cid, v){
  const s = (v.surveys || []).slice(-1)[0];
  if (!s || s.answers != null || s.rejected || v.speaking) return [];
  return (s.questions || []).map((q, k) => ({key: 'survey:' + s.n + ':' + k, group: 'survey:' + s.n, tag: T('Haskap asks'), sub: '',
    question: q.question, options: q.options || [], other: true, reject: true, k}));
}

// The questions the agents of conversation cid (view v) asked you (their ask_you tool,
// v.agent_questions) as question-panel pages: each tagged with who asks ("Critic asks"), beside
// Haskap's and the run's, answered on its own (POST /api/agents/c/<id>/agent-answer); the answer
// is said in the chat to that agent, which answers it.
function npAgentAskPages(cid, v){
  return (v.agent_questions || []).filter(q => q.answer == null).map(q => ({key: 'agentq:' + q.id,
    tag: T('{who} asks', {who: q.name || ''}), sub: '', question: q.question, options: q.options || [], other: true,
    answer: async a => {
      const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/agent-answer',
        {id: q.id, choice: a.choice == null ? null : a.choice, answer: a.other || ''}).catch(e => reachError(e));
      const again = npAskRefresh.get(cid); if (again) setTimeout(again, 200);
      return r && r.accepted ? {ok: true} : {ok: false, error: (r && r.error) || T('Not sent.')};
    }}));
}

// Returns: Whether conversation cid's question panel is open now (the chat box's Send and voice
// are off): Haskap's questions, an agent's, or a question its run's entry or agent asked.
function npSurveyOpen(cid){
  const v = agentViews.get(cid) || {};
  return npSurveyPages(cid, v).length > 0 || npAgentAskPages(cid, v).length > 0
    || (typeof crAskPages === 'function' && crAskPages(cid).length > 0);
}

// Draws conversation cid's question panel above its chat box from its last view and its run.
function npAskDraw(cid){
  if (typeof view === 'undefined' || view.kind !== 'planner' || view.id !== cid) return;
  const v = agentViews.get(cid) || {};
  const pages = [...npSurveyPages(cid, v), ...npAgentAskPages(cid, v), ...(typeof crAskPages === 'function' ? crAskPages(cid) : [])];
  const refresh = npAskRefresh.get(cid) || (() => {});
  const survey = pages.filter(p => p.group);
  npAskPanel(document.querySelector('#composer .inner'), pages, {key: cid,
    // Haskap's questions are answered together: the last one posts them all.
    send: async (path, body) => {
      const r = await post('/api/agents/c/' + encodeURIComponent(cid) + '/' + path, body).catch(e => reachError(e));
      if (!r || !r.accepted) return {ok: false, error: (r && r.error) || T('Not sent.')};
      setTimeout(refresh, 200); return {ok: true};
    }, survey});
}

// Kept for callers of the earlier name: draws conversation cid's question panel (view v).
function npSurvey(cid, v, refresh){ agentViews.set(cid, v); npAskRefresh.set(cid, refresh); npAskDraw(cid); }

// The question panel above a chat box (holder: #composer .inner, or a run page's own dock): every
// question for you in one place, each page tagged with who asks ("Haskap asks", "gitleaks asks")
// and the step it is for; several at once are pages of one panel ("‹ 1 of 2 ›"), answered in
// any order, each answer going back to whoever asked (a run's question at once, POST
// .../answer; Haskap's together, once each of them has its answer). Numbered answers and, on
// every page, a typed Other (1 to N+1 choose, ← → move between pages); × rejects Haskap's
// questions; no skipping. While it is open, the chat box's Send and voice are off. Removed when
// no page is left. opts: {key (where its place is kept), send(path, body) (Haskap's answers or
// rejection), survey (Haskap's pages)}.
function npAskPanel(holder, pages, opts){
  const old = document.getElementById('np-survey');
  const voice = document.querySelector('[data-part=composer-voice]');
  const setOff = on => {
    if (voice) for (const b of voice.querySelectorAll('button')) b.disabled = on;
    const box = document.getElementById('box'), h = box && box.haskapComposer;
    if (typeof updateComposer === 'function') updateComposer();
    if (h) { if (on) h.endVoice && h.endVoice(); h.setBusy(on); }
  };
  let st = npAsks.get(opts.key);
  if (!st) { st = {i: 0, answers: {}, done: {}, sig: ''}; npAsks.set(opts.key, st); }
  // (A page answered here stays answered until the read that no longer has it.)
  const qs = pages.filter(p => !st.done[p.key]);
  for (const k of Object.keys(st.done)) if (!pages.some(p => p.key === k)) delete st.done[k];
  if (!holder || !qs.length) {
    if (old) { old.remove(); npSurveyKeys = null; setOff(false); }
    return;
  }
  const sig = qs.map(p => p.key).join('|');
  if (old && st.sig === sig && old.parentElement === holder) return;
  // Where it was: the same page when it is still there.
  const was = st.want || (st.sig ? st.sig.split('|')[st.i] : '');
  delete st.want;
  st.sig = sig; st.i = Math.max(0, qs.findIndex(p => p.key === was));
  const panel = old || el('div', 'np-survey');
  panel.id = 'np-survey'; panel.dataset.part = 'np-survey'; panel.setAttribute('role', 'dialog');
  panel.setAttribute('aria-label', T('Questions for you'));
  if (panel.parentElement !== holder) holder.prepend(panel);
  const survey = qs.filter(p => p.group);
  const lock = on => { for (const b of panel.querySelectorAll('button,input')) b.disabled = on; };
  const problem = why => { const p = panel.querySelector('.np-problem') || el('p', 'np-problem'); p.textContent = why; panel.append(p); };
  // Haskap's answers in its questions' order, once each has one; else null.
  const together = () => survey.every(p => st.answers[p.key]) ? survey.map(p => st.answers[p.key]) : null;
  const next = () => qs.findIndex(p => p.group ? !st.answers[p.key] : !st.done[p.key]);
  const pick = async a => {
    const q = qs[st.i];
    if (q.group) {
      st.answers[q.key] = a;
      const all = together();
      if (all) {
        lock(true);
        const r = await opts.send('survey', {answers: all});
        if (!r.ok) { lock(false); problem(r.error); return; }
        for (const p of survey) delete st.answers[p.key];
        npAsks.delete(opts.key); panel.remove(); npSurveyKeys = null; setOff(false); return;
      }
    } else {
      lock(true);
      const r = await q.answer(a);
      if (!r.ok) { lock(false); problem(r.error); return; }
      st.done[q.key] = true;
      const left = qs.filter(p => !st.done[p.key]);
      if (!left.length) { panel.remove(); npSurveyKeys = null; setOff(false); return; }
      // The pages left, counted again ("1 of 1"), on the next one still to answer.
      st.want = (left.find(p => p.group ? !st.answers[p.key] : true) || left[0]).key;
      st.sig = '';
      npAskPanel(holder, left, opts);
      return;
    }
    const n = next();
    st.i = n === -1 ? Math.min(st.i + 1, qs.length - 1) : n;
    draw('next');
  };
  const draw = dir => {
    let q = qs[st.i];
    if (!q.group && st.done[q.key]) { const n = next(); if (n >= 0) { st.i = n; q = qs[n]; } }
    panel.textContent = '';
    const tag = el('div', 'np-ask-who'); tag.dataset.part = 'np-ask-who';
    const pill = el('span', 'np-ask-tag', q.tag || T('Haskap asks')); pill.dataset.part = 'np-ask-tag';
    tag.append(pill); if (q.sub) tag.append(el('span', null, q.sub));
    // (A question of several lines asks in its first; what it says after that is smaller, below it.)
    const [asked, ...more] = String(q.question || '').split('\n');
    const head = el('div', 'np-survey-head'); head.append(el('b', null, asked));
    const nav = el('span', 'np-survey-nav');
    const prev = el('button', 'ghost small', '‹'); prev.type = 'button'; prev.disabled = st.i === 0;
    prev.setAttribute('aria-label', T('Previous question')); prev.onclick = () => { st.i--; draw('prev'); };
    const nx = el('button', 'ghost small', '›'); nx.type = 'button'; nx.disabled = st.i === qs.length - 1;
    nx.setAttribute('aria-label', T('Next question')); nx.onclick = () => { st.i++; draw('next'); };
    const count = el('span', null, T('{n} of {total}', {n: st.i + 1, total: qs.length})); count.dataset.part = 'np-survey-count';
    nav.append(prev, count, nx);
    if (q.reject) {
      const x = el('button', 'ghost small', '×'); x.type = 'button'; x.dataset.part = 'np-survey-reject';
      x.setAttribute('aria-label', T('Reject Haskap’s questions')); x.title = T('Reject Haskap’s questions');
      x.onclick = async () => { lock(true); const r = await opts.send('survey-reject', {});
        if (!r.ok) { lock(false); problem(r.error); return; }
        for (const p of survey) delete st.answers[p.key];
        panel.remove(); npSurveyKeys = null; setOff(false); };
      nav.append(x);
    }
    head.append(nav); panel.append(tag, head);
    if (more.length) { const m = el('div', 'np-survey-more', more.join('\n')); m.dataset.part = 'np-survey-more'; panel.append(m); }
    const body = el('div', 'np-survey-body'); if (dir) body.dataset.dir = dir;
    const given = q.group ? st.answers[q.key] : null;
    (q.options || []).forEach((o, k) => {
      const b = el('button', 'np-survey-opt'); b.type = 'button'; b.dataset.n = String(k + 1);
      b.setAttribute('aria-pressed', String(!!given && given.choice === k));
      const words = el('span'); words.append(el('span', null, o.label)); if (o.detail) words.append(el('small', null, o.detail));
      b.append(el('span', 'np-survey-num', String(k + 1)), words); b.onclick = () => pick({choice: k}); body.append(b);
    });
    // Every question ends with Other: your own answer, typed.
    const other = el('div', 'np-survey-other'); other.dataset.n = String((q.options || []).length + 1);
    const f = el('input'); f.type = 'text'; f.placeholder = (q.options || []).length ? T('Other: type your own answer') : T('Your answer'); f.setAttribute('aria-label', T('Other: your own answer'));
    f.dataset.part = 'np-survey-other';
    if (given && given.other) f.value = given.other;
    f.onkeydown = e => { if (e.key === 'Enter' && !imeBusy(e) && f.value.trim()) { e.preventDefault(); pick({other: f.value.trim()}); } };
    other.append(el('span', 'np-survey-num', String((q.options || []).length + 1)), f); body.append(other);
    const n = (q.options || []).length + 1;
    const after = qs[st.i + 1];
    const keys = el('div', 'np-survey-keys', (after ? T('Next: {who}: “{question}”', {who: after.tag, question: String(after.question || '').split('\n')[0]}) + ' · ' : '')
      + (n > 1 || qs.length > 1 ? T('1–{n} to choose · ← → to move', {n}) : '') + (q.wait ? (n > 1 || qs.length > 1 ? ' · ' : '') + q.wait : ''));
    panel.append(body, keys);
  };
  // Keys work wherever focus is, but in a text box (the Other answer, the chat box).
  panel.keys = e => {
    if (!document.contains(panel) || ['INPUT', 'TEXTAREA'].includes(e.target.tagName)) return;
    const q = qs[st.i], n = parseInt(e.key, 10);
    if (n >= 1 && n <= (q.options || []).length) { pick({choice: n - 1}); e.preventDefault(); }
    else if (n === (q.options || []).length + 1) { const f = panel.querySelector('[data-part=np-survey-other]'); if (f) f.focus(); e.preventDefault(); }
    // The next question is toward the inline end: → left to right, ← right to left.
    else if (uiNextKey(e) > 0 && st.i < qs.length - 1) { st.i++; draw('next'); e.preventDefault(); }
    else if (uiNextKey(e) < 0 && st.i > 0) { st.i--; draw('prev'); e.preventDefault(); }
  };
  panel.tabIndex = -1;
  npSurveyKeys = panel.keys;
  draw();
  setOff(true);
}
// The open panel's keys (npAskPanel), on the whole page.
let npSurveyKeys = null;
document.addEventListener('keydown', e => { if (npSurveyKeys) npSurveyKeys(e); });

// Who's here (v.here, harness.haskap_agents.groupchat.here), while a conversation has agents in it: one
// button at the start of the top bar, made once: {b, marks, words, cid, sig, pop (its open list)}.
let npHereBar = null;
// How many agents' marks the button shows before "+2".
const NP_HERE_MARKS = 4;

// The mark of agent a of view v (Haskap's logo, or its first letter in its colour, or its picture).
function npHereMark(a, v){
  const m = el('span', 'np-here-mark', a.id === 'haskap' ? '' : (a.name || '?')[0].toUpperCase()); m.dataset.agent = a.id; m.setAttribute('aria-hidden', 'true');
  npTint(m, a.id, v); return m;
}

// The marks of agents of view v, overlapping where they are put: at most NP_HERE_MARKS, the last "+2" for
// those left out. Returns the elements.
function npHereMarks(agents, v){
  const left = agents.length - NP_HERE_MARKS, marks = (left > 0 ? agents.slice(0, NP_HERE_MARKS - 1) : agents).map(a => npHereMark(a, v));
  if (left > 0) { const m = el('span', 'np-here-mark', '+' + (left + 1)); m.dataset.more = ''; m.setAttribute('aria-hidden', 'true'); marks.push(m); }
  return marks;
}

// Brings the button up to conversation cid's view v ('' or a view not read yet: the button goes). In every
// conversation; quiet, with Haskap's mark alone, while no other agent is there. Pressed, it lists who is
// here, who may join and Spread models (npHereList).
function npHere(cid, v){
  const h = (v || {}).here, agents = (h && h.agents) || [], title = document.getElementById('title');
  let w = npHereBar;
  if (!cid || !h || !title) { if (w) { if (w.pop) w.pop.close(); w.b.remove(); w.cid = w.sig = ''; } return; }
  if (!w) {
    const b = el('button', 'ghost small np-here'); b.type = 'button'; b.dataset.part = 'np-here'; b.setAttribute('aria-expanded', 'false'); b.title = T('In this chat');
    const marks = el('span', 'np-here-marks'), words = el('span', 'np-here-words'); b.append(marks, words);
    w = npHereBar = {b, marks, words, cid: '', sig: '', pop: null, v: null};
    b.onclick = () => {
      if (w.pop && w.pop.body.isConnected && b.getAttribute('aria-expanded') === 'true') { w.pop.close(); return; }
      w.pop = popover(b, T('In this chat')); npHereList(w);
    };
  }
  if (w.cid !== cid && w.pop) { w.pop.close(); w.pop = null; }
  npHerePlace(true);
  const sig = JSON.stringify([cid, h]);
  w.cid = cid; w.v = v;
  if (w.sig === sig) return;
  w.sig = sig;
  w.b.toggleAttribute('data-alone', !agents.length);
  w.marks.replaceChildren(...npHereMarks(agents.length ? agents : [{id: 'haskap', name: 'Haskap'}], v));
  w.words.textContent = agents.length ? plural(agents.length, T('{n} agent', {n: agents.length}), T('{n} agents', {n: agents.length})) : T('In this chat');
  w.b.setAttribute('aria-label', T('In this chat') + ': ' + (agents.length ? w.words.textContent : 'Haskap'));
  if (w.pop && w.pop.body.isConnected) npHereList(w);
}

// Puts the button on the side of the top bar the person dragged it to while arranging the page (page/
// appearance_studio.js): at its start, or at its end before the Workspace button; its list opens there. show:
// put it in the bar if it is not there.
function npHerePlace(show){
  const w = npHereBar, bar = document.getElementById('hdrright'), title = document.getElementById('title'); if (!w || !bar || !title || (!show && !w.b.isConnected)) return;
  const end = document.documentElement.dataset.agentsSide === 'right';
  if (w.b.isConnected && end === bar.contains(w.b)) return;
  if (w.pop) { w.pop.close(); w.pop = null; }
  // (At the start before the title, which takes the room between, and before Workspace: at phone width too.)
  if (end) bar.prepend(w.b); else document.getElementById('menu').after(w.b);
}

// Fills the open panel of w (npHereBar): Haskap and each agent with its model, and Remove (POST
// /api/agents/c/<id>/dismiss: it leaves, said as a quiet line "Critic left · you removed it"); under a
// line, Open to join with how many places are taken and − and + to change them, and Spread models
// (npHereJoin). What had the focus keeps it when the panel is filled again.
function npHereList(w){
  const h = w.v.here || {}, ul = el('ul', 'np-here-list'); ul.dataset.part = 'np-here-list';
  for (const a of [{id: 'haskap', name: 'Haskap', model: (h.haskap || {}).model}, ...h.agents]) {
    const li = el('li'), who = el('span'); li.dataset.agent = a.id; li.dataset.part = 'np-here-agent';
    who.append(el('b', null, a.name)); if (a.model) who.append(el('span', 'dim', a.model));
    li.append(npHereMark(a, w.v), who);
    if (a.id !== 'haskap') {
      const x = el('button', 'ghost small', T('Remove')); x.type = 'button'; x.dataset.part = 'np-here-remove';
      x.setAttribute('aria-label', T('Remove {name} from this chat', {name: a.name})); x.title = T('Remove {name} from this chat', {name: a.name});
      x.onclick = async () => {
        x.disabled = true;
        const r = await post('/api/agents/c/' + w.cid + '/dismiss', {guest: a.id}).catch(e => reachError(e));
        if (!r || r.error) { x.disabled = false; if (typeof announce === 'function') announce(T('Not removed: {error}', {error: (r && r.error) || T('something went wrong')})); }
        if (npRefresh) npRefresh();
      };
      li.append(x);
    }
    ul.append(li);
  }
  const at = w.pop.body.contains(document.activeElement) ? document.activeElement : null;
  const li = at && at.closest('li');
  // (A control being saved is disabled, which takes its focus: npHereJoin says which it was.)
  const was = at ? [at.dataset.part || '', li ? li.dataset.agent : ''] : w.keep && document.activeElement === document.body ? [w.keep, ''] : null;
  w.keep = '';
  w.pop.body.replaceChildren(ul, ...npHereJoin(w));
  if (!was) return;
  // (The one removed had the focus: the next one to remove takes it.)
  const same = [...w.pop.body.querySelectorAll('button')].find(b => b.dataset.part === was[0] && !b.disabled
    && ((b.closest('li') || {dataset: {}}).dataset.agent || '') === was[1]);
  const f = same || (was[0] === 'np-here-remove' ? ul.querySelector('button') : [...w.pop.body.querySelectorAll('.np-here-set button:not(:disabled)')][0]) || w.b;
  f.focus({preventScroll: true});
}

// The panel's two settings of the chat of w (npHereBar), saved at once and drawn from the answer: whether
// agents whose area the talk reaches may join by themselves, with the places taken and their number
// (harness.haskap_agents.places; POST /api/agents/c/<id>/places), and Spread models, whether its
// agents run on model families as different as can be (POST /c/<id>/chat-spread: they pick their models
// again, shown in the list above). None in a teammate's chat, whose side decides; no Open to join
// while an agent or a workflow is made. Returns: the elements.
function npHereJoin(w){
  const h = w.v.here || {}, j = h.join, box = el('div', 'np-here-set'); box.dataset.part = 'np-here-set';
  if (!j && h.spread == null) return [];
  const said = el('p', 'np-problem-line'); said.setAttribute('role', 'alert'); said.dataset.part = 'np-here-said';
  // Sends body to the chat's route for the control named part, and draws the panel from the view it answers.
  const send = async (part, route, body) => {
    w.keep = part;
    const cid = w.cid, r = await post('/api/agents/c/' + cid + '/' + route, body).catch(e => reachError(e));
    if (!r || r.error || !r.here) { said.textContent = T('Not changed: {error}', {error: (r && r.error) || T('try again.')}); return false; }
    if (w.cid === cid) { agentViews.set(cid, r); npHere(cid, r); }
    if (npRefresh) npRefresh();
    return true;
  };
  const row = (part, name, about, ...controls) => {
    const d = el('div', 'np-here-row'), words = el('span', 'np-here-about'); d.dataset.part = part;
    name.className = 'np-here-name'; about.id = part + '-about'; words.append(name, about); d.append(words, ...controls); box.append(d);
    controls[controls.length - 1].setAttribute('aria-describedby', about.id);
  };
  if (j) {
    const n = h.agents.length, name = el('b', null, T('Open to join'));
    const about = el('span', 'dim', j.open ? T('{n} of {places} places', {n, places: j.places}) : T('Only you bring agents in'));
    const sw = setSwitch(j.open, T('Open to join'), on => send('np-here-open', 'places', {open: on})); sw.dataset.part = 'np-here-open';
    const step = el('span', 'np-here-step'); step.setAttribute('role', 'group'); step.setAttribute('aria-label', T('Places for agents'));
    for (const [by, sign, label, part] of [[-1, '−', T('One place fewer'), 'np-here-fewer'], [1, '+', T('One place more'), 'np-here-more']]) {
      const b = el('button', 'ghost small', sign); b.type = 'button'; b.dataset.part = part; b.setAttribute('aria-label', label); b.title = label;
      const to = j.places + by; b.disabled = to < j.fewest || to > j.ceiling;
      b.onclick = async () => { for (const x of step.children) x.disabled = true; if (!await send(part, 'places', {places: to})) npHereList(w); };
      step.append(b);
    }
    row('np-here-join', name, about, ...(j.open ? [step, sw] : [sw]));
  }
  if (h.spread != null) {
    const name = el('b'); name.append(awSpreadMark('np-here-knot'), T('Spread models'));
    const sw = setSwitch(h.spread, T('Spread models'), on => send('np-here-spread', 'chat-spread', {on})); sw.dataset.part = 'np-here-spread';
    row('np-here-models', name, el('span', 'dim', T('Agents on different model families')), sw);
  }
  box.append(said);
  return [box];
}

// While an agent of the group chat speaks, the chat box sends again as soon as something is typed:
// the person goes first (index.html updateComposer).
document.addEventListener('input', e => {
  if (!e.target || e.target.id !== 'input' || typeof plannerHere !== 'function' || !plannerHere()) return;
  const v = agentViews.get(view.id) || {};
  // (In a crew too: people talk while Haskap works, page/crews.js.)
  if (v.speaking && ((v.floor && v.floor.busy) || v.crew_info) && typeof updateComposer === 'function') updateComposer();
});

// Whether the pointer is down on the page now, and how soon a conversation waiting for that is drawn (ms).
let npPressed = false;
const NP_PRESS_MS = 150;
addEventListener('pointerdown', () => { npPressed = true; }, true);
for (const e of ['pointerup', 'pointercancel', 'blur']) addEventListener(e, () => { npPressed = false; }, true);

// The button that has the focus in a turn's line or steps inside box, before box is drawn again: returns
// what to call after, which gives the focus to the same button.
function npFocusHeld(box){
  const was = document.activeElement, turn = was && was.tagName === 'BUTTON' && box.contains(was) && was.closest('[data-turn]');
  if (!turn) return () => {};
  const i = [...turn.querySelectorAll('button')].indexOf(was);
  return () => { const now = box.querySelector('[data-turn="' + CSS.escape(turn.dataset.turn) + '"]'), b = now && now.querySelectorAll('button')[i];
    if (b && b.className === was.className && (!document.activeElement || document.activeElement === document.body)) b.focus({preventScroll: true}); };
}

// Whether two turns of an answer say the same (a small one comes again whole, as another object).
const npSameTurn = (a, b) => a === b || JSON.stringify(a) === JSON.stringify(b);
// Whether view v of a conversation is was, the one drawn, but for what its agents at work do and write now: the rest are
// the same objects (index.html withParts). Then only that is drawn again, not a whole long chat.
function npOnlyWork(v, was){
  const live = k => k === 'drafts' || k === 'activity', rest = o => Object.keys(o).filter(k => !live(k));
  if (!was || !v.messages || rest(v).length !== rest(was).length || !rest(v).every(k => k in was && v[k] === was[k])) return false;
  const a = (was.activity || {}).turns || [], b = (v.activity || {}).turns || [], did = t => !!(t.actions || []).length;
  // (A turn's first action takes the place of Haskap's quiet line about its workspace.)
  return a.length === b.length && b.every((t, i) => t.state === 'working'
    ? t.id === a[i].id && a[i].state === 'working' && did(t) === did(a[i]) : npSameTurn(t, a[i]));
}
// Whether of that only more words of the same replies came, which flow into their drafts (npDraftTick).
function npOnlyWords(v, was){
  const a = was.drafts || {}, b = v.drafts || {}, names = Object.keys(b);
  return names.length === Object.keys(a).length && names.every(k => a[k] && b[k].startsWith(a[k]))
    && ((v.activity || {}).turns || []).every((t, i) => npSameTurn(t, was.activity.turns[i]));
}

// #planner/<id>: one conversation, drawn from GET /api/agents/c/<id>, read again while a turn runs.
async function renderAgentConversation(cid){
  const mine = renderSeq;
  $('#title').textContent = '';
  const page = el('div', 'np-page'); page.dataset.part = 'agent-conversation'; page.dataset.id = cid;
  // (The loader until the conversation is first drawn.)
  const reading = uiAreaLoader(); page.append(reading);
  $('#thread').append(page);
  const conns = (await api('/api/agents').catch(() => ({}))).connections || [];
  // The conversation's chat box is the composer (index.html).
  const b = {box: el('div'), bar: el('div'), input: $('#input'), spoken: () => false, clear: () => {}};
  let last = '', drawn = null;
  // The next read, when one is due (one at a time): a sooner one takes the place of a later one, so
  // a turn starting while the slow idle read waits is followed at once.
  let followTimer = 0, followAt = 0;
  const follow = ms => {
    const at = Date.now() + ms;
    if (followTimer && followAt <= at) return;
    clearTimeout(followTimer); followAt = at;
    followTimer = setTimeout(() => { followTimer = 0; refresh(); }, ms);
  };
  // The newest version of the plan drawn (null before the first draw, 0 for none), and those a run was started from.
  let planDrawn = null, planStarted = new Set();
  // Reads the conversation and draws it when it changed; reads again while a turn runs.
  const refresh = async () => {
    if (mine !== renderSeq) return;
    const v = await api(asking('/api/agents/c/' + cid)).catch(e => reachError(e));
    if (mine !== renderSeq) return;
    // (The server's clock, v.activity.now, changes every read: only the timers use it.)
    npTlClock(v.activity);
    // (The very answer that is drawn: nothing changed, and it is not looked through.)
    const work = v !== drawn && npOnlyWork(v, drawn);
    const key = v === drawn ? last : work ? null : JSON.stringify(v, (k, x) => k === 'now' ? undefined : x);
    const other = v !== drawn && (work || key !== last);
    // (Never redrawn under a press: what is pressed would be gone before it is let go.)
    if (other && npPressed) { follow(NP_PRESS_MS); return; }
    reading.remove();
    if (other) { if (work) drawWork(v, drawn); else draw(v); }
    last = key; drawn = v;
    agentViews.set(cid, v); if (typeof updateComposer === 'function') updateComposer();
    // (Faster while a reply is being written, so its words come in as they are written.)
    const drafting = Object.keys(v.drafts || {}).length > 0;
    if (v.speaking || drafting) follow(drafting ? NP_DRAFT_POLL_MS : NP_POLL_MS);
    // A cited report runs for minutes: read again now and then until its
    // report is in (the server takes it from its run when it ends).
    else if ((v.answers || []).some(a => a.status === 'researching')) follow(NP_POLL_MS * 5);
    // A crew: teammates speak, and Haskap answers them: read again every few seconds.
    else if (typeof crewPolls === 'function' && crewPolls(v)) follow(NP_CREW_POLL_MS);
    // Agents in the chat, or others that may join it while its run goes on: read again now and then, for
    // one joining in on a step that finished.
    else if (((v.here || {}).agents || []).length || (((v.here || {}).join || {}).open && (v.runs || []).length)) follow(NP_AGENTS_POLL_MS);
    // An answer drawn here has been seen: no card says it a moment later (page/notifications.js).
    if (!v.speaking && typeof notifSeen === 'function') notifSeen(cid);
  };
  npRefresh = () => { if (mine === renderSeq) setTimeout(refresh, 200); };
  const body = el('div', 'np-page');
  page.append(body);
  const send = el('button', 'primary', T('Send')); send.type = 'button'; send.id = 'np-send';
  // Stop, while a turn runs: the runtime is interrupted and the message kept to retry.
  const stop = el('button', 'ghost', T('Stop')); stop.type = 'button'; stop.id = 'np-stop'; stop.hidden = true;
  stop.onclick = async () => { stop.disabled = true; uiButtonWait(stop, T('Stopping…'));
    const r = await post('/api/agents/c/' + cid + '/stop', {}).catch(e => reachError(e));
    if (!r.stopping) { stop.disabled = false; stop.textContent = T('Stop'); }
    setTimeout(refresh, 200); };
  b.bar.append(send, stop);
  send.onclick = async () => {
    const text = b.input.value.trim(); if (!text) return;
    send.disabled = true;
    const r = await post('/api/agents/c/' + cid + '/say', {text, spoken: b.spoken()}).catch(e => reachError(e));
    send.disabled = false;
    if (r.accepted) { b.clear(); setTimeout(refresh, 200); } else body.append(el('p', 'np-problem', r.error || T('Not sent.')));
  };
  // Returns: how high each reply being written is on the page, by its draft key.
  const draftsHigh = () => new Map([...body.querySelectorAll('[data-draft-key]')].map(n => [n.dataset.draftKey, n.offsetHeight]));
  // The agents working now (running: their turns), Haskap and any other alike, in the order they began and never in
  // another: one that writes its reply (v.drafts, by who writes it: the server's process-local drafts, for this
  // page only) as the message it will be, which the finished one then replaces, its words flowing in, or
  // with others writing too, at one height (high: draftsHigh); the others as lines at the end of the chat (npWorkLines).
  const atWork = (v, running, high) => {
    const drafts = v.drafts || {};
    running.sort((a, b) => Number(a.t0 || 0) - Number(b.t0 || 0));
    const writers = running.filter(t => drafts[t.who]), rest = running.filter(t => !drafts[t.who]);
    const lines = npWorkLines(cid, rest, v, {alone: running.length === 1, fold: running.length >= NP_WORK_FOLD && rest.length > 1});
    const working = writers.map(t => { const key = cid + ':' + t.who; return npDraftBubble(cid, t, drafts[t.who], v, key, writers.length > 1 ? high.get(key) || 0 : null); });
    return lines ? [...working, lines] : working;
  };
  // Draws of view v only what its agents at work do and write now (npOnlyWork: the rest is drawn, was).
  const drawWork = (v, was) => {
    const msgs = body.querySelector('[data-part=np-messages]'), plans = typeof hostPlanChat === 'function';
    if (npOnlyWords(v, was)) {
      for (const who of Object.keys(v.drafts || {})) npDraftPace(cid + ':' + who, v.drafts[who]);
      if (plans) hostPlanShowSent(page, document.getElementById('chat'));
      return;
    }
    const seen = plans ? hostPlanSeen(page) : null, refocus = npFocusHeld(body), high = draftsHigh();
    for (const n of [...msgs.children]) if (['np-draft', 'np-work'].includes(n.dataset.part)) n.remove();
    msgs.append(...atWork(v, ((v.activity || {}).turns || []).filter(t => t.state === 'working'), high));
    if (typeof wsDraw === 'function') wsDraw(cid, v);
    for (const d of msgs.querySelectorAll('.np-draft-steady')) npDraftLatest(d);
    refocus();
    if (plans) hostPlanView(page, [], seen, null);
  };
  // How high each message drawn so far is (npHighs), for the messages of a long chat not drawn yet.
  const highs = new Map();
  // Draws view v into body.
  const draw = v => {
    // The plan's cards stay the same nodes across redraws (page/plan.js): held aside meanwhile.
    const plans = typeof hostPlanChat === 'function', seen = plans ? hostPlanSeen(page) : null;
    const aside = plans ? hostPlanAside(cid, page) : null;
    // (Not scrolled by the browser after a control in one of them while they are moved.)
    if (seen) requestAnimationFrame(hostPlanNoAnchor(seen.chat));
    // (The focus on a turn's line, and how high each reply being written is.)
    const refocus = npFocusHeld(body), high = draftsHigh();
    npHighs(body.querySelector('[data-part=np-messages]'), highs);
    body.textContent = '';
    if (v.error && !v.messages) { if (aside) aside.remove(); body.append(el('div', 'problem', v.error)); return; }
    // (No lines about which client it runs on or which project: the sidebar says the project.)
    if (v.spending) body.append(el('p', 'dim', T('Billed to the connection’s key: {used} of its {limit} spending limit used.', {used: money(v.spending.usd), limit: money(v.spending.limit)})));
    // What it started from: a workflow of yours.
    if (v.starting_workflow) { const w = el('p', 'dim', T('Starts from your workflow {name}.', {name: v.starting_workflow.name || v.starting_workflow.id})); w.dataset.part = 'np-starting-workflow'; body.append(w); }
    // The chat it was started from, and what came along (harness.haskap_agents.new_chat).
    if (v.from_chat) {
      const w = el('div', 'np-from-chat dim'), a = el('a', null, T('Started from {title}', {title: v.from_chat.title || v.from_chat.id})); w.dataset.part = 'np-from-chat';
      a.href = '#planner/' + v.from_chat.id; a.onclick = e => { e.preventDefault(); open('planner', v.from_chat.id); };
      w.append(a, npCarried(T('What Haskap carried over'), '', v.from_chat, cid)); body.append(w);
    }
    // A crew's strip (page/crews.js): who is in it, who hosts it, Bring people in, Crew settings.
    // A member's copy says so on the page: its plan is started on the host's Haskap.
    const crew = typeof crewStrip === 'function' ? crewStrip(cid, v, refresh) : null; if (crew) body.append(crew);
    page.dataset.crewRole = (v.crew_info && v.crew_info.role) || '';
    // Who's here: the button at the start of the top bar (npHere).
    npHere(cid, v);
    const msgs = el('div', 'np-msgs'); msgs.dataset.part = 'np-messages';
    const all = v.messages || [];
    // What each turn did (v.activity), drawn in the message it led to (npTimeline): the first
    // message of Haskap or a guest that carries the turn's id; a turn with none gets its own bubble.
    const turns = new Map(((v.activity || {}).turns || []).map(t => [t.id, t]));
    const placed = new Set(), held = new Set();
    const withTimeline = (d, m) => {
      const t = m.turn && turns.get(m.turn);
      if (!t || placed.has(t.id) || !['planner', 'guest', 'sources', 'haskap', 'card'].includes(m.who)) return;
      // (One still working has its line at the end of the chat until then: npWorkLine.)
      if (t.state === 'working') return;
      const tl = npTimeline(cid, t); if (!tl) return;
      placed.add(t.id);
      const who = d.querySelector(':scope > .np-who'); if (who) who.after(tl); else d.prepend(tl);
    };
    all.forEach((m, i) => {
      // Haskap's quiet line about its workspace is said by the turn's Timeline when there is one.
      if (m.who === 'system' && m.workspace && m.turn && ((turns.get(m.turn) || {}).actions || []).length) return;
      // A turn that did not finish is said once: by its card below, with its retry, not also as
      // Haskap's last message.
      if (v.stop && !v.speaking && m.who === 'haskap' && m.stop && i === all.length - 1) return;
      if (m.who === 'card') {
        // A guest's verdict reaches Haskap; in the chat its reply says it. Only a guest that could
        // not answer (or gave no reply) is shown here, with its retry.
        const c = (v.cards || []).find(x => x.id === (m.card || {}).id) || m.card || {};
        const replied = i > 0 && all[i - 1].who === 'guest' && all[i - 1].guest === m.guest;
        if (replied && !c.failed) return;
        const d = npMessage(m, v); d.dataset.part = c.failed ? 'np-guest-failed' : 'np-guest-said';
        withTimeline(d, m); npTint(d, m.guest, v);
        if (c.failed && !c.retried && !v.speaking) d.append(npGuestRetry(cid, c, refresh));
        d.dataset.at = String(m.at || 0); msgs.append(d); return;
      }
      const d = m.who === 'sources' ? npSources(m, v) : m.asks ? npAsk(cid, m, refresh)
        : m.who === 'system' && m.suggest ? npSuggest(cid, m, v, refresh)
        : m.who === 'system' && m.new_chat ? npNewChat(cid, m, v, refresh)
        : m.who === 'system' && m.schedule ? npSchedule(cid, m, v, refresh) : npMessage(m, v);
      withTimeline(d, m); if (m.who === 'guest' || m.who === 'sources') npTint(d, m.guest, v);
      // (The message its turn wrote: it stands where its draft was, page/plan.js hostPlanSeen.)
      if (m.turn && (m.who === 'planner' || m.who === 'guest') && !held.has(m.turn) && (turns.get(m.turn) || {}).state !== 'working') { held.add(m.turn); d.dataset.hold = 'turn:' + m.turn; }
      // What Haskap showed of its run (a deliverable in its viewer) and proposed (a change to the
      // running plan, as a card), beneath its reply (page/conversation_run.js).
      if (m.who === 'planner' && typeof crShown === 'function') d.append(...crShown(cid, m), ...crProposals(cid, m));
      // (Each message's time, so the run's quiet notes go between them.)
      d.dataset.at = String(m.at || 0);
      msgs.append(d);
      // @all with no other agent here to ask (harness.haskap_agents.groupchat nobody_else): said right under it.
      if (m.alone) { const n = el('div', 'np-quiet', T('No other agent is in this chat yet, so only Haskap answers @all. Type @ to bring one in.'));
        n.setAttribute('role', 'status'); n.dataset.part = 'np-alone'; n.dataset.at = d.dataset.at; msgs.append(n); }
    });
    // A turn not drawn in a message: the one running now (at the end), or one whose message is not
    // shown, where it happened.
    const running = [];
    for (const t of turns.values()) {
      if (placed.has(t.id)) continue;
      if (t.state === 'working') { running.push(t); continue; }
      // (Another agent that had nothing to say in the end says nothing: what it did is in the
      //  Workspace's Activity.)
      if (t.who !== 'haskap' || !(t.actions || []).length || !npTimeline(cid, t)) continue;
      const b = npTurnBubble(cid, t); npTint(b, t.who, v);
      const after = [...msgs.children].find(k => Number(k.dataset.at) > Number(t.t1 || t.t0));
      if (after) msgs.insertBefore(b, after); else msgs.append(b);
    }
    const working = atWork(v, running, high);
    msgs.append(...working);
    body.append(msgs);
    // Haskap's task and plan: the Proposed plan card (page/plan.js) with the workflow that runs
    // it, to start on the host, where it was proposed; each earlier version's, read only, where it
    // was. One that came just now eases in, the one before it collapsing in place. Once a run was
    // started from a version, its card stays where it was started, above the run's divider; the
    // conversation (and the run) go on below it.
    // A version comes when the turn that proposed it is over, not while Haskap still works on it
    // (page/plan.js hostPlanWaits); until then its line says it is writing the plan.
    let planRows = [], planLast = null;
    const version = v.task && plans ? (hostPlanRows(v).pop() || {}).version || 0 : 0;
    if (version) {
      planRows = hostPlanChat(v, {live: planDrawn !== null && version > planDrawn,
        say: async text => { const r = await post('/api/agents/c/' + cid + '/say', {text}).catch(e => reachError(e));
          if (!r.accepted) body.append(el('p', 'np-problem', r.error || T('Not sent.'))); setTimeout(refresh, 200); }});
      planLast = hostPlanPlace(v, planRows, msgs);
    }
    // Working, before its turn has begun (the running turn's own line says it after).
    if (v.speaking && !running.length) { const w = uiWorkingLine('p', T('Working…'), 'np-work-soon'); w.dataset.part = 'np-working'; body.append(w); }
    // A turn that did not finish (a plan's limit, the request allowance, your Stop, a failure):
    // said plainly where the reply would have been, with what to do and a retry of the saved message.
    if (v.stop && !v.speaking) body.append(npStop(cid, v, refresh));
    else if (v.error && !v.speaking) { const pr = el('p', 'np-problem-line', T('The last turn failed: {error}', {error: v.error})); pr.dataset.part = 'np-turn-failed'; body.append(pr); }
    const q = (v.questions || []).slice(-1)[0];
    if (q && q.answer == null && !v.speaking) body.append(npQuestion(cid, q, refresh));
    // Haskap's questions before a plan: a panel above the chat box (npSurvey).
    npSurvey(cid, v, refresh);
    // (A conversation from before its plan's time was kept: the plan last.)
    if (planLast) hostPlanMove(body, planLast.node);
    if (aside) aside.remove();
    if (v.agent && v.agent.fields) body.append(npAgent(cid, v, refresh));
    // A reusable workflow Haskap proposed: its own piece of the reply, with Save workflow.
    if (v.recipe && v.recipe.workflow) npPlaceWorkflowPiece(cid, v, refresh, msgs);
    // (Project memory and guests are asked in Haskap's questions and by @mention, not here.)
    send.disabled = !!v.speaking;
    stop.hidden = !v.speaking; stop.disabled = false; stop.textContent = T('Stop');
    // Haskap's own workspace: its button in the top bar, and its panel kept up to date
    // (page/workspace_panel.js).
    if (typeof wsDraw === 'function') wsDraw(cid, v);
    // The run of its plan lives here: its notes and Haskap's card for it.
    if (typeof crDraw === 'function') crDraw(cid, v, page, msgs);
    // The one card about a custom entry, when there is something to say (page/custom_entries.js).
    if (typeof ceChat === 'function') ceChat(cid, v, msgs, refresh);
    // (What works now stays the last thing in the chat, below what was put in since.)
    msgs.append(...working);
    npLong(msgs, highs);
    for (const d of msgs.querySelectorAll('.np-draft-steady')) npDraftLatest(d);
    refocus();
    if (plans) {
      const first = planDrawn === null;
      planDrawn = version;
      for (const r of planRows) { if (r.replaced) hostPlanReplaced(r.node); if (r.fresh) hostPlanIn(r.node); }
      const moved = first ? null : planRows.find(r => r.started && !r.fresh && !planStarted.has(r.version));
      planStarted = new Set(planRows.filter(r => r.started).map(r => r.version));
      hostPlanView(page, planRows, seen, moved);
    }
  };
  await refresh();
}

// ---- A reusable workflow Haskap proposed (harness.haskap_agents.workflow_recipes) ----

// The Timeline's words for Haskap's tools for reusable workflows.
Object.assign(NP_TL_WORDS, {
  propose_reusable_workflow: [T('Proposing a workflow {what}'), T('Proposed a workflow {what}'), T('Could not propose a workflow {what}'), T('Proposing a workflow'), T('Proposed a workflow'), T('Could not propose a workflow'), T('propose a workflow {what}'), T('propose a workflow')],
  save_proposed_workflow: [T('Saving the workflow {what}'), T('Saved the workflow {what}'), T('Could not save the workflow {what}'), T('Saving the workflow'), T('Saved the workflow'), T('Could not save the workflow'), T('save the workflow {what}'), T('save the workflow')],
  list_saved_workflows: [T('Listing your workflows {what}'), T('Listed your workflows {what}'), T('Could not list your workflows {what}'), T('Listing your workflows'), T('Listed your workflows'), T('Could not list your workflows'), T('list your workflows {what}'), T('list your workflows')],
  read_saved_workflow: [T('Reading your workflow {what}'), T('Read your workflow {what}'), T('Could not read your workflow {what}'), T('Reading your workflow'), T('Read your workflow'), T('Could not read your workflow'), T('read your workflow {what}'), T('read your workflow')],
  set_before_merge: [T('Setting what runs before merging: {what}'), T('Set what runs before merging: {what}'), T('Could not set what runs before merging: {what}'), T('Setting what runs before merging'), T('Set what runs before merging'), T('Could not set what runs before merging'), T('set what runs before merging: {what}'), T('set what runs before merging')],
  schedule_workflow: [T('Planning when a workflow runs: {what}'), T('Planned when a workflow runs: {what}'), T('Could not plan when a workflow runs: {what}'), T('Planning when a workflow runs'), T('Planned when a workflow runs'), T('Could not plan when a workflow runs'), T('plan when a workflow runs: {what}'), T('plan when a workflow runs')],
  set_places: [T('Setting who may join this chat'), T('Set who may join this chat'), T('Could not set who may join this chat'), T('Setting who may join this chat'), T('Set who may join this chat'), T('Could not set who may join this chat'), T('set who may join this chat'), T('set who may join this chat')],
  suggest_new_chat: [T('Suggesting a new chat: {what}'), T('Suggested a new chat: {what}'), T('Could not suggest a new chat: {what}'), T('Suggesting a new chat'), T('Suggested a new chat'), T('Could not suggest a new chat'), T('suggest a new chat: {what}'), T('suggest a new chat')]});
Object.assign(NP_TL_OWN, {propose_reusable_workflow: T('proposed a workflow'), save_proposed_workflow: T('saved the workflow'), set_before_merge: T('set what runs before merging{#past}'), schedule_workflow: T('planned when a workflow runs'), set_places: T('set who may join this chat{#past}'), suggest_new_chat: T('suggested a new chat')});
NP_TL_LOOK.add('list_saved_workflows'); NP_TL_LOOK.add('read_saved_workflow');

// The graph drawn in each conversation's workflow piece (its key), unmounted when it is drawn
// again; and each conversation's graph as read (GET /api/agents/c/<id>/workflow-piece), by version.
const npPieceGraphs = new Map(), npPieceRead = new Map();
const NP_FLOW_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="3" y="4" width="7" height="6" rx="1.5"/><rect x="14" y="14" width="7" height="6" rx="1.5"/><path d="M6.5 10v4a3 3 0 0 0 3 3H14"/></svg>';

// Puts the workflow Haskap proposed in view v into the messages msgs, right after the reply of
// Haskap's that proposed it (the first of its messages after it), or at the end while Haskap is
// still answering.
function npPlaceWorkflowPiece(cid, v, refresh, msgs){
  const piece = npWorkflowPiece(cid, v, refresh), at = Number(v.recipe.at || 0);
  piece.dataset.at = String(at);
  const reply = [...msgs.children].find(k => k.dataset.who === 'planner' && Number(k.dataset.at) >= at);
  if (reply) reply.after(piece); else msgs.append(piece);
}

// The workflow Haskap proposed (v.recipe: {version, name, description, steps, inputs, workflow,
// saved}) as its own piece of Haskap's reply: a Workflow tag, its name and description, Haskap's own
// workflow graph exactly as the Proposed plan card draws it (page/plan.js hostWorkflowGraphInto:
// Preview, − and +, Fit, the side panel, Export PNG, Download workflow, Full screen, Key),
// "Each time, it asks for" with its inputs, then Save workflow (POST /api/agents/c/<id>/
// save-workflow with the version read) and Change it (the chat box, for what to change). A
// workflow is a recipe: no goal, no kill criteria and no Start run. Once saved: "✓ Saved · Open in
// Workflows". Returns the element.
function npWorkflowPiece(cid, v, refresh){
  const r = v.recipe || {};
  const sec = el('section', 'plan-card wf-piece'); sec.dataset.part = 'np-workflow'; sec.dataset.version = String(r.version || 0);
  const tag = el('span', 'wf-kind'); tag.dataset.part = 'np-workflow-kind'; tag.innerHTML = NP_FLOW_ICON; tag.append(T('Workflow'));
  const h = el('h3', 'wf-title', r.name || ''); h.id = 'np-workflow-title-' + cid; sec.setAttribute('aria-labelledby', h.id);
  sec.append(tag, h);
  if (r.description) { const d = el('p', 'dim wf-sub', r.description); d.dataset.part = 'np-workflow-description'; sec.append(d); }
  // Its graph: the plan card's own (read once a version; drawn again with each redraw).
  const flow = el('section', 'plan-wf-sec'); flow.dataset.part = 'np-workflow-graph';
  sec.append(flow);
  const was = npPieceGraphs.get(cid);
  if (was && window.HaskapGraph) { window.HaskapGraph.unmount(was); npPieceGraphs.delete(cid); }
  const draw = graph => {
    flow.textContent = '';
    const slug = String(r.name || 'workflow').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'workflow';
    const key = hostWorkflowGraphInto(flow, {workflow: r.workflow, graph}, {key: 'np-workflow-graph-' + cid, add: !r.saved,
      steps: (r.steps || []).map(s => s.entry), file: slug});
    if (key) npPieceGraphs.set(cid, key);
  };
  const read = npPieceRead.get(cid);
  if (read && read.version === r.version) draw(read.graph);
  else {
    const wait = uiWorkingLine('div', T('Drawing the workflow…'), 'plan-loading'); wait.setAttribute('role', 'status'); flow.append(wait);
    api('/api/agents/c/' + encodeURIComponent(cid) + '/workflow-piece').then(g => {
      const graph = g && !g.error ? g.graph : null;
      npPieceRead.set(cid, {version: r.version, graph});
      if (flow.isConnected) draw(graph);
    }).catch(() => { if (flow.isConnected) draw(null); });
  }
  // What it asks for each time it is used.
  if ((r.inputs || []).length) {
    const ins = el('div', 'wf-inputs'); ins.dataset.part = 'np-workflow-inputs';
    ins.append(el('span', null, T('Each time, it asks for')));
    for (const i of r.inputs) {
      const chip = el('span', 'wf-input'); chip.dataset.part = 'np-workflow-input'; if (i.hint) chip.title = i.hint;
      chip.append(el('b', null, i.name)); if (i.default) chip.append(' · ' + i.default);
      ins.append(chip);
    }
    sec.append(ins);
  }
  const acts = el('div', 'plan-acts'); acts.dataset.part = 'np-workflow-actions';
  const out = el('div', 'dim'); out.setAttribute('role', 'status');
  if (r.saved) acts.append(wfSavedLine(r.saved));
  else {
    const save = el('button', 'primary', T('Save workflow')); save.type = 'button'; save.dataset.part = 'np-workflow-save';
    save.disabled = !!v.speaking;
    save.onclick = async () => { save.disabled = true; uiSay(out, T('Saving…'));
      const res = await post('/api/agents/c/' + encodeURIComponent(cid) + '/save-workflow', {version: r.version}).catch(e => reachError(e));
      if (res && res.recipe && res.recipe.saved) { out.textContent = ''; refresh(); return; }
      save.disabled = false; out.textContent = ''; out.append(el('p', 'np-problem', (res && res.error) || T('Not saved.'))); };
    // Change it: the chat box, ready for what to change; nothing is sent until the person sends it.
    const change = el('button', null, T('Change it')); change.type = 'button'; change.dataset.part = 'np-workflow-change';
    change.onclick = () => { const box = $('#input'); if (!box) return;
      const words = 'Change the workflow: ', had = box.value.replace(/\s+$/, '');
      if (!had.endsWith(words.trim())) box.value = had ? had + '\n\n' + words : words;
      box.dispatchEvent(new Event('input', {bubbles: true})); box.focus(); box.setSelectionRange(box.value.length, box.value.length); };
    acts.append(save, change);
  }
  sec.append(acts, out);
  return sec;
}
