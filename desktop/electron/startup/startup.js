'use strict';
const $=id=>document.getElementById(id);
const status=$('status'),log=$('log'),start=$('start');
const state=$('startup-state'),details=$('startup-details');
// The Linux app's first start (the host's status says setup.mode): 1 Language, 2 Check this
// computer, 3 Choose what to install, 4 Installing, 5 Set up the owner (the workspace's own
// page). On another platform, a first launch asks the language before the Start card. Everything shown comes from the host as plain values and is set as text, never HTML.
const card=$('card'),title=$('welcome-title'),lead=$('lead'),loader=$('loader'),loaderText=$('loader-text'),flow=$('flow'),steps=$('steps'),firstNote=$('first-note'),requirementsToggle=$('requirements'),footer=$('footer');
const STEPS=['Language','Check this computer','Choose what to install','Installing','Set up the owner'];
// The page's words in the person's language: the app's catalogue for it ({code, words}, from the
// preload; haskap:words when the language changes). T(key, values) is key's translation, or its
// English as written, with each {placeholder} filled; a key's closing {#hint} is never shown.
let words={code:'en',words:{}};
function T(key,values){const s=Object.hasOwn(words.words,key)?words.words[key]:String(key).replace(/\{#[^}]*\}$/,'');return values?s.replace(/\{(\w+)\}/g,(m,k)=>Object.hasOwn(values,k)?String(values[k]):m):s;}
// Puts the page's fixed words in the language: each element marked data-t (its text) and
// data-t-label (its aria-label), from the English it was written in; the page's lang, and its
// direction (right to left for Arabic, Hebrew, Persian and Urdu, as harness.ui.words.RTL).
const RTL=new Set(['ar','he','fa','ur']);
function translatePage(){
  if(document.documentElement){document.documentElement.lang=words.code||'en';document.documentElement.dir=RTL.has(String(words.code||'').split('-')[0])?'rtl':'ltr';}
  if(typeof document.querySelectorAll!=='function')return;
  for(const node of document.querySelectorAll('[data-t]')){if(node.dataset.en==null)node.dataset.en=node.textContent;node.textContent=T(node.dataset.en);}
  for(const node of document.querySelectorAll('[data-t-label]')){if(node.dataset.enLabel==null)node.dataset.enLabel=node.getAttribute('aria-label')||'';node.setAttribute('aria-label',T(node.dataset.enLabel));}
  const browser=$('footer-browser');if(browser)browser.textContent=T('To use your browser instead, start Haskap, then choose {command}.',{command:T('Backend')+(document.documentElement&&document.documentElement.dir==='rtl'?' ← ':' → ')+T('Open workspace in browser')});
}
let requirementsKey='',setup={mode:'plain'},view='',offer=null,check=null,installed=null,chosen=null,samples=[],install=null,experiments=false;
function updateLogVisibility(){
  const empty=!log.textContent.trim();
  log.hidden=empty;
  document.getElementById('log-empty').hidden=!empty;
}
updateLogVisibility();
function renderRequirements(value){
  const key=JSON.stringify(value);if(key===requirementsKey)return;
  const list=document.getElementById('platform-requirements');
  const rows=value.items.map(([label,text])=>{
    const row=document.createElement('div'),term=document.createElement('dt'),description=document.createElement('dd');
    term.textContent=label;description.textContent=text;row.append(term,description);return row;
  });
  list.replaceChildren(...rows);
  document.getElementById('requirements-title').textContent=T('{platform} requirements',{platform:value.platform});
  requirementsKey=key;
}
function render(message,busy,failed=false){
  status.textContent=message;
  status.hidden=!message.trim();
  start.disabled=busy;
  const label=busy?T('Starting…'):failed?T('Try again'):T('Start Haskap OSS');
  if(start.textContent!==label){start.textContent=label;if(busy)start.append(arcs());}
  state.dataset.state=busy?'busy':failed?'error':'idle';
  state.setAttribute('aria-busy',String(busy));
  if(failed)details.open=true;
}
function appendLog(text){log.textContent=(log.textContent+text).slice(-100000);updateLogVisibility();}
function el(tag,className,text){const node=document.createElement(tag);if(className)node.className=className;if(text!=null)node.textContent=text;return node;}
function button(words,primary,action){const node=el('button',primary?'start-button':'quiet-button',words);node.type='button';node.onclick=action;return node;}
// Bytes as a person reads a size: "about" is added where it is an estimate.
function size(n){n=Number(n)||0;if(n>=10e9)return Math.round(n/1e9)+' GB';if(n>=1e9)return (n/1e9).toFixed(1)+' GB';return Math.max(1,Math.round(n/1e6))+' MB';}
// The two small arcs of a wait (.ui-twin-mini), drawn before the words of what they are put in, and
// turning on from where they were when that is drawn anew.
function arcs(){const box=el('span','ui-twin-mini');box.setAttribute('aria-hidden','true');for(const c of['ui-arc ui-arc-a','ui-arc ui-arc-b']){const a=el('span',c);if(a.style)a.style.animationDelay=-(Date.now()%29640)+'ms';box.append(a);}return box;}
// The loader's words, its dots stepping as the app's do (. .. ...), kept in their place.
function loading(words){loader.hidden=!words;loaderText.replaceChildren(String(words||'').replace(/(…|\.\.\.)$/,''));if(words)for(let i=0;i<3;i++){const d=el('span','ui-dot','.');d.setAttribute('aria-hidden','true');loaderText.append(d);}loaderText.setAttribute('aria-label',words||'');}
// The step pills (none: n is null) and a flow card with its title and lead.
function stepView(n,heading,words){
  steps.hidden=n==null;
  if(n!=null)steps.replaceChildren(...STEPS.map((name,i)=>{const pill=el('li',null,(i+1)+'. '+T(name));pill.dataset.on=String(i===n);pill.dataset.done=String(i<n);if(i===n)pill.setAttribute('aria-current','step');return pill;}));
  card.className='welcome-card flow-card';title.hidden=false;title.className='';
  title.textContent=heading;lead.textContent=words||'';lead.hidden=!words;
  state.hidden=true;firstNote.hidden=true;flow.hidden=false;requirementsToggle.hidden=true;footer.hidden=true;
  document.getElementById('requirements-panel').hidden=true;requirementsToggle.setAttribute('aria-expanded','false');
  flow.replaceChildren();loading('');
}
// The Start card as the page was written (another platform, or a later start).
// The Start card's heading is what Haskap is (as the README says it), in the tagline's smaller
// size; its one button starts it (Start Haskap OSS).
function classicTitle(){title.hidden=false;title.className='tagline';title.textContent=T('An open-source software factory');}
function showClassic(){
  view='classic';steps.hidden=true;card.className='welcome-card';classicTitle();lead.hidden=true;
  state.hidden=false;flow.hidden=true;flow.replaceChildren();requirementsToggle.hidden=false;footer.hidden=false;firstNote.hidden=true;loading('');
}
// The language, first of all (step 1 of a Linux first start; before the Start card elsewhere):
// Automatic (this computer's) and each language in its own name, as large buttons. A choice
// switches the page (and the app's menus) at once, and Haskap opens in it (main.cjs
// haskap:language); Continue goes on (next). Settings, System, Language changes it later.
let choices=[],picked='auto';
function showLanguage(next){
  view='language';languageNext=next;
  stepView(setup.mode==='first'?0:null,T('Choose your language'),T('You can change it later in Settings, System, Language.'));
  const list=el('div','language-list');list.setAttribute('role','group');list.setAttribute('aria-label',T('Language'));
  for(const c of [{code:'auto',name:T('Automatic (this computer’s language)')},...choices]){
    const b=el('button','language-choice',c.name);b.type='button';if(c.code!=='auto')b.lang=c.code;
    b.setAttribute('aria-pressed',String(c.code===picked));
    b.onclick=async()=>{picked=c.code;for(const x of list.children)x.disabled=true;
      try{useWords(await window.haskapDesktop.language(c.code));}catch(_){/* the page stays as it is */}
      showLanguage(languageNext);const again=[...(flow.children[0]||{children:[]}).children].find(x=>x.getAttribute&&x.getAttribute('aria-pressed')==='true');if(again&&typeof again.focus==='function')again.focus();};
    list.append(b);
  }
  flow.replaceChildren(list,button(T('Continue'),true,()=>{asking=false;languageNext();}));
}
let languageNext=()=>{};
function showFirst(){if(asking||setup.mode==='first')showLanguage(()=>runCheck());else runCheck();}
// Step 2: setup.sh's checks of this computer (nothing downloads), then the sizes.
async function runCheck(){
  view='check';stepView(1,T('Checking this computer'),T('The first start sets Haskap up on this computer. You choose how much to install next.')+' '+T('Nothing has downloaded yet.'));loading(T('Checking…'));
  let result;
  try{result=await window.haskapDesktop.check();}
  catch(error){loading('');appendLog('\n'+String(error&&error.message||error)+'\n');details.open=true;
    flow.replaceChildren(el('p','flow-error',T('The check could not run. See Startup details.')),button(T('Check again'),true,()=>runCheck()));return;}
  offer=result.sizes;check=result.check;installed=result.installed||null;
  if(setup.mode==='more'){showChoose();return;}
  renderCheck();
}
const MARKS={ok:'✓',warn:'!',fail:'✕'};
function renderCheck(){
  loading('');const list=el('ul','checks');list.setAttribute('aria-label',T('This computer'));
  for(const item of check.checks){
    if(item.id==='packages'&&item.state==='ok')continue;
    const row=el('li');row.dataset.state=item.state;const said=el('div');said.append(el('span','check-name',T(item.name)));
    if(item.detail)said.append(el('small',null,T(item.detail)));
    row.append(el('span','mark mark-'+item.state,MARKS[item.state]),said,el('span','check-value',T(item.value)));list.append(row);
  }
  flow.replaceChildren(list);
  if(check.ok)flow.append(button(T('Continue'),true,()=>showChoose()));
  else flow.append(el('p','flow-error',T('Haskap cannot be installed on this computer yet. Do what the marked lines say, then check again.')),button(T('Check again'),true,()=>runCheck()));
}
// What each size is, in words; the counts and sizes come from install_sizes.json.
function sizeWords(id){
  const s=offer.sizes[id],entries=s.entries.length,part=pid=>(s.parts.find(p=>p.id===pid)||{bytes:0}).bytes;
  // Those it has only for Haskap's own agents are said apart from the hand-picked ones.
  const forAgents=(s.for_agents||[]).map(i=>(s.entries.find(e=>e.id===i)||{name:i}).name),picked=entries-forAgents.length;
  const agents=[...forAgents,...(s.sources||[]).map(n=>T('the {name} skills',{name:n}))];
  const voice=T('Voice input, with its lightest speech model (about {size}, runs on this computer)',{size:size(part('voice'))}),map=T('The map of your machines (about {size})',{size:size(part('machine-map'))});
  const needed=agents.length?[T('What Haskap’s own agents need: {list}',{list:agents.join(T(', {#between the items of a list}'))})]:[];
  const all=size(part('entries'));
  return{
    light:{line:T('Try Haskap. The model clients, {count} catalog entries hand-picked across the shelves that run on a model connection alone, what Haskap’s own agents need, and voice input.',{count:picked}),
      has:[T('Haskap and its sandbox'),T('The model clients: Codex, Claude Code, the Kimi Code CLI, the GitHub Copilot CLI'),T('The {count} catalog entries hand-picked across the shelves that run on a model connection alone',{count:picked}),...needed,T('{count} catalog entries in all (about {size})',{count:entries,size:all}),voice,map],
      not:[T('Document readers: installed the first time a task needs them'),T('Tool search model: keyword search until it is installed')]},
    medium:{line:T('Everyday use. {count} everyday catalog entries across the shelves, the document readers and tool search.',{count:picked}),
      has:[T('Everything in Light'),T('The {count} everyday catalog entries (with those Haskap’s own agents need, {total} entries, about {size})',{count:picked,total:entries,size:all}),T('Document readers (PDF and Excel)'),T('Tool search model (about {size}, runs on this computer)',{size:size(part('tool-search'))})],
      not:[]},
    full:{line:T('Everything. Every catalog entry and every optional tool.'),
      has:[T('Everything in Medium'),T('All {count} catalog entries (about {size})',{count:entries,size:all})],not:[]}
  }[id];
}
// A part's name from install_sizes.json in the language ("Catalog entries (58)" with its count).
function partName(name){const m=/^Catalog entries \((\d+)\)$/.exec(name);return m?T('Catalog entries ({count})',{count:m[1]}):T(name);}
const ORDER=['light','medium','full'];
function smaller(id){return installed&&ORDER.indexOf(id)<=ORDER.indexOf(installed);}
// Step 3: Light, Medium or Full, each with its size, what it is, whether it fits, and what it
// includes. With Install more… the sizes installed already are shown as installed.
function showChoose(){
  view='choose';const more=setup.mode==='more';
  if(!chosen||smaller(chosen))chosen=more?(ORDER.find(id=>!smaller(id))||null):offer.default;
  stepView(2,more?T('Install more'):T('How much should Haskap install?'),more?T('Choose a larger size. Installing more only adds: nothing installed is removed.'):T('You can add or remove catalog entries at any time from the Catalog. An entry a task needs is offered then.'));
  const group=el('div','sizes');group.setAttribute('role','radiogroup');group.setAttribute('aria-label',T('Install size'));
  const free=check.free_bytes;
  for(const id of ORDER){
    const s=offer.sizes[id],words=sizeWords(id),done=smaller(id);
    const option=el('button','size');option.type='button';option.setAttribute('role','radio');option.setAttribute('aria-checked',String(chosen===id));option.dataset.size=id;option.disabled=done;
    const name=el('span','size-name',s.name);if(s.default)name.append(el('em',null,T('Default')));
    const fits=free>=s.needs_bytes;
    const fit=el('span','fit',done?T('Installed'):fits?T('Fits: {free} free on this computer.',{free:size(free)}):T('Needs about {needs} free; this computer has {free}.',{needs:size(s.needs_bytes),free:size(free)}));fit.dataset.fits=String(done||fits);
    option.append(el('span','dot'),name,el('span','size-bytes',T('about {size}',{size:size(s.bytes)})),el('span','size-line',words.line),fit);
    option.onclick=()=>{chosen=id;showChoose();};group.append(option);
  }
  flow.append(group);
  if(!chosen){flow.append(el('p','flow-note',T('Everything is installed.')));return;}
  const s=offer.sizes[chosen],words=sizeWords(chosen),box=el('div','what');
  box.append(el('h3',null,T('{name} includes',{name:s.name})));const has=el('ul');for(const line of words.has)has.append(el('li',null,line));box.append(has);
  if(words.not.length){box.append(el('h3',null,T('Not included')));const not=el('ul','not');for(const line of words.not)not.append(el('li',null,line));box.append(not);}
  const which=el('details','entries');which.append(el('summary',null,T('Which catalog entries ({count})',{count:s.entries.length})));
  which.append(el('p','entry-names',s.entries.map(e=>e.nonfree?T('{name} (non-free)',{name:e.name}):e.name).join(T(', {#between the items of a list}'))));
  if(s.unknown_entries)which.append(el('p','flow-note',T('{count} of these have no measured size yet and are not counted.',{count:s.unknown_entries})));
  box.append(which);flow.append(box);
  flow.append(el('p','flow-note',T('Some entries are labelled non-free (for example Claude Code). They are not part of Haskap and are installed only from their publisher.')));
  // The Experiments (Crews, voice calls, custom entries), off unless ticked; Settings, System turns them on later.
  const x=offer.experiments;
  if(x&&!more){
    const lab=el('label','experiments-pick');const box=el('input');box.type='checkbox';box.id='experiments';box.checked=experiments;
    box.onchange=()=>{experiments=box.checked;showChoose();};
    const words=el('span');words.append(el('b',null,T('Also turn on the Experiments: Crews, voice calls and custom entries')),el('small',null,T('Working with people you trust, each on their own Haskap, voice calls in a group chat, and programs of your own in the Catalog. They are still being shaped. Nothing more is downloaded now: your first voice call asks before it downloads its voices (about {size}). You can also turn them on later in Settings, System.',{size:size(x.call_bytes)})));
    lab.append(box,words);flow.append(lab);
  }
  const fits=free>=s.needs_bytes,go=button(T('Install {name} (about {size})',{name:s.name,size:size(s.bytes)}),true,()=>beginInstall(chosen));
  go.disabled=!fits&&!more;go.id='install';flow.append(go);
}
async function beginInstall(id){
  chosen=id;showInstall(id);
  try{await window.haskapDesktop.install(id,experiments&&setup.mode!=='more');}
  catch(error){appendLog('\n'+String(error&&error.message||error)+'\n');showStopped();}
}
// Step 4: the loader, the overall bar with percent and time left, one row per part (the
// window's own close hides it; installing carries on); the rows are what setup's progress file
// says, nothing else. A part at its ceiling that is still writing says Finishing, its bar moving.
function showInstall(id){
  view='install';chosen=id;samples=[];const name=offer?offer.sizes[id].name:id[0].toUpperCase()+id.slice(1);
  stepView(3,T('Installing {name}',{name}),T('You can close this window. Installing carries on, and if it stops it picks up where it left off.'));loading(T('Installing'));
  const bar=el('progress','overall');bar.max=100;bar.value=0;bar.setAttribute('aria-label',T('Installed so far'));
  const said=el('p','overall-said',T('Starting…')),rows=el('ul','parts'),stopped=el('div','stopped');stopped.hidden=true;
  said.append(arcs());install={bar,said,rows,stopped};
  flow.append(bar,said,rows,stopped);
  if(offer)paint({rows:offer.sizes[id].parts.map(p=>({...p,state:'waiting',done_bytes:0})),percent:0,done_bytes:0,total_bytes:offer.sizes[id].bytes});
}
function left(progress){
  const now=Date.now();samples.push({t:now,d:progress.done_bytes});samples=samples.filter(s=>now-s.t<=300000);
  const first=samples[0],rate=first&&now-first.t>=10000?(progress.done_bytes-first.d)/((now-first.t)/1000):0;
  if(progress.percent>=100)return'';if(!(rate>0))return' · '+T('working out the time left');
  const minutes=Math.ceil((progress.total_bytes-progress.done_bytes)/rate/60);
  return' · '+(minutes<=1?T('about a minute left'):minutes<60?T('about {minutes} min left',{minutes}):T('about {hours} h {minutes} min left',{hours:Math.floor(minutes/60),minutes:minutes%60}));
}
function paint(progress){
  if(!install||!progress)return;
  install.bar.value=progress.percent;install.said.textContent=progress.percent+'%'+left(progress);
  install.rows.replaceChildren(...progress.rows.map(row=>{
    const item=el('li'),head=el('div','part'),done=row.state==='done';item.dataset.state=row.state;
    const name=el('span','part-name');if(done)name.append(el('span','mark mark-ok','✓'));name.append(partName(row.name));
    const state=done?(row.failed?T('done ({count} did not install)',{count:row.failed}):T('done')):row.state==='failed'?T('did not install'):row.state==='active'?(row.finishing?T('Finishing…'):T('{done} of {total}',{done:size(row.done_bytes),total:size(row.bytes)})):T('waiting');
    const at=el('span','part-state',state);if(row.state==='active')at.append(arcs());head.append(name,at);item.append(head);
    if(row.state==='active'){const bar=el('progress');if(!row.finishing){bar.max=row.bytes||1;bar.value=row.done_bytes;}item.append(bar);}
    return item;}));
}
function showStopped(){
  if(!install)return;loading('');install.stopped.hidden=false;details.open=true;
  install.stopped.replaceChildren(el('p','flow-error',T('Installing stopped before it finished. What finished is kept; it picks up where it left off. See Startup details.')),button(T('Try again'),true,()=>beginInstall(chosen)));
}
// Step 5: installed; the workspace opens on the owner's setup page (the startup window closes).
function showOwner(){view='owner';install=null;stepView(4,T('Set up the owner'),T('Installed. The workspace opens on the owner setup: your Gmail address, a Haskap password, a Gmail app password, then a code emailed to you.'));loading(T('Opening the workspace'));}
function applySetup(value){
  setup=value.setup||{mode:'plain'};
  if(setup.installing&&view!=='install'&&view!=='owner'){showInstall(setup.size);}
  if(view==='install'){
    paint(value.progress);
    if(setup.failed&&!value.busy)showStopped();
    else if(install&&!install.stopped.hidden&&value.busy){install.stopped.hidden=true;loading(T('Installing'));}
    // (Every part done: step 5 at once, while Haskap starts and makes the owner's setup link,
    // rather than the finished bars until the workspace opens and this window closes.)
    if((value.progress&&value.progress.state==='done'&&!setup.failed)||(!setup.installing&&!value.busy&&/workspace is ready/.test(value.message||'')))showOwner();
    return;
  }
  if(setup.mode==='more'){if(view!=='check'&&view!=='choose')runCheck();return;}
  if(view)return;
  if(setup.mode==='first')showFirst();
  else if(asking)showLanguage(()=>showClassic());
  else view='classic';
}
// The host's status: message is its English (what is read here), said the same in the person's language (shown).
window.haskapDesktop.onStatus(value=>{
  const message=value.message||'',said=typeof value.said==='string'?value.said:message;
  const failed=!value.busy&&/could not|failed|stopped \(exit|could not complete|stopped responding/i.test(message);
  render(failed?T('Startup failed. See Startup details.'):value.busy?(said||T('Starting Haskap…')):/^Ready to start Haskap\.?$/.test(message)?'':said,Boolean(value.busy),failed);
  if(value.log||failed)log.textContent=(log.textContent+(value.log||'\n'+said)).slice(-100000);
  updateLogVisibility();
  if(value.requirements)renderRequirements(value.requirements);
  applySetup(value);
});
start.onclick=async()=>{
  if(setup.mode==='first'){runCheck();return;}
  render(T('Starting Haskap…'),true);
  try{await window.haskapDesktop.start();}
  catch(error){
    log.textContent=(log.textContent+'\n'+String(error.message||error)).slice(-100000);
    updateLogVisibility();
    render(T('Startup failed. See Startup details.'),false,true);
  }
};
document.getElementById('requirements').onclick=()=>{
  const panel=document.getElementById('requirements-panel');
  panel.hidden=!panel.hidden;
  document.getElementById('requirements').setAttribute('aria-expanded',String(!panel.hidden));
};
for(const link of document.querySelectorAll('[data-doc]'))link.onclick=()=>window.haskapDesktop.documentation(link.dataset.doc);
// Whether the desktop never remembered a language (its first launch): the language is asked first.
let asking=false;
// The words: the language's from the start, and again when it changes (the host then sends its
// status again, which words the status, the requirements and the start button).
function useWords(value){
  if(!value||typeof value!=='object'||!value.words||typeof value.words!=='object')return;
  words={code:String(value.code||'en'),words:value.words};requirementsKey='';translatePage();
  if(Array.isArray(value.choices))choices=value.choices.filter(c=>c&&typeof c.code==='string'&&typeof c.name==='string');
  if(value.ask===true&&!view)asking=true;
  if(!view||view==='classic')classicTitle();
}
useWords(typeof window.haskapDesktop.words==='function'?window.haskapDesktop.words():null);
if(typeof window.haskapDesktop.onWords==='function')window.haskapDesktop.onWords(useWords);
