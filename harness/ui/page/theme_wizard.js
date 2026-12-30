// harness/ui/page/theme_wizard.js
// Purpose: The theme pop-up. "Create a theme" (and Edit on one of the person's own themes) opens
//   it, all by hand, with no model. "Describe a theme" is a small pop-up of its own
//   (openDescribe): Haskap's own model makes a theme and a background of its own from what you
//   write (harness.ui.theme_maker), the background is checked on this computer's graphics card
//   (compiled, fixed by the model when it does not compile, up to 3 tries, test-rendered, and
//   made lighter when it is unusually long or heavy, up to 2 tries, never refused), you
//   send more to change it, and Use this theme keeps both or Adjust it opens them here. Asked
//   only for a background ("just a new background, keep my colours"), Haskap makes a background
//   alone in the theme colours in use, checked the same way, and Use this background keeps it in
//   Yours and puts it in use; the theme stays as it is. Six pages, Back
//   and Next inside the pop-up, a step list showing where you are, and a live preview of a small
//   Haskap (sidebar, a chat message, a card, the composer) drawn in the theme being made, its
//   background drawing behind it. Pages: start from a style; colors for light and dark, with
//   readability warnings; shape (corners, material, borders, shadows, density); type; background;
//   name and save. "Change background" in Settings opens the background page on its own.
//   The background page: None or one of the six ready-made animations, the person's own files
//   (a picture, a video or GIF, code), Yours
//   (everything made or uploaded: use, rename, duplicate, export, delete), and
//   Readability. A shader's tagged settings are sliders and colour pickers, with Drawing
//   resolution and Frame rate as plain sliders beside them. Code is edited only for one of Yours:
//   "Edit code" in Yours opens it in an editor with a live preview, a compile error said in plain
//   words; "Duplicate and edit" copies a ready-made background or one of Yours into Yours and
//   opens that editor. Nothing is refused for size: a large file or a heavy background is warned
//   about.
//   Readability: "Match text to the background" (on by default) gives each part of the preview
//   (the sidebar, the conversation, the composer) the theme's light or dark look as a whole,
//   whichever reads better over the background behind it, exactly as the page does
//   (page/ambient_background.js applyTones); no colour is laid over the background. Off, the
//   theme's colours stay as chosen and a plain warning says when text is hard to read. "Calmer
//   behind the conversation" softly blurs the background behind the messages only.
//   Nothing changes on the page until Save (or Use this background): the preview alone shows
//   the draft. Code never runs in this page: shaders only through WebGL, code files only in the
//   sealed frame (page/ambient_background.js).
// Used by: page/appearance_studio.js (Settings, Voice & look), through window.HaskapThemeWizard.
// Uses: window.HaskapAppearance (page/appearance_studio.js), window.HaskapBackdrop
//   (page/ambient_background.js), setPop and setSwitch (page/settings_kit.js), post.
(() => {
  'use strict';
  const STEPS=[['style',T('Style'),T('Start from a style')],['colors',T('Colors'),T('Colors')],['graph',T('Graphs'),T('Graphs')],['shape',T('Shape'),T('Shape')],['type',T('Type{#fonts}'),T('Type{#fonts}')],['background',T('Background'),T('Background')],['name',T('Name'),T('Name and save')]];
  const COLOR_FIELDS=[['background',T('Background')],['ink',T('Text')],['accent',T('Accent'),T('Buttons, links and selection')],['panel',T('Panels'),T('Sidebar, cards and the composer')],['dim',T('Secondary text')],['border',T('Borders')]];
  // Graphs and running steps (appearance_studio.js GRAPH_COLORS): what a step is part of, which its box and the lines to it
  // show, then how it is going.
  const PART_FIELDS=[['step',T('One after another')],['split',T('At the same time')],['team',T('An agent leads others')],['loop',T('Repeats')]];
  const GOING_FIELDS=[['working',T('Working')],['done',T('Finished')],['waiting',T('Needs you')],['failed',T('Failed')]],GRAPH_FIELDS=[...PART_FIELDS,...GOING_FIELDS];
  const ROUNDED={cap:'9999px',card:'14px',box:'12px',ctl:'9px',pill:'999px',btn:'9px',input:'12px',composer:'19px',side:'19px',sheet:'26px',dot:'50%'};
  const ABOUT={
    material:{opal:T('Frosted glass with a soft sheen, Haskap’s original look.'),flat:T('One plain surface, no glass and no depth.'),solid:T('Opaque panels that sit on the page.'),outlined:T('See-through panels drawn with a line.')},
    corners:{sharp:T('Square corners everywhere.'),slight:T('Corners rounded a little (4 px at most).'),rounded:T('Soft rounded corners, as Haskap has today.'),pill:T('Fully round buttons, fields and composer.')},
    borders:{none:T('No outlines on panels and cards.'),subtle:T('Light outlines.'),strong:T('Outlines in the text color.')},
    shadows:{none:T('Flat: no shadows.'),soft:T('A light shadow under panels.'),deep:T('A deeper, softer shadow.'),hard:T('A solid offset shadow, like print.')},
    density:{compact:T('More fits on screen.'),comfortable:T('The usual spacing.'),spacious:T('More room between things.')},
    composer:{page:T('The composer sits on the page color.'),raised:T('The composer is a step lighter than the page.')}
  };
  // The background page's choices: None, the six ready-made animations (page/ambient_background.js
  // READY), and the person's own files.
  const FILE_CHOICES=[['image',T('Your picture'),T('A picture of your own, dimmed and blurred to taste.')],['video',T('Your video or GIF'),T('MP4, WebM, GIF or animated WebP, played as it is.')],
    ['code',T('Your code'),T('Your own animation: an .html or .js file (canvas, three.js, p5.js) or a shader.')]];
  const KIND_EFFECT={shader:'shader',code:'code',video:'video',image:'image'};
  const KIND_WORDS={shader:T('Shader'),code:T('Code'),video:T('Video'),image:T('Picture')};
  const ORIGIN_WORDS={you:T('Made by you'),haskap:T('Made by Haskap from your words'),upload:T('Uploaded')};
  // The parts of a background a theme keeps (Readability and drawing settings are the person's own).
  const THEME_BG=['effect','paused','image','item','name','values','dim','blur'];
  const pickBg=b=>Object.fromEntries(THEME_BG.filter(k=>b&&b[k]!==undefined).map(k=>[k,b[k]]));
  const readyOf=id=>(window.HaskapBackdrop?.ready?.()||[]).find(r=>r.id===id);
  // The name a background is shown by: one of the person's own by its own name.
  const effectName=b=>{const e=b?.effect||'off';if(e==='off')return T('None');const r=readyOf(e);if(r)return r.name;return (b.name||'').trim()||({shader:T('Your shader'),code:T('Your code'),video:T('Your video'),image:T('Your picture')}[e]||T('None'));};
  const sizeText=n=>n>=1e6?T('{n} MB',{n:(n/1e6).toFixed(n<1e7?1:0)}):T('{n} KB',{n:Math.max(1,Math.round(n/1e3))});
  const clone=v=>JSON.parse(JSON.stringify(v));
  const make=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n;};
  let seq=0;
  const CSS=`
  .modal.set-pop.tw-pop .sheet{width:min(1020px,100%);max-height:min(92vh,900px);max-height:min(92dvh,900px)}
  .modal.set-pop.tw-pop.tw-single .sheet{width:min(860px,100%)}
  .modal.set-pop.tw-pop .sheet>.body{padding-top:4px;gap:14px}
  .tw-steps{list-style:none;margin:0;padding:6px 22px 12px;display:flex;flex-wrap:wrap;gap:6px;flex:none;border-bottom:1px solid var(--line-soft)}
  .tw-steps button{min-height:30px;padding-block:0;padding-inline:4px 10px;border-radius:var(--r-pill);font-size:12.5px;font-weight:500;gap:6px;color:var(--dim);background:transparent;border-color:var(--line-soft)}
  .tw-steps .tw-n{display:inline-grid;place-items:center;width:20px;height:20px;border-radius:min(50%,var(--r-cap));background:var(--panel);font-size:11px;color:var(--ink)}
  .tw-steps button[aria-current=step]{color:var(--ink);border-color:var(--accent)}.tw-steps button[aria-current=step] .tw-n{background:var(--accent-fill);color:var(--on-accent)}
  .tw-steps button.tw-done .tw-n{background:var(--accent-soft)}
  .tw-layout{display:grid;grid-template-columns:minmax(0,1fr) minmax(280px,360px);gap:22px;align-items:start;min-width:0}
  .tw-controls{display:grid;gap:16px;min-width:0}
  .tw-controls h4{margin:0;font-size:16px}.tw-controls h4:focus{outline:none}
  .tw-lead{margin:0;color:var(--dim);font-size:13px}
  .tw-aside{position:sticky;top:0;display:grid;gap:8px;min-width:0}
  .tw-aside-head{display:flex;align-items:center;justify-content:space-between;gap:8px;font-size:12.5px;color:var(--dim)}
  .tw-seg{display:inline-flex;border:1px solid var(--line);border-radius:var(--r-pill);padding:2px;gap:2px}
  .tw-seg button{min-height:26px;padding:0 10px;border:0;border-radius:var(--r-pill);font-size:12px;background:transparent}
  .tw-seg button[aria-pressed=true]{background:var(--accent-fill);color:var(--on-accent)}
  .tw-note{font-size:12px;color:var(--dim);margin:0}
  .tw-styles{display:grid;grid-template-columns:repeat(auto-fill,minmax(122px,1fr));gap:14px 10px}
  .tw-style{display:flex;flex-direction:column;gap:6px;cursor:pointer;min-width:0;position:relative}
  .tw-style .as-theme-preview{height:76px}
  .tw-style:has(input:checked) .as-theme-preview{outline:2px solid var(--accent);outline-offset:3px}
  .tw-style:has(input:focus-visible) .as-theme-preview{outline:2px solid var(--link);outline-offset:3px}
  .tw-style:has(input:checked) .as-theme-name{font-weight:600}
  .tw-sr{position:absolute;width:1px;height:1px;margin:-1px;padding:0;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap;border:0;opacity:0}
  .tw-about{font-size:13px;color:var(--dim);margin:0;min-height:20px}
  .tw-describe{display:grid;gap:8px;padding:12px 14px;border:1px solid var(--line);border-radius:var(--r-box);background:var(--panel)}
  .tw-describe textarea{width:100%;min-height:58px;font-size:14px;padding:8px 10px}
  .tw-describe-row{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center}
  .tw-describe-status{margin:0;font-size:12.5px;color:var(--dim);flex:1 1 200px;min-width:0}
  .modal.set-pop.tw-describe-pop .sheet{width:min(760px,100%);max-width:none}
  .tw-describe-pop .sheet>.body{display:flex;flex-direction:column;gap:10px;height:min(64vh,560px)}
  .tw-dthread{flex:1 1 auto;min-height:0;display:flex;flex-direction:column;gap:10px;overflow:auto;padding:2px}
  .tw-describe-pop .tw-describe-status{flex:none;min-height:1.2em}
  .tw-dthread.np-msgs{display:flex;flex-direction:column;gap:10px}
  .tw-dthread>.np-msg{flex:none;font-size:14px;min-width:0;overflow-wrap:anywhere;word-break:break-word}
  .tw-dthread>.np-msg[data-who=person]{align-self:flex-end;max-width:80%;white-space:pre-wrap}
  .tw-dthread>.np-msg[data-who=planner]{align-self:flex-start;width:calc(100% - 40px);box-sizing:border-box}
  .tw-dthread .tw-dbody{display:grid;gap:8px}
  .tw-dthread .tw-dmsg.problem .tw-dbody{color:var(--st-failed)}
  .tw-dthread .tw-preview{height:240px}
  .tw-dthread>.ui-working{flex:none;margin-block:0;margin-inline:40px 0}
  .tw-drow{display:flex;gap:8px;align-items:flex-end}
  .tw-dcomposer{position:static;padding:0;margin:0;background:none;border:0;box-shadow:none;width:100%}
  .tw-dcomposer .inner{max-width:none;padding:0}
  .tw-drow textarea{flex:1;min-height:40px;font-size:14px;padding:8px 10px;resize:none}
  .tw-made{font-size:12.5px;color:var(--dim);padding:8px 10px;border:1px dashed var(--line);border-radius:var(--r-box)}
  .tw-colors{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 18px}
  .tw-color{display:grid;gap:6px;font-size:13px;min-width:0}.tw-color>span{font-weight:500}.tw-color small{color:var(--dim);font-weight:400}
  .tw-color .tw-pair{display:flex;gap:8px;align-items:center}
  .tw-color input[type=color]{width:42px;height:38px;padding:3px;border:1px solid var(--line);border-radius:var(--r-input);background:var(--raised);flex:none;cursor:pointer}
  .tw-color input[type=text]{font-family:var(--mono);min-width:0;height:38px;font-size:14px}
  .tw-color input[aria-invalid=true]{border-color:var(--st-failed)}
  .tw-err{color:var(--st-failed);font-size:12px}.tw-err:empty{display:none}
  .tw-graph svg{width:100%;display:block}.tw-graph .step{--k:var(--g-step)}.tw-graph .split{--k:var(--g-split)}.tw-graph .team{--k:var(--g-team)}.tw-graph .loop{--k:var(--g-loop)}
  .tw-graph .working{--k:var(--st-running)}.tw-graph .done{--k:var(--st-completed)}.tw-graph .waiting{--k:var(--st-warning)}.tw-graph .failed{--k:var(--st-failed)}
  .tw-lines path{fill:none;stroke:var(--k);stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}.tw-lines .tw-head{fill:var(--k);stroke-width:1}
  .tw-steps rect{fill:color-mix(in srgb,var(--k) 13%,var(--raised));stroke:var(--k);stroke-width:1.5}.tw-steps circle{fill:var(--k)}
  /* On the page of the graph's colours the example is most of the preview. */
  .tw-preview.tw-on-graph :is(.tw-bubble,.tw-reply,.tw-card){display:none}.tw-preview.tw-on-graph .tw-side{display:none}.tw-preview.tw-on-graph .tw-app{grid-template-columns:minmax(0,1fr)}.tw-preview.tw-on-graph .tw-graph{margin-block:auto}
  .tw-graph-head{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:center;gap:4px 12px;margin-top:6px}
  .tw-checks{list-style:none;margin:0;padding:0;display:grid;gap:4px;font-size:12.5px}
  .tw-checks li{display:flex;gap:6px;align-items:baseline}.tw-checks .tw-ok{color:var(--st-completed)}.tw-checks .tw-warn{color:var(--st-warning)}
  .tw-check-note{font-size:12.5px;margin:0;color:var(--dim)}
  .tw-group{border:0;margin:0;padding:0;display:grid;gap:8px;min-width:0}
  .tw-group legend{font-size:13px;font-weight:600;padding:0;margin:0 0 6px}
  .tw-cards{display:grid;grid-template-columns:repeat(auto-fill,minmax(150px,1fr));gap:8px}
  .tw-card-choice{position:relative;display:grid;gap:2px;border:1px solid var(--line);border-radius:var(--r-box);padding:9px 11px;cursor:pointer;font-size:13px;min-width:0;background:var(--raised)}
  .tw-card-choice b{font-weight:600}.tw-card-choice span{color:var(--dim);font-size:12px;line-height:1.4}
  .tw-card-choice:has(input:checked){border-color:var(--accent);background:var(--accent-soft);box-shadow:inset 0 0 0 1px var(--accent)}
  .tw-card-choice:has(input:focus-visible){outline:2px solid var(--link);outline-offset:2px}
  .tw-fields{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 18px}
  .tw-field{display:grid;gap:6px;font-size:13px;min-width:0}.tw-field>span{font-weight:500;display:flex;gap:8px}.tw-field output{margin-inline-start:auto;color:var(--dim);font-weight:400;font-variant-numeric:tabular-nums}
  .tw-field select,.tw-field input[type=text]{width:100%;height:38px;font-size:14px}.tw-field input[type=range]{width:100%;accent-color:var(--accent-fill)}
  .tw-check{display:flex;gap:8px;align-items:center;font-size:13px}.tw-check input{width:auto;margin:0}
  .tw-drop{display:grid;gap:8px;justify-items:center;text-align:center;padding:22px 16px;border:1.5px dashed var(--line);border-radius:var(--r-box);background:var(--panel);min-width:0}
  .tw-drop[data-over]{border-color:var(--accent);background:var(--accent-soft)}
  .tw-drop-icon{width:34px;height:34px;border-radius:50%;display:grid;place-items:center;background:var(--raised);border:1px solid var(--line);color:var(--dim)}
  .tw-drop-icon .ui-chev{width:16px;height:16px;transform:rotate(-90deg)}
  .tw-drop-chosen{display:flex;align-items:center;gap:10px;width:100%;justify-content:space-between;min-width:0}
  .tw-drop-chosen>span{display:grid;text-align:start;min-width:0}.tw-drop-chosen b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
  .tw-warn{margin:0;display:flex;gap:8px;align-items:flex-start;font-size:12.5px;color:var(--ink)}.tw-warn>b{color:var(--st-warning);flex:none}
  .tw-warn:empty{display:none}
  .tw-settings{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px 16px}
  .tw-settings input[type=color]{width:100%;height:32px;padding:2px;border:1px solid var(--line);border-radius:var(--r-input);background:var(--raised);cursor:pointer}
  .tw-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
  .tw-more{display:grid;gap:8px;min-width:0}
  .tw-code{width:100%;min-height:200px;font:12px/1.5 var(--mono,ui-monospace,monospace);white-space:pre;tab-size:2;resize:vertical}
  .tw-code-said{font-size:12.5px;margin:0;white-space:pre-wrap;color:var(--dim)}.tw-code-said.bad{color:var(--st-failed)}.tw-code-said.ok{color:var(--st-completed)}
  .tw-yours{list-style:none;margin:0;padding:0;display:grid;gap:6px}
  .tw-yours>li{display:flex;align-items:center;gap:10px;flex-wrap:wrap;padding:8px 10px;border:1px solid var(--line-soft);border-radius:var(--r-box);background:var(--raised);min-width:0}
  .tw-yours>li:has(input:checked){border-color:var(--accent);background:var(--accent-soft)}
  .tw-yours label{flex:1 1 180px;min-width:0;display:flex;gap:10px;align-items:center;cursor:pointer}
  .tw-yours input[type=radio]{width:auto;margin:0;flex:none}
  .tw-yname{min-width:0;display:grid}.tw-yname b{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600;font-size:13px}
  .tw-yacts{display:flex;gap:2px;flex-wrap:wrap}
  .tw-yours-empty{padding:16px 14px;gap:0}.tw-yours-empty h3{font-size:14px;margin:0 0 4px;padding:0;border:0;letter-spacing:normal;font-weight:600}.tw-yours-empty p{font-size:12.5px}
  .tw-read{display:grid;gap:14px}
  .tw-readopt{display:grid;gap:3px;min-width:0}
  .tw-swrow{display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:13px;font-weight:500}
  .tw-readopt>.tw-note{max-width:60ch}
  .tw-confirm .sheet{width:min(440px,100%)}
  /* Describe a theme: Haskap's steps, folded when done, the theme's colours and the background's settings. */
  .tw-dsteps{list-style:none;margin:2px 0 0;padding:0;display:grid;gap:5px;font-size:13px}
  .tw-dsteps li{display:flex;gap:8px;align-items:flex-start}
  .tw-dsteps li>i{flex:none;width:14px;height:14px;margin-top:2px;border-radius:50%}
  .tw-dsteps .ui-twin-mini,.tw-dsteps .ui-arc-a{width:14px;height:14px}.tw-dsteps .ui-arc-b{width:9px;height:9px}.tw-dsteps .ui-arc{--w:1.5px}.tw-dsteps .ui-twin-mini{flex:none;margin-top:2px}
  .tw-dsteps li[data-s=ok]>i{background:var(--st-completed);-webkit-mask:radial-gradient(circle,#000 60%,transparent 62%);mask:radial-gradient(circle,#000 60%,transparent 62%)}
  .tw-dsteps li[data-s=fix]>i{background:var(--st-warning)}.tw-dsteps li[data-s=bad]>i{background:var(--st-failed)}
  .tw-dsteps li small{display:block;color:var(--dim);font-size:12px}
  .tw-dfold{justify-self:start;display:flex;gap:8px;align-items:center;font-size:13px;font-weight:400;color:var(--dim);cursor:pointer;background:none;border:0;padding:0;min-height:0;box-shadow:none;text-align:start}
  .tw-dswatches{display:flex;gap:6px;align-items:center;font-size:12px;color:var(--dim)}
  .tw-dswatches span{width:18px;height:18px;border-radius:5px;border:1px solid var(--line)}
  .tw-dbg{display:grid;gap:8px;border-top:1px solid var(--line-soft);padding-top:8px}
  .tw-dbg-head{display:flex;justify-content:space-between;align-items:baseline;gap:8px;flex-wrap:wrap}
  .tw-dbg-head b{font-size:13px}.tw-dbg-head small{color:var(--dim);font-size:12px}
  .tw-dbox{position:relative;height:150px;border:1px solid var(--line);border-radius:var(--r-card);overflow:hidden;background:var(--bg)}
  .tw-summary{display:grid;gap:4px;margin:0;font-size:13px;border:1px solid var(--line-soft);border-radius:var(--r-box);padding:10px 12px;background:var(--panel)}
  .tw-summary>div{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}.tw-summary dt{color:var(--dim)}.tw-summary dd{margin:0;text-align:end}
  .tw-foot-gap{flex:1}
  .tw-pop .foot2{flex-wrap:wrap}
  /* The preview: a small Haskap drawn with the draft's variables, set on .tw-preview alone. */
  .tw-preview{position:relative;height:330px;overflow:hidden;border:1px solid var(--line);border-radius:var(--r-card);background:var(--bg);color:var(--ink);font-family:var(--tw-body);font-style:var(--tw-body-style,normal);font-size:calc(var(--tw-size,14px) * .82);line-height:1.45;isolation:isolate}
  .tw-fx{position:absolute;inset:0;z-index:0;pointer-events:none}
  .tw-app{position:relative;z-index:1;display:grid;grid-template-columns:32% minmax(0,1fr);gap:var(--tw-gap,10px);padding:10px;height:100%}
  .tw-side{display:flex;flex-direction:column;gap:6px;padding:10px 8px;border-radius:var(--r-side);border:1px solid transparent;min-width:0;
    background:linear-gradient(135deg,var(--pearl-sheen),transparent 60%),var(--chrome);box-shadow:inset 0 1px 0 var(--pearl-glint),inset 0 -1px 0 var(--pearl-rim-shadow),4px 10px 22px var(--pearl-depth);backdrop-filter:blur(14px) saturate(1.4);-webkit-backdrop-filter:blur(14px) saturate(1.4)}
  .tw-brand{display:flex;align-items:center;gap:5px;font-family:var(--tw-display);font-style:var(--tw-display-style,normal);font-weight:var(--tw-display-weight,400);font-size:17px;line-height:1.1;margin-block:-2px 2px;margin-inline:-3px 0;padding-block:2px;padding-inline:3px 0;white-space:nowrap;overflow:hidden}
  .tw-brand img{width:23px;height:23px;flex:none;margin-block:-2px;margin-inline:-3px 0}
  .tw-new{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;border:1px solid var(--line-soft);background:var(--pearl-glass);border-radius:var(--r-btn);padding:4px 8px;font-size:11px;font-weight:500;text-align:center}
  .tw-nav{display:grid;gap:3px;font-size:10.5px;color:var(--dim);margin:2px 2px 4px;min-width:0}.tw-nav span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .tw-proj{font-size:9.5px;color:var(--faint,var(--dim));letter-spacing:.02em;margin:2px 2px 0}
  .tw-conv{display:flex;align-items:center;gap:5px;font-size:10.5px;padding:3px 4px;border-radius:var(--r-box);white-space:nowrap;overflow:hidden}
  .tw-conv.on{background:var(--accent-soft)}.tw-conv span{overflow:hidden;text-overflow:ellipsis}
  .tw-conv i{flex:none;width:7px;height:7px;border-radius:50%}
  .tw-mk-open{background:var(--accent)}.tw-mk-run{background:var(--st-running)}.tw-mk-done{background:var(--st-completed)}
  .tw-foot{margin-top:auto;display:flex;gap:7px;justify-content:flex-end;padding:0 2px}
  .tw-ic{width:9px;height:9px;border-radius:50%;border:1.5px solid var(--dim);opacity:.8}
  .tw-main{display:flex;flex-direction:column;gap:8px;min-width:0}
  .tw-bubble{align-self:flex-end;max-width:84%;background:var(--bubble-me);border-start-start-radius:var(--r-card);border-start-end-radius:var(--r-card);border-end-end-radius:min(4px,var(--r-cap));border-end-start-radius:var(--r-card);padding:6px 10px}
  .tw-reply{display:flex;gap:6px;align-items:flex-start}
  .tw-said{display:grid;gap:1px;background:var(--raised);border:1px solid var(--line);border-start-start-radius:min(4px,var(--r-cap));border-start-end-radius:var(--r-card);border-end-end-radius:var(--r-card);border-end-start-radius:var(--r-card);padding:5px 9px;max-width:88%}
  .tw-who{font-size:9.5px;color:var(--dim)}
  .tw-av{flex:none;width:20px;height:20px;border-radius:min(50%,var(--r-cap));background:var(--raised);box-shadow:inset 0 0 0 1px var(--line);display:grid;place-items:center}.tw-av img{width:13px;height:13px}
  .tw-card{display:flex;align-items:center;gap:8px;flex-wrap:wrap;background:var(--raised);border:1px solid var(--line-soft);border-radius:var(--r-card);padding:8px 10px}
  .tw-card b{font-weight:600}
  .tw-chip{border:1px solid var(--line);border-radius:var(--r-pill);padding:0 7px;font-size:10px;color:var(--st-completed)}
  .tw-btn{margin-inline-start:auto;background:var(--accent-fill);color:var(--on-accent);border-radius:var(--r-btn);padding:3px 10px;font-weight:600;font-size:11px}
  .tw-composer{margin-top:auto;display:flex;align-items:center;gap:8px;padding-block:9px;padding-inline:12px 8px;border-radius:var(--r-composer);color:var(--dim);border:1px solid transparent;
    background:linear-gradient(125deg,var(--pearl-sheen),transparent 58%),var(--pearl-glass);box-shadow:inset 0 1px 0 var(--pearl-glint),inset 0 -1px 0 var(--pearl-rim-shadow),3px 10px 22px var(--pearl-depth);backdrop-filter:blur(14px) saturate(1.4);-webkit-backdrop-filter:blur(14px) saturate(1.4)}
  .tw-send{margin-inline-start:auto;flex:none;width:22px;height:22px;border-radius:50%;background:var(--accent-fill);display:grid;place-items:center}
  .tw-send::before{content:"";width:8px;height:9px;background:linear-gradient(90deg,var(--on-accent) 0 2px,transparent 2px 3px,var(--on-accent) 3px 5px,transparent 5px 6px,var(--on-accent) 6px 8px);border-radius:1px}
  .tw-ph{overflow:hidden;white-space:nowrap;text-overflow:ellipsis;min-width:0;font-size:11px}
  .tw-model{flex:none;font-size:10px;border:1px solid var(--line);border-radius:var(--r-btn);padding:1px 6px;color:var(--ink)}
  .tw-preview:not([data-material=opal]) :is(.tw-side,.tw-composer){backdrop-filter:none;-webkit-backdrop-filter:none}
  .tw-preview:not([data-material=opal]) .tw-side{background:var(--side);box-shadow:var(--tw-shadow)}
  .tw-preview:not([data-material=opal]) .tw-composer{background:var(--raised);border-color:var(--line);box-shadow:var(--tw-shadow)}
  .tw-preview:not([data-material=opal]) .tw-card{box-shadow:var(--tw-shadow)}
  .tw-preview[data-material=flat] .tw-side{box-shadow:none}.tw-preview[data-material=flat] .tw-composer{background:var(--composer-fill,var(--bg))}
  .tw-preview[data-material=solid] .tw-side{background:var(--raised);border-color:var(--line-soft)}
  .tw-preview[data-material=outlined] :is(.tw-side,.tw-composer,.tw-card){background:var(--bg);border-color:var(--line)}
  .tw-preview[data-material=outlined] .tw-bubble{background:transparent;box-shadow:inset 0 0 0 1px var(--line)}
  .tw-preview[data-borders=none] :is(.tw-side,.tw-composer,.tw-card){border-color:transparent}
  .tw-preview[data-borders=strong] :is(.tw-side,.tw-composer,.tw-card){border-color:var(--ink)}
  .tw-preview[data-shadows=hard] .tw-btn{box-shadow:2px 2px 0 var(--ink)}
  @media(max-width:620px){.tw-steps{padding:4px 16px 10px}}
  @media(max-width:760px){.tw-layout{grid-template-columns:minmax(0,1fr)}.tw-aside{position:static;order:-1}.tw-preview{height:230px}.tw-colors,.tw-fields{grid-template-columns:minmax(0,1fr)}.tw-styles{grid-template-columns:repeat(2,minmax(0,1fr))}.tw-cards{grid-template-columns:repeat(2,minmax(0,1fr))}.tw-settings{grid-template-columns:minmax(0,1fr)}.tw-steps .tw-w{display:none}.tw-steps button{padding:0 4px}}
  @media(max-width:420px){.tw-preview{height:200px}.tw-app{grid-template-columns:30% minmax(0,1fr)}.tw-card .tw-chip{display:none}}
  @media(prefers-reduced-motion:reduce){.tw-steps button{transition:none}}
  @media(forced-colors:active){.tw-card-choice:has(input:checked),.tw-style:has(input:checked) .as-theme-preview{outline:2px solid Highlight}}
  `;
  function css(){if(document.getElementById('theme-wizard-css'))return;const s=make('style');s.id='theme-wizard-css';s.textContent=CSS;document.head.append(s);}
  // The pop-up shell: the Settings pop-up when the kit is there, else the page's dialog.
  function shell(title,cls){
    if(typeof setPop==='function')return setPop(title,{part:'theme-wizard',cls:'tw-pop'+(cls?' '+cls:'')});
    const s=sheet(title,'set-pop tw-pop'+(cls?' '+cls:''));s.wrap.querySelector('.sheet').dataset.part='theme-wizard';return s;
  }
  function say(text){const node=document.querySelector('#announce');if(node)node.textContent=text;}
  // ---------------------------------------------------------------- preview
  // Draws the draft into the preview: every variable it uses is set on the preview itself.
  function paintPreview(view,draft,scheme){
    const A=window.HaskapAppearance;
    const full={light:A.paletteOf(draft.colors,'light'),dark:A.paletteOf(draft.colors,'dark')};
    const look={colors:full,style:draft.style,text:draft.text,material:draft.material};
    const corners={...ROUNDED,...(A.corners()[draft.style.corners]||{})};
    if(draft.style.corners==='rounded'&&draft.material.radius){const r=draft.material.radius;corners.card=corners.box=corners.composer=corners.side=corners.sheet=r+'px';corners.ctl=corners.btn=Math.max(6,r-4)+'px';}
    if(draft.style.corners!=='rounded'&&!corners.btn)corners.btn=corners.ctl;
    const fonts=Object.fromEntries(A.fonts().map(f=>[f.id,f]));
    const body=fonts[draft.text.bodyFont||'geist']||fonts.geist,display=fonts[draft.text.displayFont||'serif']||fonts.serif;
    const shadow={none:'none',soft:'var(--shadow-sm)',deep:'var(--shadow-md)',hard:'3px 3px 0 var(--ink)'}[draft.style.shadows];
    const gap={compact:'7px',comfortable:'10px',spacious:'14px'}[draft.text.density||'comfortable'];
    let decl=A.schemeCSS(look,scheme)+Object.entries(corners).map(([k,v])=>'--r-'+k+':'+v+';').join('');
    decl+='--tw-body:'+body.family+';--tw-body-style:'+body.style+';--tw-display:'+display.family+';--tw-display-style:'+display.style+';--tw-display-weight:'+(draft.text.displayWeight||400)+';--tw-size:'+(draft.text.fontSize||14)+'px;--tw-shadow:'+shadow+';--tw-gap:'+gap+';';
    view.root.style.cssText=decl;
    for(const key of ['material','corners','borders','shadows'])view.root.setAttribute('data-'+key,draft.style[key]);
  }
  // Returns: the theme colours a background draws with in draft's palette for scheme.
  function paletteFor(draft,scheme){const p=window.HaskapAppearance.paletteOf(draft.colors,scheme);return {bg:p.background,ink:p.ink,accent:p.accent,panel:p.panel};}
  // Draws background b behind the preview view (page/ambient_background.js preview). opts: theme()
  // (the colours), still, onReady(result, preview), onSample() when code reports its brightness.
  // Returns: {stop(), setValues(v), setSource(src), sample(), view} or null with no background.
  function previewBackground(view,b,opts={}){
    const B=window.HaskapBackdrop;
    if(!B?.preview||!b||b.effect==='off')return null;
    const fx=B.preview(view.fx,b,{theme:opts.theme,still:opts.still,scale:1,onReady:r=>{opts.onReady?.(r,fx);},onSample:()=>opts.onSample?.()});
    return fx;
  }
  // A small Haskap as it is today: the sidebar (New conversation, the pages, projects with their
  // conversations and state marks, the bell, Help and Settings), a conversation (your message, Haskap's
  // in its bubble with its name, a finished run) and the message box with its model and voice.
  function buildPreview(){
    const root=make('div','tw-preview');root.setAttribute('aria-hidden','true');root.dataset.part='theme-preview';
    const fx=make('div','tw-fx'),calm=make('div','haskap-calm');fx.dataset.part='theme-preview-background';calm.hidden=true;calm.dataset.part='theme-preview-calm';
    const app=make('div','tw-app'),side=make('div','tw-side'),brand=make('div','tw-brand'),logo=make('img');logo.alt='';logo.src='/assets/haskap-oss.svg';brand.append(logo,document.createTextNode('Haskap'));
    const nav=make('div','tw-nav');for(const w of [T('Catalog'),T('Agents & workflows'),T('Library')])nav.append(make('span',null,w));
    side.append(brand,make('span','tw-new','+ '+T('New conversation')),nav,make('span','tw-proj',T('Projects')));
    for(const [w,mark,on] of [[T('Tidy the README'),'tw-mk-open',true],[T('Fix the login bug'),'tw-mk-run',false],[T('Add dark mode'),'tw-mk-done',false]]){
      const c=make('span','tw-conv'+(on?' on':''));c.append(make('i',mark),make('span',null,w));side.append(c);}
    const foot=make('span','tw-foot');for(const k of ['bell','help','gear'])foot.append(make('i','tw-ic tw-ic-'+k));side.append(foot);
    const main=make('div','tw-main'),bubble=make('div','tw-bubble',T('Can you tidy up the README?'));
    const reply=make('div','tw-reply'),av=make('span','tw-av'),avl=make('img');avl.alt='';avl.src='/assets/haskap-oss.svg';av.append(avl);
    const said=make('div','tw-said');said.append(make('span','tw-who','Haskap'),make('span',null,T('Done. I fixed two broken links and the install steps.')));reply.append(av,said);
    const card=make('div','tw-card');card.dataset.part='theme-preview-card';card.append(make('b',null,T('Run finished')),make('span','tw-chip',T('Passed')),make('span','tw-btn',T('Open')));
    const composer=make('div','tw-composer');composer.dataset.part='theme-preview-composer';
    composer.append(make('span','tw-ph',T('A new idea, a small fix, a big what if…')),make('span','tw-model',T('Model')),make('span','tw-send'));
    // A small graph in the theme's graph colours: a step, one that leads two at the same time, one that repeats; and a step
    // at work, finished, waiting for the person and failed.
    const graph=make('div','tw-graph');graph.setAttribute('aria-hidden','true');
    const line=(k,d,x,y,turn=0)=>`<path class="${k}" d="${d}"/>`+(x==null?'':`<path class="${k} tw-head" d="M0 0L-5 -3V3Z" transform="translate(${x},${y}) rotate(${turn})"/>`),box=(k,x,y,w=56,mark)=>`<rect class="${k}" x="${x}" y="${y}" width="${w}" height="24" rx="6"/>`+(mark?`<circle class="${k}" cx="${x+13}" cy="${y+12}" r="4.5"/>`:'');
    graph.innerHTML='<svg viewBox="0 0 302 118"><g class="tw-lines">'+line('step','M60 36H74',77,36)+line('split','M134 36H140Q145 36 145 31V22Q145 17 150 17H152',156,17)+line('split','M145 36V50Q145 55 150 55H152',156,55)
      +line('split','M212 17H218Q223 17 223 22V50Q223 55 218 55H212')+line('step','M223 36H237',241,36)+line('loop','M284 48V58Q284 63 279 63H261Q256 63 256 58V54',256,50,-90)+'</g><g class="tw-steps">'
      +box('step',4,24)+box('team',78,24)+box('split',156,5)+box('split',156,43)+box('loop',242,24)+box('working',4,86,68,true)+box('done',80,86,68,true)+box('waiting',156,86,68,true)+box('failed',232,86,66,true)+'</g></svg>';
    main.append(bubble,reply,card,graph,composer);app.append(side,main);root.append(fx,calm,app);
    return {root,fx,calm};
  }
  // ---------------------------------------------------------------- controls
  function radioCards(name,legend,options,value,onPick,about){
    const fs=make('fieldset','tw-group');fs.append(make('legend',null,legend));const grid=make('div','tw-cards');
    for(const [key,label] of Object.entries(options)){const card=make('label','tw-card-choice'),input=make('input','tw-sr');input.type='radio';input.name=name;input.value=key;input.checked=String(value)===String(key);input.id=name+'-'+key;
      input.onchange=()=>{if(input.checked)onPick(key);};card.append(input,make('b',null,label));if(about?.[key])card.append(make('span',null,about[key]));grid.append(card);}
    fs.append(grid);return fs;
  }
  function slider(label,min,max,step,value,suffix,onInput,id){
    const wrap=make('label','tw-field'),head=make('span',null,label),out=make('output',null,value===undefined?T('Default'):value+suffix),input=make('input');head.append(out);
    input.type='range';input.min=min;input.max=max;input.step=step;input.value=value===undefined?(min+max)/2:value;input.setAttribute('aria-label',label);if(id)input.id=id;
    input.oninput=()=>{const n=Number(input.value);out.textContent=n+suffix;input.setAttribute('aria-valuetext',n+suffix);onInput(n);};wrap.append(head,input);return wrap;
  }
  function choose(label,options,value,onPick,id){
    const wrap=make('label','tw-field'),select=make('select');wrap.append(make('span',null,label));select.setAttribute('aria-label',label);if(id)select.id=id;
    for(const [key,text] of options){const o=make('option',null,text);o.value=key;select.append(o);}select.value=String(value);select.onchange=()=>onPick(select.value);wrap.append(select);return wrap;
  }
  // The readability checks of one palette: [what, foreground, background].
  const graphChecks=(p,A)=>GRAPH_FIELDS.map(([key,label])=>[label,p[key],A.contrast(p[key],p.background)<A.contrast(p[key],p.panel)?p.background:p.panel]);
  function checks(p,A){return [[T('Text on the background'),p.ink,p.background],[T('Text on panels'),p.ink,p.panel],[T('Secondary text on the background'),p.dim,p.background],[T('Button text on the accent'),A.onAccent(p.accent),p.accent],[T('Links on the background'),p.accent,p.background]];}
  // ---------------------------------------------------------------- the pop-up
  // Opens the pop-up. opts.edit: one of the person's themes to change (saved under the same id);
  // opts.from: a theme to start from (a built-in one is copied, never changed); opts.fromCurrent:
  // start from the look in use; opts.only: 'background' for the background page alone; opts.made:
  // a theme made in Describe a theme, to adjust (opened on Colors, its background chosen).
  // Returns: {close, step(i), draft(), node, ...} for tests and callers, or null without the
  //   appearance module.
  function open(opts={}){
    const A=window.HaskapAppearance,B=window.HaskapBackdrop;if(!A)return null;css();
    const only=opts.only==='background';
    // (Opened at one page, opts.at: it can be saved from there, a copy of a built-in theme under a name of its own.)
    const at=!only&&opts.at||'';
    const editing=!only&&opts.edit&&A.resolve(opts.edit)&&!A.resolve(opts.edit).builtin?opts.edit:'';
    const startId=editing||(opts.from&&A.resolve(opts.from)?opts.from:'')||(!opts.fromCurrent&&A.resolve(A.current())?A.current():'');
    const base=only||opts.fromCurrent||!startId?A.currentLook():A.resolve(startId);
    let draft={name:editing?base.name:at?T('{name} copy',{name:base.label||base.name||A.label(A.current())}).slice(0,40):'',colors:clone(base.colors),style:clone(base.style),text:clone(base.text),material:clone(base.material||{}),background:pickBg(clone(base.background||{effect:'off'}))};
    // Readability and drawing settings are the person's own, kept with the page's background.
    const now=B?.get?B.get():{};
    let reading={match:now.match!==false,calm:now.calm===true,scale:now.scale??.5,fps:now.fps??30};
    if(only&&B?.get)draft.background=pickBg(now);
    // Describe a theme: what was asked, and what Haskap made of it (made: {model, fixed}).
    let described=opts.made?String(opts.made.described||''):'',made=null;
    let picked=startId||'',scheme=A.mode(),step=Math.max(0,STEPS.findIndex(([id])=>id===(only?'background':opts.at))),sameColors=JSON.stringify(A.paletteOf(draft.colors,'light'))===JSON.stringify(A.paletteOf(draft.colors,'dark')),closed=false;
    if(opts.made&&!only){const t=opts.made.theme;draft={name:t.name||'',colors:clone(t.colors),style:{...draft.style,...t.style},text:clone(t.text||{}),material:{},background:pickBg(clone(t.background||{effect:'off'}))};
      sameColors=false;picked='';made={fixed:opts.made.fixed||[]};step=1;}
    const visited=new Set([step]);
    const pop=shell(only?T('Background'):editing?T('Edit {name}',{name:base.name}):T('Create a theme'),only?'tw-single':'');
    const sheetNode=pop.wrap.querySelector('.sheet');
    const live=make('p','tw-sr');live.setAttribute('role','status');live.setAttribute('aria-live','polite');
    const stepper=make('ol','tw-steps');stepper.setAttribute('aria-label',T('Steps'));stepper.dataset.part='theme-steps';
    const stepButtons=STEPS.map(([id,short,title],i)=>{const li=make('li'),b=make('button');b.type='button';b.id='tw-step-'+id;b.dataset.step=id;
      b.setAttribute('aria-label',T('Step {n} of {count}: {title}',{n:i+1,count:STEPS.length,title}));const n=make('span','tw-n',String(i+1));n.setAttribute('aria-hidden','true');const w=make('span','tw-w',short);w.setAttribute('aria-hidden','true');b.append(n,w);
      b.onclick=()=>go(i);li.append(b);stepper.append(li);return b;});
    const layout=make('div','tw-layout'),controls=make('section','tw-controls');controls.dataset.part='theme-step';
    const aside=make('div','tw-aside'),asideHead=make('div','tw-aside-head'),seg=make('div','tw-seg');seg.setAttribute('role','group');seg.setAttribute('aria-label',T('Preview in'));
    const segButtons={};for(const [key,label] of [['light',T('Light')],['dark',T('Dark')]]){const b=make('button',null,label);b.type='button';b.id='tw-preview-'+key;b.setAttribute('aria-pressed',String(scheme===key));b.onclick=()=>{scheme=key;paintSeg();render(true);};segButtons[key]=b;seg.append(b);}
    asideHead.append(make('span',null,T('Preview')),seg);
    const view=buildPreview();const previewNote=make('p','tw-note');
    aside.append(asideHead,view.root,previewNote);layout.append(controls,aside);
    if(!only)sheetNode.insertBefore(stepper,pop.body);pop.body.append(live,layout);
    const cancel=make('button',null,T('Cancel'));cancel.type='button';cancel.id='tw-cancel';cancel.onclick=()=>close();
    const gapNode=make('span','tw-foot-gap');
    const back=make('button',null,T('Back'));back.type='button';back.id='tw-back';back.onclick=()=>go(step-1);
    const next=make('button','primary',T('Next'));next.type='button';next.id='tw-next';next.onclick=()=>go(step+1);
    const saveNew=make('button',null,T('Save as a new theme'));saveNew.type='button';saveNew.id='tw-save-new';saveNew.onclick=()=>save(true);
    const saveButton=make('button','primary',only?T('Use this background'):editing?T('Save changes'):T('Save theme'));saveButton.type='button';saveButton.id='tw-save';saveButton.onclick=()=>only?useBackground():save(false);
    pop.foot.append(cancel,gapNode,back,next,saveNew,saveButton);
    // Closing, saved or not: the preview's background is stopped.
    function finish(){if(closed)return;closed=true;observer?.disconnect();clearInterval(toneLoop);clearTimeout(toneTimer);fx?.stop();fx=null;}
    function close(){finish();pop.close();}
    const observer=typeof MutationObserver==='function'?new MutationObserver(()=>{if(!pop.wrap.isConnected)finish();}):null;
    observer?.observe(document.body,{childList:true});
    function paintSeg(){for(const k in segButtons)segButtons[k].setAttribute('aria-pressed',String(scheme===k));}
    // The preview's background: drawn again when what it shows changes, its settings changed in
    // place. It moves on the background page (unless kept still or reduced motion is asked for);
    // on the other pages it is a still frame.
    let fx=null,fxKey='',heavyMs=0,fxError='';
    const palette=()=>paletteFor(draft,scheme);
    function syncBackground(){
      const b=draft.background,liveHere=STEPS[step][0]==='background';
      const key=[b.effect,b.item,b.image,b.blur,b.dim,b.paused,liveHere,b.effect==='code'?codeVersion:''].join('|');
      if(key!==fxKey){fx?.stop();fxKey=key;heavyMs=0;fxError='';
        fx=previewBackground(view,b,{theme:palette,still:!liveHere||b.paused,onSample:()=>paintTonesPreview(),onReady:(r,own)=>{if(closed||own!==fx)return;fxError=r.ok?'':r.error;
          if(r.ok&&own.view){const c=own.view;const cv=view.fx.querySelector('canvas');const area=Math.max(1,(cv?.width||1)*(cv?.height||1));
            const page=(window.innerWidth||1280)*(window.innerHeight||800)*Math.pow(Math.min(window.devicePixelRatio||1,2)*reading.scale,2);
            heavyMs=Math.round(c.measure(6)*page/area*10)/10;if(!liveHere||b.paused)c.still();}
          paintHeavy();paintTonesPreview();}});}
      else{fx?.setValues(b.values||{});if(fx?.view&&!fx.view.running())fx.view.draw();}
      paintTonesPreview();
    }
    // Readability in the preview, as on the page: each part takes the theme's light or dark look
    // as a whole, whichever reads better over the background behind it (a sealed frame's code by
    // what its helper reports, the dark look when it cannot tell); the calm sits behind the
    // messages. Looked at again every two seconds while the background moves.
    let toneTimer=0,lastRead={contrast:Infinity,plain:Infinity};
    const toneLoop=setInterval(()=>{if(!closed&&STEPS[step][0]==='background'&&draft.background.effect!=='off')paintTonesPreview();},2000);
    function paintTonesPreview(){clearTimeout(toneTimer);toneTimer=setTimeout(()=>{if(closed||!B?.applyTones)return;
      const b=draft.background,off=b.effect==='off',r=view.root.getBoundingClientRect();
      const rel=n=>{const q=n.getBoundingClientRect();return {left:q.left-r.left,top:q.top-r.top,right:q.right-r.left,bottom:q.bottom-r.top};};
      const full={light:A.paletteOf(draft.colors,'light'),dark:A.paletteOf(draft.colors,'dark')},look={colors:full,style:draft.style};
      const areas=['.tw-side','.tw-main','.tw-composer'].map(q=>view.root.querySelector(q)).filter(Boolean).map(node=>({node,rect:rel(node)}));
      lastRead=B.applyTones(areas,{samples:off?null:(fx?.sample?.()||null),w:r.width||1,h:r.height||1,base:palette().bg,inks:{light:full.light.ink,dark:full.dark.ink},scheme,
        fallback:b.effect==='code'?'dark':'',match:reading.match&&!off,paint:(node,tone)=>{node.style.cssText=tone?A.schemeCSS(look,tone):'';}});
      const main=view.root.querySelector('.tw-main'),comp=view.root.querySelector('.tw-composer');
      if(reading.calm&&!off&&main){const m=rel(main),c=comp?rel(comp):null;B.placeCalm(view.calm,{left:m.left,right:m.right,top:m.top,bottom:c?c.top:m.bottom});}else view.calm.hidden=true;
      paintReadWarn();},60);}
    // The plain warning under Match text to the background, when it is off and text is hard to
    // read over the background (a warning, never a limit).
    function paintReadWarn(){const slot=controls.querySelector('#tw-read-warn');if(!slot)return;slot.replaceChildren();
      const low=lastRead.plain;if(reading.match||draft.background.effect==='off'||!Number.isFinite(low)||low>=4.5)return;
      slot.append(make('b',null,'!'),make('span',null,T('Text is hard to read over parts of this background (about {ratio} to 1; 4.5 to 1 is the aim). Match text to the background fixes this.',{ratio:low.toFixed(1)})));}
    // The warning that a background is heavy on this computer (never a refusal).
    function paintHeavy(){const slot=controls.querySelector('#tw-heavy');if(!slot)return;slot.replaceChildren();
      if(fxError){slot.append(make('b',null,'!'),make('span',null,T('It does not draw here: {error}',{error:fxError})));return;}
      if(heavyMs>14)slot.append(make('b',null,'!'),make('span',null,T('This background is heavy on this computer; on battery it may drain faster. A lower drawing resolution or frame rate makes it lighter.')));}
    let codeVersion=0;
    function render(previewOnly){
      paintPreview(view,draft,scheme);syncBackground();view.root.classList.toggle('tw-on-graph',STEPS[step][0]==='graph');
      const moving=STEPS[step][0]==='background'&&draft.background.effect!=='off'&&draft.background.effect!=='image'&&!draft.background.paused;
      previewNote.textContent=(moving?T('The preview moves as your background will.')+' ':draft.background.effect!=='off'&&draft.background.effect!=='image'?T('Animations show as a still frame here.')+' ':'')+(only?'':T('Nothing changes until you save.'));
      if(previewOnly)return;
      controls.replaceChildren();
      const [id,,title]=STEPS[step];
      const h=make('h4',null,only?T('Choose a background'):title);h.tabIndex=-1;h.id='tw-heading-'+(++seq);controls.setAttribute('aria-labelledby',h.id);controls.dataset.step=id;controls.append(h);
      if(made&&id!=='style')controls.append(madeBar());
      ({style:stepStyle,colors:stepColors,graph:stepGraph,shape:stepShape,type:stepType,background:stepBackground,name:stepName})[id]();
      stepButtons.forEach((b,i)=>{if(i===step)b.setAttribute('aria-current','step');else b.removeAttribute('aria-current');b.classList.toggle('tw-done',visited.has(i)&&i!==step);});
      back.hidden=only||step===0;next.hidden=only||step===STEPS.length-1;saveButton.hidden=!only&&step!==STEPS.length-1&&id!==at;saveNew.hidden=only||!editing||step!==STEPS.length-1;next.classList.toggle('primary',!at||id!==at);
      paintHeavy();syncBackground();
    }
    function go(i){if(i<0||i>=STEPS.length||closed)return;step=i;visited.add(i);render();live.textContent=T('Step {n} of {count}: {title}',{n:i+1,count:STEPS.length,title:STEPS[i][2]});controls.querySelector('h4')?.focus();}
    // A theme made in Describe a theme (openDescribe) opened here to adjust: where it came from.
    function madeBar(){
      const bar=make('div','tw-made');bar.dataset.part='theme-made';
      bar.append(make('span',null,T('Made by Haskap from “{words}”.',{words:described.slice(0,80)+(described.length>80?'…':'')})));
      return bar;
    }
    // 1. Start from a style: every theme as a tile, one chosen.
    function stepStyle(){
      controls.append(make('p','tw-lead',T('Pick the theme closest to what you want. You can change everything on the next pages.')));
      const grid=make('div','tw-styles');grid.setAttribute('role','radiogroup');grid.setAttribute('aria-label',T('Styles'));
      const about=make('p','tw-about');about.setAttribute('aria-live','polite');
      for(const t of A.themes()){const record=A.resolve(t.id);const label=make('label','tw-style'),input=make('input','tw-sr');input.type='radio';input.name='tw-style-'+seq;input.value=t.id;input.id='tw-style-'+t.id;input.checked=picked===t.id;
        input.setAttribute('aria-label',record.label);input.onchange=()=>{if(!input.checked)return;picked=t.id;const r=A.resolve(t.id);Object.assign(draft,{colors:clone(r.colors),style:clone(r.style),text:clone(r.text),material:clone(r.material||{}),background:clone(r.background||{effect:'off'})});
          sameColors=JSON.stringify(A.paletteOf(draft.colors,'light'))===JSON.stringify(A.paletteOf(draft.colors,'dark'));about.textContent=r.label+': '+(t.about||'');render(true);};
        label.append(input,A.preview(record,scheme),make('span','as-theme-name',record.label));grid.append(label);}
      const chosen=picked&&A.themes().find(t=>t.id===picked);about.textContent=chosen?A.resolve(picked).label+': '+chosen.about:T('Starting from the look you have now.');
      controls.append(grid,about);
    }
    // Which of light and dark the colours below are for, on both pages of colours.
    function schemeHead(){
      const head=make('div','tw-aside-head'),pick=make('div','tw-seg');pick.setAttribute('role','group');pick.setAttribute('aria-label',T('Colors for'));
      for(const [key,label] of [['light',T('Light mode')],['dark',T('Dark mode')]]){const b=make('button',null,label);b.type='button';b.id='tw-colors-'+key;b.setAttribute('aria-pressed',String(scheme===key));b.disabled=sameColors&&key==='dark';b.onclick=()=>{scheme=key;paintSeg();render();};pick.append(b);}
      const same=make('label','tw-check'),box=make('input');box.type='checkbox';box.id='tw-same-colors';box.checked=sameColors;same.append(box,document.createTextNode(T('Use the same colors in light and dark')));
      box.onchange=()=>{sameColors=box.checked;if(sameColors){const p=A.paletteOf(draft.colors,scheme,true);draft.colors={light:clone(p),dark:clone(p)};scheme=scheme==='dark'&&sameColors?'light':scheme;paintSeg();}render();};
      head.append(pick,same);return head;
    }
    // The fields of the colours `fields` ([key, label, hint]) of the draft, which say so (changed) as one is changed.
    function colorGrid(fields,changed){
      const grid=make('div','tw-colors'),p=A.paletteOf(draft.colors,sameColors?'light':scheme);
      for(const [key,label,hint] of fields){const wrap=make('label','tw-color'),title=make('span',null,label);if(hint)title.append(make('small',null,' · '+hint));
        const pair=make('div','tw-pair'),color=make('input'),text=make('input'),err=make('span','tw-err');color.type='color';text.type='text';text.maxLength=7;text.spellcheck=false;color.value=p[key];text.value=p[key];
        color.setAttribute('aria-label',T('{name} color',{name:label}));text.setAttribute('aria-label',T('{name} color, as a hex code',{name:label}));text.id='tw-color-'+key;err.setAttribute('aria-live','polite');
        const set=value=>{const v=value.toUpperCase();for(const s of sameColors?['light','dark']:[scheme])draft.colors[s]={...A.paletteOf(draft.colors,s,true),[key]:v};color.value=v;text.value=v;err.textContent='';text.removeAttribute('aria-invalid');changed();render(true);};
        color.oninput=()=>set(color.value);text.oninput=()=>{if(/^#[0-9a-f]{6}$/i.test(text.value))set(text.value);else{text.setAttribute('aria-invalid','true');err.textContent=T('Use # and six digits or letters A to F, for example #315F74.');}};
        pair.append(color,text);wrap.append(title,pair,err);grid.append(wrap);}
      return grid;
    }
    // What is hard to read among the pairs `pairs(palette, A)` gives, said under the fields. Returns: {node, paint}.
    function colorReport(pairs){
      const node=make('ul','tw-checks');node.setAttribute('aria-live','polite');node.dataset.part='theme-contrast';
      const paint=()=>{node.replaceChildren();let bad=0;
        for(const s of sameColors?['light']:['light','dark'])for(const [what,fg,bg] of pairs(A.paletteOf(draft.colors,s),A)){const ratio=A.contrast(fg,bg),ok=ratio>=4.5;if(ok)continue;bad++;
          const li=make('li');const said=T('{what} is hard to read ({ratio} to 1). Aim for 4.5 to 1 or more.',{what,ratio:ratio.toFixed(1)});
          li.append(make('span','tw-warn','⚠'),document.createTextNode(sameColors?said:s==='light'?T('Light: {text}',{text:said}):T('Dark: {text}',{text:said})));node.append(li);}
        if(!bad){const li=make('li');li.append(make('span','tw-ok','✓'),document.createTextNode(T('Every text color is easy to read on its background.')));node.append(li);}};
      paint();return {node,paint};
    }
    // 2. Colors, for light and dark, with readability checks.
    function stepColors(){
      controls.append(make('p','tw-lead',T('Haskap follows your light or dark setting. Give each its own colors, or use one set for both.')),schemeHead());
      const report=colorReport(checks);
      controls.append(colorGrid(COLOR_FIELDS,report.paint),make('p','tw-check-note',T('Readability')),report.node);
    }
    // 3. The colours of graphs: what a step is part of, and how it is going. Haskap's pick for the theme until one is changed.
    function stepGraph(){
      controls.append(make('p','tw-lead',T('What each color means in a graph. A step’s box and the lines to it have the same one.')),schemeHead());
      const report=colorReport(graphChecks),pickThem=make('button','link small',T('Pick these for me'));pickThem.type='button';pickThem.id='tw-graph-pick';
      pickThem.onclick=()=>{for(const s of sameColors?['light','dark']:[scheme])for(const [key] of GRAPH_FIELDS)delete (draft.colors[s]||{})[key];render();setTimeout(()=>controls.querySelector('#tw-graph-pick')?.focus(),0);};
      const head=make('div','tw-graph-head');head.append(make('p','tw-check-note',T('How steps run')),pickThem);
      controls.append(head,colorGrid(PART_FIELDS,report.paint),make('p','tw-check-note',T('How a step is going')),colorGrid(GOING_FIELDS,report.paint),make('p','tw-check-note',T('Readability')),report.node);
    }
    // 4. Shape: corners, material, borders, shadows and density.
    function stepShape(){
      const C=A.choices();
      controls.append(make('p','tw-lead',T('How surfaces look: their corners, what they are made of, their outlines and shadows, and how tightly things sit.')));
      controls.append(radioCards('tw-corners',T('Corners'),C.corners,draft.style.corners,v=>{draft.style.corners=v;render();},ABOUT.corners));
      if(draft.style.corners==='rounded')controls.append(slider(T('Corner size'),8,28,1,draft.material.radius,' px',n=>{draft.material.radius=n;render(true);},'tw-radius'));
      controls.append(radioCards('tw-material',T('Material'),C.material,draft.style.material,v=>{draft.style.material=v;render();},ABOUT.material));
      if(draft.style.material==='flat')controls.append(radioCards('tw-composer',T('Composer'),C.composer,draft.style.composer||'page',v=>{draft.style.composer=v;render(true);},ABOUT.composer));
      if(draft.style.material==='opal'){const g=make('div','tw-fields');g.append(slider(T('Glass see-through'),20,95,1,draft.material.opacity,'%',n=>{draft.material.opacity=n;render(true);},'tw-opacity'),slider(T('Glass blur'),0,32,1,draft.material.blur,' px',n=>{draft.material.blur=n;render(true);},'tw-blur'));controls.append(g);}
      controls.append(radioCards('tw-borders',T('Borders'),C.borders,draft.style.borders,v=>{draft.style.borders=v;render(true);},ABOUT.borders));
      controls.append(radioCards('tw-shadows',T('Shadows'),C.shadows,draft.style.shadows,v=>{draft.style.shadows=v;render(true);},ABOUT.shadows));
      controls.append(radioCards('tw-density',T('Spacing'),C.density,draft.text.density||'comfortable',v=>{draft.text.density=v;render(true);},ABOUT.density));
    }
    // 5. Type: fonts, heading weight and sizes.
    function stepType(){
      const C=A.choices(),fonts=A.fonts().map(f=>[f.id,f.label]);
      controls.append(make('p','tw-lead',T('Every font here is bundled with Haskap, so nothing is fetched from the internet.')));
      const g=make('div','tw-fields');
      g.append(choose(T('Text font'),fonts,draft.text.bodyFont||'geist',v=>{draft.text.bodyFont=v;render(true);},'tw-body-font'),
        choose(T('Heading font'),fonts,draft.text.displayFont||'serif',v=>{draft.text.displayFont=v;render(true);},'tw-display-font'),
        choose(T('Heading weight'),Object.entries(C.displayWeight),draft.text.displayWeight||400,v=>{draft.text.displayWeight=Number(v);render(true);},'tw-display-weight'),
        slider(T('Text size'),13,20,1,draft.text.fontSize,' px',n=>{draft.text.fontSize=n;render(true);},'tw-font-size'),
        slider(T('Line spacing'),1.4,1.9,.05,draft.text.lineHeight,'',n=>{draft.text.lineHeight=n;render(true);},'tw-line-height'),
        slider(T('Welcome heading size'),40,80,1,draft.text.displaySize,' px',n=>{draft.text.displaySize=n;render(true);},'tw-display-size'));
      controls.append(g);
    }
    // 6. Background: None, a ready-made animation, one of the person's own files, or one of Yours;
    // its settings; and Readability.
    // What is chosen on the page: an effect ('off', a ready-made id), a kind of file waiting for
    // one ('image', 'video', 'code'), or 'yours:<id>'.
    let bgPick=pickOf(draft.background),mine=[],mineLoaded=false;
    function pickOf(b){if(!b||b.effect==='off')return 'off';if(readyOf(b.effect))return b.effect;if(b.item)return 'yours:'+b.item;return b.effect;}
    async function loadMine(){mine=await B?.yours?.list?.().catch(()=>[])||[];mineLoaded=true;}
    loadMine().then(()=>{if(!closed&&STEPS[step][0]==='background')render();});
    const recOf=id=>mine.find(r=>r.id===id);
    // Chooses record rec of Yours as the draft's background.
    function useRecord(rec,keepValues){
      const b=draft.background;draft.background={effect:KIND_EFFECT[rec.kind],paused:!!b.paused,item:rec.id,image:rec.media||'',name:rec.name,values:keepValues?clone(b.values||{}):clone(rec.values||{}),dim:b.dim??30,blur:b.blur??0};
      bgPick='yours:'+rec.id;
    }
    function stepBackground(){
      const b=draft.background;
      controls.append(make('p','tw-lead',T('None is the default. Animations stop while the tab is hidden and stay still when your system asks for reduced motion. They never react to the mouse. Big or heavy ones get a warning; nothing is refused.')));
      // The ready-made animations.
      const card=(value,name,line,group)=>{const l=make('label','tw-card-choice'),i=make('input','tw-sr');i.type='radio';i.name='tw-effect';i.value=value;i.id='tw-effect-'+value;i.checked=bgPick===value;
        i.onchange=()=>{if(!i.checked)return;choosePick(value);};l.append(i,make('b',null,name));if(line)l.append(make('span',null,line));group.append(l);return l;};
      const fs1=make('fieldset','tw-group');fs1.append(make('legend',null,T('Animations')));const g1=make('div','tw-cards');g1.setAttribute('role','radiogroup');
      card('off',T('None'),T('A plain background. The default.'),g1);for(const r of B?.ready?.()||[])card(r.id,r.name,r.about,g1);
      fs1.append(g1);
      // From your files.
      const fs2=make('fieldset','tw-group');fs2.append(make('legend',null,T('From your files')));const g2=make('div','tw-cards');
      const own=bgPick.startsWith('yours:')?recOf(bgPick.slice(6)):null,fileNow=own?own.kind==='shader'?'':own.kind:bgPick;
      for(const [k,name,line] of FILE_CHOICES){const c=card(k,name,line,g2);c.querySelector('input').checked=fileNow===k&&!(own&&own.kind==='shader');}
      fs2.append(g2);
      controls.append(fs1,fs2);
      const opts=make('div','tw-group');opts.dataset.part='background-options';
      const ready=readyOf(b.effect),rec=b.item?recOf(b.item):null;
      if(ready||b.effect==='shader')shaderOptions(opts,b,ready,rec);
      if(bgPick==='image'||b.effect==='image')fileOptions(opts,b,'image',rec);
      if(bgPick==='video'||b.effect==='video')fileOptions(opts,b,'video',rec);
      if(bgPick==='code'||b.effect==='code')codeOptions(opts,b,rec);
      if(b.effect!=='off'){const pause=make('label','tw-check'),box=make('input');box.type='checkbox';box.id='tw-paused';box.checked=!!b.paused;box.onchange=()=>{b.paused=box.checked;render(true);};
        pause.append(box,document.createTextNode(T('Keep it still (no motion)')));if(b.effect!=='image')opts.append(pause);}
      if(opts.children.length)controls.append(opts);
      controls.append(yoursList(),readability());
    }
    function choosePick(value){
      const b=draft.background;bgPick=value;
      if(value==='off'||readyOf(value)){draft.background={effect:value,paused:!!b.paused,values:readyOf(b.effect)&&b.effect===value?b.values:{},dim:b.dim??30,blur:b.blur??0};}
      else{const own=b.item&&recOf(b.item);if(!(own&&KIND_EFFECT[own.kind]===value&&own.kind!=='shader'))draft.background={effect:'off',paused:!!b.paused,values:{},dim:b.dim??30,blur:b.blur??0};
        if(value==='image'&&b.effect==='image'&&b.image&&!b.item)draft.background={...b};}
      render();
    }
    // A shader's settings (from its tagged lines), how it is drawn (Drawing resolution and Frame
    // rate), Duplicate and edit, and the code editor when one of Yours is open to edit.
    function shaderOptions(box,b,ready,rec){
      const src=ready?ready.source:rec?.source||'';
      const ps=B.params(src),pal=palette();
      const head=make('div','tw-dbg-head');head.append(make('b',null,T('Background: {name}',{name:effectName(b)})),make('small',null,ps.length?T('Move these to change it'):T('This one has no settings of its own')));box.append(head);
      if(ps.length){const g=make('div','tw-settings');g.dataset.part='background-settings';b.values=b.values||{};g.append(...settingFields(ps,b.values,pal,()=>{fx?.setValues(b.values);paintTonesPreview();},'tw-set-'));box.append(g);}
      box.append(drawingFields());
      const warn=make('p','tw-warn');warn.id='tw-heavy';warn.setAttribute('role','status');box.append(warn);
      const acts=make('div','tw-actions'),dup=make('button',null,T('Duplicate and edit'));dup.type='button';dup.id='tw-duplicate-edit';
      dup.onclick=()=>duplicateAndEdit(ready?{name:ready.name+' copy',kind:'shader',origin:'you',source:ready.source,values:b.values}:rec);acts.append(dup);box.append(acts);
      if(rec&&rec.kind==='shader'&&codeOpen===rec.id)box.append(shaderEditor(rec));
    }
    // Drawing resolution and Frame rate: plain sliders, lighter on the graphics card when lower.
    function drawingFields(){
      const g=make('div','tw-fields');g.dataset.part='background-drawing';
      const rates=[15,30,60],at=Math.max(0,rates.indexOf(reading.fps));
      const rate=make('label','tw-field'),head=make('span',null,T('Frame rate')),out=make('output',null,T('{n} a second',{n:rates[at]})),input=make('input');head.append(out);
      input.type='range';input.min=0;input.max=2;input.step=1;input.value=at;input.id='tw-fps';input.setAttribute('aria-label',T('Frame rate'));input.setAttribute('aria-valuetext',T('{n} a second',{n:rates[at]}));
      input.oninput=()=>{const n=rates[Number(input.value)]||30;reading.fps=n;out.textContent=T('{n} a second',{n});input.setAttribute('aria-valuetext',T('{n} a second',{n}));};rate.append(head,input);
      g.append(slider(T('Drawing resolution'),25,100,5,Math.round(reading.scale*100),'%',n=>{reading.scale=n/100;},'tw-scale'),rate);
      const wrap=make('div','tw-group');wrap.append(g,make('p','tw-note',T('A lower drawing resolution or frame rate is lighter on the graphics card and battery.')));return wrap;
    }
    // The code editor of a shader in Yours: its code, the preview recompiled as it is written (a
    // compile error said in plain words, Save held), Save changes and Close.
    function shaderEditor(rec){
      const d=make('div','tw-more');d.id='tw-code-editor';d.dataset.part='background-code-editor';
      d.append(make('b',null,T('Code of {name}',{name:rec.name})));
      const area=make('textarea','tw-code');area.id='tw-shader-code';area.spellcheck=false;area.value=rec.source||'';area.setAttribute('aria-label',T('Code of {name}',{name:rec.name}));area.rows=12;
      const said=make('p','tw-code-said');said.id='tw-shader-said';said.setAttribute('role','status');said.textContent=T('Changes show in the preview as they are typed.');
      const keep=make('button','primary small',T('Save changes'));keep.type='button';keep.id='tw-shader-save';let ok=true,timer=0;
      const done=make('button','small',T('Close the editor'));done.type='button';done.id='tw-shader-close';done.onclick=()=>{codeOpen='';render();controls.querySelector('#tw-duplicate-edit')?.focus();};
      area.oninput=()=>{clearTimeout(timer);timer=setTimeout(async()=>{if(closed||!fx)return;const r=await fx.setSource(area.value);ok=r.ok;keep.disabled=!ok;
        said.className='tw-code-said '+(r.ok?'ok':'bad');said.textContent=r.ok?T('It compiles and runs.'):T('It did not compile. {error}',{error:r.error});},350);};
      keep.onclick=async()=>{if(!ok)return;const up=await B.yours.update(rec.id,{source:area.value});
        if(!up){said.className='tw-code-said bad';said.textContent=T('This browser is not keeping files for Haskap (its storage is blocked or full), so the change could not be kept.');return;}
        mine=mine.map(x=>x.id===up.id?up:x);said.className='tw-code-said ok';said.textContent=T('Saved.');say(T('Saved.'));};
      const acts=make('div','tw-actions');acts.append(keep,done);
      d.append(area,said,acts,make('p','tw-note',T('A shader gets u_res, u_time and the theme colours u_bg, u_ink, u_accent and u_panel, and snoise(vec3) for noise. Lines such as // @range u_speed "Speed" 0.1 2.0 1.0 or // @color u_glow "Glow" #FFAA00 become its sliders and colour pickers.')));
      return d;
    }
    // The one of Yours open in the code editor (its id), or ''.
    let codeOpen='';
    // Edit code in Yours: chooses rec and opens its code.
    function editCode(rec){useRecord(rec);codeOpen=rec.id;render();say(T('The code of {name} is open to edit.',{name:rec.name}));(controls.querySelector('#tw-shader-code')||controls.querySelector('#tw-code-text'))?.focus();}
    async function duplicateAndEdit(spec){
      if(!spec)return;let added;
      if(spec.id)added=await B.yours.duplicate(spec.id);else added=await B.yours.add(spec);
      if(!added){say(T('This browser is not keeping files for Haskap, so the copy could not be kept.'));return;}
      mine=[added,...mine];useRecord(added,true);codeOpen=added.id;render();say(T('{name} is in Yours, open to edit.',{name:added.name}));
      (controls.querySelector('#tw-shader-code')||controls.querySelector('#tw-code-text'))?.focus();
    }
    // A drop zone of the page's own look: drop a file or choose one; then the file's name and size,
    // with Replace.
    // what: its button's words ("Choose a picture").
    function dropZone(id,accept,what,hint,chosen,onFile){
      const z=make('div','tw-drop');z.dataset.part='drop-zone';z.id=id;
      const input=make('input');input.type='file';input.accept=accept;input.hidden=true;input.id=id+'-file';
      const icon=make('span','tw-drop-icon');icon.setAttribute('aria-hidden','true');if(typeof uiChevron==='function')icon.append(uiChevron());
      const pick=make('button','primary small',what);pick.type='button';pick.onclick=()=>input.click();
      const hintNode=make('span','tw-note',T('or drop it here · {hint}',{hint}));
      const row=make('div','tw-drop-chosen');row.hidden=true;
      const show=(name,size)=>{const n=make('span');n.append(make('b',null,name),make('span','tw-note',size?sizeText(size):''));const again=make('button',null,T('Replace'));again.type='button';again.id=id+'-replace';again.onclick=()=>input.click();
        row.replaceChildren(n,again);row.hidden=false;icon.hidden=pick.hidden=hintNode.hidden=true;};
      if(chosen)show(chosen.name,chosen.size);
      const take=f=>{if(!f)return;show(f.name,f.size);onFile(f);};
      input.onchange=()=>{take(input.files[0]);input.value='';};
      z.ondragover=e=>{e.preventDefault();z.dataset.over='';};z.ondragleave=()=>{delete z.dataset.over;};
      z.ondrop=e=>{e.preventDefault();delete z.dataset.over;take(e.dataTransfer?.files?.[0]);};
      z.append(input,icon,pick,hintNode,row);return z;
    }
    const warnNode=text=>{const p=make('p','tw-warn');p.append(make('b',null,'!'),make('span',null,text));return p;};
    // A size warning (never a refusal) for a file of kind.
    function sizeWarning(slot,size,kind,gif){const lim=B.limits.warn[kind==='picture'?'image':kind==='code'?'code':'video'];slot.replaceChildren();
      if(size>lim){const s=sizeText(size);
        slot.append(warnNode(gif?(kind==='picture'?T('This {size} picture may slow Haskap on this computer; a video of the same clip is usually much smaller. You can still use it.',{size:s})
          :T('This {size} GIF may slow Haskap on this computer; a video of the same clip is usually much smaller. You can still use it.',{size:s}))
          :{picture:T('This {size} picture may slow Haskap on this computer. You can still use it.',{size:s}),GIF:T('This {size} GIF may slow Haskap on this computer. You can still use it.',{size:s}),
            video:T('This {size} video may slow Haskap on this computer. You can still use it.',{size:s}),code:T('This {size} code may slow Haskap on this computer. You can still use it.',{size:s})}[kind]));}}
    // Your picture or Your video or GIF: the drop zone, then Blur (and Dim for a picture).
    function fileOptions(box,b,kind,rec){
      const picture=kind==='image',status=make('p','tw-upload-status tw-note');status.id='tw-file-status';status.setAttribute('role','status');const warn=make('div');warn.id='tw-size-warning';
      const chosen=rec&&rec.kind===kind?{name:rec.file||rec.name,size:rec.size}:picture&&b.effect==='image'&&b.image&&!b.item?{name:T('Your picture'),size:0}:null;
      box.append(dropZone(picture?'tw-picture':'tw-video',picture?'image/jpeg,image/png,image/webp,image/avif':'video/mp4,video/webm,image/gif,image/webp',picture?T('Choose a picture'):T('Choose a video or GIF'),
        picture?T('JPEG, PNG, WebP or AVIF; it stays on this browser'):T('MP4, WebM, GIF or animated WebP, any size; it stays on this browser'),chosen,async f=>{
          uiSay(status,T('Preparing it…'));let blob=f;
          if(picture){try{blob=await B.prepareImage(f);}catch(e){status.textContent=e?.reason==='type'?T('That file is not a JPEG, PNG, WebP or AVIF picture.'):T('That picture could not be read.');return;}}
          const added=await B.yours.add({name:f.name.replace(/\.[^.]+$/,'')||f.name,file:f.name,kind,origin:'upload',blob});
          if(!added){status.textContent=T('This browser is not keeping files for Haskap (its storage is blocked or full), so the file cannot be used.');return;}
          sizeWarning(warn,f.size,picture?'picture':/gif|webp/.test(f.type)?'GIF':'video',/gif/.test(f.type));
          mine=[added,...mine];useRecord(added,true);status.textContent=picture?T('Picture ready ({size}).',{size:sizeText(added.size)}):T('Video ready ({size}).',{size:sizeText(added.size)});say(status.textContent);render();
          const s=controls.querySelector('#tw-file-status');if(s)s.textContent=status.textContent;const w=controls.querySelector('#tw-size-warning');if(w)w.replaceChildren(...warn.childNodes);}),warn,status);
      if(b.effect===kind){const g=make('div','tw-fields');
        if(picture)g.append(slider(T('Dim'),0,80,1,b.dim??30,'%',n=>{b.dim=n;fxKey='';render(true);},'tw-dim'));
        g.append(slider(T('Blur'),0,24,1,b.blur??0,' px',n=>{b.blur=n;fxKey='';render(true);},picture?'tw-picture-blur':'tw-video-blur'));box.append(g);}
    }
    // Your code: a file (an .html or .js animation, or a .glsl or .frag shader) or code written
    // here; it runs in the sealed frame.
    function codeOptions(box,b,rec){
      const status=make('p','tw-upload-status tw-note');status.id='tw-code-status';status.setAttribute('role','status');const warn=make('div');warn.id='tw-size-warning';
      const area=make('textarea','tw-code');area.id='tw-code-text';area.spellcheck=false;area.rows=10;area.setAttribute('aria-label',T('Your code'));
      area.value=rec&&rec.kind==='code'?rec.source:'<canvas id="c"></canvas>\n<style>html,body{margin:0;overflow:hidden}</style>\n<script>\nconst c = document.getElementById("c"), x = c.getContext("2d");\nfunction frame(t) {\n  c.width = innerWidth; c.height = innerHeight;\n  for (let i = 0; i < 40; i++) {\n    const a = i / 40 * 6.283 + t / 3000, r = 40 + 20 * Math.sin(t / 900 + i);\n    x.fillStyle = "hsla(" + (220 + i * 3) + ",70%,65%,.6)";\n    x.beginPath(); x.arc(c.width / 2 + Math.cos(a) * r * 2, c.height / 2 + Math.sin(a) * r, 4, 0, 7); x.fill();\n  }\n  requestAnimationFrame(frame);\n}\nrequestAnimationFrame(frame);\n<\/script>';
      const chosen=rec&&rec.kind==='code'?{name:rec.file||rec.name,size:rec.size}:null;
      box.append(dropZone('tw-code-file','.html,.htm,.js,.mjs,.glsl,.frag,text/html,text/javascript',T('Choose a file'),T('an .html or .js animation, or a .glsl shader'),chosen,async f=>{
        const text=await f.text().catch(()=>null);if(text===null){status.textContent=T('That file could not be read.');return;}
        const kind=B.fileKind(f);if(!kind||(kind!=='code'&&kind!=='shader')){status.textContent=T('That is not an .html, .js, .glsl or .frag file.');return;}
        const added=await B.yours.add({name:f.name.replace(/\.[^.]+$/,'')||f.name,file:f.name,kind,origin:'upload',source:text,lang:/\.m?js$/i.test(f.name)?'js':'html'});
        if(!added){status.textContent=T('This browser is not keeping files for Haskap, so the file cannot be used.');return;}
        sizeWarning(warn,f.size,'code');mine=[added,...mine];useRecord(added);render();say(kind==='shader'?T('Shader ready.'):T('Code ready.'));}),warn,status);
      const note=make('p','tw-note',T('It runs with no network and no access to Haskap’s page or your session, and never sees the mouse.'));
      // One of Yours shows its code only when it is open to edit (Edit code in Yours).
      if(rec&&rec.kind==='code'&&codeOpen!==rec.id){box.append(note);return;}
      const run=make('button',null,rec&&rec.kind==='code'?T('Save and run in the sealed frame'):T('Run in the sealed frame'));run.type='button';run.id='tw-code-run';
      run.onclick=async()=>{const text=area.value,lang=/^\s*</.test(text)?'html':'js';
        if(rec&&rec.kind==='code'){const up=await B.yours.update(rec.id,{source:text,lang});if(up){mine=mine.map(x=>x.id===up.id?up:x);codeVersion++;render();say(T('Saved and running.'));}return;}
        const added=await B.yours.add({name:'My code',kind:'code',origin:'you',source:text,lang});
        if(!added){status.textContent=T('This browser is not keeping files for Haskap, so the code cannot be kept.');return;}
        mine=[added,...mine];useRecord(added);render();say(T('Running in the sealed frame.'));};
      const field=make('label','tw-field');field.append(make('span',null,rec&&rec.kind==='code'?T('Its code'):T('Or write it here')),area);
      const acts=make('div','tw-actions');acts.append(run);
      if(rec&&rec.kind==='code'){const done=make('button',null,T('Close the editor'));done.type='button';done.id='tw-code-close';done.onclick=()=>{codeOpen='';render();};acts.append(done);}
      box.append(field,acts,note);
    }
    // Yours: everything made or uploaded, kept on this browser: use, rename, duplicate, export or
    // delete each, and edit the code of a shader or code of one's own.
    function yoursList(){
      const fs=make('fieldset','tw-group');fs.dataset.part='background-yours';fs.append(make('legend',null,T('Yours')));
      if(!mineLoaded)fs.append(uiWorkingLine('p',T('Looking on this browser…'),'ui-in tw-note'));
      else if(!mine.length){
        // Empty: the Library's empty state (page/library.js .pcard.lib-empty), a size smaller.
        const empty=make('section','pcard lib-empty tw-yours-empty');empty.dataset.part='background-yours-empty';
        empty.append(make('h3',null,T('No backgrounds yet')),make('p',null,T('Backgrounds you upload, write or have Haskap make are kept here, on this browser.')));fs.append(empty);}
      const list=make('ul','tw-yours');
      for(const r of mine){
        const li=make('li');li.dataset.item=r.id;const label=make('label'),radio=make('input');radio.type='radio';radio.name='tw-yours';radio.id='tw-use-'+r.id;radio.checked=bgPick==='yours:'+r.id;
        radio.setAttribute('aria-label',T('Use {name}',{name:r.name}));radio.onchange=()=>{if(radio.checked){useRecord(r);render();say(T('{name} is chosen.',{name:r.name}));}};
        const txt=make('span','tw-yname');txt.append(make('b',null,r.name),make('span','tw-note',KIND_WORDS[r.kind]+' · '+ORIGIN_WORDS[r.origin]+' · '+sizeText(r.size)));label.append(radio,txt);
        const acts=make('span','tw-yacts');
        const code=r.kind==='shader'||r.kind==='code';
        const name=r.name;
        for(const [act,word,aria,fn] of [['rename',T('Rename'),T('Rename {name}',{name}),()=>askRename(r)],...(code?[['edit-code',T('Edit code'),T('Edit code {name}',{name}),()=>editCode(r)]]:[]),
          ['duplicate',T('Duplicate'),T('Duplicate {name}',{name}),()=>duplicate(r)],['export',T('Export'),T('Export {name}',{name}),()=>exportRecord(r)],['delete',T('Delete'),T('Delete {name}',{name}),()=>askDelete(r)]]){
          const b=make('button','link small',word);b.type='button';b.dataset.act=act;b.setAttribute('aria-label',aria);b.onclick=fn;acts.append(b);}
        li.append(label,acts);list.append(li);
      }
      fs.append(list);
      return fs;
    }
    async function duplicate(r){const added=await B.yours.duplicate(r.id);if(added){mine=[added,...mine];render();say(T('{name} added.',{name:added.name}));}}
    async function exportRecord(r){const blob=await B.yours.exportBlob(r.id);if(!blob)return;const url=URL.createObjectURL(blob),a=make('a');a.href=url;a.download=(r.name.replace(/[^\w .-]+/g,'').trim()||'background')+'.haskap-background.json';
      document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),4000);say(T('{name} exported.',{name:r.name}));}
    // A small pop-up of the page's own kind, above this one. Returns: {body, foot, close}.
    function confirmPop(title){const s=sheet(title,'set-pop tw-confirm');s.wrap.style.zIndex='1300';s.wrap.querySelector('.sheet').dataset.part='background-confirm';return s;}
    // Delete asks first, saying the size it frees.
    function askDelete(r){
      const s=confirmPop(T('Delete “{name}”?',{name:r.name}));
      s.body.append(make('p',null,T('It is deleted from this browser ({size} freed). You can’t get it back, but you can upload or make it again.',{size:sizeText(r.size)})));
      if(bgPick==='yours:'+r.id)s.body.append(make('p','tw-note',T('It is the background chosen here: None takes its place.')));
      const no=make('button',null,T('Keep it')),yes=make('button','danger',T('Delete'));no.type=yes.type='button';yes.id='tw-confirm-delete';no.id='tw-keep-it';
      no.onclick=()=>s.close();yes.onclick=async()=>{const freed=await B.yours.remove(r.id);s.close();mine=mine.filter(x=>x.id!==r.id);
        if(bgPick==='yours:'+r.id){draft.background={effect:'off',paused:false,values:{},dim:draft.background.dim??30,blur:draft.background.blur??0};bgPick='off';}
        render();say(T('{name} deleted ({size} freed).',{name:r.name,size:sizeText(freed||r.size)}));};
      s.foot.append(no,yes);setTimeout(()=>no.focus(),0);
    }
    function askRename(r){
      const s=confirmPop(T('Rename “{name}”',{name:r.name}));const i=make('input');i.type='text';i.value=r.name;i.maxLength=60;i.id='tw-rename';i.setAttribute('aria-label',T('Name'));s.body.append(i);
      const no=make('button',null,T('Cancel')),yes=make('button','primary',T('Rename'));no.type=yes.type='button';yes.id='tw-confirm-rename';
      no.onclick=()=>s.close();yes.onclick=async()=>{const name=i.value.trim();if(!name){i.focus();return;}const up=await B.yours.rename(r.id,name);s.close();
        if(up){mine=mine.map(x=>x.id===up.id?up:x);if(draft.background.item===up.id)draft.background.name=up.name;render();say(T('Renamed to {name}.',{name:up.name}));}};
      i.onkeydown=e=>{if(e.key==='Enter'&&!imeBusy(e)){e.preventDefault();yes.click();}};s.foot.append(no,yes);setTimeout(()=>{i.select();i.focus();},0);
    }
    // Readability: Match text to the background (on by default) and Calmer behind the
    // conversation, each with a line saying what it does; a plain warning when matching is off
    // and text is hard to read; for code, how its brightness is known.
    function readability(){
      const fs=make('fieldset','tw-group');fs.dataset.part='background-readability';fs.append(make('legend',null,T('Readability')));const box=make('div','tw-read');
      const sw=(on,label,id,about,change)=>{const opt=make('div','tw-readopt'),row=make('div','tw-swrow');row.append(make('span',null,label));
        row.append(typeof setSwitch==='function'?setSwitch(on,label,next=>{change(next);return true;},id):(()=>{const b=make('button','switch set-sw',on?T('On'):T('Off'));b.type='button';b.id=id;b.setAttribute('role','switch');b.setAttribute('aria-checked',String(on));b.setAttribute('aria-label',label);b.onclick=()=>{const n=b.getAttribute('aria-checked')!=='true';b.setAttribute('aria-checked',String(n));b.textContent=n?T('On'):T('Off');change(n);};return b;})());
        const note=make('p','tw-note',about);note.id=id+'-about';row.lastChild.setAttribute('aria-describedby',note.id);opt.append(row,note);return opt;};
      const match=sw(reading.match,T('Match text to the background'),'tw-read-match',T('Text turns light over dark parts of the background and dark over light parts. Each area takes on the theme’s whole dark or light look, so nothing sits on a white block.'),
        n=>{reading.match=n;paintTonesPreview();});
      const warn=make('p','tw-warn');warn.id='tw-read-warn';warn.setAttribute('role','status');match.append(warn);
      box.append(match,sw(reading.calm,T('Calmer behind the conversation'),'tw-read-calm',T('Softly blurs and dims the background behind the messages only. The rest of the page stays vivid.'),n=>{reading.calm=n;paintTonesPreview();}));
      if(draft.background.effect==='code')box.append(make('p','tw-note',T('Code runs sealed off from the page. A small Haskap helper inside it reports only how bright it is; when it cannot tell, the areas take the dark look.')));
      fs.append(box);return fs;
    }
    // 7. Name and save.
    function stepName(){
      const C=A.choices(),fonts=Object.fromEntries(A.fonts().map(f=>[f.id,f.label]));
      controls.append(make('p','tw-lead',editing?T('Saving changes this theme everywhere it is used on this browser.'):T('Your theme joins the others in Settings and is applied when you save.')));
      const wrap=make('label','tw-field'),input=make('input'),err=make('span','tw-err');wrap.append(make('span',null,T('Theme name')));input.type='text';input.maxLength=40;input.id='tw-name';input.value=draft.name;input.placeholder=T('For example, Evening');input.setAttribute('aria-describedby','tw-name-error');err.id='tw-name-error';err.setAttribute('aria-live','polite');
      input.oninput=()=>{draft.name=input.value;err.textContent='';input.removeAttribute('aria-invalid');};input.onkeydown=e=>{if(e.key==='Enter'&&!imeBusy(e)){e.preventDefault();save(false);}};
      wrap.append(input,err);controls.append(wrap);
      const dl=make('dl','tw-summary');dl.dataset.part='theme-summary';
      const row=(k,v)=>{const d=make('div');d.append(make('dt',null,k),make('dd',null,v));dl.append(d);};
      row(T('Started from'),picked?A.label(picked):T('Your current look'));row(T('Material'),C.material[draft.style.material]);row(T('Corners'),C.corners[draft.style.corners]);row(T('Borders and shadows'),C.borders[draft.style.borders]+', '+C.shadows[draft.style.shadows].toLowerCase());
      row(T('Fonts'),T('{body} and {heading} for headings',{body:fonts[draft.text.bodyFont||'geist']||'Geist',heading:fonts[draft.text.displayFont||'serif']||'Instrument Serif'}));row(T('Background'),effectName(draft.background));
      controls.append(dl);
      setTimeout(()=>{if(!closed&&step===STEPS.length-1)input.focus();},0);
    }
    // Saves the draft as a theme (a new one, or the one being edited) and applies it, with its
    // background and the person's Readability and drawing settings.
    async function save(asNew){
      const input=controls.querySelector('#tw-name'),err=controls.querySelector('#tw-name-error');const name=(draft.name||'').trim();
      if(!name){if(step!==STEPS.length-1)go(STEPS.length-1);const i=controls.querySelector('#tw-name'),e=controls.querySelector('#tw-name-error');if(e)e.textContent=T('Give the theme a name.');i?.setAttribute('aria-invalid','true');i?.focus();return '';}
      if(!editing||asNew){if(A.getPreferences().savedThemes.length>=24){if(err)err.textContent=T('You have 24 themes already: delete one in Settings first.');return '';}}
      const id=editing&&!asNew?editing:A.newThemeId();const background=pickBg(clone(draft.background));
      if((background.effect==='image'||background.effect==='video')&&!background.image)background.effect='off';
      const kept=A.saveTheme({id,name,colors:draft.colors,style:draft.style,text:draft.text,material:draft.material,background});
      if(!kept){if(err)err.textContent=T('That theme could not be saved.');input?.focus();return '';}
      B?.apply?.(reading);close();say(T('{name} theme saved and applied.',{name}));return id;
    }
    // The background page alone: applies the chosen background (and Readability) to the look in use.
    async function useBackground(){
      const background=pickBg(clone(draft.background));
      if((background.effect==='image'||background.effect==='video')&&!background.image)background.effect='off';
      if((background.effect==='shader'||background.effect==='code')&&!background.item)background.effect='off';
      if(background.item&&background.values)B?.yours?.update(background.item,{values:background.values});
      B?.apply?.({effect:'off',image:'',item:'',name:'',values:{},...background,...reading});close();say(background.effect==='off'?T('No background in use.'):T('{name} background in use.',{name:effectName(background)}));
    }
    render();if(!only)live.textContent=T('Step {n} of {count}: {title}',{n:1,count:STEPS.length,title:STEPS[0][2]});
    setTimeout(()=>{if(!closed)(controls.querySelector('input:checked')||controls.querySelector('h4'))?.focus();},0);
    return {close,step:i=>go(i),draft:()=>clone(draft),reading:()=>clone(reading),save,node:sheetNode,preview:()=>fx,heavy:()=>heavyMs};
  }
  // When Describe a theme makes a working shader lighter: over this many characters, or slower
  // than this many milliseconds a frame as the page would draw it (the background page's heavy
  // warning). The browser tests set them, so the pass runs, or not, whatever the computer.
  const LIGHTEN={long:30000,heavyMs:14};
  // ---------------------------------------------------------------- settings of a shader
  const fmt=n=>Math.abs(n)>=10?String(Math.round(n)):String(Math.round(n*100)/100);
  // Returns: a field for each of a shader's settings ps (page/ambient_background.js params): a
  //   colour picker or a slider, writing values[name] and calling changed() as it moves. prefix
  //   names their ids ('' for none).
  function settingFields(ps,values,pal,changed,prefix){
    const B=window.HaskapBackdrop;
    return ps.map(p=>{const wrap=make('label','tw-field'),head=make('span',null,p.label),input=make('input');if(prefix)input.id=prefix+p.name;input.setAttribute('aria-label',p.label);input.dataset.setting=p.name;
      if(p.kind==='color'){input.type='color';input.value=B.colorOf(p,values,pal).toLowerCase();input.oninput=()=>{values[p.name]=input.value.toUpperCase();changed();};wrap.append(head,input);}
      else{const v=typeof values[p.name]==='number'?values[p.name]:p.def,out=make('output',null,fmt(v));head.append(out);input.type='range';input.min=p.min;input.max=p.max;input.step=String(Math.pow(10,Math.floor(Math.log10((p.max-p.min)/100))));input.value=v;
        input.oninput=()=>{values[p.name]=Number(input.value);out.textContent=fmt(Number(input.value));changed();};wrap.append(head,input);}
      return wrap;});
  }
  // ---------------------------------------------------------------- Describe a theme
  // A small pop-up apart from Create a theme (which stays manual), opened with Haskap's own first
  // message (no model call), the message bar at the bottom. You write what you want; Haskap's model
  // makes the theme and a background shader of its own (POST /api/appearance/describe, nothing
  // kept). The shader is compiled here on the graphics card; a compile error goes back to the model
  // (POST /api/appearance/describe/fix) to be fixed, up to 3 tries, so a broken one is never shown;
  // then a few frames are test-rendered (it moves, is not blank or one flat colour, and its frame
  // time is measured). The reply shows Haskap's steps as they happen, folded to one line under its
  // name when done, then the theme's colours, the preview with the background drawing behind it,
  // and the background's settings. Send more to change it: the words sent here go with each
  // request, and the background's current code, so it is revised rather than made again. Use
  // this theme keeps both (the background also in Yours) and applies them; Adjust it opens them in
  // Create a theme. A working shader that is unusually long or heavy is sent back once or twice to
  // be made lighter with the same look (lighten); one still long or heavy is kept, with a plain
  // warning. When the person asks only for a background, Haskap's answer is a background alone
  // (harness.ui.theme_maker is_background), drawn in the theme colours in use and checked the
  // same way; Use this background keeps it in Yours and gives it to opts.onUse(record), or puts
  // it in use, and the theme stays as it is. A background alone that follows a theme made here
  // becomes that theme's background.
  // Returns: {close, send(text)}.
  function openDescribe(opts={}){
    const A=window.HaskapAppearance,B=window.HaskapBackdrop;if(!A)return null;css();
    const title=T('Describe a theme');
    const pop=typeof setPop==='function'?setPop(title,{part:'theme-describe-pop',cls:'tw-describe-pop'}):sheet(title,'set-pop tw-describe-pop');
    const sheetNode=pop.wrap.querySelector('.sheet');sheetNode.dataset.part='theme-describe-pop';
    const thread=make('div','tw-dthread np-msgs');thread.dataset.part='theme-describe-thread';thread.setAttribute('aria-live','polite');
    const said=make('p','tw-describe-status');said.id='tw-describe-status';said.setAttribute('role','status');
    // The message box: the page's own composer (page/composer.js), with its voice (the round button
    // talks while the box is empty) and its send arrow; no call, no @ list, no model or approval chip.
    let comp=null,input,send_;
    if(window.HaskapComposer){
      comp=window.HaskapComposer.create({placeholder:T('For example: cozy autumn library'),label:title,onSend:t=>send(t),
        model:null,call:null,approval:false,voice:true,mentions:()=>Promise.resolve([])});
      comp.el.classList.add('tw-dcomposer');comp.el.dataset.part='theme-describe-composer';
      input=comp.el.querySelector('textarea');send_=comp.el.querySelector('.send');
      pop.body.append(thread,said,comp.el);
    }else{
      const row=make('div','tw-drow');input=make('textarea');send_=make('button','primary',T('Send'));send_.type='button';
      row.append(input,send_);pop.body.append(thread,said,row);
      send_.onclick=()=>send();input.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey&&!imeBusy(e)){e.preventDefault();send();}};
    }
    input.id='tw-describe';input.maxLength=400;send_.id='tw-make';
    const cancel=make('button',null,T('Close'));cancel.type='button';cancel.id='tw-describe-close';
    const adjust=make('button',null,T('Adjust it'));adjust.type='button';adjust.id='tw-adjust';adjust.disabled=true;
    const keep=make('button','primary',T('Use this theme'));keep.type='button';keep.id='tw-use-made';keep.disabled=true;
    const gap=make('span','tw-foot-gap');pop.foot.append(cancel,gap,adjust,keep);
    // made: {theme (null for a background alone), fixed, described, bg: {name, source} or null,
    // values, ready}.
    let asks=[],made=null,making=false,closed=false,live=null;
    // No model connected at all: nothing can be typed or said here, as in the conversation's box (the
    // placeholder says what to do; the voice button shows, greyed).
    const lockNoModel=o=>{if(!o||o.selected||closed||o.configured||(o.connections||[]).some(c=>c.available))return;
      input.readOnly=true;input.value='';input.placeholder=T('Connect a model first, in Settings, Models');
      send_.disabled=true;comp?.el.setAttribute('data-locked','no-model');comp?.refresh?.();};
    if(typeof plannerOpts!=='undefined'&&plannerOpts)lockNoModel(plannerOpts);
    else if(typeof api==='function')api('/api/planner').then(lockNoModel).catch(()=>{});
    // The buttons say what they keep: a theme, or a background alone (which has nothing to adjust).
    const label=()=>{const alone=!!made&&!made.theme;keep.textContent=alone?T('Use this background'):T('Use this theme');adjust.hidden=alone;};
    // A shader over LIGHTEN.long characters, or slower than LIGHTEN.heavyMs a frame as the page would draw it
    // (pageMs: a test-render's time at 640 by 400 scaled to this window at the drawing resolution
    // in use, as the background page measures it), is sent to be made lighter.
    const pageMs=ms=>{const scale=B.get?.().scale??.5,px=(window.innerWidth||1280)*(window.innerHeight||800)*Math.pow(Math.min(window.devicePixelRatio||1,2)*scale,2);return Math.round((ms||0)*px/(640*400)*10)/10;};
    const fps=ms=>Math.max(1,Math.min(60,Math.round(1000/Math.max(ms,1))));
    const close=()=>{if(closed)return;closed=true;live?.stop();live=null;if(comp){comp.endVoice?.();comp.destroy?.();}pop.close();};
    cancel.onclick=close;
    // One message, drawn like a conversation with Haskap (page/new_planner.js np-msg): Haskap's in its
    // bubble, its logo beside it and its name inside; the person's on the right. Returns the message's
    // content element.
    const bubble=(who,cls)=>{
      const m=make('div','np-msg tw-dmsg '+who+(cls?' '+cls:''));
      if(who==='me')m.dataset.who='person';else{m.dataset.who='planner';m.dataset.logo='';m.dataset.mark='';m.append(make('div','np-who','Haskap'));}
      const body=make('div','tw-dbody');m.append(body);thread.append(m);thread.scrollTop=thread.scrollHeight;return body;};
    const hello=bubble('haskap');hello.dataset.part='theme-describe-hello';
    hello.textContent=T('Tell me the look you want: a mood, a place or a few colours, such as a cozy autumn library or neon with sharp corners. I can make a whole theme with a background of its own, or just a new background that keeps your current colours. You can send more to change it, then use it. I forget it all once this closes.');
    const modelsLink=()=>{const a=make('a',null,T('Open Models'));a.href='#settings/models';a.id='tw-open-models';
      a.onclick=e=>{e.preventDefault();close();if(typeof goSection==='function')goSection('models');else location.hash='#settings/models';};return a;};
    // What is sent: the words of this pop-up, the latest last, within the 400 characters a request takes.
    const words=next=>{let all=[...asks,next];let text=all.join('. Then: ');while(text.length>400&&all.length>1){all=all.slice(1);text=all.join('. Then: ');}return text.slice(-400);};
    const scroll=()=>{thread.scrollTop=thread.scrollHeight;};
    // Haskap's steps as they happen: step(text) adds one running; done(li, state, text, small).
    function stepper(body){const ul=make('ul','tw-dsteps');ul.dataset.part='describe-steps';body.append(ul);
      return {ul,step(text){const li=make('li');li.dataset.s='run';const sp=make('span',null,text);li.append(uiWorkingArcs(),sp);ul.append(li);scroll();return li;},
        done(li,s,text,small){li.dataset.s=s;if(s!=='run')li.firstChild.replaceWith(make('i'));const sp=li.lastChild;sp.textContent=text;if(small)sp.append(make('small',null,small));scroll();}};}
    // Compiles and test-renders bg's shader, sending an error back to be fixed (up to 3 tries),
    // then makes a working one that is unusually long or heavy lighter (lighten). themed: the
    // background belongs to a theme (which then has none when it cannot be made to work).
    // Returns: {name, source, fixes, ms} or null when it could not be made to work.
    async function check(bg,steps,description,themed){
      let source=bg.source,name=bg.name,fixes=0;
      for(;;){
        const li=steps.step(fixes?T('Checking it again…'):T('Checking it on your graphics card…'));
        const t=await B.testRender(source);if(closed)return null;
        const problem=!t.compiled?t.error:!t.ok?'It compiles, but '+t.error.charAt(0).toLowerCase()+t.error.slice(1):'';
        // (problem goes to the model in English; shown is the same in the page's words.)
        const shown=(!t.compiled?t.error:!t.ok?T('It compiles, but {error}',{error:t.error.charAt(0).toLowerCase()+t.error.slice(1)}):'').split('\n')[0];
        if(!problem){steps.done(li,'ok',T('It compiles'));const li2=steps.step(T('Test-rendering a few frames…'));
          steps.done(li2,'ok',T('Test-rendered 3 frames'),T('Moving, not blank, about {n} frames a second here',{n:Math.max(1,Math.min(60,Math.round(1000/Math.max(t.ms,1))))}));
          return lighten({name,source,fixes,ms:t.ms},steps,description);}
        if(fixes>=3){steps.done(li,'bad',themed?T('Its background still did not work after 3 tries, so the theme has none'):T('It still did not work after 3 tries'),shown);return null;}
        steps.done(li,'run',t.compiled?T('The test frames showed a problem; fixing it…'):T('Your graphics card found an error; fixing it…'),T('{problem} (try {n} of 3)',{problem:shown,n:fixes+1}));
        let r;try{r=await post('/api/appearance/describe/fix',{description,shader:source,error:problem});}catch(_){r=null;}
        if(closed)return null;
        if(!r||!r.background||typeof r.background.source!=='string'){steps.done(li,'bad',T('I could not fix it'),(r&&r.error)||T('The request failed.'));return null;}
        fixes++;steps.done(li,'fix',t.compiled?T('The test frames showed a problem and I fixed it'):T('Your graphics card found an error and I fixed it'),T('{problem} (try {n} of 3)',{problem:shown,n:fixes}));
        source=r.background.source;name=r.background.name||name;
      }
    }
    // The optimize pass: a working shader over LIGHTEN.long characters, or heavy on this page (its frame
    // time as the page would draw it, the measure the background page warns at), goes back to be
    // rewritten lighter and shorter with the same look, up to 2 tries. The lighter one is kept
    // only when it still compiles, renders cleanly and is lighter or shorter; otherwise the one
    // that works stays. Nothing is refused: one still long or heavy is kept, with a warning.
    // Returns: cur, or the lighter shader ({name, source, fixes, ms}); null when closed.
    async function lighten(cur,steps,description){
      for(let tries=0;tries<2;tries++){
        const long=cur.source.length>LIGHTEN.long,heavy=pageMs(cur.ms)>LIGHTEN.heavyMs;if(!long&&!heavy)return cur;
        const li=steps.step(T('Making it lighter…'));
        let r;try{r=await post('/api/appearance/describe/fix',{description,shader:cur.source,reason:heavy?'heavy':'long',ms:pageMs(cur.ms)});}catch(_){r=null;}
        if(closed)return null;
        if(!r||!r.background||typeof r.background.source!=='string'){steps.done(li,'fix',T('Kept the version that works'),(r&&r.error)||T('The request to make it lighter failed.'));return cur;}
        const src=r.background.source,t=await B.testRender(src);if(closed)return null;
        // Lighter: clearly faster (a frame time is never exact) and not much longer; shorter: not
        // clearly slower. The same shader again is neither.
        const lighter=t.ms<cur.ms*.8,shorter=src.length<cur.source.length;
        if(t.ok&&src.trim()!==cur.source.trim()&&(lighter&&src.length<=cur.source.length*1.2||shorter&&t.ms<=cur.ms*1.5)){
          steps.done(li,'ok',T('Made it lighter'),(shorter?T('{n} characters, was {was}',{n:src.length.toLocaleString(viewerLocale()),was:cur.source.length.toLocaleString(viewerLocale())}):'')+(shorter&&lighter?'; ':'')+(lighter?T('about {n} frames a second here, was {was}',{n:fps(t.ms),was:fps(cur.ms)}):''));
          cur={name:r.background.name||cur.name,source:src,fixes:cur.fixes,ms:t.ms};}
        else steps.done(li,'fix',T('Kept the version that works'),t.ok?T('The rewrite was not lighter or shorter.'):T('The rewrite did not render cleanly: {error}',{error:String(t.error||'').split('\n')[0]}));
      }
      return cur;
    }
    // A plain warning (never a refusal) for a shader still long or heavy after lighten.
    function weightWarning(cur){
      const long=cur.source.length>LIGHTEN.long,heavy=pageMs(cur.ms)>LIGHTEN.heavyMs;if(!long&&!heavy)return null;
      const p=make('p','tw-warn');p.dataset.part='describe-weight-warning';
      p.append(make('b',null,'!'),make('span',null,heavy?T('This background is heavy on this computer; on battery it may drain faster. A lower drawing resolution or frame rate makes it lighter.')
        :T('This background’s code is long ({n} characters); it may take a moment longer to start. It works as it is.',{n:cur.source.length.toLocaleString(viewerLocale())})));
      return p;
    }
    async function send(text){
      if(input.readOnly)return;   // no model: nothing is sent (the box is locked too)
      const next=String(text??input.value).trim();if(making||closed)return;
      if(!next){said.textContent=T('Describe the theme or background you want first.');input.focus();return;}
      bubble('me').textContent=next;if(comp)comp.clear();else input.value='';said.textContent='';
      making=true;if(comp)comp.setBusy(true);send_.disabled=true;
      const revising=!!made?.bg,t0=performance.now(),b=bubble('haskap');b.dataset.part='theme-describe-made';const steps=stepper(b);
      const first=steps.step(revising?T('Revising the background…'):T('Working out what to make…'));
      let r;try{r=await post('/api/appearance/describe',{description:words(next),shader:made?.bg?.source||''});}catch(e){r={error:T('Haskap could not be reached. Try again in a moment.')};}
      const finish=()=>{making=false;send_.disabled=false;if(comp)comp.setBusy(false);};
      if(closed){finish();return;}
      // A theme, or a background alone (asked for on its own: the theme colours stay as they are).
      const theme=r&&r.theme||null,alone=!theme&&!!(r&&r.background);
      const bgIn=alone?r.background:theme&&theme.background&&theme.background.effect==='shader'?{name:theme.background.name,source:theme.background.source}:null;
      if(!theme&&!alone){finish();steps.ul.remove();b.parentNode.classList.add('problem');b.append((r&&r.error)||T('That did not work.'));if(r&&r.models)b.append(' ',modelsLink());input.focus();return;}
      // A background alone after a theme made here becomes that theme's background.
      const base=alone?made?.theme||null:theme;
      if(alone)steps.done(first,'ok',revising?T('Revised the background'):T('Wrote a background alone'),base?T('“{name}”, for “{theme}”',{name:bgIn.name,theme:base.name}):T('“{name}”, in your current theme colours',{name:bgIn.name}));
      else{steps.done(first,'ok',T('Chose colours, type and shape'),T('“{name}”',{name:theme.name}));
        if(bgIn){const li=steps.step(T('Writing the background…'));steps.done(li,'ok',revising?T('Revised the background'):T('Wrote a background of its own'),T('“{name}”',{name:bgIn.name}));}}
      const checked=bgIn?await check(bgIn,steps,words(next),!!base):null;
      finish();if(closed)return;
      asks.push(next);
      // A background alone that could not be made to work leaves what was made before as it was.
      const failed=alone&&!checked;
      if(!failed){const values=revising&&checked?clone(made.values||{}):{};
        made={theme:base,fixed:alone?[]:(r.fixed||[]),described:asks.join('. Then: '),bg:checked?{name:checked.name,source:checked.source}:null,values,ready:!alone&&theme?.background?.effect&&theme.background.effect!=='shader'?theme.background.effect:''};}
      // The steps fold to one line, directly under Haskap's name.
      const secs=Math.max(1,Math.round((performance.now()-t0)/1000)),fixes=checked?checked.fixes:0;
      const what=failed?T('tried a background'):revising?T('revised the background'):alone?T('made the background'):checked?T('made the theme and its background'):T('made the theme');
      const fold=make('button','tw-dfold');if(typeof uiChevron==='function')fold.append(uiChevron());fold.append(document.createTextNode(T('Worked for {n} s',{n:secs})+' · '+what+(fixes?' · '+plural(fixes,T('fixed {n} error',{n:fixes}),T('fixed {n} errors',{n:fixes})):'')));fold.type='button';fold.dataset.part='describe-fold';
      fold.setAttribute('aria-expanded','false');steps.ul.hidden=true;fold.onclick=()=>{const o=fold.getAttribute('aria-expanded')!=='true';fold.setAttribute('aria-expanded',String(o));steps.ul.hidden=!o;};
      b.prepend(fold);
      if(failed){b.append(make('div',null,T('I could not make that background work. Try describing it another way.')+(made?' '+T('What I made before is unchanged.'):'')));
        scroll();said.textContent=made?T('Send more to change it, or use it.'):'';say(T('It did not work.'));input.focus();return;}
      // The reply: what was made, the theme's colours (or the ones in use, kept), the preview with
      // its background, the settings.
      const t=made.theme,bgName=made.bg?made.bg.name:'';
      const named=t&&(t.name||T('Your theme')),nf=made.fixed.length;
      const words_=alone?(revising?(t?T('Done: the background is revised. The preview shows it now.'):T('Done: “{name}” is revised. The preview shows it now.',{name:bgName}))
          :t?T('Here is “{name}”, a new background for “{theme}”.',{name:bgName,theme:named}):T('Here is “{name}”, a new background in your current theme colours. Move the sliders to change it, or send more.',{name:bgName}))
        :(revising?T('Done: the background is revised. The preview shows it now.'):made.bg?T('Here is “{theme}”, with a background of its own, “{name}”.',{theme:named,name:bgName})
          :made.ready?T('Here is “{theme}”, with the {name} background.',{theme:named,name:effectName({effect:made.ready})})
          :bgIn?T('Here is “{theme}”. I could not get its background to work, so it has none.',{theme:named}):T('Here is “{theme}”.',{theme:named}))
          +(nf?' '+plural(nf,T('I made {n} colour easier to read.',{n:nf}),T('I made {n} colours easier to read.',{n:nf})):'');
      b.append(make('div',null,words_));
      const weight=checked?weightWarning(checked):null;if(weight)b.append(weight);
      const look=t?{name:t.name,colors:t.colors,style:{...A.defaults().style,...t.style},text:t.text||{},material:{}}:A.currentLook();
      {const p=A.paletteOf(look.colors,A.mode()),sw=make('div','tw-dswatches');sw.dataset.part='describe-colours';
        sw.append(...[p.background,p.panel,p.accent,p.ink,p.dim].map(c=>{const s=make('span');s.style.background=c;return s;}),document.createTextNode(t?T('Theme colours'):T('Your theme colours, kept as they are')));b.append(sw);}
      const view=buildPreview();paintPreview(view,look,A.mode());view.root.setAttribute('aria-label',t?(made.bg?T('Preview of {name} with its background',{name:t.name||T('the theme')}):T('Preview of {name}',{name:t.name||T('the theme')})):T('Preview of {name} in your current theme',{name:bgName}));b.append(view.root);
      live?.stop();live=null;for(const old of thread.querySelectorAll('.tw-dbg input[id]'))old.removeAttribute('id');
      const background=made.bg?{effect:'shader',source:made.bg.source,values:made.values}:made.ready?{effect:made.ready}:null;
      if(background)live=previewBackground(view,background,{theme:()=>paletteFor(look,A.mode())});
      if(made.bg){const box=make('div','tw-dbg');box.dataset.part='describe-background';const head=make('div','tw-dbg-head');head.append(make('b',null,T('Background: {name}',{name:bgName})),make('small',null,T('Move these to change it')));box.append(head);
        const ps=B.params(made.bg.source);if(ps.length){const g=make('div','tw-settings');g.append(...settingFields(ps,made.values,paletteFor(look,A.mode()),()=>live?.setValues(made.values),'tw-dset-'));box.append(g);}
        b.append(box);}
      scroll();
      adjust.disabled=!made.theme;keep.disabled=false;label();
      said.textContent=T('Send more to change it, or use it.');
      say(T('{name} is ready.',{name:t?t.name||T('A theme'):bgName}));input.focus();
    }
    // Keeps the background made in Yours. Returns: the theme background naming it, {effect:'off'}
    // when there is none, or null when this browser keeps nothing.
    async function keepBackground(){
      if(!made.bg)return made.ready?{effect:made.ready}:{effect:'off'};
      const rec=await B.yours.add({name:made.bg.name,kind:'shader',origin:'haskap',source:made.bg.source,values:made.values});
      return rec?{rec,background:{effect:'shader',item:rec.id,name:rec.name,values:clone(made.values)}}:null;
    }
    adjust.onclick=async()=>{if(!made?.theme)return;const kept=await keepBackground();if(!kept){said.textContent=T('This browser is not keeping files for Haskap, so the background cannot be kept.');return;}
      const background=kept.background||kept;const m={...made,theme:{...made.theme,background}};close();open({made:m});};
    keep.onclick=async()=>{
      if(!made)return;
      // A background alone: kept in Yours and put in use; the theme stays as it is.
      if(!made.theme){const kept=await keepBackground();if(!kept?.rec){said.textContent=T('This browser is not keeping files for Haskap, so the background cannot be kept.');return;}
        close();if(opts.onUse)opts.onUse(kept.rec);else{B.apply({...kept.background,image:''});say(T('{name} background in use.',{name:kept.rec.name}));}return;}
      const t=made.theme;
      if(A.getPreferences().savedThemes.length>=24){said.textContent=T('You have 24 themes already: delete one in Settings first.');return;}
      const kept=await keepBackground();if(!kept){said.textContent=T('This browser is not keeping files for Haskap, so the background cannot be kept.');return;}
      const id=A.newThemeId(),background=kept.background||kept;
      const ok=A.saveTheme({id,name:t.name||'My theme',colors:t.colors,style:{...A.defaults().style,...t.style},text:t.text||{},material:{},background});
      if(!ok){said.textContent=T('That theme could not be saved.');return;}
      close();say(made.bg?T('{name} saved and applied, with its background “{background}”, which is also in Yours.',{name:t.name||T('The theme'),background:made.bg.name}):T('{name} saved and applied.',{name:t.name||T('The theme')}));
    };
    setTimeout(()=>input.focus(),0);
    return {close,send};
  }
  // Opens the page of the graph's colours for the theme in use: one of the person's own is changed; of a
  // built-in one the look as it is now, its variant and background too, is copied.
  function openGraph(){
    const A=window.HaskapAppearance,id=A&&A.current(),t=id&&A.resolve(id);
    return open({at:'graph',...(t&&!t.builtin?{edit:id}:{fromCurrent:true})});
  }
  window.HaskapThemeWizard=Object.freeze({open,openBackground:()=>open({only:'background'}),openGraph,openDescribe,lighten:LIGHTEN});
})();
