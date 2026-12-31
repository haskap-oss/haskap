// harness/ui/page/appearance_studio.js
// Purpose: Themes and workspace arrangement. A theme is a whole style: its colors for light and
//   dark, a material (Opal glass, Flat, Solid or Outlined), a corner style (Sharp, Slight,
//   Rounded or Pill), borders, shadows, fonts and text size, density and a background. This
//   module keeps the person's choice on this browser, writes it to the page as CSS variables and
//   attributes on <html> (data-material, data-corners, data-borders, data-shadows), draws the
//   theme tiles in Settings, Voice & look, and keeps the person's own themes.
// Used by: Production page assembly, Settings (index.html drawLookSettings) and the theme
//   pop-up (page/theme_wizard.js, through window.HaskapAppearance).
// Local only: preferences affect presentation, and this module makes no request. When the colours
//   in use change it says so ('haskap-theme' on document); index.html tellTheme tells the server
//   those colours, for the pictures a run draws in the person's theme.
(() => {
  'use strict';
  const KEY = 'haskap.appearance.v1', DRAWN = 'haskap.appearance.drawn';
  const COLORS = ['background', 'ink', 'accent', 'panel', 'dim', 'border'];
  // The colours of graphs and of everything that runs: how a step is going (working, done, waiting for the person,
  // failed), and what a step is part of (at the same time, an agent that leads others, steps that repeat, or only one
  // after another).
  const GRAPH_COLORS = ['working', 'done', 'waiting', 'failed', 'split', 'team', 'loop', 'step'], ALL_COLORS = [...COLORS, ...GRAPH_COLORS];
  // Each built-in theme's, in GRAPH_COLORS' order (but the last: an ordinary step has the theme's secondary text colour,
  // so what is not ordinary stands out). Every one is text that reads at 4.5 to 1 on the theme's background
  // and panels, and the others are told apart with red-green colour blindness too (tests/ui/test_graph_colours_ui.py).
  const GRAPHS = {
    pearl: {light: ['#096284', '#1F5C15', '#7E6717', '#9B404B', '#0A7462', '#775AA8', '#813567'],
      dark: ['#5DC6F9', '#84E0A6', '#DDB558', '#EA7C6C', '#5EB6BA', '#C3A5F8', '#EC83B0']},
    ocean: {light: ['#056EB2', '#007A5A', '#926302', '#8E2731', '#007983', '#745FBA', '#852C64'],
      dark: ['#73BFFE', '#3EC897', '#D59C2B', '#D96C63', '#0EB7D3', '#CCC2FD', '#E983AE']},
    graphite: {light: ['#1265C9', '#056549', '#8E6013', '#A2180E', '#12718C', '#7C4DC0', '#A2266D'],
      dark: ['#73ACFD', '#4BD57E', '#E79A0E', '#FD7267', '#1BC9E9', '#B488FF', '#FA76B1']},
    parchment: {light: ['#0971A5', '#395500', '#8C6403', '#913951', '#0B6767', '#8C559A', '#90430A'],
      dark: ['#5BB5EF', '#A9CE77', '#BF9335', '#E48399', '#38CECE', '#BE83CB', '#EE966B']},
    swiss: {light: ['#0A58EA', '#036245', '#8A5D0F', '#A5020E', '#156E85', '#892ECF', '#BB007A'],
      dark: ['#7EAAFD', '#0CCC74', '#E49B10', '#FE403D', '#01C1EC', '#BA76FE', '#FE72BB']},
    terminal: {light: ['#06797E', '#185D00', '#8D6819', '#AA2645', '#005D83', '#A045B5', '#5C7203'],
      dark: ['#00BEC5', '#64E277', '#E2A200', '#F8645A', '#51C1FD', '#C96DDE', '#AEB503']},
    paper: {light: ['#3C62B5', '#177252', '#875C13', '#8C2538', '#085E63', '#744499', '#A53471'],
      dark: ['#82AAFE', '#7ADB92', '#C18C22', '#EE7E7F', '#07B7D5', '#E5BFFE', '#D575AE']},
    poster: {light: ['#0467C6', '#007F5D', '#966304', '#A30407', '#036E81', '#7E3ECB', '#BF116A'],
      dark: ['#6DAEFE', '#05CF76', '#E49B0A', '#F95746', '#07C9E9', '#B586FF', '#FE78AB']},
    blueprint: {light: ['#036BB8', '#207D5F', '#92640B', '#95232D', '#147A88', '#7B5DC0', '#902D6C'],
      dark: ['#61B0FD', '#3ED9A4', '#E7AA29', '#F07771', '#1FADC1', '#B892FA', '#FEB3DC']},
    neon: {light: ['#0E7781', '#047D00', '#624B02', '#D5265A', '#155FF1', '#7119C2', '#B5048B'],
      dark: ['#07C2D1', '#3EE352', '#B38B00', '#FF7170', '#91B8FD', '#AF78FE', '#FB56C5']}
  };
  const MAP = {background:'--bg', ink:'--ink', accent:'--accent', panel:'--panel', dim:'--dim', border:'--line'};
  const HEX=/^#[0-9a-f]{6}$/i;
  const FONTS = {geist:'Geist,system-ui,sans-serif', serif:'"Instrument Serif",Georgia,serif', system:'system-ui,sans-serif', mono:'ui-monospace,SFMono-Regular,Menlo,monospace'};
  const FONT_LABELS={geist:'Geist',serif:'Instrument Serif',system:T('System'),mono:T('System monospace')},FONT_STYLES={serif:'italic'};
  for(const font of Array.isArray(window.HaskapFontCatalog)?window.HaskapFontCatalog:[]){
    if(!font||!/^[a-z][a-z0-9_-]*$/.test(font.id)||typeof font.family!=='string'||/[;{}]/.test(font.family))continue;
    FONTS[font.id]=font.family;FONT_LABELS[font.id]=String(font.label||font.id);FONT_STYLES[font.id]=font.style==='italic'?'italic':'normal';
  }
  // Haskap's one logo, by its whole URL so the server versions it (harness.ui.asset_version):
  // every theme shows it (the theme tiles' small previews too).
  const LOGO='/assets/haskap-oss.svg';
  const LIMITS = {fontSize:[13,20], lineHeight:[1.4,1.9], displaySize:[40,80], opacity:[20,95], blur:[0,32], radius:[8,28], sidebarWidth:[220,340]};
  // What can be hidden. The sidebar and the message box never can: without them there is no way
  // to reach a conversation or write one.
  const HIDEABLE=['intro','setup','suggestions','status','tabs'];
  const ORDERS = {welcome:['intro','setup','suggestions'], run:['status','tabs']};
  // The choices a theme's shape is made of, with the words Settings shows for them.
  const CHOICES = {
    material:{opal:T('Opal glass'),flat:T('Flat'),solid:T('Solid'),outlined:T('Outlined')},
    corners:{sharp:T('Sharp'),slight:T('Slight'),rounded:T('Rounded'),pill:T('Pill')},
    borders:{none:T('None'),subtle:T('Subtle'),strong:T('Strong')},
    shadows:{none:T('None'),soft:T('Soft'),deep:T('Deep'),hard:T('Hard edge')},
    density:{compact:T('Compact'),comfortable:T('Comfortable'),spacious:T('Spacious')},
    // On a Flat theme: the composer on the page's own color, or raised a step lighter.
    composer:{page:T('Same as the page'),raised:T('Raised')},
    displayWeight:{400:T('Regular'),500:T('Medium'),600:T('Semibold'),700:T('Bold'),800:T('Extra bold')}
  };
  const STYLE_DEFAULT={material:'opal',corners:'rounded',borders:'subtle',shadows:'soft',composer:'page'};
  // The page's own colors (index.html :root), as a palette: what an empty palette means.
  const BASE={light:['#F3F4F3','#222A29','#354B43','#FBFCFB','#58615F','#D6DCD9'],dark:['#141618','#ECEFF1','#D0D7DE','#24272B','#BEC4C9','#464D54']};
  const pal=(light,dark)=>({light:Object.fromEntries(COLORS.map((k,i)=>[k,light[i]])),dark:Object.fromEntries(COLORS.map((k,i)=>[k,(dark||light)[i]]))});
  // The built-in themes, each a real light and a real dark mode. Opal (the pearl glass Haskap
  // started with) is two of them; the others are distinct styles. Each palette is
  // [background, text, accent, panels, secondary text, borders].
  // Variants (the dots under a tile): the theme's own look first, then other accents
  // (accent: [light, dark]) or a warmer or cooler base (tint). Every variant is made readable
  // (variantColors), so an accent that would be hard to read is darkened or lightened.
  const V=(id,name,accent,tint)=>({id,name,...(accent?{accent}:{}),...(tint?{tint}:{})});
  const BUILTIN = [
    {id:'pearl',name:'Opal',about:T('Pearl glass by day, smoky glass by night. Haskap’s original look.'),colors:{light:{},dark:pal(BASE.dark,['#242628','#F0F2F1','#B8CCC2','#303336','#C0C6C3','#4B5350']).dark},style:{...STYLE_DEFAULT},text:{},
      variants:[V('base',T('Mineral')),V('blue',T('Blue'),['#2F5D8A','#9CC3E6']),V('rose',T('Rose'),['#9A3B5A','#E8A3B8']),V('warm',T('Warm pearl'),null,'warm')]},
    {id:'ocean',family:'Opal',name:'Ocean',about:T('Sea-blue glass by day, blue-black glass by night.'),colors:pal(['#EAF2F7','#203541','#315C73','#F2F8FC','#516772','#C7D8E2'],['#11151B','#EDF1F7','#ACC4E5','#1C2430','#B2C0D2','#394A60']),style:{...STYLE_DEFAULT},text:{},
      variants:[V('base',T('Sea')),V('teal',T('Teal'),['#0E6B6B','#7FD6D0']),V('coral',T('Coral'),['#A2412A','#F4A58A']),V('cool',T('Cooler'),null,'cool')]},
    {id:'graphite',name:'Graphite',about:T('Plain white or near-black, light borders, a round composer and a clean sans.'),colors:pal(['#FFFFFF','#0D0D0D','#0D0D0D','#F7F7F7','#5D5D5D','#E3E3E3'],['#212121','#ECECEC','#ECECEC','#2A2A2A','#B4B4B4','#3D3D3D']),style:{material:'flat',corners:'pill',borders:'subtle',shadows:'soft',composer:'raised'},text:{bodyFont:'inter',displayFont:'inter',displayWeight:600,fontSize:15},
      variants:[V('base',T('Black and white')),V('green',T('Green'),['#0F7B5F','#4FD1A5']),V('blue',T('Blue'),['#2563EB','#7AA7FF']),V('orange',T('Orange'),['#C2410C','#FB923C'])]},
    {id:'parchment',name:'Parchment',about:T('Warm cream, serif headings and a clay accent on soft surfaces.'),colors:pal(['#F4F1EA','#2B2A27','#A3492A','#FBF9F4','#615D55','#DDD6C8'],['#262624','#F2F0E8','#D97757','#30302E','#BDB9AE','#4A4843']),style:{material:'solid',corners:'rounded',borders:'subtle',shadows:'soft'},text:{bodyFont:'dmsans',displayFont:'newsreader',displayWeight:500,fontSize:15},
      variants:[V('base',T('Clay')),V('olive',T('Olive'),['#5B6B2A','#B5C77A']),V('ink',T('Ink blue'),['#2E4A7D','#9DB4E6']),V('cool',T('Cooler'),null,'cool')]},
    {id:'swiss',name:'Swiss',about:T('Square corners, black rules, a signal red and a bold sans.'),colors:pal(['#FFFFFF','#000000','#C8001A','#F2F2F2','#474747','#000000'],['#000000','#FFFFFF','#FF4D4D','#121212','#C2C2C2','#FFFFFF']),style:{material:'flat',corners:'sharp',borders:'strong',shadows:'none'},text:{bodyFont:'inter',displayFont:'spacegrotesk',displayWeight:700},
      variants:[V('base',T('Red')),V('blue',T('Blue'),['#0047BB','#5C9DFF']),V('green',T('Green'),['#00704A','#3DDC97'])]},
    {id:'terminal',name:'Terminal',about:T('Square corners and monospace: dark green on pale paper by day, green on black by night.'),colors:pal(['#F3F7F1','#0F2A12','#1E7A32','#FFFFFF','#3D5A3F','#B9CDB7'],['#0B0F0B','#D2F5CE','#4ADE6B','#111811','#93BD8E','#2B3D2A']),style:{material:'outlined',corners:'sharp',borders:'subtle',shadows:'none'},text:{bodyFont:'jetbrainsmono',displayFont:'ibmplexmono',displayWeight:600,fontSize:13,density:'compact'},
      variants:[V('base',T('Green')),V('amber',T('Amber'),['#8A5A00','#FFB000']),V('cyan',T('Cyan'),['#006D77','#5CE1E6'])]},
    {id:'paper',name:'Paper',about:T('Ink on off-white paper: flat, barely rounded, serif text.'),colors:pal(['#FAF8F2','#1A1A1A','#1D3E8F','#F3F0E7','#55514A','#D8D2C4'],['#1B1A18','#ECE8DF','#A3B8F5','#24231F','#B3AEA3','#46433D']),style:{material:'flat',corners:'slight',borders:'subtle',shadows:'none'},text:{bodyFont:'sourceserif',displayFont:'sourceserif',displayWeight:600,fontSize:15,density:'spacious'},
      variants:[V('base',T('Blue ink')),V('red',T('Red ink'),['#9B1C1C','#F28B82']),V('green',T('Green ink'),['#1F5E3A','#8FD3A6']),V('sepia',T('Sepia'),null,'warm')]},
    {id:'poster',name:'Poster',about:T('Bold color, thick outlines, hard shadows and round buttons.'),colors:pal(['#FFF3D6','#1B1035','#C21A5C','#FFFFFF','#4F4366','#1B1035'],['#1B1035','#FFF3D6','#FF7AB0','#2A1C4F','#D2C7E6','#FFF3D6']),style:{material:'solid',corners:'pill',borders:'strong',shadows:'hard'},text:{bodyFont:'outfit',displayFont:'outfit',displayWeight:800},
      variants:[V('base',T('Pink')),V('blue',T('Blue'),['#1D4ED8','#7FB0FF']),V('green',T('Green'),['#0F7A3E','#5EE08F']),V('orange',T('Orange'),['#B4430B','#FF9A5A'])]},
    {id:'blueprint',name:'Blueprint',about:T('Drafting lines: blue ink on pale paper by day, white lines on blueprint blue by night.'),colors:pal(['#EEF4FB','#0B2545','#1F5FBF','#F8FBFF','#3E5675','#9DB7D9'],['#0B2545','#E8F1FF','#8FC1FF','#123360','#B4C8E6','#4C78B0']),style:{material:'outlined',corners:'slight',borders:'subtle',shadows:'none'},text:{bodyFont:'dmsans',displayFont:'ibmplexmono',displayWeight:600},
      variants:[V('base',T('Blue')),V('red',T('Red pencil'),['#B42318','#FF8A80']),V('green',T('Green'),['#13715B','#6EE7C5']),V('cool',T('Cooler'),null,'cool')]},
    {id:'neon',name:'Neon',about:T('Electric color: vivid accents on white by day, glowing on deep violet-black by night.'),colors:pal(['#FAF7FF','#1A0B2E','#A3127A','#FFFFFF','#4E4366','#DCD3F0'],['#0D0A1A','#F2EEFF','#FF4FD8','#17122B','#B9B0D9','#3A2F66']),style:{material:'solid',corners:'rounded',borders:'strong',shadows:'deep'},text:{bodyFont:'jakarta',displayFont:'spacegrotesk',displayWeight:700},
      variants:[V('base',T('Magenta')),V('cyan',T('Cyan'),['#007C91','#3DF2FF']),V('lime',T('Lime'),['#4D7C0F','#B6FF3B']),V('orange',T('Orange'),['#B8430B','#FF8A3D'])]}
  ];
  for(const t of BUILTIN)for(const m of ['light','dark'])GRAPHS[t.id][m].forEach((c,i)=>{t.colors[m][GRAPH_COLORS[i]]=c;});
  const BUILTINS=Object.fromEntries(BUILTIN.map(t=>[t.id,t]));
  // Themes Haskap no longer offers, each to the nearest one it does (a saved choice moves there).
  // Opal Smoke is now Opal's dark mode and Opal Midnight Opal Ocean's.
  const RETIRED={original:'pearl',smoke:'pearl',midnight:'ocean',plum:'ocean',sand:'parchment',forest:'pearl',slate:'ocean',rose:'pearl',amber:'parchment',mono:'paper',contrast:'swiss'};
  const themeName=t=>t?(t.family?t.family+' · '+t.name:t.name):T('Custom');
  const clone = value => JSON.parse(JSON.stringify(value));
  // A right-to-left page: the sidebar's 'left' (the grid's first column) is drawn on the right,
  // the next tile is to the left, and a menu lines up with its opener's right edge.
  const mirrored=()=>document.documentElement?.dir==='rtl';
  // The top bar's buttons that are dragged to either side of it: what each opens opens on that side ('left' is the
  // start, as the sidebar's). SHELLS: everything dragged to an edge, with where it is on the page.
  const SIDED=['workspace','agents'],SHELLS={sidebar:'.side',composer:'.composer',workspace:'.hdr .ws-open',agents:'.hdr .np-here'};
  const defaults = () => ({version:2, theme:'pearl', variant:'base', hidden:[], savedThemes:[], colors:{light:{},dark:{}}, style:{...STYLE_DEFAULT}, text:{}, material:{}, layout:{sidebar:'left',composer:'bottom',workspace:'right',agents:'left',welcome:[...ORDERS.welcome],run:[...ORDERS.run]}});
  function cleanColors(src){const out={light:{},dark:{}};for(const scheme of ['light','dark'])for(const key of ALL_COLORS){const value=src?.[scheme]?.[key];if(typeof value==='string'&&HEX.test(value))out[scheme][key]=value.toUpperCase();}return out;}
  function cleanNumbers(src,keys){const out={};for(const key of keys){const value=src?.[key];if(typeof value==='number'&&Number.isFinite(value))out[key]=Math.min(LIMITS[key][1],Math.max(LIMITS[key][0],value));}return out;}
  function cleanText(src){
    const out=cleanNumbers(src,['fontSize','lineHeight','displaySize']);
    for(const key of ['bodyFont','displayFont'])if(Object.hasOwn(FONTS,src?.[key]))out[key]=src[key];
    if(Object.hasOwn(CHOICES.density,src?.density))out.density=src.density;
    if(Object.hasOwn(CHOICES.displayWeight,String(src?.displayWeight))&&typeof src.displayWeight==='number')out.displayWeight=src.displayWeight;
    return out;
  }
  function cleanStyle(src){const out={};for(const key of Object.keys(STYLE_DEFAULT))out[key]=Object.hasOwn(CHOICES[key],src?.[key])?src[key]:STYLE_DEFAULT[key];return out;}
  // A theme's background, as the background module keeps it (page/ambient_background.js): a
  // ready-made one by name with its settings, or one of the person's own by its item in Yours
  // (a shader's code is never kept in the theme). A removed one (Bokeh, an animation made of
  // layers) loads as None.
  function cleanBackground(src){
    const B=window.HaskapBackdrop;
    if(!src||typeof src!=='object')return {effect:'off'};
    if(B?.validate){const v=B.validate({...src,version:1});const out={};for(const key of ['effect','paused','image','item','name','values','dim','blur'])if(v[key]!==undefined)out[key]=v[key];return out;}
    // Without the background module: a name it offers, else None.
    return {effect:['aurora','silk','tide','fog','clouds','northern'].includes(src.effect)?src.effect:'off'};
  }
  // One theme record (built-in, saved or the wizard's draft), checked as strictly as the live
  // preferences; a broken entry is dropped, never repaired into live values.
  function cleanTheme(entry){
    const id=typeof entry?.id==='string'&&/^st-[a-z0-9]{4,48}$/.test(entry.id)?entry.id:'';
    const name=String(entry?.name||'').trim().slice(0,40);
    if(!id||!name)return null;
    return {id,name,colors:cleanColors(entry.colors),style:cleanStyle(entry.style),text:cleanText(entry.text),material:cleanNumbers(entry.material,['opacity','blur','radius']),background:cleanBackground(entry.background)};
  }
  function lookOf(theme){return {colors:clone(theme.colors),style:{...STYLE_DEFAULT,...clone(theme.style||{})},text:clone(theme.text||{}),material:clone(theme.material||{})};}
  function validate(raw) {
    const out=defaults(); if(!raw || (raw.version!==1&&raw.version!==2)) return out;
    const legacy=raw.version===1;
    out.colors=cleanColors(raw.colors);out.text=cleanText(raw.text);out.style=cleanStyle(raw.style);
    out.material=cleanNumbers(raw.material,['opacity','blur','radius','sidebarWidth']);
    if(['left','right'].includes(raw.layout?.sidebar)) out.layout.sidebar=raw.layout.sidebar;
    if(['top','bottom'].includes(raw.layout?.composer)) out.layout.composer=raw.layout.composer;
    for(const key of SIDED)if(['left','right'].includes(raw.layout?.[key])) out.layout[key]=raw.layout[key];
    for(const group of ['welcome','run']) {
      const order=raw.layout?.[group];
      if(Array.isArray(order) && order.length===ORDERS[group].length && new Set(order).size===order.length && order.every(x=>ORDERS[group].includes(x))) out.layout[group]=[...order];
    }
    out.hidden=Array.isArray(raw.hidden)?[...new Set(raw.hidden.filter(id=>HIDEABLE.includes(id)))]:[];
    // The person's own themes, after the built-in ones (at most 24).
    out.savedThemes=[];
    if(Array.isArray(raw.savedThemes))for(const entry of raw.savedThemes.slice(0,24)){const theme=cleanTheme(entry);if(theme&&!out.savedThemes.some(x=>x.id===theme.id))out.savedThemes.push(theme);}
    let theme=typeof raw.theme==='string'?raw.theme:'custom';
    if(legacy){
      // Version 1 kept one palette for both light and dark.
      if(raw.palette!=='universal'){const chosen=clone(out.colors[mode()]);out.colors={light:clone(chosen),dark:clone(chosen)};}
      // A theme since retired lands on the nearest one offered now, in full; a kept Opal theme
      // takes its new colors (light and dark) and keeps the person's fonts and sizes.
      if(BUILTINS[theme]&&!Object.hasOwn(RETIRED,theme)){out.colors=clone(BUILTINS[theme].colors);out.style=cleanStyle(BUILTINS[theme].style);}
    }
    // A theme since retired (in either version: Opal Smoke and Midnight became the dark modes
    // of Opal and Opal Ocean) lands on the nearest one offered now, in full.
    if(Object.hasOwn(RETIRED,theme)){theme=RETIRED[theme];const width=out.material.sidebarWidth;Object.assign(out,lookOf(BUILTINS[theme]),{material:width===undefined?{}:{sidebarWidth:width}});}
    out.variant=BUILTINS[theme]&&BUILTINS[theme].variants.some(v=>v.id===raw.variant)&&!Object.hasOwn(RETIRED,raw.theme)?raw.variant:'base';
    if(BUILTINS[theme]||out.savedThemes.some(x=>x.id===theme)||theme==='custom')out.theme=theme;
    // A theme by a name never offered (a seasonal one, say) falls back to Opal · Pearl.
    else {out.theme='pearl';Object.assign(out,lookOf(BUILTINS.pearl),{material:{}});if(raw.material?.sidebarWidth)out.material=cleanNumbers(raw.material,['sidebarWidth']);}
    return out;
  }
  let prefs; try { const saved=JSON.parse(localStorage.getItem(KEY)||'null');prefs=validate(saved);if(saved?.version===1)try{localStorage.setItem(KEY,JSON.stringify(prefs));}catch(_){} } catch (_) { prefs=defaults(); }
  let host=null, status=null, drag=null, editing=false, hold=null, visibilityMenu=null, menuOpener=null, lastScheme='', lastColors='', drawn='';
  // Told when the list of themes changes or light and dark swap (the tiles are drawn again).
  const themeWatchers=new Set();
  function changedThemes(){for(const fn of [...themeWatchers])fn();try{document.dispatchEvent(new CustomEvent('haskap-appearance-themes'));}catch(_){}}
  const make=(tag,cls,text)=>{const n=document.createElement(tag); if(cls)n.className=cls;if(text!=null)n.textContent=text;return n;};
  const setVar=(node,name,value)=>{if(node.style.setProperty)node.style.setProperty(name,value);else node.style[name]=value;};
  const style=make('style'); style.id='appearance-studio-css'; document.head.append(style);
  const live=make('style'); live.id='appearance-studio-live'; document.head.append(live);
  // The surfaces a theme's material, borders and shadows reach.
  const SURFACES='.side,.composer .box,.card,.pcard,.set-card,.sheet,.summary';
  style.textContent=`
  .appearance-studio{display:grid;gap:22px;margin:0;min-width:0}
  .appearance-studio section{min-width:0}
  .appearance-studio h3{font-size:15px;font-weight:600;margin:0}.appearance-studio p{color:var(--dim);font-size:13px;line-height:1.6;margin:0;max-width:65ch}
  .as-field{display:grid;gap:8px;min-width:0;font-size:13px}.as-field > span{font-weight:500;display:flex;gap:8px}.as-field input[type=range]{width:100%;accent-color:var(--accent-fill)}
  .as-value{color:var(--dim);font-variant-numeric:tabular-nums;font-weight:400;margin-inline-start:auto}
  .as-inline{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
  .as-layout-hidden{display:none!important}
  .as-arranging .as-layout-ghost{animation:none!important;outline:1px dashed var(--faint)!important;outline-offset:3px}.as-layout-ghost>*:not([data-appearance-handle]){opacity:.38;filter:grayscale(1);pointer-events:none}
  .as-visibility-menu{position:fixed;z-index:1100;min-width:220px;max-width:calc(100vw - 16px);max-height:calc(100dvh - 16px);overflow:auto;padding:6px;background:var(--raised);border:1px solid var(--line);border-radius:var(--r-box);box-shadow:var(--shadow-md)}.as-visibility-menu button{display:block;width:100%;text-align:start;border:0;background:none;padding:10px 12px;border-radius:min(7px,var(--r-cap));min-height:40px;font-size:13px}.as-visibility-menu button:hover,.as-visibility-menu button:focus-visible{background:var(--panel)}
  .as-state{font-size:12px;color:var(--dim);min-height:20px}
  .as-region-grabbable,.as-shell-grabbable{position:relative;touch-action:pan-y}.as-region-drag{display:inline-flex!important;position:absolute;inset-inline-end:0;top:0;width:24px!important;min-width:24px;max-width:100%;min-height:28px!important;height:28px;padding:4px!important;border:0!important;border-radius:min(6px,var(--r-cap));background:transparent!important;color:var(--dim);justify-self:start;align-self:start;opacity:0;visibility:hidden;touch-action:none;user-select:none;-webkit-user-drag:none;cursor:grab;z-index:5;pointer-events:none;box-shadow:none!important}.as-region-drag svg{pointer-events:none;width:13px;height:18px;fill:currentColor}.as-arranging .as-region-drag{opacity:.75;visibility:visible;pointer-events:auto}.as-arranging .as-region-grabbable,.as-arranging .as-shell-grabbable{touch-action:none;user-select:none;cursor:grab}.as-is-dragging,.as-is-dragging *{cursor:grabbing!important}.as-arranging .as-region-grabbable *,.as-arranging .as-shell-grabbable *{user-select:none!important;-webkit-user-select:none!important;-webkit-user-drag:none!important;cursor:grab}.as-drag-origin{opacity:.25}.as-drag-preview{opacity:.92;box-shadow:var(--shadow-md);overflow:hidden}.as-region-drag:focus-visible{opacity:1}.as-region-drag:active{cursor:grabbing}.as-drop-region{outline:2px solid var(--accent);outline-offset:5px}.side>.as-shell-drag{top:13px;inset-inline-end:9px}.composer>.as-shell-drag{top:13px;inset-inline-end:28px}
  .as-grip-holder{position:absolute;top:0;inset-inline-end:0;width:24px;height:28px;list-style:none}.as-arrange-done{position:fixed;inset-inline-end:24px;bottom:24px;z-index:1100;border-radius:var(--r-pill);padding:0 22px;min-height:42px;background:color-mix(in srgb,var(--accent-fill) 55%,transparent);color:var(--on-accent);border:1.5px solid var(--accent-fill);text-shadow:0 1px 2px color-mix(in srgb,var(--accent-fill) 70%,#000);font-weight:650;box-shadow:0 4px 14px color-mix(in srgb,var(--accent-fill) 22%,transparent);transition:background-color .15s}.as-arranging .help-fab{display:none}html[data-help-side=left] .as-arrange-done{left:24px;right:auto}.as-arrange-done:hover,.as-arrange-done:focus-visible{background:var(--accent-fill)}
  .as-arranging .as-region-grabbable,.as-arranging .as-shell-grabbable{animation:as-wiggle .25s ease-in-out infinite alternate;outline:1px dashed var(--line);outline-offset:3px;transform-origin:50% 50%}.as-arranging .as-shell-grabbable .as-region-grabbable{animation:none}
  @keyframes as-wiggle{from{transform:rotate(-.2deg)}to{transform:rotate(.2deg)}}
  @media(prefers-reduced-motion:reduce){.as-arranging .as-region-grabbable,.as-arranging .as-shell-grabbable{animation:none;transform:none}}
  @media(max-width:860px){.side>.as-shell-drag{display:none!important}.composer>.as-shell-drag{inset-inline-end:20px}}
  /* The theme tiles: each a small Haskap drawn in that theme's colors, corners, material and heading font. */
  .as-theme-heading{display:flex;align-items:baseline;justify-content:space-between;gap:16px;margin-bottom:14px}.as-theme-current{font-size:12px;color:var(--dim)}
  .as-theme-previews{display:grid;grid-template-columns:repeat(auto-fill,minmax(128px,1fr));gap:16px 12px}
  .as-theme-tile{display:flex;flex-direction:column;align-items:stretch;gap:7px;padding:0;border:0;background:none!important;min-width:0;min-height:0;border-radius:min(10px,var(--r-cap));box-shadow:none;font-weight:400}
  .as-theme-preview{position:relative;height:88px;border:1px solid var(--line);border-radius:min(10px,var(--r-cap));display:flex;align-items:stretch;overflow:hidden;padding:7px;gap:7px;background:var(--tp-bg);transition:border-color .15s}
  .as-theme-tile:hover .as-theme-preview{border-color:var(--ink)}.as-theme-tile[aria-pressed=true] .as-theme-preview,.as-theme-tile[aria-checked=true] .as-theme-preview{outline:2px solid var(--accent);outline-offset:3px}
  .as-theme-mini-nav{display:flex;flex-direction:column;align-items:center;flex:none;width:27%;padding:5px 4px;gap:4px;border-radius:var(--tp-r);overflow:hidden;background:var(--tp-panel);border:1px solid transparent}
  .as-theme-preview[data-material=opal] .as-theme-mini-nav{background:linear-gradient(135deg,var(--tp-sheen,rgba(255,255,255,.34)),transparent 62%),var(--tp-panel);box-shadow:inset 0 1px 0 var(--tp-glint,rgba(255,255,255,.55)),inset 0 0 0 1px var(--tp-edge,transparent),2px 4px 8px rgba(0,0,0,.10)}
  .as-theme-preview[data-material=solid] .as-theme-mini-nav{border-color:var(--tp-line)}
  .as-theme-preview[data-material=outlined] .as-theme-mini-nav{background:transparent;border-color:var(--tp-line)}
  .as-theme-preview[data-borders=strong] .as-theme-mini-nav,.as-theme-preview[data-borders=strong] .as-theme-composer{border-color:var(--tp-ink)}
  .as-theme-preview[data-shadows=hard] .as-theme-composer,.as-theme-preview[data-shadows=hard] .as-theme-mini-nav{box-shadow:2px 2px 0 var(--tp-ink)}
  .as-theme-logo{display:block;width:17px;height:17px;object-fit:contain;margin-bottom:3px}
  .as-theme-nav-line{display:block;height:2px;width:85%;border-radius:var(--tp-r);opacity:.25;background:var(--tp-ink)}
  .as-theme-mini-content{display:flex;flex:1;min-width:0;flex-direction:column;gap:4px}
  .as-theme-aa{display:block;font-family:var(--tp-display);font-style:var(--tp-display-style,normal);font-weight:var(--tp-display-weight,400);font-size:17px;line-height:1.05;color:var(--tp-ink);white-space:nowrap;overflow:hidden}
  .as-theme-text-line{display:block;height:3px;border-radius:var(--tp-r);opacity:.45;background:var(--tp-ink)}
  .as-theme-accent-line{display:block;width:46%;height:7px;border-radius:var(--tp-rb);margin-block:1px;margin-inline:auto 0;background:var(--tp-accent)}
  .as-theme-composer{display:block;height:13px;margin-top:auto;border-radius:var(--tp-rc);border:1px solid var(--tp-line);background:var(--tp-panel)}
  .as-theme-preview[data-material=flat] .as-theme-composer{background:var(--tp-bg)}
  .as-theme-preview[data-material=outlined] .as-theme-composer{background:transparent}
  .as-theme-name{font-size:12px;color:var(--ink);text-align:start;overflow-wrap:anywhere}.as-theme-tile[aria-pressed=true] .as-theme-name,.as-theme-tile[aria-checked=true] .as-theme-name{font-weight:600}
  .as-theme-mine,.as-theme-built{display:flex;flex-direction:column;gap:6px;min-width:0}
  .as-variants{display:flex;flex-wrap:wrap;gap:6px;align-items:center;min-height:20px}
  .as-variant-dot{width:20px;height:20px;min-width:20px;min-height:20px;padding:0;border-radius:min(50%,var(--r-cap));border:1px solid var(--line);background:linear-gradient(135deg,var(--vd-b) 0 45%,var(--vd-a) 45%);box-shadow:none}
  .as-variant-dot:hover:not(:disabled){border-color:var(--ink);background:linear-gradient(135deg,var(--vd-b) 0 45%,var(--vd-a) 45%)}
  .as-variant-dot[aria-pressed=true]{outline:2px solid var(--accent);outline-offset:2px}
  @media(forced-colors:active){.as-variant-dot[aria-pressed=true]{outline-color:Highlight}}
  .as-theme-mine .as-theme-tile,.as-theme-built .as-theme-tile{width:100%}
  .as-theme-manage{display:flex;flex-wrap:wrap;gap:4px 10px}
  .as-theme-manage button{min-height:24px;font-size:12px}
  .as-theme-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:18px}
  .as-graph-dots{display:inline-flex;gap:5px;margin-top:5px}.as-graph-dots i{width:18px;height:12px;border-radius:min(4px,var(--r-cap));border:1.5px solid var(--k);background:color-mix(in srgb,var(--k) 16%,var(--raised))}
  .as-row{display:flex;align-items:center;flex-wrap:wrap;gap:8px 14px;border-top:1px solid var(--line-soft);padding-top:16px}
  .as-row .as-grow{flex:1 1 220px;min-width:0}.as-row .as-grow b{font-weight:500;display:block}.as-row .as-grow span{font-size:12.5px;color:var(--dim)}
  .as-row .as-field{flex:1 1 240px}
  @media(max-width:620px){.as-theme-previews{grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 10px}.as-theme-preview{height:80px;padding:6px;gap:6px}}
  @media(prefers-reduced-motion:reduce){.as-theme-preview{transition:none}}
  @media(forced-colors:active){.as-theme-tile[aria-pressed=true] .as-theme-preview{outline-color:Highlight}}
  /* Opal glass at night: a fine light edge and a soft sheen, so the glass reads on a dark page. */
  @media(prefers-color-scheme:dark){:root:not([data-theme=light])[data-material=opal] :is(.side,.composer .box){box-shadow:inset 0 0 0 1px var(--chrome-line),inset 0 1px 0 var(--pearl-glint),8px 18px 40px var(--pearl-depth)}}
  :root[data-theme=dark][data-material=opal] :is(.side,.composer .box){box-shadow:inset 0 0 0 1px var(--chrome-line),inset 0 1px 0 var(--pearl-glint),8px 18px 40px var(--pearl-depth)}
  :root[data-material=opal] :is(.side[data-tone=dark],.composer[data-tone=dark] .box){box-shadow:inset 0 0 0 1px var(--chrome-line),inset 0 1px 0 var(--pearl-glint),8px 18px 40px var(--pearl-depth)}
  /* Materials. Opal glass is the page's own look (index.html); the others take the glass away. */
  :root[data-material]:not([data-material=opal]) :is(.side,.composer .box,.modal.signin .sheet,.hdr .menu){backdrop-filter:none!important;-webkit-backdrop-filter:none!important}
  :root[data-material]:not([data-material=opal]) .side{background:var(--side);border:1px solid transparent;box-shadow:var(--surface-shadow,none)}
  :root[data-material]:not([data-material=opal]) .composer .box,:root[data-material]:not([data-material=opal]) .composer .box:focus-within{background:var(--raised);border:1px solid var(--line);box-shadow:var(--surface-shadow,none)}
  :root[data-material]:not([data-material=opal]) :is(.card,.pcard,.set-card,.sheet,.summary){box-shadow:var(--surface-shadow,none)}
  :root[data-material]:not([data-material=opal]) .modal.signin .sheet{background:var(--raised);border:1px solid var(--line);box-shadow:var(--surface-shadow,none)}
  :root[data-material=flat]:not([data-material=opal]) .composer .box,:root[data-material=flat]:not([data-material=opal]) .composer .box:focus-within{background:var(--composer-fill,var(--bg))}
  :root[data-material=flat]:not([data-material=opal]) .side{box-shadow:none}
  :root[data-material=solid]:not([data-material=opal]) .side{background:var(--raised);border-color:var(--line-soft)}
  :root[data-material=outlined] :is(${SURFACES}),:root[data-material=outlined] .composer .box:focus-within{background:var(--bg);border:1px solid var(--line)}
  :root[data-material=outlined] .msg.me .txt{background:transparent;border:1px solid var(--line)}
  :root[data-shadows=soft],:root[data-shadows=soft] [data-tone]{--surface-shadow:var(--shadow-sm)}:root[data-shadows=deep],:root[data-shadows=deep] [data-tone]{--surface-shadow:var(--shadow-md)}:root[data-shadows=hard],:root[data-shadows=hard] [data-tone]{--surface-shadow:3px 3px 0 var(--ink)}:root[data-shadows=none]{--surface-shadow:none}
  /* Borders: None leaves the surfaces to their fill; Strong draws them in the text color. */
  :root[data-borders=none] :is(${SURFACES}),:root[data-borders=none] .composer .box:focus-within{border-color:transparent!important}
  :root[data-borders=strong] :is(${SURFACES}),:root[data-borders=strong] .composer .box:focus-within{border:1px solid var(--ink)}
  :root[data-borders=strong] :is(button,a.button,input,select,textarea):not(.link):not(.as-theme-tile):not(.set-link):not(.set-x):not(.set-swatch){border-color:var(--ink)}
  /* Sharp and Slight reach the run graph's drawn nodes too. */
  :root[data-corners=sharp] .g-canvas svg rect{rx:0;ry:0}:root[data-corners=slight] .g-canvas svg rect{rx:3px;ry:3px}
  @media(prefers-reduced-transparency:reduce),(prefers-contrast:more){:root[data-material]:not([data-material=opal]) .side{background:var(--raised)}}
  `;
  function mode(){ const explicit=document.documentElement.getAttribute('data-theme');return explicit==='dark'||(!explicit&&window.matchMedia?.('(prefers-color-scheme:dark)').matches)?'dark':'light'; }
  function onAccent(hex){const c=hex.slice(1).match(/../g).map(x=>parseInt(x,16)/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);return (.2126*c[0]+.7152*c[1]+.0722*c[2])>.179?'#111111':'#FFFFFF';}
  function luminance(hex){const c=hex.slice(1).match(/../g).map(x=>parseInt(x,16)/255).map(x=>x<=.04045?x/12.92:((x+.055)/1.055)**2.4);return .2126*c[0]+.7152*c[1]+.0722*c[2];}
  function contrast(a,b){const [hi,lo]=[luminance(a),luminance(b)].sort((x,y)=>y-x);return (hi+.05)/(lo+.05);}
  function colorCSS(values){let s='';for(const key of COLORS)if(values[key])s+=MAP[key]+':'+values[key]+';';
    if(values.panel)s+='--raised:'+values.panel+';--side:'+values.panel+';--bubble-me:'+values.panel+';--code:'+values.panel+';--chrome:'+values.panel+'88;--pearl-glass:'+values.panel+'99;';
    const materialBase=values.panel||values.background;
    if(materialBase){
      const dark=onAccent(values.background||materialBase)==='#FFFFFF';
      s+='--as-material-base:'+materialBase+';--chrome:'+materialBase+'88;--pearl-glass:'+materialBase+'99;';
      s+=dark?'--pearl-atmosphere:rgba(87,100,113,.20);--pearl-cool-light:rgba(72,90,109,.24);--pearl-sheen:rgba(220,230,240,.10);--pearl-rim-shadow:rgba(0,0,0,.40);--pearl-depth:rgba(0,0,0,.38);--pearl-glint:rgba(229,235,241,.18);--chrome-line:rgba(229,235,241,.12);--shadow-sm:0 1px 2px rgba(0,0,0,.4);--shadow-md:0 4px 16px rgba(0,0,0,.35);--shadow-lg:0 8px 32px rgba(0,0,0,.5);'
        :'--pearl-atmosphere:rgba(184,210,194,.52);--pearl-cool-light:rgba(192,211,228,.46);--pearl-sheen:rgba(255,255,255,.40);--pearl-rim-shadow:rgba(83,112,96,.10);--pearl-depth:rgba(39,68,53,.10);--pearl-glint:rgba(255,255,255,.95);--chrome-line:rgba(255,255,255,.85);--shadow-sm:0 3px 10px rgba(32,49,41,.04);--shadow-md:0 14px 38px rgba(37,52,44,.055);--shadow-lg:0 24px 70px rgba(32,49,41,.13);';
    }
    if(values.ink)s+='--code-ink:'+values.ink+';';
    if(values.dim)s+='--faint:'+values.dim+';';
    if(values.border)s+='--line-soft:'+values.border+';';
    if(values.accent)s+='--link:'+values.accent+';--accent-fill:'+values.accent+';--accent-hover:'+values.accent+';--on-accent:'+onAccent(values.accent)+';--accent-soft:'+values.accent+'18;--accent-ring:'+values.accent+'44;';return s;}
  // A theme's whole palette for one scheme: its own colors over the page's.
  // ``given``: only those it has itself, without the graph colours Haskap picks for a theme that names none.
  function paletteOf(colors,scheme,given){
    const own=colors?.[scheme]||{},p=Object.fromEntries(COLORS.map((key,i)=>[key,own[key]||BASE[scheme][i]]));
    const picked=given||GRAPH_COLORS.every(k=>own[k])?{}:graphOf(p,scheme);
    for(const k of GRAPH_COLORS)if(own[k]||picked[k])p[k]=own[k]||picked[k];
    return p;
  }
  // What graph colours are read on in palette ``p``: its background, its panels, and the darker ones of a flat theme (schemeCSS).
  const graphGrounds=p=>[p.background,p.panel,mix(p.panel,p.ink,.05)];
  // Returns: Graph colours for palette ``p`` of ``scheme``: those of the built-in theme it is nearest to, by its
  //   background and its accent (the page's own, with no theme chosen, is Opal's), each made to read on it.
  function graphOf(p,scheme){
    const rgb=hex=>hex.slice(1).match(/../g).map(x=>parseInt(x,16)),apart=(a,b)=>{const x=rgb(a),y=rgb(b);return Math.hypot(x[0]-y[0],x[1]-y[1],x[2]-y[2]);};
    let near='pearl',least=Infinity;
    if(p.background!==BASE[scheme][0])for(const t of BUILTIN){const own=t.colors[scheme],d=apart(own.background||BASE[scheme][0],p.background)*2+apart(own.accent||BASE[scheme][2],p.accent);if(d<least){near=t.id;least=d;}}
    return Object.fromEntries(GRAPH_COLORS.map((k,i)=>[k,readable(GRAPHS[near][scheme][i]||p.dim,graphGrounds(p))]));
  }
  // The corner variables (index.html :root) for each corner style; Rounded is the page's own.
  const CORNERS={
    sharp:{cap:'0px',card:'0px',box:'0px',ctl:'0px',pill:'0px',btn:'0px',input:'0px',composer:'0px',side:'0px',sheet:'0px',dot:'0px'},
    slight:{cap:'4px',card:'4px',box:'4px',ctl:'3px',pill:'4px',btn:'4px',input:'4px',composer:'4px',side:'4px',sheet:'4px'},
    rounded:{},
    pill:{card:'16px',box:'12px',ctl:'999px',pill:'999px',btn:'999px',input:'999px',composer:'28px',side:'22px',sheet:'26px'}
  };
  function cornerCSS(corners,radius){
    const v={...CORNERS[corners]};
    // Rounded keeps a person's own corner size from before (8 to 28 px).
    if(corners==='rounded'&&radius){v.card=v.box=v.composer=v.side=v.sheet=radius+'px';v.ctl=Math.max(6,radius-4)+'px';}
    return Object.entries(v).map(([k,x])=>'--r-'+k+':'+x+';').join('');
  }
  // Shadows: Soft is each palette's own; None, Deep and Hard replace them.
  function shadowCSS(shadows,dark){
    if(shadows==='none')return '--shadow-sm:none;--shadow-md:none;--shadow-lg:none;--pearl-depth:transparent;--pearl-rim-shadow:transparent;';
    if(shadows==='deep')return dark?'--shadow-sm:0 2px 6px rgba(0,0,0,.55);--shadow-md:0 12px 32px rgba(0,0,0,.55);--shadow-lg:0 28px 80px rgba(0,0,0,.7);--pearl-depth:rgba(0,0,0,.5);'
      :'--shadow-sm:0 2px 8px rgba(20,24,30,.12);--shadow-md:0 14px 34px rgba(20,24,30,.16);--shadow-lg:0 30px 80px rgba(20,24,30,.26);--pearl-depth:rgba(20,30,40,.22);';
    if(shadows==='hard')return '--shadow-sm:2px 2px 0 var(--ink);--shadow-md:4px 4px 0 var(--ink);--shadow-lg:6px 6px 0 var(--ink);--pearl-depth:transparent;';
    return '';
  }
  // Every variable one scheme of a look sets: colors, material, borders and shadows.
  function schemeCSS(look,scheme){
    const p=paletteOf(look.colors,scheme),st=look.style,dark=luminance(p.background)<.2;
    let s=colorCSS(look.colors[scheme]||{});
    s+='--st-running:'+p.working+';--st-completed:'+p.done+';--st-warning:'+p.waiting+';--st-waiting:'+p.waiting+';--st-paused:'+p.waiting+';--st-failed:'+p.failed+';--st-blocked:'+p.failed+';--st-retrying:'+p.loop+';--g-split:'+p.split+';--g-team:'+p.team+';--g-loop:'+p.loop+';--g-step:'+p.step+';';
    if(st.material!=='opal'){
      s+='--pearl-sheen:transparent;--pearl-glint:transparent;--pearl-rim-shadow:transparent;--pearl-depth:transparent;--chrome-line:transparent;';
      s+=st.material==='outlined'?'--chrome:'+p.background+';--pearl-glass:'+p.background+';':'--chrome:'+p.panel+';--pearl-glass:'+(st.material==='flat'?p.background:p.panel)+';--side:'+p.panel+';--raised:'+p.panel+';';
      if(st.material==='flat')s+='--panel:'+mix(p.panel,p.ink,.05)+';--composer-fill:'+composerFill(p,st.composer)+';';
    }
    s+=shadowCSS(st.shadows,dark);
    if(st.borders==='strong')s+='--line:'+mix(p.background,p.ink,.45)+';--line-soft:'+mix(p.background,p.ink,.25)+';';
    return s;
  }
  // A Flat theme's composer: the page's color, or raised a step lighter (white stays white;
  // a dark page gets a slightly lighter surface, as a raised field does there).
  function composerFill(p,composer){return composer==='raised'?mix(p.background,'#FFFFFF',luminance(p.background)<.2?.07:.6):p.background;}
  // Mixes two hex colors (t of b into a).
  function mix(a,b,t){const x=a.slice(1).match(/../g).map(h=>parseInt(h,16)),y=b.slice(1).match(/../g).map(h=>parseInt(h,16));return '#'+x.map((v,i)=>Math.round(v+(y[i]-v)*t).toString(16).padStart(2,'0')).join('').toUpperCase();}
  const DISPLAY='.empty h2,.brand,.modal.signin .sheet>h3,.settings-body h2,.libpage>h2,.page>h2,.main:has(> :where(.chat) > :where(.thread) > [data-part=welcome])>.hdr .title';
  // The CSS of a whole look: both schemes, corners, fonts, density and the glass's own controls.
  function lookCSS(look){
    const t=look.text,m=look.material,st=look.style;
    let css=':root:not([data-theme=dark]){'+schemeCSS(look,'light')+'}:root[data-theme=dark]{'+schemeCSS(look,'dark')+'}@media(prefers-color-scheme:dark){:root:not([data-theme=light]){'+schemeCSS(look,'dark')+'}}';
    // An area of the page in a look of its own (data-tone, page/ambient_background.js): the
    // theme's light or dark look set on the area, whatever the page's.
    css+='html [data-tone=light]{'+schemeCSS(look,'light')+'}html [data-tone=dark]{'+schemeCSS(look,'dark')+'}';
    const corners=cornerCSS(st.corners,m.radius);if(corners)css+=':root{'+corners+'}';
    if(t.bodyFont)css+='body{font-family:'+FONTS[t.bodyFont]+'!important;font-style:'+(FONT_STYLES[t.bodyFont]||'normal')+'!important}';
    if(t.fontSize)css+='body{font-size:'+t.fontSize+'px!important}.msg .txt,.composer textarea,.settings-body p,.settings-body label,.as-field{font-size:'+t.fontSize+'px!important}';
    if(t.lineHeight)css+='body,.msg .txt,.empty .welcome-copy,.settings-body p{line-height:'+t.lineHeight+'!important}';
    if(t.displayFont)css+=DISPLAY+'{font-family:'+FONTS[t.displayFont]+'!important;font-style:'+(FONT_STYLES[t.displayFont]||'normal')+'!important}';
    if(t.displayWeight)css+=DISPLAY+'{font-weight:'+t.displayWeight+'!important}';
    if(t.displaySize)css+='.empty h2{font-size:clamp(32px,5vw,'+t.displaySize+'px)!important}';
    const density={compact:8,comfortable:14,spacious:21}[t.density];if(density)css+='.conv{padding-top:'+density+'px!important;padding-bottom:'+density+'px!important}.empty .step{padding-top:'+density+'px!important;padding-bottom:'+density+'px!important}.settings-body .pcard{padding:'+density+'px!important}.set-row,.set-fold-head{padding-top:'+Math.round(density*.95)+'px!important;padding-bottom:'+Math.round(density*.95)+'px!important}';
    if(st.material==='opal'&&m.blur!==undefined)css+='.side,.composer .box,.modal.signin .sheet{backdrop-filter:blur('+m.blur+'px)!important;-webkit-backdrop-filter:blur('+m.blur+'px)!important}';
    if(st.material==='opal'&&m.opacity!==undefined)css+=':root,[data-tone]{--as-glass:color-mix(in srgb,var(--as-material-base,var(--raised)) '+m.opacity+'%,transparent)}.side,.composer .box,.modal.signin .sheet{background:var(--as-glass)!important}';
    return css;
  }
  // Moves ``fg`` toward black or white (whichever needs less) until it reads at 4.5 to 1 on
  // every one of ``grounds``. Returns: the colour (``fg`` itself when it already reads).
  function readable(fg,grounds,target=4.5){
    if(grounds.every(g=>contrast(fg,g)>=target))return fg;
    let best=fg,steps=99;
    for(const end of ['#000000','#FFFFFF'])for(let i=1;i<=20;i++){const c=mix(fg,end,i/20);if(grounds.every(g=>contrast(c,g)>=target)){if(i<steps){best=c;steps=i;}break;}}
    return best;
  }
  // An accent that reads as a link on the page and under its own button text.
  function readableAccent(accent,background){
    if(contrast(accent,background)>=4.5&&contrast(onAccent(accent),accent)>=4.5)return accent;
    const ends=luminance(background)>.4?['#000000','#FFFFFF']:['#FFFFFF','#000000'];
    for(let i=1;i<=20;i++)for(const end of ends){const c=mix(accent,end,i/20);if(contrast(c,background)>=4.5&&contrast(onAccent(c),c)>=4.5)return c;}
    return accent;
  }
  const TINTS={warm:{light:'#F3D9B4',dark:'#5A3D22'},cool:{light:'#C9DBF2',dark:'#1F3550'}};
  // Returns: The colors of built-in theme ``t`` in variant ``vid`` ({light, dark}): the theme's
  //   own for its first variant, else its full palettes with the variant's accent or tint, every
  //   text pair readable.
  function variantColors(t,vid){
    const v=(t.variants||[]).find(x=>x.id===vid);
    if(!v||v.id==='base')return clone(t.colors);
    const out={};
    for(const [i,scheme] of ['light','dark'].entries()){
      const p=paletteOf(t.colors,scheme);
      if(v.tint){const to=TINTS[v.tint][scheme],k=scheme==='light'?.16:.14;p.background=mix(p.background,to,k);p.panel=mix(p.panel,to,k*.7);p.border=mix(p.border,to,k);}
      if(v.accent)p.accent=v.accent[i];
      p.ink=readable(p.ink,[p.background,p.panel]);p.dim=readable(p.dim,[p.background]);p.accent=readableAccent(p.accent,p.background);
      for(const k of GRAPH_COLORS)p[k]=readable(p[k],v.tint?graphGrounds(p):[p.background,p.panel]);
      out[scheme]=p;
    }
    return out;
  }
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
    const m=prefs.material,html=document.documentElement;
    for(const key of ['material','corners','borders','shadows'])if(html.getAttribute('data-'+key)!==prefs.style[key])html.setAttribute('data-'+key,prefs.style[key]);
    let css=lookCSS(prefs);
    css+='@media(min-width:861px){';
    if(m.sidebarWidth)css+='.app{grid-template-columns:'+ (prefs.layout.sidebar==='right'?'minmax(0,1fr) '+m.sidebarWidth+'px':m.sidebarWidth+'px minmax(0,1fr)')+'!important}';
    if(prefs.layout.sidebar==='right'){if(!m.sidebarWidth)css+='.app{grid-template-columns:minmax(0,1fr) 246px!important}';css+='.app>.side{grid-column:2;grid-row:1}.app>.main{grid-column:1;grid-row:1}';}css+='}';
    if(prefs.layout.composer==='top')css+='.main>.hdr{order:0}.main>.composer{order:1}.main>.chat{order:2}.main>.actionbar{order:3}';
    css+='@media(prefers-reduced-transparency:reduce),(prefers-contrast:more){.side,.composer .box,.modal.signin .sheet{background:var(--raised)!important;backdrop-filter:none!important;-webkit-backdrop-filter:none!important}}@media(forced-colors:active){.side,.composer .box,.modal.signin .sheet{background:Canvas!important;backdrop-filter:none!important;-webkit-backdrop-filter:none!important}}';
    // The top bar's buttons, on their sides (page/workspace_panel.js wsPlace, page/new_planner.js npHerePlace).
    for(const key of SIDED)if(html.getAttribute('data-'+key+'-side')!==prefs.layout[key])html.setAttribute('data-'+key+'-side',prefs.layout[key]);
    // (While the page loads neither is there yet.)
    if(document.readyState!=='loading'){if(typeof npHerePlace==='function')npHerePlace();if(typeof wsPlace==='function')wsPlace();}
    // A hidden section is gone, except while arranging: then it shows greyed out (Show is in its grip's menu).
    for(const group of ['welcome','run'])for(const node of regionNodes(group)){const h=prefs.hidden.includes(node.dataset.appearanceRegion);node.classList.toggle('as-layout-hidden',h&&!editing);node.classList.toggle('as-layout-ghost',h&&editing);}
    // Saved before the sidebar and the message box could no longer be hidden: shown again.
    for(const selector of ['.side','.composer'])document.querySelector(selector)?.classList.remove('as-layout-hidden');
    if(live.textContent!==css)live.textContent=css;
    keepDrawn();
    reorder('welcome');reorder('run');
    // The tiles show each theme in the scheme in use: drawn again when light and dark swap.
    const scheme=mode();const swapped=lastScheme&&scheme!==lastScheme;lastScheme=scheme;if(swapped)changedThemes();
    const colors=JSON.stringify(inUse());if(colors!==lastColors){lastColors=colors;try{document.dispatchEvent(new CustomEvent('haskap-theme'));}catch(_){}}
  }
  // Keeps the look as it is on the page now for the next time it opens (start.js), whose own copy of it goes.
  function keepDrawn(){
    const marks={};for(const {name,value} of Array.from(document.documentElement.attributes||[]))if(name.startsWith('data-')&&name!=='data-theme')marks[name]=value;
    const look=JSON.stringify({marks,css:style.textContent+live.textContent});
    document.getElementById?.('appearance-first')?.remove?.();
    if(look===drawn)return;drawn=look;
    try{if(localStorage.getItem(DRAWN)!==look)localStorage.setItem(DRAWN,look);}catch(_){}
  }
  // Returns: the colors in use now: {mode: light or dark, and each of COLORS}.
  function inUse(){const p=paletteOf(prefs.colors,mode(),true);return {mode:mode(),...Object.fromEntries(COLORS.map(k=>[k,p[k]]))};}
  function grip(label){
    const button=make('button','as-region-drag');button.type='button';button.draggable=false;
    button.setAttribute('aria-label',T('Drag {name}',{name:label}));button.dataset.appearanceHandle='true';
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');svg.setAttribute('viewBox','0 0 16 20');svg.setAttribute('aria-hidden','true');
    for(const x of [5,11])for(const y of [4,10,16]){const dot=document.createElementNS('http://www.w3.org/2000/svg','circle');dot.setAttribute('cx',x);dot.setAttribute('cy',y);dot.setAttribute('r','1.3');svg.append(dot);}button.append(svg);return button;
  }
  function cancelHold(){if(hold){clearTimeout(hold.timer);hold=null;}}
  function enter(){cancelHold();editing=true;document.documentElement.classList.add('as-arranging');decorate();
    let done=document.querySelector('.as-arrange-done');if(!done){done=make('button','as-arrange-done',T('Done'));done.type='button';done.setAttribute('aria-label',T('Finish arranging workspace'));done.onclick=()=>exit();document.body.append(done);}
    if(status)status.textContent=T('Arrange workspace. Drag any part of a section, or use a grip’s arrow keys. Press Escape or Done to finish.');
  }
  function focusWorkspaceHeader(){const header=document.querySelector('.hdr');header?.setAttribute('tabindex','-1');header?.focus();}
  function exit(){closeVisibilityMenu(false);cancelHold();editing=false;cancelPointer();document.documentElement.classList.remove('as-arranging');document.querySelector('.as-arrange-done')?.remove();decorate();focusWorkspaceHeader();}
  // Whether the press is on a scrollbar of the pressed element or one around it up to the surface:
  // outside the client box of one that scrolls. (Dragging a scrollbar sends no pointer moves, so
  // its hold would otherwise start arranging.)
  function onScrollbar(event,surface){
    for(let el=event.target;el&&el.getBoundingClientRect;el=el===surface?null:el.parentElement){
      if(!(el.scrollHeight>el.clientHeight||el.scrollWidth>el.clientWidth))continue;
      const r=el.getBoundingClientRect(),x=event.clientX-r.left-(el.clientLeft||0),y=event.clientY-r.top-(el.clientTop||0);
      if(x<0||y<0||x>el.clientWidth||y>el.clientHeight)return true;
    }
    return false;
  }
  function armHold(event,surface){
    if(editing||event.button>0||event.isPrimary===false)return;
    if(event.target?.closest?.('input,textarea,select,[contenteditable]:not([contenteditable=false])'))return;
    if(onScrollbar(event,surface))return;
    cancelHold();const pending={x:event.clientX,y:event.clientY,surface,timer:null};hold=pending;
    pending.timer=setTimeout(()=>{if(hold!==pending)return;hold=null;if(surface.isConnected===false||window.getSelection?.()?.isCollapsed===false)return;enter();startSurfacePointer(event,surface);},550);
  }
  function moveHold(event){if(hold&&Math.hypot(event.clientX-hold.x,event.clientY-hold.y)>8)cancelHold();}
  const held=new WeakSet();
  function prepareHold(surface){if(held.has(surface))return;held.add(surface);surface.addEventListener('pointerdown',event=>{if(editing)startSurfacePointer(event,surface);else armHold(event,surface);},true);surface.addEventListener('click',event=>{if(editing&&!event.target?.closest?.('.as-region-drag')){event.preventDefault();event.stopPropagation();}},true);}
  document.addEventListener('pointermove',event=>{moveHold(event);movePointer(event);},{passive:false});document.addEventListener('pointerup',event=>{cancelHold();finishPointer(event);},{passive:true});document.addEventListener('pointercancel',()=>{cancelHold();cancelPointer();},{passive:true});
  document.addEventListener('pointerdown',event=>{if(visibilityMenu&&!visibilityMenu.contains(event.target)&&!menuOpener?.contains?.(event.target))closeVisibilityMenu(false);},true);
  // Scrolling closes it too: it is drawn where its button was and would float away from it.
  // (A scroll anywhere while a press is held, by wheel or by an overlay scrollbar, is not a hold.)
  document.addEventListener('scroll',event=>{cancelHold();if(visibilityMenu&&!visibilityMenu.contains(event.target))closeVisibilityMenu(false);},true);
  document.addEventListener('keydown',event=>{if(event.ctrlKey&&event.shiftKey&&event.key===' '){event.preventDefault();if(editing)exit();else enter();return;}if(event.key==='Escape'&&visibilityMenu){event.preventDefault();closeVisibilityMenu();return;}if(event.key==='Escape'&&editing){event.preventDefault();exit();}});
  function clearDropzones(){document.documentElement.classList.remove('as-is-dragging');}
  function startSurfacePointer(event,surface){
    // Arrangement mode makes the entire surface a drag target, including its controls.
    const id=surface.dataset.appearanceRegion;
    const description=id?{group:ORDERS.welcome.includes(id)?'welcome':'run',id}:{shell:Object.keys(SHELLS).find(k=>surface===document.querySelector(SHELLS[k]))||'composer'};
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
      const surface=drag.shell?document.querySelector(SHELLS[drag.shell]):regionNodes(drag.group).find(n=>n.dataset.appearanceRegion===drag.id);
      if(surface?.cloneNode){
        const rect=surface.getBoundingClientRect(),ghost=surface.cloneNode(true);drag.surface=surface;drag.offsetX=drag.x-rect.left;drag.offsetY=drag.y-rect.top;
        for(const node of [ghost,...ghost.querySelectorAll('*')]){node.removeAttribute('id');node.removeAttribute('data-appearance-region');node.removeAttribute('data-appearance-shell');}
        ghost.querySelectorAll('.as-region-drag').forEach(n=>n.remove());ghost.setAttribute('aria-hidden','true');ghost.setAttribute('inert','');ghost.classList.add('as-drag-preview');
        ghost.style.cssText+=(SIDED.includes(drag.shell)?';'+['display','align-items','gap','padding','font','color','background-color','border','border-radius','white-space','box-sizing'].map(k=>k+':'+getComputedStyle(surface).getPropertyValue(k)).join(';'):'')+';position:fixed!important;z-index:1001!important;pointer-events:none!important;margin:0!important;animation:none!important;transform:none!important;width:'+rect.width+'px!important;height:'+rect.height+'px!important;';
        document.body.append(ghost);drag.ghost=ghost;surface.classList.add('as-drag-origin');
      }
    }
    if(drag.ghost){drag.ghost.style.left=(event.clientX-drag.offsetX)+'px';drag.ghost.style.top=(event.clientY-drag.offsetY)+'px';}
    if(drag.shell){
      // (The sidebar's edge is the window's; a top bar button's is the conversation's, beside the sidebar.)
      const across=drag.shell!=='composer',bar=SIDED.includes(drag.shell)?document.querySelector('.main')?.getBoundingClientRect():null;
      const span=bar?bar.width:across?document.documentElement.clientWidth:document.documentElement.clientHeight;
      const coordinate=bar?event.clientX-bar.left:across?event.clientX:event.clientY;
      // A quiet center band keeps a moving surface from flipping under the pointer.
      if(coordinate>span*.44&&coordinate<span*.56)return;
      // layout.sidebar names the inline side ('left' is the start: the right edge on a right-to-left page).
      const position=across?((coordinate<span/2)!==mirrored()?'left':'right'):(coordinate<span/2?'top':'bottom');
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
    if(current.moved)persist(T('Layout saved.'));
    current.handle.focus();
    if(!current.moved&&current.corner)openVisibilityMenu(current.id||current.shell,current.handle);
  }
  function closeVisibilityMenu(restore=true){
    if(visibilityMenu)uiMenuClose(visibilityMenu);visibilityMenu=null;menuOpener?.setAttribute('aria-expanded','false');if(restore)menuOpener?.focus();menuOpener=null;
  }
  function setHidden(id,hidden){
    if(id==='sidebar'&&hidden&&document.body.classList.contains('nav-open'))document.querySelector('#scrim')?.click?.();
    focusWorkspaceHeader();closeVisibilityMenu(false);
    if(hidden&&!HIDEABLE.includes(id))return;
    prefs.hidden=hidden?[...new Set([...prefs.hidden,id])]:prefs.hidden.filter(value=>value!==id);const name=labelOf[id]||id;persist(hidden?T('{name} hidden.',{name}):T('{name} shown.',{name}));const announcement=document.querySelector('#announce');if(announcement)announcement.textContent=hidden?T('{name} hidden. It stays greyed out while you arrange and is hidden when you press Done; arrange again to show it.',{name}):T('{name} shown.',{name});
    document.querySelector('[data-appearance-region="'+id+'"] .as-region-drag')?.focus();
  }
  function openVisibilityMenu(id,opener){
    closeVisibilityMenu(false);document.querySelectorAll('.as-visibility-menu').forEach(m=>uiMenuClose(m,{now:true}));menuOpener=opener;opener?.setAttribute('aria-expanded','true');
    const menu=make('div','as-visibility-menu');menu.setAttribute('role','menu');menu.setAttribute('aria-label',T('Workspace visibility'));visibilityMenu=menu;
    const item=(text,action)=>{const button=make('button',null,text);button.type='button';button.setAttribute('role','menuitem');button.onclick=action;menu.append(button);return button;};
    // Only while arranging, from a section's grip: Hide it, or Show it when it is hidden (greyed out).
    if(id&&editing&&HIDEABLE.includes(id))prefs.hidden.includes(id)?item(T('Show {name}',{name:labelOf[id]}),()=>setHidden(id,false)):item(T('Hide {name}',{name:labelOf[id]}),()=>setHidden(id,true));
    if(editing&&prefs.hidden.length>1)item(T('Show all hidden sections'),()=>{closeVisibilityMenu(false);prefs.hidden=[];persist(T('All workspace sections shown.'));const announcement=document.querySelector('#announce');if(announcement)announcement.textContent=T('All workspace sections shown.');focusWorkspaceHeader();});
    if(!menu.children.length){closeVisibilityMenu();return;}
    menu.onkeydown=event=>{const buttons=Array.from(menu.children),index=buttons.indexOf(document.activeElement),next=event.key==='ArrowDown'?(index+1)%buttons.length:event.key==='ArrowUp'?(index+buttons.length-1)%buttons.length:event.key==='Home'?0:event.key==='End'?buttons.length-1:null;if(next!==null){event.preventDefault();buttons[next].focus();}else if(event.key==='Tab')closeVisibilityMenu();};
    document.body.append(menu);const rect=opener.getBoundingClientRect(),rtl=mirrored(),mw=menu.offsetWidth||252;menu.style.left=Math.max(8,Math.min(rtl?rect.right-mw:rect.left,(window.innerWidth||1000)-(rtl?mw+8:260)))+'px';menu.style.top=Math.max(8,Math.min(rect.bottom+8,(window.innerHeight||800)-menu.getBoundingClientRect().height-8))+'px';uiMenuOpen(menu,opener);menu.children[0].focus();
  }
  function decorate(){
    apply();
    const header=document.querySelector('.hdr');header?.setAttribute('aria-keyshortcuts','Control+Shift+Space');
    // No "Hidden sections" button: a hidden section comes back by arranging again.
    header?.querySelector('.as-hidden-button')?.remove();
    for(const group of ['welcome','run']) for(const region of regionNodes(group)) {
      const id=region.dataset.appearanceRegion;region.classList.add('as-region-grabbable');prepareHold(region);
      const holder=Array.from(region.children).find(n=>n.dataset?.appearanceHandle==='true');let handle=holder?.dataset.appearanceGripHolder?holder.firstChild:holder;
      if(!handle){handle=grip(labelOf[id]);if(region.tagName.toLowerCase()==='ol'){const wrap=make('li','as-grip-holder');wrap.dataset.appearanceHandle='true';wrap.dataset.appearanceGripHolder='true';wrap.setAttribute('role','presentation');wrap.append(handle);region.prepend(wrap);}else region.prepend(handle);}
      handle.onpointerdown=event=>beginPointer(event,{group,id,corner:true},handle);
      handle.setAttribute('aria-haspopup','menu');handle.setAttribute('aria-label',T('Options for {name}',{name:labelOf[id]}));handle.onclick=event=>{if(event.detail===0&&editing)openVisibilityMenu(id,handle);};
      handle.title=T('Click for visibility options. Drag to reorder {name}. Or focus this grip and press Arrow Up or Arrow Down.',{name:labelOf[id]});
      handle.ondragstart=e=>e.preventDefault();
      handle.onkeydown=e=>{if(!editing)return;const delta=e.key==='ArrowUp'?-1:e.key==='ArrowDown'?1:0;if(!delta)return;e.preventDefault();move(group,id,prefs.layout[group].indexOf(id)+delta);handle.focus();};

    }
    // A top bar button is dragged whole, or moved by its arrow keys: it has no grip, being a button itself.
    for(const key of SIDED){
      const button=document.querySelector(SHELLS[key]);if(!button)continue;button.classList.add('as-shell-grabbable');prepareHold(button);
      if(button.asKeys)continue;button.asKeys=true;
      button.addEventListener('keydown',e=>{if(!editing)return;const position=(mirrored()?{ArrowLeft:'right',ArrowRight:'left'}:{ArrowLeft:'left',ArrowRight:'right'})[e.key];if(!position)return;e.preventDefault();prefs.layout[key]=position;persist(T('Layout saved.'));button.focus();});
    }
    for(const [kind,selector]of [['sidebar','.side'],['composer','.composer']]){
      const surface=document.querySelector(selector);if(!surface)continue;surface.classList.add('as-shell-grabbable');prepareHold(surface);
      let handle=Array.from(surface.children).find(n=>n.dataset?.appearanceShell===kind);
      if(!handle){handle=grip(kind==='sidebar'?T('sidebar'):T('composer'));handle.classList.add('as-shell-drag');handle.dataset.appearanceShell=kind;surface.prepend(handle);}
      handle.onpointerdown=event=>beginPointer(event,{shell:kind,corner:true},handle);
      handle.setAttribute('aria-haspopup','menu');handle.setAttribute('aria-label',T('Options for {name}',{name:labelOf[kind]}));handle.onclick=event=>{if(event.detail===0&&editing)openVisibilityMenu(kind,handle);};
      handle.title=kind==='sidebar'?T('Drag to the left or right edge. Keyboard: Arrow Left or Arrow Right.'):T('Drag above or below the conversation. Keyboard: Arrow Up or Arrow Down.');
      handle.ondragstart=e=>e.preventDefault();
      handle.onkeydown=e=>{if(!editing)return;const position=kind==='sidebar'?(mirrored()?{ArrowLeft:'right',ArrowRight:'left'}:{ArrowLeft:'left',ArrowRight:'right'})[e.key]:({ArrowUp:'top',ArrowDown:'bottom'})[e.key];if(!position)return;e.preventDefault();prefs.layout[kind]=position;persist(T('Layout saved.'));handle.focus();};
    }
  }
  const labelOf={intro:T('Welcome introduction'),setup:T('Setup steps'),suggestions:T('Prompt suggestions'),status:T('Run status'),tabs:T('Run tabs'),sidebar:T('Sidebar'),composer:T('Composer')};
  function move(group,id,target){const list=prefs.layout[group],from=list.indexOf(id),to=typeof target==='number'?target:list.indexOf(target);if(from<0||to<0||to>=list.length)return;list.splice(from,1);list.splice(to,0,id);persist(T('{name} moved to position {n}.',{name:labelOf[id],n:to+1}));}
  function persist(message=T('Saved on this browser.')){prefs=validate(prefs);let saved=true;try{localStorage.setItem(KEY,JSON.stringify(prefs));}catch(_){saved=false;}decorate();if(status)status.textContent=saved?message:T('Applied for this visit. This browser is not keeping settings.');try{document.dispatchEvent(new CustomEvent('haskap-appearance'));}catch(_){}}
  // ---- Themes: the built-in ones, then the person's own.
  const savedOf=id=>prefs.savedThemes.find(x=>x.id===id)||null;
  // Returns: the whole theme record for id (built-in or saved), or null.
  function resolve(id){
    const builtin=BUILTINS[id];
    if(builtin)return {...clone(builtin),label:themeName(builtin),builtin:true,background:{effect:'off'},material:{}};
    const mine=savedOf(id);return mine?{...clone(mine),label:mine.name,builtin:false}:null;
  }
  function labelOf_(id){return id==='custom'?T('Custom'):(resolve(id)?.label||T('Custom'));}
  // The look in use, as a theme record (for "start from what I have now").
  function currentLook(){const t=resolve(prefs.theme);const background=window.HaskapBackdrop?.get?cleanBackground(window.HaskapBackdrop.get()):{effect:'off'};
    return {name:t?t.label:'Custom',colors:clone(prefs.colors),style:clone(prefs.style),text:clone(prefs.text),material:Object.fromEntries(Object.entries(prefs.material).filter(([k])=>k!=='sidebarWidth')),background};}
  function announce(text){const node=document.querySelector('#announce');if(node)node.textContent=text;}
  // Applies theme id in full: colors, shape, type, its glass settings and its background.
  // Returns: true when the theme exists.
  function choose(id,quiet,variant){
    const t=resolve(id);if(!t)return false;
    const width=prefs.material.sidebarWidth;
    const v=t.builtin&&(t.variants||[]).find(x=>x.id===variant)||null;
    Object.assign(prefs,lookOf(t));prefs.theme=id;prefs.variant=v?v.id:'base';if(width!==undefined)prefs.material.sidebarWidth=width;
    if(v)prefs.colors=variantColors(BUILTINS[id],v.id);
    const label=t.label+(v&&v.id!=='base'?' · '+v.name:'');
    persist(T('{name} theme applied.',{name:label}));
    try{window.HaskapBackdrop?.apply?.({effect:'off',image:'',item:'',name:'',values:{},...(t.background||{})});}catch(_){}
    if(!quiet)announce(T('{name} theme applied.',{name:label}));
    return true;
  }
  function newThemeId(){return 'st-'+(Date.now().toString(36)+Math.random().toString(36).slice(2,8));}
  // Saves a theme record (a new one, or the person's own theme of the same id) and applies it.
  // Returns: its id, or '' when the record is not a valid theme.
  function saveTheme(record){
    const theme=cleanTheme({...record,id:record.id||newThemeId()});if(!theme)return '';
    const at=prefs.savedThemes.findIndex(x=>x.id===theme.id);
    if(at>=0)prefs.savedThemes[at]=theme;else prefs.savedThemes=[...prefs.savedThemes,theme].slice(-24);
    persist(T('{name} theme saved.',{name:theme.name}));choose(theme.id,true);changedThemes();return theme.id;
  }
  // Deletes the person's theme id (its own background picture too, never one kept in Yours, an
  // img-y- key); the theme in use goes back to
  // Opal · Pearl. Returns: true when it was deleted.
  function deleteTheme(id){const theme=savedOf(id);if(!theme)return false;
    prefs.savedThemes=prefs.savedThemes.filter(x=>x.id!==id);
    if(theme.background?.image&&!theme.background.image.startsWith('img-y-'))try{window.HaskapBackdrop?.images?.remove(theme.background.image);}catch(_){}
    if(prefs.theme===id)choose('pearl',true);
    persist(T('{name} theme deleted.',{name:theme.name}));announce(T('{name} theme deleted.',{name:theme.name}));changedThemes();return true;}
  // Copies theme id (built-in or saved) as a new theme of the person's own, not applied.
  // Returns: the copy's id, or ''.
  async function duplicateTheme(id){const t=resolve(id);if(!t||prefs.savedThemes.length>=24)return '';
    const copy={...clone(t),id:newThemeId(),name:(t.label+' copy').slice(0,40)};
    if(copy.background?.image&&!copy.background.image.startsWith('img-y-')){const key='img-'+copy.id.slice(3);try{if(await window.HaskapBackdrop?.images?.copy(copy.background.image,key))copy.background.image=key;else copy.background={effect:'off'};}catch(_){copy.background={effect:'off'};}}
    const theme=cleanTheme(copy);if(!theme)return '';
    prefs.savedThemes=[...prefs.savedThemes,theme];persist(T('{name} saved.',{name:theme.name}));announce(T('{name} saved.',{name:theme.name}));changedThemes();return theme.id;}
  // The themes, in order: built-in, then the person's own.
  function themes(){
    const out=BUILTIN.map(t=>({id:t.id,name:themeName(t),family:t.family||'',about:t.about,builtin:true,background:paletteOf(t.colors,mode()).background,accent:paletteOf(t.colors,mode()).accent,
      variants:t.variants.map(v=>({id:v.id,name:v.name,accent:paletteOf(variantColors(t,v.id),mode()).accent,background:paletteOf(variantColors(t,v.id),mode()).background}))}));
    for(const t of prefs.savedThemes)out.push({id:t.id,name:t.name,family:'',about:T('One of your themes.'),builtin:false,background:paletteOf(t.colors,mode()).background,accent:paletteOf(t.colors,mode()).accent});
    return out;
  }
  // The small radii a tile draws with, for each corner style: [lines, button, composer].
  const TILE_R={sharp:['0px','0px','0px'],slight:['2px','2px','2px'],rounded:['4px','4px','5px'],pill:['4px','999px','999px']};
  // Returns: the preview (span.as-theme-preview, decorative) of a theme record in scheme.
  function preview(theme,scheme){
    const p=paletteOf(theme.colors,scheme||mode()),st={...STYLE_DEFAULT,...(theme.style||{})},t=theme.text||{};
    const box=make('span','as-theme-preview');box.setAttribute('aria-hidden','true');
    box.setAttribute('data-material',st.material);box.setAttribute('data-borders',st.borders);box.setAttribute('data-shadows',st.shadows);box.setAttribute('data-corners',st.corners);
    const r=TILE_R[st.corners]||TILE_R.rounded;
    for(const [name,value] of [['--tp-bg',p.background],['--tp-ink',p.ink],['--tp-accent',p.accent],['--tp-panel',p.panel],['--tp-line',p.border],['--tp-r',r[0]],['--tp-rb',r[1]],['--tp-rc',r[2]],
      ['--tp-display',FONTS[t.displayFont||'serif']],['--tp-display-style',FONT_STYLES[t.displayFont||'serif']||'normal'],['--tp-display-weight',String(t.displayWeight||400)],
      ...(luminance(p.background)<.2?[['--tp-sheen','rgba(255,255,255,.08)'],['--tp-glint','rgba(255,255,255,.16)'],['--tp-edge','rgba(255,255,255,.10)']]:[])])setVar(box,name,value);
    box.style.background=p.background;
    const nav=make('span','as-theme-mini-nav');const logo=make('img','as-theme-logo');logo.alt='';logo.src=LOGO;nav.append(logo);
    for(let i=0;i<3;i++)nav.append(make('span','as-theme-nav-line'));
    const content=make('span','as-theme-mini-content');content.append(make('span','as-theme-aa','Aa'));
    for(const width of [80,62]){const row=make('span','as-theme-text-line');row.style.width=width+'%';content.append(row);}
    const accent=make('span','as-theme-accent-line');accent.style.background=p.accent;
    const composer=make('span','as-theme-composer');composer.style.borderColor=st.borders==='strong'?p.ink:p.border;composer.style.background=st.material==='flat'?composerFill(p,st.composer):p.panel;
    content.append(accent,composer);box.append(nav,content);return box;
  }
  // Returns: a theme tile (button.as-theme-tile): its preview and its name.
  function tile(id,opts={}){
    const t=resolve(id);if(!t)return null;
    const button=make('button','as-theme-tile');button.type='button';button.dataset.themeId=id;
    button.setAttribute('aria-label',opts.verb?opts.verb+' '+t.label+' theme':T('Use {name} theme',{name:t.label}));
    button.append(preview(t),make('span','as-theme-name',t.label));
    return button;
  }
  function field(label){const wrap=make('label','as-field');wrap.append(make('span',null,label));return wrap;}
  function range(label,key,value,suffix){const wrap=field(label),head=wrap.firstChild,out=make('output','as-value',prefs.material[key]===undefined?T('Default'):value+suffix),input=make('input');head.append(out);input.type='range';input.min=LIMITS[key][0];input.max=LIMITS[key][1];input.step=2;input.value=value;input.setAttribute('aria-label',label);input.oninput=()=>{const n=Number(input.value);prefs.material[key]=n;out.textContent=n+suffix;input.setAttribute('aria-valuetext',n+suffix);persist();};wrap.append(input);return wrap;}
  const BACKGROUND_NAMES={off:T('None'),aurora:T('Aurora'),silk:T('Silk'),tide:T('Tide'),fog:T('Fog'),clouds:T('Clouds'),northern:T('Northern lights'),shader:T('Your shader'),code:T('Your code'),video:T('Your video'),image:T('Your picture')};
  // The name Settings shows for background b: one of the person's own by the name it was given.
  const backgroundName=b=>['shader','code','video','image'].includes(b?.effect)&&b.name?b.name:(BACKGROUND_NAMES[b?.effect]||T('None'));
  // Settings, Voice & look: every theme as a tile (built-in first, then the person's own with
  // Edit, Duplicate and Delete under each), Create a theme, the background, the sidebar's width
  // and Reset appearance. Choosing a tile applies that theme at once, on this browser.
  function mount(container){host=make('div','appearance-studio');host.dataset.part='appearance-studio';container.append(host);
    const tiles=[];
    const wizard=()=>window.HaskapThemeWizard;
    const overview=make('section','as-overview'),heading=make('div','as-theme-heading'),currentTheme=make('span','as-theme-current');heading.append(make('h3',null,T('Choose a theme')),currentTheme);overview.append(heading);
    const previews=make('div','as-theme-previews');previews.setAttribute('role','group');previews.setAttribute('aria-label',T('Themes'));previews.id='theme-tiles';
    const keys=(button,id)=>{button.onkeydown=event=>{const index=tiles.findIndex(item=>item.id===id);const step=event.key==='ArrowRight'?(mirrored()?-1:1):event.key==='ArrowLeft'?(mirrored()?1:-1):0,to=step?Math.min(tiles.length-1,Math.max(0,index+step)):event.key==='Home'?0:event.key==='End'?tiles.length-1:null;if(to===null)return;event.preventDefault();tiles[to].button.focus();};};
    const dots=[];
    for(const t of BUILTIN){const box=make('div','as-theme-built');box.dataset.themeId=t.id;
      const button=tile(t.id);button.id='theme-'+t.id;button.onclick=()=>{choose(t.id,false,prefs.theme===t.id?prefs.variant:'base');updateTheme();};keys(button,t.id);tiles.push({id:t.id,button});
      // The theme's variants: one dot each, its accent on its background.
      const row=make('div','as-variants');row.setAttribute('role','group');row.setAttribute('aria-label',T('{name} variants',{name:themeName(t)}));
      for(const v of t.variants){const cols=paletteOf(variantColors(t,v.id),mode());const dot=make('button','as-variant-dot');dot.type='button';dot.id='variant-'+t.id+'-'+v.id;dot.dataset.theme=t.id;dot.dataset.variant=v.id;
        dot.setAttribute('aria-label',themeName(t)+' · '+v.name);dot.title=v.name;setVar(dot,'--vd-a',cols.accent);setVar(dot,'--vd-b',cols.background);
        dot.onclick=()=>{choose(t.id,false,v.id);updateTheme();};dots.push(dot);row.append(dot);}
      box.append(button,row);previews.append(box);}
    for(const t of prefs.savedThemes){
      const mine=make('div','as-theme-mine');mine.dataset.themeId=t.id;
      const button=tile(t.id);button.id='theme-'+t.id;button.onclick=()=>{choose(t.id);updateTheme();};keys(button,t.id);tiles.push({id:t.id,button});
      const manage=make('div','as-theme-manage');
      const edit=make('button','link small',T('Edit'));edit.type='button';edit.id='as-edit-'+t.id;edit.setAttribute('aria-label',T('Edit {name} theme',{name:t.name}));edit.onclick=()=>wizard()?.open({edit:t.id});
      const dup=make('button','link small',T('Duplicate'));dup.type='button';dup.id='as-duplicate-'+t.id;dup.setAttribute('aria-label',T('Duplicate {name} theme',{name:t.name}));dup.onclick=async()=>{const copy=await duplicateTheme(t.id);if(status)status.textContent=copy?T('{name} copied.',{name:t.name}):T('You have 24 themes already: delete one to copy another.');};
      const del=make('button','link small',T('Delete'));del.type='button';del.id='as-delete-'+t.id;del.setAttribute('aria-label',T('Delete {name} theme',{name:t.name}));
      del.setAttribute('aria-haspopup','dialog');
      // Delete asks in a pop-up (settings_kit.js setPop), like every other confirmation.
      del.onclick=()=>{
        const s=setPop(T('Delete the theme “{name}”?',{name:t.name}),{part:'theme-delete-pop'});
        s.body.append(make('p',null,T('It is deleted from this browser. You can’t get it back, but you can make it again.')));
        if(prefs.theme===t.id)s.body.append(make('p','set-d',T('It is the theme in use: Opal · Pearl takes its place.')));
        const no=make('button',null,T('Keep it')),yes=make('button','danger',T('Delete'));no.type=yes.type='button';
        yes.id='as-delete-yes-'+t.id;yes.setAttribute('aria-label',T('Delete {name} for good',{name:t.name}));
        no.onclick=()=>{s.close();del.focus();};yes.onclick=()=>{s.close();deleteTheme(t.id);};
        s.foot.append(no,yes);setTimeout(()=>no.focus(),0);
      };
      manage.append(edit,dup,del);mine.append(button,manage);previews.append(mine);
    }
    overview.append(previews);
    const actions=make('div','as-theme-actions');
    const create=make('button','primary',T('Create a theme'));create.type='button';create.id='as-create-theme';create.setAttribute('aria-haspopup','dialog');create.onclick=()=>wizard()?.open({});
    const copy=make('button',null,T('Change this theme'));copy.type='button';copy.id='as-customize-theme';copy.setAttribute('aria-haspopup','dialog');copy.onclick=()=>wizard()?.open(BUILTINS[prefs.theme]?{from:prefs.theme}:savedOf(prefs.theme)?{edit:prefs.theme}:{fromCurrent:true});
    // Describe a theme: a small pop-up of its own where Haskap's model makes one from a few words
    // (page/theme_wizard.js openDescribe); Create a theme stays manual.
    const describe=make('button',null,T('Describe a theme'));describe.type='button';describe.id='as-describe-theme';describe.setAttribute('aria-haspopup','dialog');describe.onclick=()=>wizard()?.openDescribe();
    actions.append(create,describe,copy);overview.append(actions);host.append(overview);
    // The background in use, changed in a pop-up of its own (page/theme_wizard.js).
    const bg=make('div','as-row as-background-row'),bgText=make('div','as-grow'),bgName=make('span');bgText.append(make('b',null,T('Background')),bgName);
    const bgButton=make('button',null,T('Change background'));bgButton.type='button';bgButton.id='as-change-background';bgButton.setAttribute('aria-haspopup','dialog');bgButton.onclick=()=>wizard()?.openBackground();
    bg.append(bgText,bgButton);host.append(bg);
    // The colours of graphs in the theme in use, changed on their own page of the theme pop-up.
    const gr=make('div','as-row as-graph-row'),grText=make('div','as-grow'),grDots=make('span','as-graph-dots');grText.append(make('b',null,T('Graph colors')),grDots);
    const grButton=make('button',null,T('Change graph colors'));grButton.type='button';grButton.id='as-change-graph';grButton.setAttribute('aria-haspopup','dialog');grButton.onclick=()=>wizard()?.openGraph();
    gr.append(grText,grButton);host.append(gr);
    grDots.setAttribute('aria-hidden','true');for(const v of ['--g-step','--g-split','--g-team','--g-loop','--st-running','--st-completed','--st-warning','--st-failed']){const i=make('i');setVar(i,'--k','var('+v+')');grDots.append(i);}
    // A background that is heavy on this computer is said (never refused).
    const bgWarn=make('p','set-d');bgWarn.style.margin='2px 0 0';bgWarn.id='as-background-heavy';bgWarn.hidden=true;bgText.append(bgWarn);
    const paintBackground=()=>{const b=window.HaskapBackdrop?.get?.();bgName.textContent=b?backgroundName(b)+(b.effect!=='off'&&b.paused?' '+T('(paused)'):''):T('None');
      const st=window.HaskapBackdrop?.state?.();bgWarn.hidden=!(st&&st.heavy&&b&&b.effect!=='off');bgWarn.textContent=T('This background is heavy on this computer; on battery it may drain faster.');};
    setTimeout(paintBackground,1500);
    paintBackground();if(window.HaskapBackdrop?.subscribe){const off=window.HaskapBackdrop.subscribe(()=>{if(host&&!host.isConnected){off();return;}paintBackground();});}
    const layout=make('div','as-row');layout.append(range(T('Sidebar width'),'sidebarWidth',prefs.material.sidebarWidth??246,' px'));host.append(layout);
    function updateTheme(){const vt=BUILTINS[prefs.theme],vv=vt&&vt.variants.find(x=>x.id===prefs.variant);currentTheme.textContent=T('In use: {name}',{name:labelOf_(prefs.theme)+(vv&&vv.id!=='base'?' · '+vv.name:'')});for(const d of dots)d.setAttribute('aria-pressed',String(d.dataset.theme===prefs.theme&&d.dataset.variant===prefs.variant));for(const item of tiles)item.button.setAttribute('aria-pressed',String(prefs.theme===item.id));copy.textContent=BUILTINS[prefs.theme]?T('Change a copy of this theme'):savedOf(prefs.theme)?T('Edit this theme'):T('Save this look as a theme');}
    updateTheme();
    const foot=make('div','as-inline'),reset=make('button',null,T('Reset appearance'));reset.type='button';reset.id='as-reset';reset.onclick=()=>{const keep=prefs.savedThemes;prefs=defaults();prefs.savedThemes=keep;exit();try{localStorage.setItem(KEY,JSON.stringify(prefs));}catch(_){}window.HaskapBackdrop?.reset?.();decorate();try{document.dispatchEvent(new CustomEvent('haskap-appearance'));}catch(_){}rebuild();status.textContent=T('Opal · Pearl and the original layout are back. Your own themes are kept.');};
    foot.append(reset);status=make('div','as-state');status.setAttribute('role','status');status.textContent=T('Changes apply at once and stay on this browser.');host.append(foot,status);
    const mine=host;
    // Redrawn in place when themes are saved, deleted or light and dark swap.
    function rebuild(){if(host!==mine||!mine.isConnected)return;const prior=mine,message=status?.textContent;mount(container);container.insertBefore(host,prior);prior.remove();if(message&&status)status.textContent=message;}
    const onThemes=()=>{themeWatchers.delete(onThemes);if(host===mine&&mine.isConnected)rebuild();};
    themeWatchers.add(onThemes);
    const onApplied=()=>{if(host===mine&&mine.isConnected)updateTheme();};document.addEventListener('haskap-appearance',onApplied);
    return host;
  }
  window.HaskapAppearance={mount,apply,decorate,enter,exit,validate,defaults,getPreferences:()=>clone(prefs),setPreferences:raw=>{prefs=validate(raw);persist();},move,storageKey:KEY,
    themes,choose,current:()=>prefs.theme,label:labelOf_,resolve,currentLook,saveTheme,deleteTheme,duplicateTheme,newThemeId,cleanTheme,preview,tile,
    inUse,lookCSS,paletteOf,graphColors:[...GRAPH_COLORS],contrast,onAccent,colorCSS,mode,builtinIds:()=>BUILTIN.map(t=>t.id),retired:()=>({...RETIRED}),
    choices:()=>clone(CHOICES),fonts:()=>Object.keys(FONTS).map(id=>({id,label:FONT_LABELS[id],family:FONTS[id],style:FONT_STYLES[id]||'normal'})),backgroundNames:()=>({...BACKGROUND_NAMES}),backgroundName,
    corners:()=>clone(CORNERS),schemeCSS,cornerCSS,variantColors:(id,v)=>BUILTINS[id]?variantColors(BUILTINS[id],v):null,variant:()=>prefs.variant,readable,readableAccent};
  // The tiles follow the system's light or dark when the page follows it.
  try{window.matchMedia?.('(prefers-color-scheme: dark)')?.addEventListener?.('change',()=>apply());}catch(_){}
  apply();
})();
