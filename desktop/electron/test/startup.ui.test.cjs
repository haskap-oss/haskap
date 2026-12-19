'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const {madeIcons}=require('./brand_icons.cjs');
test('startup shows the same logo as the UI and bundles canonical UI fonts',()=>{
  const root=path.resolve(__dirname,'../../..'),startup=path.join(__dirname,'../startup');
  // The UI's own logo art, haskap-oss.svg, byte for byte: the build copies it from
  // harness/ui/assets (python -m harness.desktop_icons desktop), and a copy already made is the same.
  const svg=fs.readFileSync(path.join(root,'harness/ui/assets/haskap-oss.svg'));
  assert.deepEqual(fs.readFileSync(path.join(madeIcons().electron,'startup/assets/haskap-oss.svg')),svg);
  const kept=path.join(startup,'assets/haskap-oss.svg');
  if(fs.existsSync(kept))assert.deepEqual(fs.readFileSync(kept),svg,'the startup logo made by the last build is the UI\'s');
  for(const old of ['logo.png','haskap.png'])assert(!fs.existsSync(path.join(startup,'assets',old)),'no old logo is left beside it: '+old);
  for(const name of ['Geist-Variable.woff2','InstrumentSerif-Italic.woff2'])assert.deepEqual(fs.readFileSync(path.join(startup,'assets/fonts',name)),fs.readFileSync(path.join(root,'harness/ui/assets/fonts',name)));
  const html=fs.readFileSync(path.join(startup,'index.html'),'utf8'),css=fs.readFileSync(path.join(startup,'startup.css'),'utf8');
  assert.match(html,/<img class="brand-mark" src="assets\/haskap-oss.svg"/);
  assert.match(html,/font-src 'self'/);
  // The logo is drawn as the UI's: nothing added to it (no glow, mask or filter on its own rules).
  const marks=css.match(/[^}]*\.brand-mark[^{]*\{[^}]*\}/g)||[];assert(marks.length,'the logo has its rules');
  for(const m of marks)assert.doesNotMatch(m,/brand-mark::|filter:|mask:|radial-gradient/,m);
  assert.match(css,/font:14px\/1\.5 Geist/);
  assert.match(css,/font-family:"Instrument Serif"/);
});
test('startup palette stays aligned with the canonical light and dark UI',()=>{
  const css=fs.readFileSync(path.join(__dirname,'../startup/startup.css'),'utf8');
  const canonical=fs.readFileSync(path.resolve(__dirname,'../../../harness/ui/index.html'),'utf8');
  for(const name of ['bg','panel','raised','ink','dim','faint','line','line-soft','link','accent-fill','accent-hover','on-accent']){
    const values=Array.from(css.matchAll(new RegExp('--'+name+':([^;}]+)','g')),match=>match[1]);
    assert.equal(values.length,2,name);
    for(const value of values)assert.ok(canonical.includes('--'+name+':'+value),name+':'+value);
  }
});
test('startup keeps Haskap branding, removes the subtitle and pins every button state to berry',()=>{
  const folder=path.join(__dirname,'../startup');
  const html=fs.readFileSync(path.join(folder,'index.html'),'utf8'),css=fs.readFileSync(path.join(folder,'startup.css'),'utf8');
  assert.match(html,/<span>Haskap<\/span>/);
  assert.match(html,/>Start Haskap OSS<\/button>/);
  assert.doesNotMatch(html,/class="intro"|Start Haskap to open your workspace/);
  // The logo's berry replaces the old slate blue everywhere, Start Haskap OSS included.
  assert.doesNotMatch(css,/#4D6797/i);
  assert.match(css,/\.start-button\{background:linear-gradient\(180deg,var\(--berry\),var\(--berry-shade\)\);color:var\(--on-berry\)/);
  assert.match(css,/\.start-button,\.start-button:hover:not\(:disabled\)\{[^}]*color:var\(--on-berry\)/);
  assert.match(css,/\.start-button:disabled\{opacity:1;cursor:wait\}/);
  assert.match(css,/\.start-button:focus-visible\{outline-color:var\(--berry\)\}/);
});
function fixture(start=async()=>{}){
  const node=()=>({disabled:false,hidden:true,textContent:'',dataset:{},attributes:{},children:[],append(...children){this.children.push(...children);},replaceChildren(...children){this.children=children;},setAttribute(name,value){this.attributes[name]=value;}});
  const elements=Object.fromEntries(['status','log','log-empty','start','platform-requirements','requirements-title','requirements-panel','requirements','startup-state','startup-details','card','welcome-title','lead','loader','loader-text','flow','steps','first-note','footer'].map(id=>[id,node()]));
  const details=elements['startup-details'];details.open=false;let onStatus;
  vm.runInNewContext(fs.readFileSync(path.join(__dirname,'../startup/startup.js'),'utf8'),{document:{createElement:node,getElementById:id=>elements[id],querySelector:()=>details,querySelectorAll:()=>[]},window:{haskapDesktop:{start,onStatus:fn=>{onStatus=fn;}}}});
  return{elements,details,status:value=>onStatus(value)};
}
test('requirements stay collapsed while status updates and logs stream',()=>{
  const requirements={platform:'Linux',items:[['Architecture','x86-64 or ARM64.']]};
  const ui=fixture();ui.status({busy:true,message:'Installing tools',requirements,log:'checked download\n'});
  assert.equal(ui.elements['requirements-panel'].hidden,true);
  assert.equal(ui.elements['platform-requirements'].children[0].children[1].textContent,'x86-64 or ARM64.');
  ui.elements.requirements.onclick();assert.equal(ui.elements['requirements-panel'].hidden,false);
  const row=ui.elements['platform-requirements'].children[0];
  ui.status({busy:true,message:'Installing tools',requirements});
  assert.equal(ui.elements['platform-requirements'].children[0],row);
  assert.equal(ui.elements['requirements-panel'].hidden,false);
});
test('status copy is objective and preserves actual startup progress',()=>{
  const ui=fixture();ui.status({message:'Ready to start Haskap.',busy:false});
  assert.equal(ui.elements.status.textContent,'');
  assert.equal(ui.elements.status.hidden,true);
  ui.status({message:'Installing tools',busy:true});assert.equal(ui.elements.status.textContent,'Installing tools');
  assert.equal(ui.elements.status.hidden,false);
  ui.status({message:'Startup failed',busy:false});assert.equal(ui.elements.status.hidden,false);
  ui.status({message:'Ready to start Haskap.',busy:false});assert.equal(ui.elements.status.hidden,true);
});
test('startup details show an empty state until non-whitespace output arrives',()=>{
  const ui=fixture();assert.equal(ui.elements.log.hidden,true);assert.equal(ui.elements['log-empty'].hidden,false);
  ui.status({busy:true,log:' \n'});assert.equal(ui.elements.log.hidden,true);
  ui.status({busy:true,log:'Checking runtime\n'});assert.equal(ui.elements.log.hidden,false);assert.equal(ui.elements['log-empty'].hidden,true);
  assert.equal(ui.details.open,false);
  ui.status({busy:false,message:'Startup failed',log:'Missing dependency'});assert.equal(ui.details.open,true);assert.equal(ui.elements.log.hidden,false);
});
// Every platform's app carries its own Python, so the page offers no Python download.
test('requirements use plain text, and no platform is sent to download Python',()=>{
  const ui=fixture();ui.status({requirements:{platform:'Windows',items:[['Python','<b>Python 3.10+</b>']]}});
  assert.equal(ui.elements['requirements-title'].textContent,'Windows requirements');
  assert.equal(ui.elements['platform-requirements'].children[0].children[1].textContent,'<b>Python 3.10+</b>');
  const page=file=>fs.readFileSync(path.join(__dirname,'..',file),'utf8');
  assert(!/python\.org|data-doc="python"/.test(page('startup/index.html')+page('main.cjs')));
});
test('startup failure reveals the log and enables retry',async()=>{
  const ui=fixture(async()=>{throw Error('Missing prerequisite');});
  await ui.elements.start.onclick();assert.equal(ui.details.open,true);assert.equal(ui.elements.start.disabled,false);
  assert.match(ui.elements.log.textContent,/Missing prerequisite/);
  assert.equal(ui.elements.start.textContent,'Try again');
  assert.equal(ui.elements['startup-state'].dataset.state,'error');
});
test('busy state prevents repeated starts and restores the primary action afterwards',()=>{
  const ui=fixture();ui.status({busy:true,message:'Starting the isolated backend'});
  assert.equal(ui.elements.start.disabled,true);
  assert.equal(ui.elements.start.textContent,'Starting…');
  assert.equal(ui.elements['startup-state'].attributes['aria-busy'],'true');
  assert.equal(ui.details.open,false);
  ui.status({busy:false,message:'Haskap’s workspace is ready.'});
  assert.equal(ui.elements.start.disabled,false);
  assert.equal(ui.elements.start.textContent,'Start Haskap OSS');
  assert.equal(ui.elements['startup-state'].attributes['aria-busy'],'false');
});
test('requirements toggle exposes its expanded state without changing startup',()=>{
  const ui=fixture();ui.elements.requirements.onclick();
  assert.equal(ui.elements.requirements.attributes['aria-expanded'],'true');
  ui.elements.requirements.onclick();
  assert.equal(ui.elements.requirements.attributes['aria-expanded'],'false');
  assert.equal(ui.elements['requirements-panel'].hidden,true);
});
test('diagnostics remain bounded and untrusted output is plain text',()=>{
  const ui=fixture();ui.status({busy:true,log:'x'.repeat(100001)});
  assert.equal(ui.elements.log.textContent.length,100000);
  ui.status({busy:false,message:'failed',log:'<script>untrusted</script>'});
  assert.ok(ui.elements.log.textContent.endsWith('<script>untrusted</script>'));
  assert.equal(ui.details.open,true);
});
test('backend failure status automatically reveals the diagnostic log',()=>{
  const ui=fixture();ui.status({busy:false,message:'Haskap could not start.',log:'Access denied'});
  assert.equal(ui.details.open,true);assert.equal(ui.elements.log.textContent,'Access denied');
});
test('failure messages are preserved even when the backend sends no log',()=>{
  const ui=fixture();ui.status({busy:false,message:'Haskap OSS stopped responding.'});
  assert.match(ui.elements.log.textContent,/stopped responding/);
  assert.equal(ui.details.open,true);
});