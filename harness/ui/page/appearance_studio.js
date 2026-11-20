// harness/ui/page/appearance_studio.js
// Purpose: Apply local theme, typography and direct workspace arrangement preferences.
// Used by: Production page assembly and Appearance settings.
// Local Appearance Studio. Preferences affect presentation only; no backend requests.
(() => {
  'use strict';
  const KEY = 'haskap.appearance.v1';
  const COLORS = ['background', 'ink', 'accent', 'panel', 'dim', 'border'];
  const MAP = {background:'--bg', ink:'--ink', accent:'--accent', panel:'--panel', dim:'--dim', border:'--line'};
  const FONTS = {geist:'Geist,system-ui,sans-serif', serif:'"Instrument Serif",Georgia,serif', system:'system-ui,sans-serif', mono:'ui-monospace,SFMono-Regular,Menlo,monospace'};
  const FONT_LABELS={geist:'Geist',serif:'Instrument Serif',system:'System',mono:'System monospace'},FONT_STYLES={serif:'italic'};
  for(const font of Array.isArray(window.HaskapFontCatalog)?window.HaskapFontCatalog:[]){
    if(!font||!/^[a-z][a-z0-9_-]*$/.test(font.id)||typeof font.family!=='string'||/[;{}]/.test(font.family))continue;
    FONTS[font.id]=font.family;FONT_LABELS[font.id]=String(font.label||font.id);FONT_STYLES[font.id]=font.style==='italic'?'italic':'normal';
  }
  // Haskap's one logo, by its whole URL so the server versions it (harness.ui.asset_version):
  // every theme shows it (the theme tiles' small previews too).
  const LOGO='/assets/haskap.png';
  const LIMITS = {fontSize:[14,20], lineHeight:[1.4,1.9], displaySize:[40,80], opacity:[20,95], blur:[0,32], radius:[8,28], sidebarWidth:[220,340]};
  const HIDEABLE=['intro','setup','suggestions','status','tabs','sidebar','composer'];
  const ORDERS = {welcome:['intro','setup','suggestions'], run:['status','tabs']};
  const PRESETS = {
    pearl:['#F3F4F3','#222A29','#354B43','#FBFCFB','#58615F','#D6DCD9'],
    smoke:['#242628','#F0F2F1','#B8CCC2','#303336','#C0C6C3','#4B5350'],
    midnight:['#11151B','#EDF1F7','#ACC4E5','#1C2430','#B2C0D2','#394A60'],
    ocean:['#EAF2F7','#203541','#315C73','#F2F8FC','#516772','#C7D8E2'],
    plum:['#2A2130','#F3EAF5','#D6B3DD','#392E42','#C9B8D1','#614C6C'],
    sand:['#F7F3EC','#39342C','#716044','#FFFBF4','#6C6253','#DDD1BE'],
    forest:['#172A25','#E8F3EB','#ACD6BB','#233B31','#B2CBBE','#406452'],
    slate:['#202830','#EEF2F6','#A9C8D7','#2D3842','#B5C5D0','#485D6C'],
    rose:['#F8EFF1','#462C35','#93576B','#FFF8FA','#775D67','#E2CBD3'],
    amber:['#30271C','#F7EEDC','#E5C185','#403425','#D2BFA3','#6B563B'],
    mono:['#F4F4F4','#242424','#404040','#FFFFFF','#626262','#D5D5D5'],
    contrast:['#080808','#FFFFFF','#FAE65B','#151515','#E0E0E0','#929292']
  };
  const THEME_LABELS={pearl:'Pearl',smoke:'Smoke',midnight:'Midnight',ocean:'Ocean',plum:'Plum',sand:'Sand',forest:'Forest',slate:'Slate',rose:'Rose',amber:'Amber',mono:'Mono',contrast:'Contrast',original:'Original',custom:'Custom'};
  const clone = value => JSON.parse(JSON.stringify(value));
  const defaults = () => ({version:1, palette:'universal', theme:'original', hidden:[], savedThemes:[], colors:{light:{},dark:{}}, text:{}, material:{}, layout:{sidebar:'left',composer:'bottom',welcome:[...ORDERS.welcome],run:[...ORDERS.run]}});
  function validate(raw) {
    const out=defaults(); if(!raw || raw.version!==1) return out;
    for(const mode of ['light','dark']) for(const key of COLORS) {
      const value=raw.colors?.[mode]?.[key]; if(typeof value==='string' && /^#[0-9a-f]{6}$/i.test(value)) out.colors[mode][key]=value.toUpperCase();
    }
    for(const group of ['text','material']) for(const [key,value] of Object.entries(raw[group] || {})) {
      if(LIMITS[key] && typeof value==='number' && Number.isFinite(value)) out[group][key]=Math.min(LIMITS[key][1],Math.max(LIMITS[key][0],value));
    }
    for(const key of ['bodyFont','displayFont']) if(Object.hasOwn(FONTS,raw.text?.[key])) out.text[key]=raw.text[key];
    if(['comfortable','compact','spacious'].includes(raw.text?.density)) out.text.density=raw.text.density;
    if(['left','right'].includes(raw.layout?.sidebar)) out.layout.sidebar=raw.layout.sidebar;
    if(['top','bottom'].includes(raw.layout?.composer)) out.layout.composer=raw.layout.composer;
    for(const group of ['welcome','run']) {
      const order=raw.layout?.[group];
      if(Array.isArray(order) && order.length===ORDERS[group].length && new Set(order).size===order.length && order.every(x=>ORDERS[group].includes(x))) out.layout[group]=[...order];
    }
    out.hidden=Array.isArray(raw.hidden)?[...new Set(raw.hidden.filter(id=>HIDEABLE.includes(id)))]:[];
    // The person's saved theme templates: each holds what a theme may hold, checked as
    // strictly as the live preferences (colors, typography, density, material)
    // and always a name; a broken entry is dropped, never repaired into live values.
    // Built-in themes are never touched, and saved ones live after them.
    out.savedThemes=[];
    if(Array.isArray(raw.savedThemes))for(const entry of raw.savedThemes.slice(0,24)){
      const id=typeof entry?.id==='string'&&/^st-[a-z0-9]{4,48}$/.test(entry.id)?entry.id:'';
      const name=String(entry?.name||'').trim().slice(0,40);
      if(!id||!name)continue;
      const theme={id,name,colors:{light:{},dark:{}},text:{},material:{}};
      for(const scheme of ['light','dark'])for(const key of COLORS){
        const value=entry.colors?.[scheme]?.[key];
        if(typeof value==='string'&&/^#[0-9a-f]{6}$/i.test(value))theme.colors[scheme][key]=value.toUpperCase();
      }
      for(const group of ['text','material'])for(const [key,value] of Object.entries(entry[group]||{})){
        if(LIMITS[key]&&typeof value==='number'&&Number.isFinite(value))theme[group][key]=Math.min(LIMITS[key][1],Math.max(LIMITS[key][0],value));
        else if(group==='text'&&['bodyFont','displayFont'].includes(key)&&Object.hasOwn(FONTS,value))theme.text[key]=value;
        else if(group==='text'&&key==='density'&&['comfortable','compact','spacious'].includes(value))theme.text.density=value;
      }
      out.savedThemes.push(theme);
    }
    // A theme by a name no longer offered (a built-in theme since removed) falls back to the
    // original appearance: its colors went with it. No theme named keeps the colors as custom.
    if(typeof raw.theme==='string'&&!Object.hasOwn(THEME_LABELS,raw.theme)&&!out.savedThemes.some(x=>x.id===raw.theme)){out.theme='original';out.colors={light:{},dark:{}};}
    else out.theme=Object.hasOwn(THEME_LABELS,raw.theme)||out.savedThemes.some(x=>x.id===raw.theme)?raw.theme:'custom';
    const chosen=clone(out.colors[mode()]);out.colors.light=clone(chosen);out.colors.dark=clone(chosen);
    return out;
  }
  let prefs; try { const saved=JSON.parse(localStorage.getItem(KEY)||'null');prefs=validate(saved);if(saved?.version===1&&saved.palette!=='universal')try{localStorage.setItem(KEY,JSON.stringify(prefs));}catch(_){} } catch (_) { prefs=defaults(); }
  let host=null, status=null, drag=null, editing=false, hold=null, visibilityMenu=null, menuOpener=null;
  let chooseLive=null;
  const make=(tag,cls,text)=>{const n=document.createElement(tag); if(cls)n.className=cls;if(text!=null)n.textContent=text;return n;};
  const style=make('style'); style.id='appearance-studio-css'; document.head.append(style);
  const live=make('style'); live.id='appearance-studio-live'; document.head.append(live);
  style.textContent=`
  .appearance-studio{display:grid;gap:28px;margin:24px 0 32px;min-width:0}
  .appearance-studio section{border-top:1px solid var(--line);padding-top:20px;min-width:0}
  .appearance-studio h3{font-size:17px;font-weight:500;margin:0 0 7px}.appearance-studio p{color:var(--dim);font-size:13px;line-height:1.65;margin:0 0 14px;max-width:65ch}
  .as-grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:20px 24px}.as-field{display:grid;gap:8px;min-width:0;font-size:13px}.as-field > span{font-weight:500}.as-field select,.as-field input:not([type=color]):not([type=range]){width:100%;min-height:40px;font-size:14px}
  .as-color{display:flex;align-items:center;gap:12px}.as-color input[type=color]{width:42px;height:40px;padding:3px;border:1px solid var(--line);border-radius:8px;background:var(--raised);flex:none}.as-color input[type=text]{font-family:var(--mono);min-width:0}.as-field input[type=range]{width:100%;accent-color:var(--accent-fill)}
  .as-presets{margin-bottom:24px}.as-grid + .as-inline{margin-top:22px}
  .as-inline{display:flex;align-items:center;flex-wrap:wrap;gap:8px}.as-inline button{min-height:36px;font-size:12px}.as-value{color:var(--dim);font-variant-numeric:tabular-nums;font-weight:400;margin-left:auto}.as-heading{display:flex;align-items:center;gap:12px;justify-content:space-between;margin-bottom:12px}.as-heading h3{margin:0}
  .as-layout-hidden{display:none!important}.as-hidden-button{font-size:12px;min-height:32px;white-space:nowrap}.as-visibility-menu{position:fixed;z-index:1100;min-width:220px;max-width:calc(100vw - 16px);max-height:calc(100dvh - 16px);overflow:auto;padding:6px;background:var(--raised);border:1px solid var(--line);border-radius:12px;box-shadow:var(--shadow-md)}.as-visibility-menu button{display:block;width:100%;text-align:left;border:0;background:none;padding:10px 12px;border-radius:7px;min-height:40px;font-size:13px}.as-visibility-menu button:hover,.as-visibility-menu button:focus-visible{background:var(--panel)}
  .as-state{font-size:12px;color:var(--dim);min-height:20px}.as-invalid:empty{display:none}.as-invalid{color:var(--st-failed);font-size:12px}.as-color input[aria-invalid=true]{border-color:var(--st-failed)!important}
  .as-region-grabbable,.as-shell-grabbable{position:relative;touch-action:pan-y}.as-region-drag{display:inline-flex!important;position:absolute;right:0;top:0;width:24px!important;min-width:24px;max-width:100%;min-height:28px!important;height:28px;padding:4px!important;border:0!important;border-radius:6px;background:transparent!important;color:var(--dim);justify-self:start;align-self:start;opacity:0;visibility:hidden;touch-action:none;user-select:none;-webkit-user-drag:none;cursor:grab;z-index:5;pointer-events:none;box-shadow:none!important}.as-region-drag svg{pointer-events:none;width:13px;height:18px;fill:currentColor}.as-arranging .as-region-drag{opacity:.75;visibility:visible;pointer-events:auto}.as-arranging .as-region-grabbable,.as-arranging .as-shell-grabbable{touch-action:none;user-select:none;cursor:grab}.as-is-dragging,.as-is-dragging *{cursor:grabbing!important}.as-arranging .as-region-grabbable *,.as-arranging .as-shell-grabbable *{user-select:none!important;-webkit-user-select:none!important;-webkit-user-drag:none!important;cursor:grab}.as-drag-origin{opacity:.25}.as-drag-preview{opacity:.92;box-shadow:var(--shadow-md);overflow:hidden}.as-region-drag:focus-visible{opacity:1}.as-region-drag:active{cursor:grabbing}.as-drop-region{outline:2px solid var(--accent);outline-offset:5px}.side>.as-shell-drag{top:13px;right:9px}.composer>.as-shell-drag{top:13px;right:28px}
  .as-grip-holder{position:absolute;top:0;right:0;width:24px;height:28px;list-style:none}.as-arrange-done{position:fixed;right:24px;bottom:24px;z-index:1100;border-radius:999px;padding:0 22px;min-height:42px;background:var(--accent-fill);color:var(--on-accent);border-color:var(--accent-fill);box-shadow:var(--shadow-md)}
  .as-arranging .as-region-grabbable,.as-arranging .as-shell-grabbable{animation:as-wiggle .25s ease-in-out infinite alternate;outline:1px dashed var(--line);outline-offset:3px;transform-origin:50% 50%}.as-arranging .as-shell-grabbable .as-region-grabbable{animation:none}
  @keyframes as-wiggle{from{transform:rotate(-.2deg)}to{transform:rotate(.2deg)}}
  @media(prefers-reduced-motion:reduce){.as-arranging .as-region-grabbable,.as-arranging .as-shell-grabbable{animation:none;transform:none}}

  @media(max-width:860px){.side>.as-shell-drag{display:none!important}.composer>.as-shell-drag{right:20px}}
  .appearance-studio{gap:24px}.appearance-studio .as-overview{border:0;padding-top:0}.as-overview h3{margin:0;font-size:15px}.as-theme-heading{display:flex;align-items:center;justify-content:space-between;gap:16px;margin-bottom:16px}.as-theme-current{font-size:12px;color:var(--dim)}
  .as-theme-previews{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px 12px}.as-theme-tile{display:flex;flex-direction:column;align-items:stretch;gap:7px;padding:0;border:0;background:none!important;min-width:0;border-radius:10px;box-shadow:none}.as-theme-preview{height:84px;border:1px solid var(--line);border-radius:10px;display:flex;align-items:stretch;overflow:hidden;padding:7px;gap:8px;transition:border-color .15s}.as-theme-tile:hover .as-theme-preview{border-color:var(--ink)}.as-theme-tile[aria-pressed=true] .as-theme-preview{outline:2px solid var(--accent);outline-offset:3px}.as-theme-mini-nav{display:flex;flex-direction:column;align-items:center;flex:none;width:27%;padding:5px 4px;gap:4px;border-radius:4px;overflow:hidden}.as-theme-logo{display:block;width:17px;height:17px;object-fit:contain;margin-bottom:3px}.as-theme-nav-line{display:block;height:2px;width:85%;border-radius:2px;opacity:.22}.as-theme-mini-content{display:flex;flex:1;min-width:0;flex-direction:column;gap:5px;padding-top:8px}.as-theme-text-line{display:block;height:3px;border-radius:2px;opacity:.5}.as-theme-accent-line{display:block;width:54%;height:4px;border-radius:2px;margin:3px 0 3px auto}.as-theme-composer{display:block;height:11px;margin-top:auto;border-radius:4px;border:1px solid;opacity:.8}.as-theme-name{font-size:12px;color:var(--ink);text-align:left}.as-theme-tile[aria-pressed=true] .as-theme-name{font-weight:600}
  .as-font-picker{min-width:0;border:1px solid var(--line);border-radius:12px;background:var(--raised);padding:0 16px}.as-font-picker>summary{display:flex;align-items:center;gap:16px;justify-content:space-between;min-height:62px;cursor:pointer;font-size:13px;font-weight:500;list-style:none}.as-font-picker>summary::-webkit-details-marker{display:none}.as-font-current{margin-left:auto;color:var(--dim);font-size:16px;font-weight:400}.as-font-chevron{width:14px;height:14px;flex:none;transition:transform .15s}.as-font-picker[open] .as-font-chevron{transform:rotate(180deg)}.as-font-search{width:100%;min-height:38px;margin-bottom:12px}.as-font-options{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:8px;padding-bottom:16px}.as-font-option{display:flex;flex-direction:column;gap:5px;align-items:flex-start;min-width:0;white-space:normal;text-align:left;padding:11px 12px;border:1px solid var(--line);background:transparent;border-radius:8px}.as-font-option:hover{background:var(--panel)}.as-font-option[aria-pressed=true]{border-color:var(--accent);background:var(--accent-soft)}.as-font-label{font-size:11px;color:var(--dim);font-family:Geist,system-ui,sans-serif;font-style:normal}.as-font-sample{font-size:17px;line-height:1.4}.as-font-empty{color:var(--dim);font-size:13px;padding-bottom:16px}.as-font-option[hidden],.as-font-empty[hidden]{display:none}
  .as-advanced{border:1px solid var(--line);border-radius:12px;padding:0 18px}.as-advanced>summary{padding:15px 0;font-size:13px;font-weight:500;cursor:pointer;color:var(--ink)}.as-advanced-body{display:grid;gap:28px;padding:4px 0 22px}.as-advanced-body>section{margin:0}.as-advanced-body>section:first-child{border:0;padding-top:0}
  /* A saved theme's tile: the built-in tile look, with Rename and Delete under it. */
  .as-theme-mine{display:flex;flex-direction:column;gap:6px;min-width:0}
  .as-theme-mine .as-theme-tile{width:100%}
  .as-theme-manage{display:flex;justify-content:center;gap:10px}
  .as-theme-manage button{min-height:24px;font-size:12px}
  .as-rename{display:flex;gap:6px;align-items:center;width:100%}
  .as-rename input{flex:1 1 auto;min-width:0;min-height:32px;font-size:13px;padding:0 8px}
  .as-save-theme input{flex:1 1 14rem;min-height:36px;font-size:14px}
  .as-invalid{color:var(--st-failed);font-size:12px}
  @media(max-width:620px){.as-grid{grid-template-columns:minmax(0,1fr)}.appearance-studio{gap:24px}.as-theme-previews{grid-template-columns:repeat(3,minmax(0,1fr));gap:14px 10px}.as-theme-preview{height:74px;padding:6px;gap:6px}.as-font-options{grid-template-columns:minmax(0,1fr)}.as-heading{align-items:flex-start}}
  @media(max-width:380px){.as-theme-previews{grid-template-columns:repeat(2,minmax(0,1fr))}}
  @media(prefers-reduced-motion:reduce){.as-theme-preview,.as-font-chevron{transition:none}}
  @media(forced-colors:active){.as-order li.as-drop{outline-color:Highlight}.as-color input[type=color]{border-color:CanvasText}}
  `;
  function mode(){ const explicit=document.documentElement.getAttribute('data-theme');return explicit==='dark'||(!explicit&&window.matchMedia?.('(prefers-color-scheme:dark)').matches)?'dark':'light'; }
  function onAccent(hex){const c=hex.slice(1).match(/../g).map(x=>parseInt(x,16)/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);return (.2126*c[0]+.7152*c[1]+.0722*c[2])>.179?'#111111':'#FFFFFF';}
  function colorCSS(values){let s='';for(const key of COLORS)if(values[key])s+=MAP[key]+':'+values[key]+';';
    
    if(values.panel)s+='--raised:'+values.panel+';--side:'+values.panel+';--bubble-me:'+values.panel+';--code:'+values.panel+';--chrome:'+values.panel+'88;--pearl-glass:'+values.panel+'99;';
    const materialBase=values.panel||values.background;
    if(materialBase){
      const dark=onAccent(values.background||materialBase)==='#FFFFFF';
      s+='--as-material-base:'+materialBase+';--chrome:'+materialBase+'88;--pearl-glass:'+materialBase+'99;';
      s+=dark?'--pearl-atmosphere:rgba(87,100,113,.20);--pearl-cool-light:rgba(72,90,109,.24);--pearl-sheen:rgba(220,230,240,.07);--pearl-rim-shadow:rgba(5,10,15,.32);--pearl-depth:rgba(0,5,10,.30);--pearl-glint:rgba(229,235,241,.25);--chrome-line:rgba(229,235,241,.12);--shadow-sm:0 1px 2px rgba(0,0,0,.4);--shadow-md:0 4px 16px rgba(0,0,0,.35);--shadow-lg:0 8px 32px rgba(0,0,0,.5);'
        :'--pearl-atmosphere:rgba(184,210,194,.52);--pearl-cool-light:rgba(192,211,228,.46);--pearl-sheen:rgba(255,255,255,.40);--pearl-rim-shadow:rgba(83,112,96,.10);--pearl-depth:rgba(39,68,53,.10);--pearl-glint:rgba(255,255,255,.95);--chrome-line:rgba(255,255,255,.85);--shadow-sm:0 3px 10px rgba(32,49,41,.04);--shadow-md:0 14px 38px rgba(37,52,44,.055);--shadow-lg:0 24px 70px rgba(32,49,41,.13);';
    }
    if(values.ink)s+='--code-ink:'+values.ink+';';
    if(values.dim)s+='--faint:'+values.dim+';';
    if(values.border)s+='--line-soft:'+values.border+';';
    if(values.accent)s+='--link:'+values.accent+';--accent-fill:'+values.accent+';--accent-hover:'+values.accent+';--on-accent:'+onAccent(values.accent)+';--accent-soft:'+values.accent+'18;--accent-ring:'+values.accent+'44;';return s;}
  function regionNodes(group){
    if(group==='welcome') {const parent=document.querySelector('[data-part=welcome]');if(!parent)return [];return Array.from(parent.children).filter(n=>['intro','setup','suggestions'].includes(n.dataset.appearanceRegion));}
    return Array.from(document.querySelectorAll('[data-appearance-region=status],[data-appearance-region=tabs]'));
  }
  function reorder(group){const nodes=regionNodes(group);if(nodes.length<2)return; const parent=nodes[0].parentElement;if(!nodes.every(n=>n.parentElement===parent))return;
    const sorted=[...nodes].sort((a,b)=>prefs.layout[group].indexOf(a.dataset.appearanceRegion)-prefs.layout[group].indexOf(b.dataset.appearanceRegion));
    if(nodes.every((n,i)=>n===sorted[i]))return;
    // Move only the declared presentation regions, retaining every node and listener.
    let anchor=nodes[0];for(const node of sorted){if(node===anchor){anchor=anchor.nextSibling;continue;}parent.insertBefore(node,anchor);}
  }
  function apply(){
    const t=prefs.text,m=prefs.material;
    let css=':root:not([data-theme=dark]){'+colorCSS(prefs.colors.light)+'}:root[data-theme=dark]{'+colorCSS(prefs.colors.dark)+'}@media(prefers-color-scheme:dark){:root:not([data-theme=light]){'+colorCSS(prefs.colors.dark)+'}}';
    if(t.bodyFont)css+='body{font-family:'+FONTS[t.bodyFont]+'!important;font-style:'+(FONT_STYLES[t.bodyFont]||'normal')+'!important}';
    if(t.fontSize)css+='body{font-size:'+t.fontSize+'px!important}.msg .txt,.composer textarea,.settings-body p,.settings-body label,.as-field{font-size:'+t.fontSize+'px!important}';
    if(t.lineHeight)css+='body,.msg .txt,.empty .welcome-copy,.settings-body p{line-height:'+t.lineHeight+'!important}';
    if(t.displayFont)css+='.empty h2,.brand,.modal.signin .sheet>h3,.main:has([data-part=welcome])>.hdr .title{font-family:'+FONTS[t.displayFont]+'!important;font-style:'+(FONT_STYLES[t.displayFont]||'normal')+'!important}';
    if(t.displaySize)css+='.empty h2{font-size:clamp(32px,5vw,'+t.displaySize+'px)!important}';
    const density={compact:8,comfortable:14,spacious:21}[t.density];if(density)css+='.conv{padding-top:'+density+'px!important;padding-bottom:'+density+'px!important}.empty .step{padding-top:'+density+'px!important;padding-bottom:'+density+'px!important}.settings-body .pcard{padding:'+density+'px!important}';
    if(m.radius)css+=':root{--r-card:'+m.radius+'px;--r-box:'+m.radius+'px;--r-ctl:'+Math.max(6,m.radius-4)+'px}.side,.composer .box,.sheet,.pcard{border-radius:'+m.radius+'px!important}';
    if(m.blur!==undefined)css+='.side,.composer .box,.modal.signin .sheet{backdrop-filter:blur('+m.blur+'px)!important;-webkit-backdrop-filter:blur('+m.blur+'px)!important}';
    if(m.opacity!==undefined)css+=':root{--as-glass:color-mix(in srgb,var(--as-material-base,var(--raised)) '+m.opacity+'%,transparent)}.side,.composer .box,.modal.signin .sheet{background:var(--as-glass)!important}';
    css+='@media(min-width:861px){';
    if(m.sidebarWidth)css+='.app{grid-template-columns:'+ (prefs.layout.sidebar==='right'?'minmax(0,1fr) '+m.sidebarWidth+'px':m.sidebarWidth+'px minmax(0,1fr)')+'!important}';
    if(prefs.layout.sidebar==='right'){if(!m.sidebarWidth)css+='.app{grid-template-columns:minmax(0,1fr) 246px!important}';css+='.app>.side{grid-column:2;grid-row:1}.app>.main{grid-column:1;grid-row:1}';}css+='}';
    if(prefs.layout.composer==='top')css+='.main>.hdr{order:0}.main>.composer{order:1}.main>.chat{order:2}.main>.actionbar{order:3}';
    css+='@media(prefers-reduced-transparency:reduce),(prefers-contrast:more){.side,.composer .box,.modal.signin .sheet{background:var(--raised)!important;backdrop-filter:none!important;-webkit-backdrop-filter:none!important}}@media(forced-colors:active){.side,.composer .box,.modal.signin .sheet{background:Canvas!important;backdrop-filter:none!important;-webkit-backdrop-filter:none!important}}';
    for(const group of ['welcome','run'])for(const node of regionNodes(group))node.classList.toggle('as-layout-hidden',prefs.hidden.includes(node.dataset.appearanceRegion));
    for(const [id,selector]of [['sidebar','.side'],['composer','.composer']])document.querySelector(selector)?.classList.toggle('as-layout-hidden',prefs.hidden.includes(id));
    if(prefs.hidden.includes('sidebar'))css+='@media(min-width:861px){.app{grid-template-columns:minmax(0,1fr)!important}.app>.main{grid-column:1!important;grid-row:1}}';
    if(live.textContent!==css)live.textContent=css;
    reorder('welcome');reorder('run');
  }
  function grip(label){
    const button=make('button','as-region-drag');button.type='button';button.draggable=false;
    button.setAttribute('aria-label','Drag '+label);button.dataset.appearanceHandle='true';
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 16 20');svg.setAttribute('aria-hidden','true');
    for(const x of [5,11])for(const y of [4,10,16]){const dot=document.createElementNS('http://www.w3.org/2000/svg','circle');dot.setAttribute('cx',x);dot.setAttribute('cy',y);dot.setAttribute('r','1.3');svg.append(dot);}button.append(svg);return button;
  }
  function cancelHold(){if(hold){clearTimeout(hold.timer);hold=null;}}
  function enter(){cancelHold();editing=true;document.documentElement.classList.add('as-arranging');decorate();
    let done=document.querySelector('.as-arrange-done');if(!done){done=make('button','as-arrange-done','Done');done.type='button';done.setAttribute('aria-label','Finish arranging workspace');done.onclick=()=>exit();document.body.append(done);}
    if(status)status.textContent='Arrange workspace. Drag any part of a section, or use a grip’s arrow keys. Press Escape or Done to finish.';
  }
  function focusWorkspaceHeader(){const header=document.querySelector('.hdr');header?.setAttribute('tabindex','-1');header?.focus();}
  function exit(){closeVisibilityMenu(false);cancelHold();editing=false;cancelPointer();document.documentElement.classList.remove('as-arranging');document.querySelector('.as-arrange-done')?.remove();focusWorkspaceHeader();}
  function armHold(event,surface){
    if(editing||event.button>0||event.isPrimary===false)return;
    if(event.target?.closest?.('input,textarea,select,[contenteditable]:not([contenteditable=false])'))return;
    cancelHold();const pending={x:event.clientX,y:event.clientY,surface,timer:null};hold=pending;
    pending.timer=setTimeout(()=>{if(hold!==pending)return;hold=null;if(surface.isConnected===false||window.getSelection?.()?.isCollapsed===false)return;enter();startSurfacePointer(event,surface);},550);
  }
  function moveHold(event){if(hold&&Math.hypot(event.clientX-hold.x,event.clientY-hold.y)>8)cancelHold();}
  const held=new WeakSet();
  function prepareHold(surface){if(held.has(surface))return;held.add(surface);surface.addEventListener('pointerdown',event=>{if(editing)startSurfacePointer(event,surface);else armHold(event,surface);},true);surface.addEventListener('click',event=>{if(editing&&!event.target?.closest?.('.as-region-drag')){event.preventDefault();event.stopPropagation();}},true);}
  document.addEventListener('pointermove',event=>{moveHold(event);movePointer(event);},{passive:false});document.addEventListener('pointerup',event=>{cancelHold();finishPointer(event);},{passive:true});document.addEventListener('pointercancel',()=>{cancelHold();cancelPointer();},{passive:true});
  document.addEventListener('pointerdown',event=>{if(visibilityMenu&&!visibilityMenu.contains(event.target)&&!menuOpener?.contains?.(event.target))closeVisibilityMenu(false);},true);
  document.addEventListener('keydown',event=>{if(event.ctrlKey&&event.shiftKey&&event.key===' '){event.preventDefault();if(editing)exit();else enter();return;}if(event.key==='Escape'&&visibilityMenu){event.preventDefault();closeVisibilityMenu();return;}if(event.key==='Escape'&&editing){event.preventDefault();exit();}});
  function clearDropzones(){document.documentElement.classList.remove('as-is-dragging');}
  function startSurfacePointer(event,surface){
    // Arrangement mode makes the entire surface a drag target, including its controls.
    const id=surface.dataset.appearanceRegion;
    const description=id?{group:ORDERS.welcome.includes(id)?'welcome':'run',id}:{shell:surface.classList.contains('side')?'sidebar':'composer'};
    const corner=event.target?.closest?.('.as-region-drag');
    beginPointer(event,{...description,corner:!!corner},corner||surface);
  }
  function beginPointer(event,description,handle){
    if(!editing||event.button>0||event.isPrimary===false)return;
    closeVisibilityMenu(false);event.preventDefault();event.stopPropagation();handle.focus();cancelHold();
    drag={...description,pointerId:event.pointerId,x:event.clientX,y:event.clientY,moved:false,target:null,initialLayout:JSON.parse(JSON.stringify(prefs.layout)),handle,capture:document.documentElement};
    try{drag.capture.setPointerCapture(event.pointerId);}catch(_){}
  }
  function pointerHit(event){return document.elementFromPoint?.(event.clientX,event.clientY);}
  function movePointer(event){
    if(!drag||drag.pointerId===undefined||event.pointerId!==drag.pointerId)return;
    if(!drag.moved&&Math.hypot(event.clientX-drag.x,event.clientY-drag.y)<5)return;
    event.preventDefault();
    if(!drag.moved){
      drag.moved=true;document.documentElement.classList.add('as-is-dragging');
      const surface=drag.shell?document.querySelector(drag.shell==='sidebar'?'.side':'.composer'):regionNodes(drag.group).find(n=>n.dataset.appearanceRegion===drag.id);
      if(surface?.cloneNode){
        const rect=surface.getBoundingClientRect(),ghost=surface.cloneNode(true);drag.surface=surface;drag.offsetX=drag.x-rect.left;drag.offsetY=drag.y-rect.top;
        for(const node of [ghost,...ghost.querySelectorAll('*')]){node.removeAttribute('id');node.removeAttribute('data-appearance-region');node.removeAttribute('data-appearance-shell');}
        ghost.querySelectorAll('.as-region-drag').forEach(n=>n.remove());ghost.setAttribute('aria-hidden','true');ghost.setAttribute('inert','');ghost.classList.add('as-drag-preview');
        ghost.style.cssText+=';position:fixed!important;z-index:1001!important;pointer-events:none!important;margin:0!important;animation:none!important;transform:none!important;width:'+rect.width+'px!important;height:'+rect.height+'px!important;';
        document.body.append(ghost);drag.ghost=ghost;surface.classList.add('as-drag-origin');
      }
    }
    if(drag.ghost){drag.ghost.style.left=(event.clientX-drag.offsetX)+'px';drag.ghost.style.top=(event.clientY-drag.offsetY)+'px';}
    if(drag.shell){
      const span=drag.shell==='sidebar'?document.documentElement.clientWidth:document.documentElement.clientHeight;
      const coordinate=drag.shell==='sidebar'?event.clientX:event.clientY;
      // A quiet center band keeps a moving surface from flipping under the pointer.
      if(coordinate>span*.44&&coordinate<span*.56)return;
      const position=drag.shell==='sidebar'?(coordinate<span/2?'left':'right'):(coordinate<span/2?'top':'bottom');
      if(prefs.layout[drag.shell]!==position){prefs.layout[drag.shell]=position;apply();}
      return;
    }
    const target=pointerHit(event)?.closest?.('[data-appearance-region]'),id=target?.dataset.appearanceRegion;
    if(!ORDERS[drag.group].includes(id)||id===drag.id)return;
    const list=prefs.layout[drag.group],from=list.indexOf(drag.id),to=list.indexOf(id),rect=target.getBoundingClientRect();
    if(from<to?event.clientY<rect.top+rect.height/2:event.clientY>rect.top+rect.height/2)return;
    list.splice(from,1);list.splice(to,0,drag.id);reorder(drag.group);
  }
  function cancelPointer(restore=true){
    const current=drag;drag=null;clearDropzones();current?.ghost?.remove();current?.surface?.classList.remove('as-drag-origin');
    if(restore&&current?.initialLayout){prefs.layout=current.initialLayout;apply();}
    if(current?.pointerId!==undefined)try{current.capture.releasePointerCapture(current.pointerId);}catch(_){}
  }
  function finishPointer(event){
    if(!drag||drag.pointerId===undefined||event.pointerId!==drag.pointerId)return;
    const current=drag;cancelPointer(false);
    if(current.moved)persist('Layout saved.');
    current.handle.focus();
    if(!current.moved&&current.corner)openVisibilityMenu(current.id||current.shell,current.handle);
  }
  function closeVisibilityMenu(restore=true){
    if(visibilityMenu)uiMenuClose(visibilityMenu);visibilityMenu=null;menuOpener?.setAttribute('aria-expanded','false');if(restore)menuOpener?.focus();menuOpener=null;
  }
  function setHidden(id,hidden){
    if(id==='sidebar'&&hidden&&document.body.classList.contains('nav-open'))document.querySelector('#scrim')?.click?.();
    focusWorkspaceHeader();closeVisibilityMenu(false);
    prefs.hidden=hidden?[...new Set([...prefs.hidden,id])]:prefs.hidden.filter(value=>value!==id);persist((labelOf[id]||id)+(hidden?' hidden.':' shown.'));const announcement=document.querySelector('#announce');if(announcement)announcement.textContent=(labelOf[id]||id)+(hidden?' hidden. Restore it from Hidden sections in the header.':' shown.');
    document.querySelector('.as-hidden-button')?.focus();
  }
  function openVisibilityMenu(id,opener){
    closeVisibilityMenu(false);document.querySelectorAll('.as-visibility-menu').forEach(m=>uiMenuClose(m,{now:true}));menuOpener=opener;opener?.setAttribute('aria-expanded','true');
    const menu=make('div','as-visibility-menu');menu.setAttribute('role','menu');menu.setAttribute('aria-label','Workspace visibility');visibilityMenu=menu;
    const item=(text,action)=>{const button=make('button',null,text);button.type='button';button.setAttribute('role','menuitem');button.onclick=action;menu.append(button);return button;};
    if(id&&editing)item('Hide '+labelOf[id],()=>setHidden(id,true));
    for(const hidden of prefs.hidden)item('Show '+labelOf[hidden],()=>setHidden(hidden,false));
    if(prefs.hidden.length>1)item('Show all hidden sections',()=>{closeVisibilityMenu(false);prefs.hidden=[];persist('All workspace sections shown.');const announcement=document.querySelector('#announce');if(announcement)announcement.textContent='All workspace sections shown.';focusWorkspaceHeader();});
    if(!menu.children.length){closeVisibilityMenu();return;}
    menu.onkeydown=event=>{const buttons=Array.from(menu.children),index=buttons.indexOf(document.activeElement),next=event.key==='ArrowDown'?(index+1)%buttons.length:event.key==='ArrowUp'?(index+buttons.length-1)%buttons.length:event.key==='Home'?0:event.key==='End'?buttons.length-1:null;if(next!==null){event.preventDefault();buttons[next].focus();}else if(event.key==='Tab')closeVisibilityMenu();};
    document.body.append(menu);const rect=opener.getBoundingClientRect();menu.style.left=Math.max(8,Math.min(rect.left,(window.innerWidth||1000)-260))+'px';menu.style.top=Math.max(8,Math.min(rect.bottom+8,(window.innerHeight||800)-menu.getBoundingClientRect().height-8))+'px';uiMenuOpen(menu,opener);menu.children[0].focus();
  }
  function decorate(){
    apply();
    const header=document.querySelector('.hdr');header?.setAttribute('aria-keyshortcuts','Control+Shift+Space');
    if(header){let restore=header.querySelector('.as-hidden-button');if(prefs.hidden.length){if(!restore){restore=make('button','as-hidden-button ghost');restore.type='button';restore.setAttribute('aria-haspopup','menu');restore.onclick=()=>openVisibilityMenu(null,restore);header.append(restore);}restore.textContent='Hidden sections ('+prefs.hidden.length+')';}else restore?.remove();}
    for(const group of ['welcome','run']) for(const region of regionNodes(group)) {
      const id=region.dataset.appearanceRegion;region.classList.add('as-region-grabbable');prepareHold(region);
      const holder=Array.from(region.children).find(n=>n.dataset?.appearanceHandle==='true');let handle=holder?.dataset.appearanceGripHolder?holder.firstChild:holder;
      if(!handle){handle=grip(labelOf[id]);if(region.tagName.toLowerCase()==='ol'){const wrap=make('li','as-grip-holder');wrap.dataset.appearanceHandle='true';wrap.dataset.appearanceGripHolder='true';wrap.setAttribute('role','presentation');wrap.append(handle);region.prepend(wrap);}else region.prepend(handle);}
      handle.onpointerdown=event=>beginPointer(event,{group,id,corner:true},handle);
      handle.setAttribute('aria-haspopup','menu');handle.setAttribute('aria-label','Options for '+labelOf[id]);handle.onclick=event=>{if(event.detail===0&&editing)openVisibilityMenu(id,handle);};
      handle.title='Click for visibility options. Drag to reorder '+labelOf[id]+'. Or focus this grip and press Arrow Up or Arrow Down.';
      handle.ondragstart=e=>e.preventDefault();
      handle.onkeydown=e=>{if(!editing)return;const delta=e.key==='ArrowUp'?-1:e.key==='ArrowDown'?1:0;if(!delta)return;e.preventDefault();move(group,id,prefs.layout[group].indexOf(id)+delta);handle.focus();};

    }
    for(const [kind,selector]of [['sidebar','.side'],['composer','.composer']]){
      const surface=document.querySelector(selector);if(!surface)continue;surface.classList.add('as-shell-grabbable');prepareHold(surface);
      let handle=Array.from(surface.children).find(n=>n.dataset?.appearanceShell===kind);
      if(!handle){handle=grip(kind==='sidebar'?'sidebar':'composer');handle.classList.add('as-shell-drag');handle.dataset.appearanceShell=kind;surface.prepend(handle);}
      handle.onpointerdown=event=>beginPointer(event,{shell:kind,corner:true},handle);
      handle.setAttribute('aria-haspopup','menu');handle.setAttribute('aria-label','Options for '+labelOf[kind]);handle.onclick=event=>{if(event.detail===0&&editing)openVisibilityMenu(kind,handle);};
      handle.title=kind==='sidebar'?'Drag to the left or right edge. Keyboard: Arrow Left or Arrow Right.':'Drag above or below the conversation. Keyboard: Arrow Up or Arrow Down.';
      handle.ondragstart=e=>e.preventDefault();
      handle.onkeydown=e=>{if(!editing)return;const position=kind==='sidebar'?({ArrowLeft:'left',ArrowRight:'right'})[e.key]:({ArrowUp:'top',ArrowDown:'bottom'})[e.key];if(!position)return;e.preventDefault();prefs.layout[kind]=position;persist('Layout saved.');handle.focus();};
    }
  }
  function persist(message='Saved on this browser.'){prefs=validate(prefs);let saved=true;try{localStorage.setItem(KEY,JSON.stringify(prefs));}catch(_){saved=false;}decorate();if(status)status.textContent=saved?message:'Applied for this visit. Browser storage is unavailable.';try{document.dispatchEvent(new CustomEvent('haskap-appearance'));}catch(_){}}
  function field(label){const wrap=make('label','as-field');wrap.append(make('span',null,label));return wrap;}
  function select(label,values,value,change){const wrap=field(label),control=make('select');control.setAttribute('aria-label',label);for(const [key,name] of values){const option=make('option',null,name);option.value=key;control.append(option);}control.value=value;control.onchange=()=>change(control.value);wrap.append(control);return wrap;}
  function range(label,key,group,value,step=1,suffix=''){const wrap=field(label),head=wrap.firstChild,out=make('output','as-value',group==='material'&&prefs[group][key]===undefined?'Default':value+suffix),input=make('input');head.append(out);input.type='range';input.min=LIMITS[key][0];input.max=LIMITS[key][1];input.step=step;input.value=value;input.setAttribute('aria-label',label);input.oninput=()=>{const n=Number(input.value);prefs[group][key]=n;out.textContent=n+suffix;input.setAttribute('aria-valuetext',n+suffix);persist();};wrap.append(input);return wrap;}
  function section(title,description){const sec=make('section');sec.append(make('h3',null,title),make('p',null,description));return sec;}
  const labelOf={intro:'Welcome introduction',setup:'Setup steps',suggestions:'Prompt suggestions',status:'Run status',tabs:'Run tabs',sidebar:'Sidebar',composer:'Composer'};
  function move(group,id,target){const list=prefs.layout[group],from=list.indexOf(id),to=typeof target==='number'?target:list.indexOf(target);if(from<0||to<0||to>=list.length)return;list.splice(from,1);list.splice(to,0,id);persist(labelOf[id]+' moved to position '+(to+1)+'.');}
  function mountBackdrop(container){
    const backdrop=window.HaskapBackdrop;if(!backdrop?.get||!backdrop?.apply)return;
    const sec=section('Background effects','Add a quiet ambient layer behind the workspace, or leave the canvas still. Reduced motion and reduced transparency preferences take priority.');
    const grid=make('div','as-grid'),controls={};
    const effect=select('Background effect',[['off','Off'],['aurora','Aurora'],['silk','Silk']],backdrop.get().effect,v=>backdrop.apply({effect:v}));controls.effect=effect.querySelector('select');grid.append(effect);
    for(const [key,title,min,max,step]of [['intensity','Intensity',0,60,1],['speed','Cycle duration',8,60,1]]){
      const label=field(title),input=make('input'),out=make('output','as-value');input.type='range';input.min=min;input.max=max;input.step=step;input.setAttribute('aria-label',title);label.firstChild.append(out);input.oninput=()=>{const value=Number(input.value);backdrop.apply({[key]:key==='intensity'?value/100:value});};controls[key]={input,out};label.append(input);grid.append(label);
    }
    const paused=make('label','as-inline'),pause=make('input');pause.type='checkbox';pause.setAttribute('aria-label','Pause background motion');pause.onchange=()=>backdrop.apply({paused:pause.checked});paused.append(pause,document.createTextNode('Pause motion'));controls.pause=pause;grid.append(paused);
    const colorgrid=make('div','as-grid');colorgrid.style.marginTop='22px';controls.colors=[];
    for(let i=0;i<3;i++){const label=field('Effect color '+(i+1)),pair=make('div','as-color'),picker=make('input'),hex=make('input'),error=make('span','as-invalid');picker.type='color';hex.type='text';hex.maxLength=7;hex.spellcheck=false;picker.setAttribute('aria-label','Effect color '+(i+1));hex.setAttribute('aria-label','Effect color '+(i+1)+' hex');error.setAttribute('aria-live','polite');const set=value=>{const colors=[...backdrop.get().colors];colors[i]=value;error.textContent='';hex.removeAttribute('aria-invalid');backdrop.apply({colors});};picker.oninput=()=>set(picker.value);hex.oninput=()=>{if(/^#[0-9a-f]{6}$/i.test(hex.value))set(hex.value);else{hex.setAttribute('aria-invalid','true');error.textContent='Use six hex digits, for example #315F74.';}};pair.append(picker,hex);label.append(pair,error);colorgrid.append(label);controls.colors.push({picker,hex});}
    function refresh(){const value=backdrop.get();controls.effect.value=value.effect;controls.intensity.input.value=value.intensity*100;controls.intensity.out.textContent=Math.round(value.intensity*100)+'%';controls.speed.input.value=value.speed;controls.speed.out.textContent=value.speed+' seconds';controls.pause.checked=value.paused;value.colors.forEach((color,i)=>{controls.colors[i].picker.value=color;controls.colors[i].hex.value=color;});}
    sec.append(grid,colorgrid);container.append(sec);refresh();let unsubscribe=null;if(backdrop.subscribe)unsubscribe=backdrop.subscribe(()=>{if(sec.isConnected===false){unsubscribe?.();return;}refresh();});
  }
  function mount(container){host=make('div','appearance-studio');container.append(host);
    const fontOptions=Object.keys(FONTS).map(id=>[id,FONT_LABELS[id]]),editors=[],tiles=[];
    const overview=make('section','as-overview'),heading=make('div','as-theme-heading'),currentTheme=make('span','as-theme-current');heading.append(make('h3',null,'Theme'),currentTheme);overview.append(heading);
    const previews=make('div','as-theme-previews');previews.setAttribute('role','group');previews.setAttribute('aria-label','Themes');
    for(const id of Object.keys(PRESETS)){const button=make('button','as-theme-tile');button.type='button';button.setAttribute('aria-label','Apply '+THEME_LABELS[id]+' theme');const preview=make('span','as-theme-preview'),palette=PRESETS[id];preview.setAttribute('aria-hidden','true');preview.style.background=palette[0];
      const nav=make('span','as-theme-mini-nav');nav.style.background=palette[3];const logo=make('img','as-theme-logo');logo.alt='';logo.src=LOGO;nav.append(logo);
      for(let i=0;i<3;i++){const row=make('span','as-theme-nav-line');row.style.background=palette[1];nav.append(row);}
      const content=make('span','as-theme-mini-content');for(const width of [52,80,65]){const row=make('span','as-theme-text-line');row.style.width=width+'%';row.style.background=palette[1];content.append(row);}
      const accent=make('span','as-theme-accent-line');accent.style.background=palette[2];const composer=make('span','as-theme-composer');composer.style.borderColor=palette[5];composer.style.background=palette[3];content.append(accent,composer);preview.append(nav,content);button.append(preview,make('span','as-theme-name',THEME_LABELS[id]));button.onclick=()=>chooseTheme(id);button.onkeydown=event=>{const index=tiles.findIndex(item=>item.id===id);const to=event.key==='ArrowRight'?Math.min(tiles.length-1,index+1):event.key==='ArrowLeft'?Math.max(0,index-1):event.key==='Home'?0:event.key==='End'?tiles.length-1:null;if(to===null)return;event.preventDefault();tiles[to].button.focus();};tiles.push({id,button});previews.append(button);}
    // The person's saved themes, after every built-in one: the same tile, plus Rename and
    // Delete under it. Built-in themes stay immutable and keep their order; a saved theme
    // restores exactly what was saved (colors, typography, density, material).
    const savedOf=id=>prefs.savedThemes.find(x=>x.id===id)||null;
    const themeLabel=id=>(savedOf(id)||{}).name||THEME_LABELS[id]||'Custom';
    // Redraws the whole studio where it stands (the same as Reset does): new tiles, new fields.
    const rebuild=()=>{const prior=host;mount(container);container.insertBefore(host,prior);prior.remove();};
    function saveTheme(name){
      const theme={id:'st-'+(Date.now().toString(36)+Math.random().toString(36).slice(2,6)),name,
        colors:clone(prefs.colors),text:clone(prefs.text),material:clone(prefs.material)};
      prefs.savedThemes=[...prefs.savedThemes,theme].slice(-24);
      persist(name+' theme saved.');rebuild();
    }
    function renameTheme(id,name){const theme=savedOf(id);if(!theme)return;
      theme.name=name;persist(name+' theme renamed.');rebuild();}
    function deleteTheme(id){const theme=savedOf(id);if(!theme)return;
      prefs.savedThemes=prefs.savedThemes.filter(x=>x.id!==id);
      if(prefs.theme===id)prefs.theme='custom';
      persist(theme.name+' theme deleted.');rebuild();}
    function savedTile(t){
      const mine=make('div','as-theme-mine');mine.dataset.themeId=t.id;
      const button=make('button','as-theme-tile');button.type='button';
      button.setAttribute('aria-label','Apply '+t.name+' theme');
      const at=i=>t.colors.light[COLORS[i]]||PRESETS.pearl[i];
      const preview=make('span','as-theme-preview');
      preview.setAttribute('aria-hidden','true');preview.style.background=at(0);
      const nav=make('span','as-theme-mini-nav');nav.style.background=at(3);
      const logo=make('img','as-theme-logo');logo.alt='';logo.src=LOGO;nav.append(logo);
      for(let i=0;i<3;i++){const row=make('span','as-theme-nav-line');row.style.background=at(1);nav.append(row);}
      const content=make('span','as-theme-mini-content');for(const width of [52,80,65]){const row=make('span','as-theme-text-line');row.style.width=width+'%';row.style.background=at(1);content.append(row);}
      const accent=make('span','as-theme-accent-line');accent.style.background=at(2);const composer=make('span','as-theme-composer');composer.style.borderColor=at(5);composer.style.background=at(3);content.append(accent,composer);preview.append(nav,content);
      button.append(preview,make('span','as-theme-name',t.name));
      button.onclick=()=>chooseTheme(t.id);
      button.onkeydown=event=>{const index=tiles.findIndex(item=>item.id===t.id);const to=event.key==='ArrowRight'?Math.min(tiles.length-1,index+1):event.key==='ArrowLeft'?Math.max(0,index-1):event.key==='Home'?0:event.key==='End'?tiles.length-1:null;if(to===null)return;event.preventDefault();tiles[to].button.focus();};
      tiles.push({id:t.id,button});
      const manage=make('div','as-theme-manage');
      const rename=make('button','link small','Rename');rename.type='button';rename.id='as-rename-'+t.id;rename.setAttribute('aria-label','Rename '+t.name+' theme');
      rename.onclick=()=>{
        const row=make('div','as-rename');const input=make('input');input.type='text';input.maxLength=40;input.value=t.name;input.setAttribute('aria-label','New name for '+t.name+' theme');
        const ok=make('button','primary small','Save');ok.type='button';const no=make('button','small','Cancel');no.type='button';
        const done=keep=>{if(keep){const name=input.value.trim();if(name){renameTheme(t.id,name);return;}}rebuild();};
        ok.onclick=()=>done(true);no.onclick=()=>done(false);
        input.onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();done(true);}else if(e.key==='Escape'){e.preventDefault();e.stopPropagation();done(false);}};
        row.append(input,ok,no);manage.replaceChildren(row);
      };
      const del=make('button','link small','Delete');del.type='button';del.id='as-delete-'+t.id;del.setAttribute('aria-label','Delete '+t.name+' theme');
      del.onclick=()=>deleteTheme(t.id);
      manage.append(rename,del);
      mine.append(button,manage);
      return mine;
    }
    for(const t of prefs.savedThemes)previews.append(savedTile(t));
    overview.append(previews);
    const themes=make('details','as-advanced as-themes'),themeSummary=make('summary',null,'Themes'),themeBody=make('div','as-advanced-body');
    themes.open=true;themes.append(themeSummary,themeBody);themeBody.append(overview);host.append(themes);
    function colorsValue(key){const current=mode();const base={light:PRESETS.pearl,dark:['#141618','#ECEFF1','#D0D7DE','#24272B','#BEC4C9','#464D54']}[current];return prefs.colors[current][key]||base[COLORS.indexOf(key)];}
    function updateTheme(){currentTheme.textContent=themeLabel(prefs.theme);for(const item of tiles)item.button.setAttribute('aria-pressed',String(prefs.theme===item.id));}
    function refreshColors(){for(const control of editors){const value=colorsValue(control.key);control.picker.value=value;control.text.value=value;control.error.textContent='';control.text.removeAttribute('aria-invalid');}updateTheme();}
    chooseLive=chooseTheme;
    function chooseTheme(id){if(id==='custom'){prefs.theme='custom';persist();updateTheme();return;}
      const mine=savedOf(id);
      if(mine){prefs.colors=clone(mine.colors);prefs.text=clone(mine.text);prefs.material=clone(mine.material);prefs.theme=id;persist(mine.name+' theme applied.');refreshColors();return;}
      const chosen=id==='original'?{}:Object.fromEntries(COLORS.map((key,i)=>[key,PRESETS[id][i]]));for(const scheme of ['light','dark'])prefs.colors[scheme]=clone(chosen);prefs.theme=id;persist(THEME_LABELS[id]+' theme applied.');refreshColors();}
    function colorField(key,title,compact=false){const wrap=field(title);if(compact)wrap.className='as-row';const pair=make('div','as-color'),picker=make('input'),text=make('input'),error=make('span','as-invalid');picker.type='color';text.type='text';text.maxLength=7;text.spellcheck=false;picker.setAttribute('aria-label',title+' color');text.setAttribute('aria-label',title+' hex color');error.setAttribute('aria-live','polite');const control={key,picker,text,error};editors.push(control);
      function set(value){for(const scheme of ['light','dark'])prefs.colors[scheme][key]=value;prefs.theme='custom';picker.value=value;text.value=value;error.textContent='';text.removeAttribute('aria-invalid');persist();updateTheme();}
      picker.oninput=()=>set(picker.value);text.oninput=()=>{if(/^#[0-9a-f]{6}$/i.test(text.value))set(text.value);else{text.setAttribute('aria-invalid','true');error.textContent='Use six hex digits, for example #315F74.';}};pair.append(picker,text);wrap.append(pair,error);return wrap;}
    const fontPicker=make('details','as-font-picker'),fontSummary=make('summary'),fontCurrent=make('span','as-font-current');fontSummary.append(make('span',null,'Font'),fontCurrent);const chevron=document.createElementNS('http://www.w3.org/2000/svg','svg');chevron.setAttribute('viewBox','0 0 16 16');chevron.setAttribute('aria-hidden','true');chevron.classList.add('as-font-chevron');const line=document.createElementNS('http://www.w3.org/2000/svg','path');line.setAttribute('d','m4 6 4 4 4-4');line.setAttribute('fill','none');line.setAttribute('stroke','currentColor');line.setAttribute('stroke-width','1.5');chevron.append(line);fontSummary.append(chevron);fontPicker.append(fontSummary);
    const fontSearch=make('input','as-font-search');fontSearch.type='search';fontSearch.placeholder='Find a font';fontSearch.setAttribute('aria-label','Find a font');const fontOptionsGrid=make('div','as-font-options'),fontEmpty=make('div','as-font-empty','No matching fonts.');fontEmpty.hidden=true;fontEmpty.setAttribute('role','status');fontOptionsGrid.setAttribute('role','group');fontOptionsGrid.setAttribute('aria-label','Interface font');const fontButtons=[];
    function updateFont(){const id=prefs.text.bodyFont||'geist';fontCurrent.textContent=FONT_LABELS[id];fontCurrent.style.fontFamily=FONTS[id];fontCurrent.style.fontStyle=FONT_STYLES[id]||'normal';for(const item of fontButtons)item.button.setAttribute('aria-pressed',String(item.id===id));}
    for(const [id,label]of fontOptions){const button=make('button','as-font-option');button.type='button';button.setAttribute('aria-label','Use '+label+' font');button.append(make('span','as-font-label',label));const sample=make('span','as-font-sample','Make room for an idea.');sample.style.fontFamily=FONTS[id];sample.style.fontStyle=FONT_STYLES[id]||'normal';button.append(sample);button.onclick=()=>{prefs.text.bodyFont=id;persist(label+' font applied.');updateFont();fontPicker.open=false;fontSummary.focus();};fontButtons.push({id,label,button});fontOptionsGrid.append(button);}
    fontSearch.oninput=()=>{const query=fontSearch.value.trim().toLocaleLowerCase();let count=0;for(const item of fontButtons){item.button.hidden=!item.label.toLocaleLowerCase().includes(query);if(!item.button.hidden)count++;}fontEmpty.hidden=count>0;};fontPicker.append(fontSearch,fontOptionsGrid,fontEmpty);updateFont();refreshColors();
    const advanced=make('details','as-advanced as-create-theme'),summary=make('summary',null,'Create a theme');advanced.open=true;
    advanced.append(summary);const body=make('div','as-advanced-body');advanced.append(body);body.append(fontPicker);host.append(advanced);
    const colors=section('Custom colors','Adjust any color without changing your layout or font.');const cg=make('div','as-grid');cg.append(colorField('accent','Accent'),colorField('background','Background'),colorField('ink','Text'),colorField('panel','Panels'),colorField('dim','Secondary text'),colorField('border','Borders'));colors.append(cg);body.append(colors);
    const type=section('Typography','Adjust the reading rhythm and welcome heading.');const tg=make('div','as-grid');tg.append(select('Heading font',fontOptions,prefs.text.displayFont||'serif',v=>{prefs.text.displayFont=v;persist();}),range('Text size','fontSize','text',prefs.text.fontSize||14,1,' px'),range('Line height','lineHeight','text',prefs.text.lineHeight||1.6,.05),range('Welcome heading size','displaySize','text',prefs.text.displaySize||68,1,' px'),select('Density',[['compact','Compact'],['comfortable','Comfortable'],['spacious','Spacious']],prefs.text.density||'comfortable',v=>{prefs.text.density=v;persist();}));type.append(tg);body.append(type);
    const material=section('Glass and shape','Adjust the floating surfaces. System accessibility settings take priority.');const mg=make('div','as-grid');mg.append(range('Glass opacity','opacity','material',prefs.material.opacity??50,1,'%'),range('Glass blur','blur','material',prefs.material.blur??24,1,' px'),range('Corner radius','radius','material',prefs.material.radius??19,1,' px'),range('Sidebar width','sidebarWidth','material',prefs.material.sidebarWidth??246,2,' px'));material.append(mg);body.append(material);
    // Save as theme: the appearance as it stands — colors, heading font, typography, density,
    // and material — kept under a name, listed after the built-in themes.
    // Built-in themes are never changed; a saved theme can be renamed or deleted, and
    // restoring it is one press of its tile.
    const keep=section('Save as theme','Keep this appearance as a named theme beside the built-in ones. A saved theme restores its colors, fonts, typography and density; the built-in themes stay unchanged.');
    const krow=make('div','as-inline as-save-theme');
    const kname=make('input');kname.type='text';kname.maxLength=40;kname.id='as-theme-name';kname.setAttribute('aria-label','Theme name');kname.placeholder='Name this theme';
    const kerr=make('span','as-invalid');kerr.id='as-theme-name-error';kerr.setAttribute('aria-live','polite');
    const kbtn=make('button','primary','Save as theme');kbtn.type='button';kbtn.id='as-save-theme';
    kbtn.onclick=()=>{const name=kname.value.trim();
      if(!name){kerr.textContent='Give the theme a name.';kname.setAttribute('aria-invalid','true');return;}
      kerr.textContent='';saveTheme(name);};
    krow.append(kname,kbtn);keep.append(krow,kerr);
    mountBackdrop(body);body.append(keep);refreshColors();
    const foot=make('div','as-inline'),reset=make('button',null,'Reset appearance');reset.type='button';reset.onclick=()=>{prefs=defaults();exit();try{localStorage.removeItem(KEY);}catch(_){}window.HaskapBackdrop?.reset?.();decorate();const priorHost=host;mount(container);container.insertBefore(host,priorHost);priorHost.remove();status.textContent='Original appearance restored.';};foot.append(reset);status=make('div','as-state');status.setAttribute('role','status');status.textContent='Changes apply immediately and save on this browser.';host.append(foot,status);return host;
  }
  // The themes Settings, Voice and look shows as swatches: Original, each built-in one, then the
  // person's saved ones, each with its background and accent; the one in use; and choosing one
  // (through the studio when it is shown, so its tiles and fields follow).
  function themes(){
    const out=[{id:'original',name:THEME_LABELS.original,background:'#F3F4F3',accent:'#394F48'}];
    for(const id of Object.keys(PRESETS))out.push({id,name:THEME_LABELS[id],background:PRESETS[id][0],accent:PRESETS[id][2]});
    for(const t of prefs.savedThemes)out.push({id:t.id,name:t.name,background:t.colors.light.background||PRESETS.pearl[0],accent:t.colors.light.accent||PRESETS.pearl[2]});
    return out;
  }
  function choose(id){
    if(chooseLive&&host&&host.isConnected){chooseLive(id);return;}
    const mine=prefs.savedThemes.find(x=>x.id===id);
    if(mine){prefs.colors=clone(mine.colors);prefs.text=clone(mine.text);prefs.material=clone(mine.material);prefs.theme=id;persist(mine.name+' theme applied.');return;}
    if(id!=='original'&&!PRESETS[id])return;
    const chosen=id==='original'?{}:Object.fromEntries(COLORS.map((key,i)=>[key,PRESETS[id][i]]));
    for(const scheme of ['light','dark'])prefs.colors[scheme]=clone(chosen);prefs.theme=id;persist(THEME_LABELS[id]+' theme applied.');
  }
  window.HaskapAppearance={mount,apply,decorate,enter,exit,validate,defaults,getPreferences:()=>clone(prefs),setPreferences:raw=>{prefs=validate(raw);persist();},move,storageKey:KEY,
    themes,choose,current:()=>prefs.theme};
  apply();
})();
