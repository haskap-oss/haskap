// harness/ui/page/theme_wizard.js
// Purpose: The theme pop-up. "Create a theme" (and Edit on one of the person's own themes) opens
//   it, all by hand, with no model. "Describe a theme" is a small pop-up of its own
//   (openDescribe): Haskap's own model makes a theme from what you write (harness.ui.theme_maker),
//   you send more to change it, and Save theme keeps it or Adjust it opens it here. Six
//   pages, Back and Next inside the pop-up, a step list showing where you are, and a live
//   preview of a small Haskap (sidebar, a chat message, a card, the composer) drawn in the
//   theme being made. Pages: start from a style; colors for light and dark, with readability
//   warnings; shape (corners, material, borders, shadows, density); type; background (none, an
//   animation, one made by hand with Make your own, or a picture); name and save. Make your own
//   builds an animation from one to three layers of fixed kinds, colors and bounded numbers
//   (page/ambient_background.js validateCustom): data only, never code. Saving adds the theme to the tiles in Settings and
//   applies it. "Change background" in Settings opens the background page on its own.
//   Nothing changes on the page until Save: the preview alone shows the draft.
// Used by: page/appearance_studio.js (Settings, Voice and look), through window.HaskapThemeWizard.
// Uses: window.HaskapAppearance (page/appearance_studio.js), window.HaskapBackdrop
//   (page/ambient_background.js) and the Settings pop-up, setPop (page/settings_kit.js).
(() => {
  'use strict';
  const STEPS=[['style','Style','Start from a style'],['colors','Colors','Colors'],['shape','Shape','Shape'],['type','Type','Type'],['background','Background','Background'],['name','Name','Name and save']];
  const COLOR_FIELDS=[['background','Background'],['ink','Text'],['accent','Accent','Buttons, links and selection'],['panel','Panels','Sidebar, cards and the composer'],['dim','Secondary text'],['border','Borders']];
  const ROUNDED={cap:'9999px',card:'14px',box:'12px',ctl:'9px',pill:'999px',btn:'9px',input:'12px',composer:'19px',side:'19px',sheet:'26px',dot:'50%'};
  const ABOUT={
    material:{opal:'Frosted glass with a soft sheen, Haskap’s original look.',flat:'One plain surface, no glass and no depth.',solid:'Opaque panels that sit on the page.',outlined:'See-through panels drawn with a line.'},
    corners:{sharp:'Square corners everywhere.',slight:'Corners rounded a little (4 px at most).',rounded:'Soft rounded corners, as Haskap has today.',pill:'Fully round buttons, fields and composer.'},
    borders:{none:'No outlines on panels and cards.',subtle:'Light outlines.',strong:'Outlines in the text color.'},
    shadows:{none:'Flat: no shadows.',soft:'A light shadow under panels.',deep:'A deeper, softer shadow.',hard:'A solid offset shadow, like print.'},
    density:{compact:'More fits on screen.',comfortable:'The usual spacing.',spacious:'More room between things.'},
    composer:{page:'The composer sits on the page color.',raised:'The composer is a step lighter than the page.'}
  };
  const EFFECT_ABOUT={off:['None','A plain background. The default.'],aurora:['Aurora','Soft colored light drifting slowly.'],silk:['Silk','Flowing ribbons of color.'],tide:['Tide','Gentle waves rolling along the bottom.'],bokeh:['Bokeh','Large soft discs of out-of-focus light.'],custom:['Make your own','Layers of shapes, colors and motion that you choose.'],image:['Your picture','A picture of your own, dimmed and blurred to taste.']};
  // Make your own: the words for each kind of layer, and what a new animation and a new layer start as.
  const KIND_NAMES=[['blobs','Soft blobs'],['particles','Floating dots'],['waves','Waves'],['gradient','Turning gradient']];
  const ANIMATED=['aurora','silk','tide','bokeh','custom'];
  const newCustom=c=>({name:'My animation',layers:[{kind:'blobs',colors:[c[0],c[1],c[2]],count:4,size:6,speed:4,direction:20,softness:8,opacity:70}]});
  const newLayer=c=>({kind:'particles',colors:[c[2]],count:12,size:2,speed:5,direction:270,softness:5,opacity:80});
  // The name a background is shown by: an animation of one's own by its own name.
  const effectName=b=>b?.effect==='custom'?((b.custom?.name||'').trim()||'My animation'):(EFFECT_ABOUT[b?.effect]?.[0]||'None');
  const DRAFT_IMAGE='img-draft',CURRENT_IMAGE='img-current';
  const clone=v=>JSON.parse(JSON.stringify(v));
  const make=(tag,cls,text)=>{const n=document.createElement(tag);if(cls)n.className=cls;if(text!=null)n.textContent=text;return n;};
  let seq=0;
  const CSS=`
  .modal.set-pop.tw-pop .sheet{width:min(1020px,100%);max-height:min(92vh,900px);max-height:min(92dvh,900px)}
  .modal.set-pop.tw-pop.tw-single .sheet{width:min(860px,100%)}
  .modal.set-pop.tw-pop .sheet>.body{padding-top:4px;gap:14px}
  .tw-steps{list-style:none;margin:0;padding:6px 22px 12px;display:flex;flex-wrap:wrap;gap:6px;flex:none;border-bottom:1px solid var(--line-soft)}
  .tw-steps button{min-height:30px;padding:0 10px 0 4px;border-radius:var(--r-pill);font-size:12.5px;font-weight:500;gap:6px;color:var(--dim);background:transparent;border-color:var(--line-soft)}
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
  .tw-dthread>.ui-working{flex:none;margin:0 0 0 40px}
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
  .tw-field{display:grid;gap:6px;font-size:13px;min-width:0}.tw-field>span{font-weight:500;display:flex;gap:8px}.tw-field output{margin-left:auto;color:var(--dim);font-weight:400;font-variant-numeric:tabular-nums}
  .tw-field select,.tw-field input[type=text]{width:100%;height:38px;font-size:14px}.tw-field input[type=range]{width:100%;accent-color:var(--accent-fill)}
  .tw-check{display:flex;gap:8px;align-items:center;font-size:13px}.tw-check input{width:auto;margin:0}
  .tw-layer{border:1px solid var(--line-soft);border-radius:var(--r-box);padding:10px 12px 12px;margin:0;display:grid;gap:10px;min-width:0}
  .tw-layer legend{font-size:13px;font-weight:600;padding:0 4px}
  .tw-layer-colors{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
  .tw-layer-colors input[type=color]{width:42px;height:34px;padding:3px;border:1px solid var(--line);border-radius:var(--r-input);background:var(--raised);cursor:pointer}
  .tw-layer-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
  .tw-upload{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
  .tw-upload-status{font-size:12.5px;color:var(--dim);margin:0}.tw-upload-status.bad{color:var(--st-failed)}
  .tw-summary{display:grid;gap:4px;margin:0;font-size:13px;border:1px solid var(--line-soft);border-radius:var(--r-box);padding:10px 12px;background:var(--panel)}
  .tw-summary>div{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}.tw-summary dt{color:var(--dim)}.tw-summary dd{margin:0;text-align:right}
  .tw-foot-gap{flex:1}
  .tw-pop .foot2{flex-wrap:wrap}
  /* The preview: a small Haskap drawn with the draft's variables, set on .tw-preview alone. */
  .tw-preview{position:relative;height:330px;overflow:hidden;border:1px solid var(--line);border-radius:var(--r-card);background:var(--bg);color:var(--ink);font-family:var(--tw-body);font-style:var(--tw-body-style,normal);font-size:calc(var(--tw-size,14px) * .82);line-height:1.45;isolation:isolate}
  .tw-fx{position:absolute;inset:0;z-index:0;pointer-events:none}
  .tw-fx-dim{position:absolute;inset:0;background:var(--bg);opacity:0}
  .tw-app{position:relative;z-index:1;display:grid;grid-template-columns:32% minmax(0,1fr);gap:var(--tw-gap,10px);padding:10px;height:100%}
  .tw-side{display:flex;flex-direction:column;gap:6px;padding:10px 8px;border-radius:var(--r-side);border:1px solid transparent;min-width:0;
    background:linear-gradient(135deg,var(--pearl-sheen),transparent 60%),var(--chrome);box-shadow:inset 0 1px 0 var(--pearl-glint),inset 0 -1px 0 var(--pearl-rim-shadow),4px 10px 22px var(--pearl-depth);backdrop-filter:blur(14px) saturate(1.4);-webkit-backdrop-filter:blur(14px) saturate(1.4)}
  .tw-brand{display:flex;align-items:center;gap:6px;font-family:var(--tw-display);font-style:var(--tw-display-style,normal);font-weight:var(--tw-display-weight,400);font-size:17px;line-height:1.1;margin-bottom:4px;white-space:nowrap;overflow:hidden}
  .tw-brand img{width:16px;height:16px;flex:none}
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
  .tw-bubble{align-self:flex-end;max-width:84%;background:var(--bubble-me);border-radius:var(--r-card) var(--r-card) min(4px,var(--r-cap)) var(--r-card);padding:6px 10px}
  .tw-reply{display:flex;gap:6px;align-items:flex-start}
  .tw-said{display:grid;gap:1px;background:var(--raised);border:1px solid var(--line);border-radius:min(4px,var(--r-cap)) var(--r-card) var(--r-card) var(--r-card);padding:5px 9px;max-width:88%}
  .tw-who{font-size:9.5px;color:var(--dim)}
  .tw-av{flex:none;width:20px;height:20px;border-radius:min(50%,var(--r-cap));background:var(--raised);box-shadow:inset 0 0 0 1px var(--line);display:grid;place-items:center}.tw-av img{width:13px;height:13px}
  .tw-card{display:flex;align-items:center;gap:8px;flex-wrap:wrap;background:var(--raised);border:1px solid var(--line-soft);border-radius:var(--r-card);padding:8px 10px}
  .tw-card b{font-weight:600}
  .tw-chip{border:1px solid var(--line);border-radius:var(--r-pill);padding:0 7px;font-size:10px;color:var(--st-completed)}
  .tw-btn{margin-left:auto;background:var(--accent-fill);color:var(--on-accent);border-radius:var(--r-btn);padding:3px 10px;font-weight:600;font-size:11px}
  .tw-composer{margin-top:auto;display:flex;align-items:center;gap:8px;padding:9px 8px 9px 12px;border-radius:var(--r-composer);color:var(--dim);border:1px solid transparent;
    background:linear-gradient(125deg,var(--pearl-sheen),transparent 58%),var(--pearl-glass);box-shadow:inset 0 1px 0 var(--pearl-glint),inset 0 -1px 0 var(--pearl-rim-shadow),3px 10px 22px var(--pearl-depth);backdrop-filter:blur(14px) saturate(1.4);-webkit-backdrop-filter:blur(14px) saturate(1.4)}
  .tw-send{margin-left:auto;flex:none;width:22px;height:22px;border-radius:50%;background:var(--accent-fill);display:grid;place-items:center}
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
  @media(max-width:760px){.tw-layout{grid-template-columns:minmax(0,1fr)}.tw-aside{position:static;order:-1}.tw-preview{height:230px}.tw-colors,.tw-fields{grid-template-columns:minmax(0,1fr)}.tw-styles{grid-template-columns:repeat(2,minmax(0,1fr))}.tw-cards{grid-template-columns:repeat(2,minmax(0,1fr))}.tw-steps .tw-w{display:none}.tw-steps button{padding:0 4px}}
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
  function paintPreview(view,draft,scheme,pictureURL){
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
    // The background, as a still frame.
    const b=draft.background||{effect:'off'},c=b.colors||['#6F8F82','#72709C','#8296B5'],fx=view.fx;
    fx.style.cssText='';fx.replaceChildren();view.dim.style.opacity='0';fx.dataset.effect=b.effect;
    const strength=Math.min(1,(b.intensity??.25)*({aurora:1,silk:1,tide:1.3,bokeh:1.4,custom:2}[b.effect]||1)*1.6);
    if(b.effect==='aurora')fx.style.cssText='background:radial-gradient(ellipse at 25% 30%,'+c[0]+',transparent 55%),radial-gradient(ellipse at 75% 65%,'+c[1]+',transparent 55%),radial-gradient(ellipse at 60% 15%,'+c[2]+',transparent 50%);opacity:'+strength;
    else if(b.effect==='silk')fx.style.cssText='background:conic-gradient(from 210deg at 45% 55%,'+c[0]+','+c[1]+','+c[2]+','+c[0]+');-webkit-mask:radial-gradient(ellipse at 50% 50%,#000 10%,transparent 72%);mask:radial-gradient(ellipse at 50% 50%,#000 10%,transparent 72%);opacity:'+strength*.7;
    else if(b.effect==='tide')fx.style.cssText='background:radial-gradient(140% 38% at 30% 104%,'+c[0]+' 0 60%,transparent 61%),radial-gradient(130% 30% at 75% 104%,'+c[1]+' 0 60%,transparent 61%),radial-gradient(120% 22% at 50% 104%,'+c[2]+' 0 60%,transparent 61%);opacity:'+strength*.8;
    else if(b.effect==='bokeh')fx.style.cssText='background:'+[[14,24,40,0],[40,70,28,1],[60,30,52,2],[82,66,34,0],[28,46,22,2]].map(([x,y,r,i])=>'radial-gradient(circle at '+x+'% '+y+'%,'+c[i]+' 0 '+r+'px,transparent '+(r+10)+'px)').join(',')+';opacity:'+strength*.6;
    // An animation of one's own: the page's own renderer draws it (a still frame, unless the
    // preview is marked data-ab-live), from the checked spec alone.
    else if(b.effect==='custom'&&window.HaskapBackdrop?.customLayers){fx.style.cssText='opacity:'+Math.min(1,strength*.8)+';--ab-speed:'+(Number(b.speed)>=8&&Number(b.speed)<=60?Number(b.speed):24)+'s';fx.append(window.HaskapBackdrop.customLayers(b.custom));}
    else if(b.effect==='image'&&pictureURL){fx.style.cssText='background:center/cover no-repeat url("'+pictureURL+'");filter:blur('+Math.round((b.blur||0)/2)+'px);transform:scale('+(b.blur?1.06:1)+')';view.dim.style.opacity=String((b.dim??30)/100);}
  }
  // A small Haskap as it is today: the sidebar (New conversation, the pages, projects with their
  // conversations and state marks, the bell, Help and Settings), a conversation (your message, Haskap's
  // in its bubble with its name, a finished run) and the message box with its model and voice.
  function buildPreview(){
    const root=make('div','tw-preview');root.setAttribute('aria-hidden','true');root.dataset.part='theme-preview';
    const fx=make('div','tw-fx'),dim=make('div','tw-fx-dim');fx.dataset.part='theme-preview-background';
    const app=make('div','tw-app'),side=make('div','tw-side'),brand=make('div','tw-brand'),logo=make('img');logo.alt='';logo.src='/assets/haskap.png';brand.append(logo,document.createTextNode('Haskap'));
    const nav=make('div','tw-nav');for(const w of ['Catalog','Agents and workflows','Library'])nav.append(make('span',null,w));
    side.append(brand,make('span','tw-new','+ New conversation'),nav,make('span','tw-proj','Projects'));
    for(const [w,mark,on] of [['Tidy the README','tw-mk-open',true],['Fix the login bug','tw-mk-run',false],['Add dark mode','tw-mk-done',false]]){
      const c=make('span','tw-conv'+(on?' on':''));c.append(make('i',mark),make('span',null,w));side.append(c);}
    const foot=make('span','tw-foot');for(const k of ['bell','help','gear'])foot.append(make('i','tw-ic tw-ic-'+k));side.append(foot);
    const main=make('div','tw-main'),bubble=make('div','tw-bubble','Can you tidy up the README?');
    const reply=make('div','tw-reply'),av=make('span','tw-av'),avl=make('img');avl.alt='';avl.src='/assets/haskap.png';av.append(avl);
    const said=make('div','tw-said');said.append(make('span','tw-who','Haskap'),make('span',null,'Done. I fixed two broken links and the install steps.'));reply.append(av,said);
    const card=make('div','tw-card');card.dataset.part='theme-preview-card';card.append(make('b',null,'Run finished'),make('span','tw-chip','Passed'),make('span','tw-btn','Open'));
    const composer=make('div','tw-composer');composer.dataset.part='theme-preview-composer';
    composer.append(make('span','tw-ph','A new idea, a small fix, a big what if…'),make('span','tw-model','Model'),make('span','tw-send'));
    main.append(bubble,reply,card,composer);app.append(side,main);root.append(fx,dim,app);
    return {root,fx,dim};
  }
  // ---------------------------------------------------------------- controls
  function radioCards(name,legend,options,value,onPick,about){
    const fs=make('fieldset','tw-group');fs.append(make('legend',null,legend));const grid=make('div','tw-cards');
    for(const [key,label] of Object.entries(options)){const card=make('label','tw-card-choice'),input=make('input','tw-sr');input.type='radio';input.name=name;input.value=key;input.checked=String(value)===String(key);input.id=name+'-'+key;
      input.onchange=()=>{if(input.checked)onPick(key);};card.append(input,make('b',null,label));if(about?.[key])card.append(make('span',null,about[key]));grid.append(card);}
    fs.append(grid);return fs;
  }
  function slider(label,min,max,step,value,suffix,onInput,id){
    const wrap=make('label','tw-field'),head=make('span',null,label),out=make('output',null,value===undefined?'Default':value+suffix),input=make('input');head.append(out);
    input.type='range';input.min=min;input.max=max;input.step=step;input.value=value===undefined?(min+max)/2:value;input.setAttribute('aria-label',label);if(id)input.id=id;
    input.oninput=()=>{const n=Number(input.value);out.textContent=n+suffix;input.setAttribute('aria-valuetext',n+suffix);onInput(n);};wrap.append(head,input);return wrap;
  }
  function choose(label,options,value,onPick,id){
    const wrap=make('label','tw-field'),select=make('select');wrap.append(make('span',null,label));select.setAttribute('aria-label',label);if(id)select.id=id;
    for(const [key,text] of options){const o=make('option',null,text);o.value=key;select.append(o);}select.value=String(value);select.onchange=()=>onPick(select.value);wrap.append(select);return wrap;
  }
  // The readability checks of one palette: [what, foreground, background].
  function checks(p,A){return [['Text on the background',p.ink,p.background],['Text on panels',p.ink,p.panel],['Secondary text on the background',p.dim,p.background],['Button text on the accent',A.onAccent(p.accent),p.accent],['Links on the background',p.accent,p.background]];}
  // ---------------------------------------------------------------- the pop-up
  // Opens the pop-up. opts.edit: one of the person's themes to change (saved under the same id);
  // opts.from: a theme to start from (a built-in one is copied, never changed); opts.fromCurrent:
  // start from the look in use; opts.only: 'background' for the background page alone.
  // Returns: {close, step(i), draft()} for tests and callers, or null without the appearance module.
  function open(opts={}){
    const A=window.HaskapAppearance,B=window.HaskapBackdrop;if(!A)return null;css();
    const only=opts.only==='background';
    const editing=!only&&opts.edit&&A.resolve(opts.edit)&&!A.resolve(opts.edit).builtin?opts.edit:'';
    const startId=editing||(opts.from&&A.resolve(opts.from)?opts.from:'')||(!opts.fromCurrent&&A.resolve(A.current())?A.current():'');
    const base=only||opts.fromCurrent||!startId?A.currentLook():A.resolve(startId);
    let draft={name:editing?base.name:'',colors:clone(base.colors),style:clone(base.style),text:clone(base.text),material:clone(base.material||{}),background:clone(base.background||{effect:'off'})};
    if(only&&B?.get){const now=B.get();draft.background={effect:now.effect,colors:now.colors,intensity:now.intensity,speed:now.speed,paused:now.paused,image:now.image,dim:now.dim,blur:now.blur,...(now.custom?{custom:clone(now.custom)}:{})};}
    // Describe a theme: what was asked, and what Haskap made of it (made: {model, fixed}).
    let described=opts.made?String(opts.made.described||''):'',made=null;
    let picked=startId||'',scheme=A.mode(),step=only?4:0,sameColors=JSON.stringify(A.paletteOf(draft.colors,'light'))===JSON.stringify(A.paletteOf(draft.colors,'dark')),pictureURL='',pictureKey='',closed=false;
    if(opts.made&&!only){const t=opts.made.theme;draft={name:t.name||'',colors:clone(t.colors),style:{...draft.style,...t.style},text:clone(t.text||{}),material:{},background:clone(t.background||{effect:'off'})};
      sameColors=false;picked='';made={fixed:opts.made.fixed||[]};step=1;}
    const visited=new Set([step]);
    const pop=shell(only?'Background':editing?'Edit '+base.name:'Create a theme',only?'tw-single':'');
    const sheetNode=pop.wrap.querySelector('.sheet');
    const live=make('p','tw-sr');live.setAttribute('role','status');live.setAttribute('aria-live','polite');
    const stepper=make('ol','tw-steps');stepper.setAttribute('aria-label','Steps');stepper.dataset.part='theme-steps';
    const stepButtons=STEPS.map(([id,short,title],i)=>{const li=make('li'),b=make('button');b.type='button';b.id='tw-step-'+id;b.dataset.step=id;
      b.setAttribute('aria-label','Step '+(i+1)+' of '+STEPS.length+': '+title);const n=make('span','tw-n',String(i+1));n.setAttribute('aria-hidden','true');const w=make('span','tw-w',short);w.setAttribute('aria-hidden','true');b.append(n,w);
      b.onclick=()=>go(i);li.append(b);stepper.append(li);return b;});
    const layout=make('div','tw-layout'),controls=make('section','tw-controls');controls.dataset.part='theme-step';
    const aside=make('div','tw-aside'),asideHead=make('div','tw-aside-head'),seg=make('div','tw-seg');seg.setAttribute('role','group');seg.setAttribute('aria-label','Preview in');
    const segButtons={};for(const [key,label] of [['light','Light'],['dark','Dark']]){const b=make('button',null,label);b.type='button';b.id='tw-preview-'+key;b.setAttribute('aria-pressed',String(scheme===key));b.onclick=()=>{scheme=key;paintSeg();render(true);};segButtons[key]=b;seg.append(b);}
    asideHead.append(make('span',null,'Preview'),seg);
    const view=buildPreview();const previewNote=make('p','tw-note');
    aside.append(asideHead,view.root,previewNote);layout.append(controls,aside);
    if(!only)sheetNode.insertBefore(stepper,pop.body);pop.body.append(live,layout);
    const cancel=make('button',null,'Cancel');cancel.type='button';cancel.id='tw-cancel';cancel.onclick=()=>close();
    const gapNode=make('span','tw-foot-gap');
    const back=make('button',null,'Back');back.type='button';back.id='tw-back';back.onclick=()=>go(step-1);
    const next=make('button','primary','Next');next.type='button';next.id='tw-next';next.onclick=()=>go(step+1);
    const saveNew=make('button',null,'Save as a new theme');saveNew.type='button';saveNew.id='tw-save-new';saveNew.onclick=()=>save(true);
    const saveButton=make('button','primary',only?'Use this background':editing?'Save changes':'Save theme');saveButton.type='button';saveButton.id='tw-save';saveButton.onclick=()=>only?useBackground():save(false);
    pop.foot.append(cancel,gapNode,back,next,saveNew,saveButton);
    // Removes the draft picture, if any, and closes.
    // Closing, saved or not: the preview's picture link is let go, and a picture chosen but not
    // saved is removed from this browser.
    function finish(){if(closed)return;closed=true;observer?.disconnect();if(pictureURL)try{URL.revokeObjectURL(pictureURL);}catch(_){}
      if(!saved&&draft.background.image===DRAFT_IMAGE)B?.images?.remove(DRAFT_IMAGE);}
    function close(){finish();pop.close();}
    let saved=false;
    const observer=typeof MutationObserver==='function'?new MutationObserver(()=>{if(!pop.wrap.isConnected)finish();}):null;
    observer?.observe(document.body,{childList:true});
    function paintSeg(){for(const k in segButtons)segButtons[k].setAttribute('aria-pressed',String(scheme===k));}
    // The picture for the preview: the draft's own key, loaded once.
    async function loadPicture(){const key=draft.background.effect==='image'?draft.background.image:'';if(!key||key===pictureKey)return;pictureKey=key;
      const blob=await B?.images?.get(key).catch(()=>null);if(closed||pictureKey!==key)return;if(pictureURL)URL.revokeObjectURL(pictureURL);pictureURL=blob?URL.createObjectURL(blob):'';render(true);}
    function render(previewOnly){
      paintPreview(view,draft,scheme,pictureURL);
      // Making one's own, the preview moves as the background will (still when reduced motion is
      // asked for or Keep it still is on); everywhere else an animation is a still frame.
      const moving=STEPS[step][0]==='background'&&draft.background.effect==='custom'&&!draft.background.paused;
      if(moving)view.fx.setAttribute('data-ab-live','');else view.fx.removeAttribute('data-ab-live');
      previewNote.textContent=(moving?'The preview moves as your animation will. ':ANIMATED.includes(draft.background.effect)?'Animations show as a still frame here. ':'')+(only?'':'Nothing changes until you save.');
      if(draft.background.effect==='image')loadPicture();
      if(previewOnly)return;
      controls.replaceChildren();
      const [id,,title]=STEPS[step];
      const h=make('h4',null,only?'Choose a background':title);h.tabIndex=-1;h.id='tw-heading-'+(++seq);controls.setAttribute('aria-labelledby',h.id);controls.dataset.step=id;controls.append(h);
      if(made&&id!=='style')controls.append(madeBar());
      ({style:stepStyle,colors:stepColors,shape:stepShape,type:stepType,background:stepBackground,name:stepName})[id]();
      stepButtons.forEach((b,i)=>{if(i===step)b.setAttribute('aria-current','step');else b.removeAttribute('aria-current');b.classList.toggle('tw-done',visited.has(i)&&i!==step);});
      back.hidden=only||step===0;next.hidden=only||step===STEPS.length-1;saveButton.hidden=!only&&step!==STEPS.length-1;saveNew.hidden=only||!editing||step!==STEPS.length-1;
    }
    function go(i){if(i<0||i>=STEPS.length||closed)return;step=i;visited.add(i);render();live.textContent='Step '+(i+1)+' of '+STEPS.length+': '+STEPS[i][2];controls.querySelector('h4')?.focus();}
    // A theme made in Describe a theme (openDescribe) opened here to adjust: where it came from.
    function madeBar(){
      const bar=make('div','tw-made');bar.dataset.part='theme-made';
      bar.append(make('span',null,'Made by Haskap from “'+described.slice(0,80)+(described.length>80?'…':'')+'”.'));
      return bar;
    }
    // 1. Start from a style: every theme as a tile, one chosen.
    function stepStyle(){
      controls.append(make('p','tw-lead','Pick the theme closest to what you want. You can change everything on the next pages.'));
      const grid=make('div','tw-styles');grid.setAttribute('role','radiogroup');grid.setAttribute('aria-label','Styles');
      const about=make('p','tw-about');about.setAttribute('aria-live','polite');
      for(const t of A.themes()){const record=A.resolve(t.id);const label=make('label','tw-style'),input=make('input','tw-sr');input.type='radio';input.name='tw-style-'+seq;input.value=t.id;input.id='tw-style-'+t.id;input.checked=picked===t.id;
        input.setAttribute('aria-label',record.label);input.onchange=()=>{if(!input.checked)return;picked=t.id;const r=A.resolve(t.id);Object.assign(draft,{colors:clone(r.colors),style:clone(r.style),text:clone(r.text),material:clone(r.material||{}),background:clone(r.background||{effect:'off'})});
          sameColors=JSON.stringify(A.paletteOf(draft.colors,'light'))===JSON.stringify(A.paletteOf(draft.colors,'dark'));about.textContent=r.label+': '+(t.about||'');render(true);};
        label.append(input,A.preview(record,scheme),make('span','as-theme-name',record.label));grid.append(label);}
      const chosen=picked&&A.themes().find(t=>t.id===picked);about.textContent=chosen?A.resolve(picked).label+': '+chosen.about:'Starting from the look you have now.';
      controls.append(grid,about);
    }
    // 2. Colors, for light and dark, with readability checks.
    function stepColors(){
      controls.append(make('p','tw-lead','Haskap follows your light or dark setting. Give each its own colors, or use one set for both.'));
      const head=make('div','tw-aside-head'),pick=make('div','tw-seg');pick.setAttribute('role','group');pick.setAttribute('aria-label','Colors for');
      for(const [key,label] of [['light','Light mode'],['dark','Dark mode']]){const b=make('button',null,label);b.type='button';b.id='tw-colors-'+key;b.setAttribute('aria-pressed',String(scheme===key));b.disabled=sameColors&&key==='dark';b.onclick=()=>{scheme=key;paintSeg();render();};pick.append(b);}
      const same=make('label','tw-check'),box=make('input');box.type='checkbox';box.id='tw-same-colors';box.checked=sameColors;same.append(box,document.createTextNode('Use the same colors in light and dark'));
      box.onchange=()=>{sameColors=box.checked;if(sameColors){const p=A.paletteOf(draft.colors,scheme);draft.colors={light:clone(p),dark:clone(p)};scheme=scheme==='dark'&&sameColors?'light':scheme;paintSeg();}render();};
      head.append(pick,same);controls.append(head);
      const grid=make('div','tw-colors'),p=A.paletteOf(draft.colors,sameColors?'light':scheme);
      const report=make('ul','tw-checks');report.setAttribute('aria-live','polite');report.dataset.part='theme-contrast';
      for(const [key,label,hint] of COLOR_FIELDS){const wrap=make('label','tw-color'),title=make('span',null,label);if(hint)title.append(make('small',null,' · '+hint));
        const pair=make('div','tw-pair'),color=make('input'),text=make('input'),err=make('span','tw-err');color.type='color';text.type='text';text.maxLength=7;text.spellcheck=false;color.value=p[key];text.value=p[key];
        color.setAttribute('aria-label',label+' color');text.setAttribute('aria-label',label+' color, as a hex code');text.id='tw-color-'+key;err.setAttribute('aria-live','polite');
        const set=value=>{const v=value.toUpperCase();for(const s of sameColors?['light','dark']:[scheme])draft.colors[s]={...A.paletteOf(draft.colors,s),[key]:v};color.value=v;text.value=v;err.textContent='';text.removeAttribute('aria-invalid');paintChecks();render(true);};
        color.oninput=()=>set(color.value);text.oninput=()=>{if(/^#[0-9a-f]{6}$/i.test(text.value))set(text.value);else{text.setAttribute('aria-invalid','true');err.textContent='Use # and six digits or letters A to F, for example #315F74.';}};
        pair.append(color,text);wrap.append(title,pair,err);grid.append(wrap);}
      function paintChecks(){report.replaceChildren();let bad=0;
        for(const s of sameColors?['light']:['light','dark'])for(const [what,fg,bg] of checks(A.paletteOf(draft.colors,s),A)){const ratio=A.contrast(fg,bg),ok=ratio>=4.5;if(ok)continue;bad++;
          const li=make('li');li.append(make('span','tw-warn','⚠'),document.createTextNode((sameColors?'':(s==='light'?'Light: ':'Dark: '))+what+' is hard to read ('+ratio.toFixed(1)+' to 1). Aim for 4.5 to 1 or more.'));report.append(li);}
        if(!bad){const li=make('li');li.append(make('span','tw-ok','✓'),document.createTextNode('Every text color is easy to read on its background.'));report.append(li);}}
      paintChecks();controls.append(grid,make('p','tw-check-note','Readability'),report);
    }
    // 3. Shape: corners, material, borders, shadows and density.
    function stepShape(){
      const C=A.choices();
      controls.append(make('p','tw-lead','How surfaces look: their corners, what they are made of, their outlines and shadows, and how tightly things sit.'));
      controls.append(radioCards('tw-corners','Corners',C.corners,draft.style.corners,v=>{draft.style.corners=v;render();},ABOUT.corners));
      if(draft.style.corners==='rounded')controls.append(slider('Corner size',8,28,1,draft.material.radius,' px',n=>{draft.material.radius=n;render(true);},'tw-radius'));
      controls.append(radioCards('tw-material','Material',C.material,draft.style.material,v=>{draft.style.material=v;render();},ABOUT.material));
      if(draft.style.material==='flat')controls.append(radioCards('tw-composer','Composer',C.composer,draft.style.composer||'page',v=>{draft.style.composer=v;render(true);},ABOUT.composer));
      if(draft.style.material==='opal'){const g=make('div','tw-fields');g.append(slider('Glass see-through',20,95,1,draft.material.opacity,'%',n=>{draft.material.opacity=n;render(true);},'tw-opacity'),slider('Glass blur',0,32,1,draft.material.blur,' px',n=>{draft.material.blur=n;render(true);},'tw-blur'));controls.append(g);}
      controls.append(radioCards('tw-borders','Borders',C.borders,draft.style.borders,v=>{draft.style.borders=v;render(true);},ABOUT.borders));
      controls.append(radioCards('tw-shadows','Shadows',C.shadows,draft.style.shadows,v=>{draft.style.shadows=v;render(true);},ABOUT.shadows));
      controls.append(radioCards('tw-density','Spacing',C.density,draft.text.density||'comfortable',v=>{draft.text.density=v;render(true);},ABOUT.density));
    }
    // 4. Type: fonts, heading weight and sizes.
    function stepType(){
      const C=A.choices(),fonts=A.fonts().map(f=>[f.id,f.label]);
      controls.append(make('p','tw-lead','Every font here is bundled with Haskap, so nothing is fetched from the internet.'));
      const g=make('div','tw-fields');
      g.append(choose('Text font',fonts,draft.text.bodyFont||'geist',v=>{draft.text.bodyFont=v;render(true);},'tw-body-font'),
        choose('Heading font',fonts,draft.text.displayFont||'serif',v=>{draft.text.displayFont=v;render(true);},'tw-display-font'),
        choose('Heading weight',Object.entries(C.displayWeight),draft.text.displayWeight||400,v=>{draft.text.displayWeight=Number(v);render(true);},'tw-display-weight'),
        slider('Text size',13,20,1,draft.text.fontSize,' px',n=>{draft.text.fontSize=n;render(true);},'tw-font-size'),
        slider('Line spacing',1.4,1.9,.05,draft.text.lineHeight,'',n=>{draft.text.lineHeight=n;render(true);},'tw-line-height'),
        slider('Welcome heading size',40,80,1,draft.text.displaySize,' px',n=>{draft.text.displaySize=n;render(true);},'tw-display-size'));
      controls.append(g);
    }
    // 5. Background: none, an animation or a picture.
    function stepBackground(){
      const b=draft.background;b.colors=b.colors||['#6F8F82','#72709C','#8296B5'];
      controls.append(make('p','tw-lead','None is the default. Animations move slowly, stop while the tab is hidden, and stay still when your system asks for reduced motion.'));
      const options=Object.fromEntries(Object.entries(EFFECT_ABOUT).map(([k,[name]])=>[k,name])),about=Object.fromEntries(Object.entries(EFFECT_ABOUT).map(([k,[,text]])=>[k,text]));
      controls.append(radioCards('tw-effect','Background',options,b.effect==='image'&&!b.image?'image':b.effect,v=>{b.effect=v;if(v==='custom'&&!b.custom)b.custom=B?.validateCustom?.(newCustom(b.colors))||newCustom(b.colors);render();},about));
      if(b.effect==='custom')customName(b);
      if(ANIMATED.includes(b.effect)){
        const g=make('div','tw-fields');
        g.append(slider('Strength',0,60,1,Math.round((b.intensity??.25)*100),'%',n=>{b.intensity=n/100;render(true);},'tw-intensity'),slider('One cycle takes',8,60,1,b.speed??24,' seconds',n=>{b.speed=n;render(true);},'tw-speed'));
        for(let i=0;i<3&&b.effect!=='custom';i++){const wrap=make('label','tw-color'),pair=make('div','tw-pair'),color=make('input');color.type='color';color.value=b.colors[i];color.setAttribute('aria-label','Animation color '+(i+1));color.id='tw-effect-color-'+i;color.oninput=()=>{b.colors=[...b.colors];b.colors[i]=color.value.toUpperCase();render(true);};pair.append(color);wrap.append(make('span',null,'Color '+(i+1)),pair);g.append(wrap);}
        const pause=make('label','tw-check'),box=make('input');box.type='checkbox';box.id='tw-paused';box.checked=!!b.paused;box.onchange=()=>{b.paused=box.checked;render(true);};pause.append(box,document.createTextNode('Keep it still (no motion)'));
        controls.append(g,pause);
      }
      if(b.effect==='custom')layerControls(b);
      if(b.effect==='image'){
        const up=make('div','tw-upload'),file=make('input'),choose=make('button',null,b.image?'Choose another picture':'Choose a picture'),state=make('p','tw-upload-status');
        file.type='file';file.accept='image/jpeg,image/png,image/webp';file.className='tw-sr';file.id='tw-picture';file.tabIndex=-1;file.setAttribute('aria-hidden','true');
        choose.type='button';choose.id='tw-choose-picture';choose.onclick=()=>file.click();state.setAttribute('role','status');state.id='tw-picture-status';
        state.textContent=b.image?'Picture ready.':'JPEG, PNG or WebP. Large pictures are made smaller (up to 2560 pixels and 3 MB). It stays on this browser.';
        file.onchange=async()=>{const f=file.files&&file.files[0];if(!f)return;state.classList.remove('bad');state.textContent='Preparing the picture…';
          await usePicture(f,state);file.value='';};
        up.append(choose,file);
        if(b.image){const remove=make('button','link small','Remove picture');remove.type='button';remove.id='tw-remove-picture';remove.onclick=()=>{if(b.image===DRAFT_IMAGE)B?.images?.remove(DRAFT_IMAGE);b.image='';b.effect='off';pictureKey='';render();say('Picture removed.');};up.append(remove);}
        controls.append(up,state);
        if(b.image){const g=make('div','tw-fields');g.append(slider('Dim',0,80,1,b.dim??30,'%',n=>{b.dim=n;render(true);},'tw-dim'),slider('Blur',0,24,1,b.blur??0,' px',n=>{b.blur=n;render(true);},'tw-picture-blur'));controls.append(g);}
      }
    }
    // Make your own: the animation's name (shown in Settings), kept as plain text.
    function customName(b){
      const wrap=make('label','tw-field'),input=make('input');wrap.append(make('span',null,'Animation name'));
      input.type='text';input.maxLength=40;input.id='tw-custom-name';input.value=b.custom.name||'';input.placeholder='For example, Embers';
      input.oninput=()=>{b.custom.name=input.value;};wrap.append(input);controls.append(wrap);
    }
    // Make your own: one to three layers, each a kind, its colors and its numbers, all within the
    // bounds the background module keeps (the sliders cannot leave them; saving checks again).
    function layerControls(b){
      const lim=B?.customLimits?.()||{kinds:{blobs:5,particles:20,waves:3,gradient:1},layers:3,colors:3};
      // Draws the controls again (a kind or a number of colors changed), keeping focus where it was.
      const again=id=>{render();controls.querySelector('#'+id)?.focus();};
      b.custom.layers.forEach((L,i)=>{
        const id='tw-layer-'+i,fs=make('fieldset','tw-layer');fs.dataset.part='custom-layer';fs.append(make('legend',null,'Layer '+(i+1)));
        const g=make('div','tw-fields');
        g.append(choose('Kind',KIND_NAMES,L.kind,v=>{L.kind=v;L.count=Math.min(L.count,lim.kinds[v]);again(id+'-kind');},id+'-kind'),
          choose('Colors',[['1','One'],['2','Two'],['3','Three']].slice(0,lim.colors),String(L.colors.length),v=>{const n=Number(v);L.colors=Array.from({length:n},(_,j)=>L.colors[j]||b.colors[j]||'#8296B5');again(id+'-colors');},id+'-colors'));
        const colors=make('div','tw-layer-colors');
        L.colors.forEach((c,j)=>{const input=make('input');input.type='color';input.value=c;input.id=id+'-color-'+j;input.setAttribute('aria-label','Layer '+(i+1)+' color '+(j+1));
          input.oninput=()=>{L.colors[j]=input.value.toUpperCase();render(true);};colors.append(input);});
        const numbers=make('div','tw-fields');
        if(lim.kinds[L.kind]>1)numbers.append(slider('How many',1,lim.kinds[L.kind],1,L.count,'',n=>{L.count=n;render(true);},id+'-count'));
        numbers.append(slider('Size',1,10,1,L.size,' of 10',n=>{L.size=n;render(true);},id+'-size'),
          slider('Speed',1,10,1,L.speed,' of 10',n=>{L.speed=n;render(true);},id+'-speed'),
          slider('Direction',0,359,1,L.direction,'°',n=>{L.direction=n;render(true);},id+'-direction'),
          slider('Softness',0,10,1,L.softness,' of 10',n=>{L.softness=n;render(true);},id+'-softness'),
          slider('Opacity',5,100,1,L.opacity,'%',n=>{L.opacity=n;render(true);},id+'-opacity'));
        fs.append(g,colors,numbers);
        if(b.custom.layers.length>1){const remove=make('button','link small','Remove layer '+(i+1));remove.type='button';remove.id=id+'-remove';
          remove.onclick=()=>{b.custom.layers.splice(i,1);render();say('Layer '+(i+1)+' removed.');controls.querySelector('#tw-add-layer,#tw-layer-0-kind')?.focus();};fs.append(remove);}
        controls.append(fs);
      });
      const actions=make('div','tw-layer-actions');
      if(b.custom.layers.length<lim.layers){const add=make('button',null,'Add a layer');add.type='button';add.id='tw-add-layer';
        add.onclick=()=>{b.custom.layers.push(newLayer(b.colors));const n=b.custom.layers.length;render();say('Layer '+n+' added.');controls.querySelector('#tw-layer-'+(n-1)+'-kind')?.focus();};actions.append(add);}
      actions.append(make('p','tw-note','Up to '+lim.layers+' layers, the first at the back. Direction: 0° moves right, 90° down, 180° left, 270° up; waves flow left or right, and a gradient starts at that angle.'));
      controls.append(actions);
    }
    // Prepares a chosen file and keeps it as the draft's picture. Returns: true when kept.
    async function usePicture(f,state){
      const words={type:'That file is not a JPEG, PNG or WebP picture.',unreadable:'That picture could not be read.',large:'That picture is too large to keep, even made smaller.'};
      let blob;try{blob=await B.prepareImage(f);}catch(e){state.classList.add('bad');state.textContent=words[e?.reason]||words.unreadable;return false;}
      const kept=await B.images.put(DRAFT_IMAGE,blob).catch(()=>false);
      if(!kept){state.classList.add('bad');state.textContent='This browser is not keeping files for Haskap (its storage is blocked or full), so the picture cannot be used.';return false;}
      draft.background.image=DRAFT_IMAGE;draft.background.effect='image';pictureKey='';render();
      const s=controls.querySelector('#tw-picture-status');if(s){s.textContent='Picture ready ('+Math.round(blob.size/1024)+' KB).';}say('Picture ready.');controls.querySelector('#tw-choose-picture')?.focus();return true;
    }
    // 6. Name and save.
    function stepName(){
      const C=A.choices(),fonts=Object.fromEntries(A.fonts().map(f=>[f.id,f.label]));
      controls.append(make('p','tw-lead',editing?'Saving changes this theme everywhere it is used on this browser.':'Your theme joins the others in Settings and is applied when you save.'));
      const wrap=make('label','tw-field'),input=make('input'),err=make('span','tw-err');wrap.append(make('span',null,'Theme name'));input.type='text';input.maxLength=40;input.id='tw-name';input.value=draft.name;input.placeholder='For example, Evening';input.setAttribute('aria-describedby','tw-name-error');err.id='tw-name-error';err.setAttribute('aria-live','polite');
      input.oninput=()=>{draft.name=input.value;err.textContent='';input.removeAttribute('aria-invalid');};input.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();save(false);}};
      wrap.append(input,err);controls.append(wrap);
      const dl=make('dl','tw-summary');dl.dataset.part='theme-summary';
      const row=(k,v)=>{const d=make('div');d.append(make('dt',null,k),make('dd',null,v));dl.append(d);};
      row('Started from',picked?A.label(picked):'Your current look');row('Material',C.material[draft.style.material]);row('Corners',C.corners[draft.style.corners]);row('Borders and shadows',C.borders[draft.style.borders]+', '+C.shadows[draft.style.shadows].toLowerCase());
      row('Fonts',(fonts[draft.text.bodyFont||'geist']||'Geist')+' and '+(fonts[draft.text.displayFont||'serif']||'Instrument Serif')+' for headings');row('Background',effectName(draft.background));
      controls.append(dl);
      setTimeout(()=>{if(!closed&&step===STEPS.length-1)input.focus();},0);
    }
    // Saves the draft as a theme (a new one, or the one being edited) and applies it.
    async function save(asNew){
      const input=controls.querySelector('#tw-name'),err=controls.querySelector('#tw-name-error');const name=(draft.name||'').trim();
      if(!name){if(step!==STEPS.length-1)go(STEPS.length-1);const i=controls.querySelector('#tw-name'),e=controls.querySelector('#tw-name-error');if(e)e.textContent='Give the theme a name.';i?.setAttribute('aria-invalid','true');i?.focus();return '';}
      if(!editing||asNew){if(A.getPreferences().savedThemes.length>=24){if(err)err.textContent='You have 24 themes already: delete one in Settings first.';return '';}}
      const id=editing&&!asNew?editing:A.newThemeId();const background=clone(draft.background);
      if(background.effect==='image'&&background.image){const key='img-'+id.slice(3);
        if(background.image!==key){const ok=await B?.images?.copy(background.image,key).catch(()=>false);if(!ok){if(err)err.textContent='The picture could not be kept on this browser. Choose None or an animation, or try again.';return '';}background.image=key;}}
      else if(background.effect==='image')background.effect='off';
      const kept=A.saveTheme({id,name,colors:draft.colors,style:draft.style,text:draft.text,material:draft.material,background});
      if(!kept){if(err)err.textContent='That theme could not be saved.';input?.focus();return '';}
      saved=true;if(draft.background.image===DRAFT_IMAGE)B?.images?.remove(DRAFT_IMAGE);
      close();say(name+' theme saved and applied.');return id;
    }
    // The background page alone: applies the chosen background to the look in use.
    async function useBackground(){
      const background=clone(draft.background);
      if(background.effect==='image'){if(!background.image){background.effect='off';}
        else if(background.image===DRAFT_IMAGE){const ok=await B?.images?.copy(DRAFT_IMAGE,CURRENT_IMAGE).catch(()=>false);if(!ok){const s=controls.querySelector('#tw-picture-status');if(s){s.classList.add('bad');s.textContent='The picture could not be kept on this browser.';}return;}background.image=CURRENT_IMAGE;saved=true;B?.images?.remove(DRAFT_IMAGE);}}
      saved=true;B?.apply?.({effect:'off',...background});close();say((background.effect==='off'?'No':effectName(background))+' background in use.');
    }
    render();if(!only)live.textContent='Step 1 of '+STEPS.length+': '+STEPS[0][2];
    setTimeout(()=>{if(!closed)(controls.querySelector('input:checked')||controls.querySelector('h4'))?.focus();},0);
    return {close,step:i=>go(i),draft:()=>clone(draft),usePicture:f=>usePicture(f,controls.querySelector('#tw-picture-status')||make('p')),save,node:sheetNode};
  }
  // ---------------------------------------------------------------- Describe a theme
  // A small pop-up apart from Create a theme (which stays manual), opened with Haskap's own first
  // message (no model call), the message bar at the bottom: you write what you want, Haskap makes one theme (POST /api/appearance/describe, one request each, nothing kept), and
  // each reply shows it. Send more to change it: the words sent in this pop-up go with each request,
  // and are gone once it closes. Save theme keeps it and applies it; Adjust it opens it in Create a
  // theme. Returns: {close, send(text)}.
  function openDescribe(){
    const A=window.HaskapAppearance;if(!A)return null;css();
    const pop=typeof setPop==='function'?setPop('Describe a theme',{part:'theme-describe-pop',cls:'tw-describe-pop'}):sheet('Describe a theme','set-pop tw-describe-pop');
    const sheetNode=pop.wrap.querySelector('.sheet');sheetNode.dataset.part='theme-describe-pop';
    const thread=make('div','tw-dthread np-msgs');thread.dataset.part='theme-describe-thread';thread.setAttribute('aria-live','polite');
    const said=make('p','tw-describe-status');said.id='tw-describe-status';said.setAttribute('role','status');
    // The message box: the page's own composer (page/composer.js), with its voice (the round button
    // talks while the box is empty) and its send arrow; no call, no @ list, no model or approval chip.
    let comp=null,input,send_;
    if(window.HaskapComposer){
      comp=window.HaskapComposer.create({placeholder:'For example: cozy autumn library',label:'Describe a theme',onSend:t=>send(t),
        model:null,call:null,approval:false,voice:true,mentions:()=>Promise.resolve([])});
      comp.el.classList.add('tw-dcomposer');comp.el.dataset.part='theme-describe-composer';
      input=comp.el.querySelector('textarea');send_=comp.el.querySelector('.send');
      pop.body.append(thread,said,comp.el);
    }else{
      const row=make('div','tw-drow');input=make('textarea');send_=make('button','primary','Send');send_.type='button';
      row.append(input,send_);pop.body.append(thread,said,row);
      send_.onclick=()=>send();input.onkeydown=e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();send();}};
    }
    input.id='tw-describe';input.maxLength=400;send_.id='tw-make';
    const cancel=make('button',null,'Close');cancel.type='button';cancel.id='tw-describe-close';
    const adjust=make('button',null,'Adjust it');adjust.type='button';adjust.id='tw-adjust';adjust.disabled=true;
    const keep=make('button','primary','Save theme');keep.type='button';keep.id='tw-save-made';keep.disabled=true;
    const gap=make('span','tw-foot-gap');pop.foot.append(cancel,gap,adjust,keep);
    let asks=[],made=null,making=false,closed=false;
    const close=()=>{if(closed)return;closed=true;if(comp){comp.endVoice?.();comp.destroy?.();}pop.close();};
    cancel.onclick=close;
    // One message, drawn like a conversation with Haskap (page/new_planner.js np-msg): Haskap's in its
    // bubble, its logo beside it and its name inside; the person's on the right. Returns the message's
    // content element.
    const bubble=(who,cls)=>{
      const m=make('div','np-msg tw-dmsg '+who+(cls?' '+cls:''));
      if(who==='me')m.dataset.who='person';else{m.dataset.who='planner';m.dataset.logo='';m.dataset.mark='';m.append(make('div','np-who','Haskap'));}
      const body=make('div','tw-dbody');m.append(body);thread.append(m);thread.scrollTop=thread.scrollHeight;return body;};
    const hello=bubble('haskap');hello.dataset.part='theme-describe-hello';
    hello.textContent='Tell me the look you want: a mood, a place or a few colours, such as a cozy autumn library or neon with sharp corners. I’ll make a theme you can save or adjust, and you can send more to change it. I forget it all once this closes.';
    const modelsLink=()=>{const a=make('a',null,'Open Models');a.href='#settings/models';a.id='tw-open-models';
      a.onclick=e=>{e.preventDefault();close();if(typeof goSection==='function')goSection('models');else location.hash='#settings/models';};return a;};
    // What is sent: the words of this pop-up, the latest last, within the 400 characters a request takes.
    const words=next=>{let all=[...asks,next];let text=all.join('. Then: ');while(text.length>400&&all.length>1){all=all.slice(1);text=all.join('. Then: ');}return text.slice(-400);};
    async function send(text){
      const next=String(text??input.value).trim();if(making||closed)return;
      if(!next){said.textContent='Describe the theme you want first.';input.focus();return;}
      bubble('me').textContent=next;if(comp)comp.clear();else input.value='';said.textContent='';
      const working=typeof uiWorkingLine==='function'?uiWorkingLine('p','Working…'):make('p','ui-working','Working…');working.dataset.part='theme-describe-working';thread.append(working);thread.scrollTop=thread.scrollHeight;making=true;if(comp)comp.setBusy(true);send_.disabled=true;
      let r;try{r=await post('/api/appearance/describe',{description:words(next)});}catch(e){r={error:'Haskap could not be reached. Try again in a moment.'};}
      making=false;working.remove();send_.disabled=false;if(comp)comp.setBusy(false);if(closed)return;
      if(!r||!r.theme){const b=bubble('haskap','problem');b.append((r&&r.error)||'That did not work.');if(r&&r.models)b.append(' ',modelsLink());said.textContent='';input.focus();return;}
      asks.push(next);
      made={theme:r.theme,fixed:r.fixed||[],described:asks.join('. Then: ')};
      const b=bubble('haskap');b.dataset.part='theme-describe-made';
      const own=r.theme.background?.effect==='custom'&&r.theme.background.custom?' It has a background animation of its own, “'+effectName(r.theme.background)+'”.':'';
      b.append(make('span',null,'Here is “'+(r.theme.name||'Your theme')+'”.'+(made.fixed.length?' I made '+made.fixed.length+' colour'+(made.fixed.length>1?'s':'')+' easier to read.':'')+own));
      const view=buildPreview();const t=r.theme;
      paintPreview(view,{name:t.name,colors:t.colors,style:{...A.defaults().style,...t.style},text:t.text||{},material:{},background:t.background||{effect:'off'}},A.mode(),'');
      b.append(view.root);thread.scrollTop=thread.scrollHeight;
      adjust.disabled=keep.disabled=false;said.textContent='Send more to change it, or save it.';say((r.theme.name||'A theme')+' is ready.');input.focus();
    }
    adjust.onclick=()=>{if(!made)return;const m=made;close();open({made:m});};
    keep.onclick=()=>{
      if(!made)return;const t=made.theme;
      if(A.getPreferences().savedThemes.length>=24){said.textContent='You have 24 themes already: delete one in Settings first.';return;}
      const id=A.newThemeId(),background=clone(t.background||{effect:'off'});if(background.effect==='image')background.effect='off';
      const kept=A.saveTheme({id,name:t.name||'My theme',colors:t.colors,style:{...A.defaults().style,...t.style},text:t.text||{},material:{},background});
      if(!kept){said.textContent='That theme could not be saved.';return;}
      close();say((t.name||'The theme')+' saved and applied.');
    };
    setTimeout(()=>input.focus(),0);
    return {close,send};
  }
  window.HaskapThemeWizard=Object.freeze({open,openBackground:()=>open({only:'background'}),openDescribe});
})();
