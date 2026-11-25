'use strict';
const $=id=>document.getElementById(id);
const status=$('status'),log=$('log'),start=$('start');
const state=$('startup-state'),details=$('startup-details');
// The Linux app's first start (the host's status says setup.mode): 1 First start, 2 Check this
// computer, 3 Choose what to install, 4 Installing, 5 Set up the owner (the workspace's own
// page). Everything shown comes from the host as plain values and is set as text, never HTML.
const card=$('card'),title=$('welcome-title'),lead=$('lead'),loader=$('loader'),loaderText=$('loader-text'),flow=$('flow'),steps=$('steps'),firstNote=$('first-note'),requirementsToggle=$('requirements'),footer=$('footer');
const STEPS=['First start','Check this computer','Choose what to install','Installing','Set up the owner'];
let requirementsKey='',setup={mode:'plain'},view='',offer=null,check=null,installed=null,chosen=null,samples=[],install=null;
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
  document.getElementById('requirements-title').textContent=value.platform+' requirements';
  document.getElementById('python-doc').hidden=value.platform!=='Windows';
  requirementsKey=key;
}
function render(message,busy,failed=false){
  status.textContent=message;
  status.hidden=!message.trim();
  start.disabled=busy;
  start.textContent=busy?'Starting…':failed?'Try again':'Start Haskap OSS';
  state.dataset.state=busy?'busy':failed?'error':'idle';
  state.setAttribute('aria-busy',String(busy));
  if(failed)details.open=true;
}
function appendLog(text){log.textContent=(log.textContent+text).slice(-100000);updateLogVisibility();}
function el(tag,className,text){const node=document.createElement(tag);if(className)node.className=className;if(text!=null)node.textContent=text;return node;}
function button(words,primary,action){const node=el('button',primary?'start-button':'quiet-button',words);node.type='button';node.onclick=action;return node;}
// Bytes as a person reads a size: "about" is added where it is an estimate.
function size(n){n=Number(n)||0;if(n>=10e9)return Math.round(n/1e9)+' GB';if(n>=1e9)return (n/1e9).toFixed(1)+' GB';return Math.max(1,Math.round(n/1e6))+' MB';}
// The loader's words, its dots stepping as the app's do (. .. ...), kept in their place.
function loading(words){loader.hidden=!words;loaderText.replaceChildren(String(words||'').replace(/(…|\.\.\.)$/,''));if(words)for(let i=0;i<3;i++){const d=el('span','ui-dot','.');d.setAttribute('aria-hidden','true');loaderText.append(d);}loaderText.setAttribute('aria-label',words||'');}
// The step pills and the card for step ``n`` (0-4), with its title and lead.
function stepView(n,heading,words){
  steps.hidden=false;
  steps.replaceChildren(...STEPS.map((name,i)=>{const pill=el('li',null,(i+1)+'. '+name);pill.dataset.on=String(i===n);pill.dataset.done=String(i<n);if(i===n)pill.setAttribute('aria-current','step');return pill;}));
  const left=n>0;card.className=left?'welcome-card flow-card':'welcome-card';
  title.textContent=heading;lead.textContent=words||'';lead.hidden=!words;
  state.hidden=left;firstNote.hidden=n!==0;flow.hidden=!left;requirementsToggle.hidden=left;footer.hidden=left;
  if(left){document.getElementById('requirements-panel').hidden=true;requirementsToggle.setAttribute('aria-expanded','false');}
  flow.replaceChildren();loading('');
}
function showFirst(){view='first';stepView(0,'Set up Haskap OSS','');}
// Step 2: setup.sh's checks of this computer (nothing downloads), then the sizes.
async function runCheck(){
  view='check';stepView(1,'Checking this computer','Nothing has downloaded yet.');loading('Checking…');
  let result;
  try{result=await window.haskapDesktop.check();}
  catch(error){loading('');appendLog('\n'+String(error&&error.message||error)+'\n');details.open=true;
    flow.replaceChildren(el('p','flow-error','The check could not run. See Startup details.'),button('Check again',true,()=>runCheck()));return;}
  offer=result.sizes;check=result.check;installed=result.installed||null;
  if(setup.mode==='more'){showChoose();return;}
  renderCheck();
}
const MARKS={ok:'✓',warn:'!',fail:'✕'};
function renderCheck(){
  loading('');const list=el('ul','checks');list.setAttribute('aria-label','This computer');
  for(const item of check.checks){
    if(item.id==='packages'&&item.state==='ok')continue;
    const row=el('li');row.dataset.state=item.state;const words=el('div');words.append(el('span','check-name',item.name));
    if(item.detail)words.append(el('small',null,item.detail));
    row.append(el('span','mark mark-'+item.state,MARKS[item.state]),words,el('span','check-value',item.value));list.append(row);
  }
  flow.replaceChildren(list);
  if(check.ok)flow.append(button('Continue',true,()=>showChoose()));
  else flow.append(el('p','flow-error','Haskap cannot be installed on this computer yet. Do what the marked lines say, then check again.'),button('Check again',true,()=>runCheck()));
}
// What each size is, in words; the counts and sizes come from install_sizes.json.
function sizeWords(id){
  const s=offer.sizes[id],entries=s.entries.length,part=pid=>(s.parts.find(p=>p.id===pid)||{bytes:0}).bytes;
  // Those it has only for Haskap's own agents are said apart from the hand-picked ones.
  const forAgents=(s.for_agents||[]).map(i=>(s.entries.find(e=>e.id===i)||{name:i}).name),picked=entries-forAgents.length;
  const agents=[...forAgents,...(s.sources||[]).map(n=>'the '+n+' skills')];
  const voice='Voice input, with its lightest speech model (about '+size(part('voice'))+', runs on this computer)';
  const needed=agents.length?['What Haskap’s own agents need: '+agents.join(', ')]:[];
  return{
    light:{line:'Try Haskap. The model clients, '+picked+' catalog entries hand-picked across the shelves that run on a model connection alone, what Haskap’s own agents need, and voice input.',
      has:['Haskap and its sandbox','The model clients: Codex, Claude Code, the Kimi Code CLI, the GitHub Copilot CLI','The '+picked+' catalog entries hand-picked across the shelves that run on a model connection alone',...needed,entries+' catalog entries in all (about '+size(part('entries'))+')',voice],
      not:['Document readers, CAD and writing tools: installed the first time a task needs them','Tool search model: keyword search until it is installed']},
    medium:{line:'Everyday use. '+picked+' everyday catalog entries across the shelves, the document readers and tool search.',
      has:['Everything in Light','The '+picked+' everyday catalog entries (with those Haskap’s own agents need, '+entries+' entries, about '+size(part('entries'))+')','Document readers (PDF and Excel)','Tool search model (about '+size(part('tool-search'))+', runs on this computer)'],
      not:['CAD and offline LaTeX: installed the first time a task needs them']},
    full:{line:'Everything. Every catalog entry and every optional tool.',
      has:['Everything in Medium','All '+entries+' catalog entries (about '+size(part('entries'))+')','CAD tools, offline LaTeX, Graphviz and Mermaid'],not:[]}
  }[id];
}
const ORDER=['light','medium','full'];
function smaller(id){return installed&&ORDER.indexOf(id)<=ORDER.indexOf(installed);}
// Step 3: Light, Medium or Full, each with its size, what it is, whether it fits, and what it
// includes. With Install more… the sizes installed already are shown as installed.
function showChoose(){
  view='choose';const more=setup.mode==='more';
  if(!chosen||smaller(chosen))chosen=more?(ORDER.find(id=>!smaller(id))||null):offer.default;
  stepView(2,more?'Install more':'How much should Haskap install?',more?'Choose a larger size. Installing more only adds: nothing installed is removed.':'You can add or remove catalog entries at any time from the Catalog. An entry a task needs is offered then.');
  const group=el('div','sizes');group.setAttribute('role','radiogroup');group.setAttribute('aria-label','Install size');
  const free=check.free_bytes;
  for(const id of ORDER){
    const s=offer.sizes[id],words=sizeWords(id),done=smaller(id);
    const option=el('button','size');option.type='button';option.setAttribute('role','radio');option.setAttribute('aria-checked',String(chosen===id));option.dataset.size=id;option.disabled=done;
    const name=el('span','size-name',s.name);if(s.default)name.append(el('em',null,'Default'));
    const fits=free>=s.needs_bytes;
    const fit=el('span','fit',done?'Installed':fits?'Fits: '+size(free)+' free on this computer.':'Needs about '+size(s.needs_bytes)+' free; this computer has '+size(free)+'.');fit.dataset.fits=String(done||fits);
    option.append(el('span','dot'),name,el('span','size-bytes','about '+size(s.bytes)),el('span','size-line',words.line),fit);
    option.onclick=()=>{chosen=id;showChoose();};group.append(option);
  }
  flow.append(group);
  if(!chosen){flow.append(el('p','flow-note','Everything is installed.'));return;}
  const s=offer.sizes[chosen],words=sizeWords(chosen),box=el('div','what');
  box.append(el('h3',null,s.name+' includes'));const has=el('ul');for(const line of words.has)has.append(el('li',null,line));box.append(has);
  if(words.not.length){box.append(el('h3',null,'Not included'));const not=el('ul','not');for(const line of words.not)not.append(el('li',null,line));box.append(not);}
  const which=el('details','entries');which.append(el('summary',null,'Which catalog entries ('+s.entries.length+')'));
  which.append(el('p','entry-names',s.entries.map(e=>e.name+(e.nonfree?' (non-free)':'')).join(', ')));
  if(s.unknown_entries)which.append(el('p','flow-note',s.unknown_entries+' of these have no measured size yet and are not counted.'));
  box.append(which);flow.append(box);
  flow.append(el('p','flow-note','Some entries are labelled non-free (for example Claude Code). They are not part of Haskap and are installed only from their publisher.'));
  const fits=free>=s.needs_bytes,go=button('Install '+s.name+' (about '+size(s.bytes)+')',true,()=>beginInstall(chosen));
  go.disabled=!fits&&!more;go.id='install';flow.append(go);
}
async function beginInstall(id){
  chosen=id;showInstall(id);
  try{await window.haskapDesktop.install(id);}
  catch(error){appendLog('\n'+String(error&&error.message||error)+'\n');showStopped();}
}
// Step 4: the loader, the overall bar with percent and time left, one row per part (the
// window's own close hides it; installing carries on); the rows are what setup's progress file
// says, nothing else. A part at its ceiling that is still writing says Finishing, its bar moving.
function showInstall(id){
  view='install';chosen=id;samples=[];const name=offer?offer.sizes[id].name:id[0].toUpperCase()+id.slice(1);
  stepView(3,'Installing '+name,'You can close this window. Installing carries on, and if it stops it picks up where it left off.');loading('Installing');
  const bar=el('progress','overall');bar.max=100;bar.value=0;bar.setAttribute('aria-label','Installed so far');
  const said=el('p','overall-said','Starting…'),rows=el('ul','parts'),stopped=el('div','stopped');stopped.hidden=true;
  install={bar,said,rows,stopped};
  flow.append(bar,said,rows,stopped);
  if(offer)paint({rows:offer.sizes[id].parts.map(p=>({...p,state:'waiting',done_bytes:0})),percent:0,done_bytes:0,total_bytes:offer.sizes[id].bytes});
}
function left(progress){
  const now=Date.now();samples.push({t:now,d:progress.done_bytes});samples=samples.filter(s=>now-s.t<=300000);
  const first=samples[0],rate=first&&now-first.t>=10000?(progress.done_bytes-first.d)/((now-first.t)/1000):0;
  if(progress.percent>=100)return'';if(!(rate>0))return' · working out the time left';
  const minutes=Math.ceil((progress.total_bytes-progress.done_bytes)/rate/60);
  return minutes<=1?' · about a minute left':minutes<60?' · about '+minutes+' min left':' · about '+Math.floor(minutes/60)+' h '+(minutes%60)+' min left';
}
function paint(progress){
  if(!install||!progress)return;
  install.bar.value=progress.percent;install.said.textContent=progress.percent+'%'+left(progress);
  install.rows.replaceChildren(...progress.rows.map(row=>{
    const item=el('li'),head=el('div','part'),done=row.state==='done';item.dataset.state=row.state;
    const name=el('span','part-name');if(done)name.append(el('span','mark mark-ok','✓'));name.append(row.name);
    const words=done?(row.failed?'done ('+row.failed+' did not install)':'done'):row.state==='failed'?'did not install':row.state==='active'?(row.finishing?'Finishing…':size(row.done_bytes)+' of '+size(row.bytes)):'waiting';
    head.append(name,el('span','part-state',words));item.append(head);
    if(row.state==='active'){const bar=el('progress');if(!row.finishing){bar.max=row.bytes||1;bar.value=row.done_bytes;}item.append(bar);}
    return item;}));
}
function showStopped(){
  if(!install)return;loading('');install.stopped.hidden=false;details.open=true;
  install.stopped.replaceChildren(el('p','flow-error','Installing stopped before it finished. What finished is kept; it picks up where it left off. See Startup details.'),button('Try again',true,()=>beginInstall(chosen)));
}
// Step 5: installed; the workspace opens on the owner's setup page (the startup window closes).
function showOwner(){view='owner';install=null;stepView(4,'Set up the owner','Installed. The workspace opens on the owner setup: your Gmail address, a Haskap password, a Gmail app password, then a code emailed to you.');loading('Opening the workspace');}
function applySetup(value){
  setup=value.setup||{mode:'plain'};
  if(setup.installing&&view!=='install'&&view!=='owner'){showInstall(setup.size);}
  if(view==='install'){
    paint(value.progress);
    if(setup.failed&&!value.busy)showStopped();
    else if(install&&!install.stopped.hidden&&value.busy){install.stopped.hidden=true;loading('Installing');}
    if(!setup.installing&&!value.busy&&/workspace is ready/.test(value.message||''))showOwner();
    return;
  }
  if(setup.mode==='more'){if(view!=='check'&&view!=='choose')runCheck();return;}
  if(view)return;
  if(setup.mode==='first')showFirst();
  else view='classic';
}
window.haskapDesktop.onStatus(value=>{
  const message=value.message||'';
  const failed=!value.busy&&/could not|failed|stopped \(exit|could not complete|stopped responding/i.test(message);
  render(failed?'Startup failed. See Startup details.':value.busy?(message||'Starting Haskap…'):/^Ready to start Haskap\.?$/.test(message)?'':message,Boolean(value.busy),failed);
  if(value.log||failed)log.textContent=(log.textContent+(value.log||'\n'+message)).slice(-100000);
  updateLogVisibility();
  if(value.requirements)renderRequirements(value.requirements);
  applySetup(value);
});
start.onclick=async()=>{
  if(setup.mode==='first'){runCheck();return;}
  render('Starting Haskap…',true);
  try{await window.haskapDesktop.start();}
  catch(error){
    log.textContent=(log.textContent+'\n'+String(error.message||error)).slice(-100000);
    updateLogVisibility();
    render('Startup failed. See Startup details.',false,true);
  }
};
document.getElementById('requirements').onclick=()=>{
  const panel=document.getElementById('requirements-panel');
  panel.hidden=!panel.hidden;
  document.getElementById('requirements').setAttribute('aria-expanded',String(!panel.hidden));
};
for(const link of document.querySelectorAll('[data-doc]'))link.onclick=()=>window.haskapDesktop.documentation(link.dataset.doc);
