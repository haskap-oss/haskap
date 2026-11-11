'use strict';
const status=document.getElementById('status'),log=document.getElementById('log'),start=document.getElementById('start');
const state=document.getElementById('startup-state'),details=document.getElementById('startup-details');
let requirementsKey='';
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
window.haskapDesktop.onStatus(value=>{
  const message=value.message||'';
  const failed=!value.busy&&/could not|failed|stopped \(exit|could not complete|stopped responding/i.test(message);
  render(failed?'Startup failed. See Startup details.':value.busy?(message||'Starting Haskap…'):/^Ready to start Haskap\.?$/.test(message)?'':message,Boolean(value.busy),failed);
  if(value.log||failed)log.textContent=(log.textContent+(value.log||'\n'+message)).slice(-100000);
  updateLogVisibility();
  if(value.requirements)renderRequirements(value.requirements);
});
start.onclick=async()=>{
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
for(const button of document.querySelectorAll('[data-doc]'))button.onclick=()=>window.haskapDesktop.documentation(button.dataset.doc);
