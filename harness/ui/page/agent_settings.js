// harness/ui/page/agent_settings.js
// Purpose: Shared agent-setting labels, tooltips, and built-in/custom profile controls.
// Used by: inlined into the page by harness.ui.server.page_bytes; index.html profile, workflow, setup and run views;
//   page/myagents.js custom-agent forms; page/myworkflows.js saved and proposed workflows; page/graph.js agent details.
const AGENT_SETTINGS_CSS = `
.as-chips{display:flex;flex-wrap:wrap;gap:5px;align-items:center;min-width:0;margin-top:4px}
.as-chip{position:relative;display:inline-flex;align-items:center;gap:4px;width:max-content;max-width:100%;padding:2px 7px;
  border:1px solid var(--line);border-radius:6px;background:var(--panel);color:var(--ink);font-size:12px;font-weight:400;
  line-height:1.4;white-space:nowrap;cursor:default}
.as-chip .as-k{color:var(--dim)} .as-chip .as-v{font-weight:600}
.as-chip[data-value=auto],.as-chip[data-value=handoffs],.as-chip[data-value=notifies]{border-style:dashed}
.as-chip[data-value=on],.as-chip[data-value=blind],.as-chip[data-value=asks]{border-style:double;border-width:3px;padding:0 5px}
.as-chip[data-value=board],.as-chip[data-value=approval]{border-style:dotted;border-width:2px;padding:1px 6px}
.as-chip:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
.as-chip[data-source=run] .as-run{font-size:10px;font-weight:600;color:var(--accent)}
.as-tooltip{position:fixed;z-index:1000;width:min(320px,calc(100vw - 16px));max-height:min(440px,calc(100vh - 16px));overflow:auto;
  padding:12px 14px;border:1px solid var(--line);border-radius:var(--r-card);background:var(--raised);color:var(--ink);
  box-shadow:var(--shadow-lg);font-size:12.5px;font-weight:400;line-height:1.5;white-space:normal;overflow-wrap:anywhere;pointer-events:none}
.as-tooltip a{pointer-events:auto}
.as-tooltip h5{margin:0 0 5px;font-size:13px}.as-tooltip p{margin:5px 0}.as-tooltip .as-scale{display:flex;flex-wrap:wrap;gap:5px;margin:8px 0}
.as-tooltip .as-scale span{flex:1 1 auto;text-align:center;padding:3px 6px;border:1px solid transparent;border-radius:6px;background:var(--panel);color:var(--dim);font-size:11px}
.as-tooltip .as-scale span[aria-current=true]{background:var(--accent);color:var(--on-accent);font-weight:600}
.as-tooltip .as-meta{color:var(--dim)}.as-tooltip .as-reason{color:var(--ink)}
.as-warning{display:inline-flex;align-items:center;width:max-content;max-width:100%;margin-top:5px;padding:2px 7px;border:1px solid var(--st-warning);
  border-radius:6px;color:var(--st-warning);background:var(--raised);font-size:12px;font-weight:600;line-height:1.4}
.as-form{display:flex;flex-direction:column;gap:12px;min-width:0}.as-form>h4{margin:0;font-size:15px}
.as-field{margin:0;padding:0;border:0;min-width:0}.as-field>legend{padding:0;font-weight:600;font-size:14px}
.as-form-purpose{margin:2px 0 6px;color:var(--dim);font-size:12.5px}
.as-seg{display:inline-flex;flex-wrap:wrap;max-width:100%;border:1px solid var(--line);border-radius:var(--r-ctl);overflow:hidden;background:var(--raised)}
.as-seg input{position:absolute;opacity:0;width:1px;height:1px;margin:0}
.as-seg label{position:relative;display:flex;align-items:center;justify-content:center;min-height:34px;padding:5px 10px;background:transparent;
  font-size:12px;text-align:center;white-space:nowrap;cursor:pointer}
.as-seg label+label{border-left:1px solid var(--line)}
.as-seg label:has(input:checked){background:var(--panel);color:var(--link);box-shadow:none;font-weight:600}
.as-seg label:has(input:focus-visible){outline:2px solid var(--accent);outline-offset:-2px}
.as-seg label:has(input:disabled){color:var(--dim);cursor:not-allowed}
.as-choice-hint{margin:5px 0 0;min-height:1.4em;color:var(--dim);font-size:12.5px}
.as-preview{margin:0;padding:9px 11px;border:1px solid var(--line-soft);border-radius:var(--r-box);background:var(--panel)}
.as-preview>span{display:block;color:var(--dim);font-size:12.5px;font-weight:600}
.aprof-settings{margin:2px 0 4px}.agent-settings-details{margin:4px 0}.agent-settings-details>summary{cursor:pointer;color:var(--link);font-size:13px}
.agent-settings-list{list-style:none;margin:8px 0 0;padding:0;display:flex;flex-direction:column;gap:9px}
.agent-settings-list .nm{font-weight:600;font-size:13px}.run-agent-settings{margin:0 0 12px}
ul.aprows{overflow:visible}.aprows>li,.aprof-group{position:relative}.aprows>li:has(.as-chip:hover),.aprows>li:has(.as-chip:focus),
.aprof-group:has(.as-chip:hover),.aprof-group:has(.as-chip:focus){z-index:30}
@media(max-width:520px){.as-tooltip{width:calc(100vw - 16px)}}
`;
(() => { const s = document.createElement('style'); s.id = 'agent-settings-css'; s.textContent = AGENT_SETTINGS_CSS; document.head.append(s); })();

const AGENT_SETTING_KEYS = ['web_search', 'downloads', 'communication', 'interrupts'];
const AGENT_SOURCE_WORDS = {profile: 'From the agent profile', workflow: 'Set by this workflow', run: 'Changed for this run', recorded: 'Recorded for this run'};
let agentSettingTipId = 0, agentSettingOpenTip = null;

function agentSettingDefinition(key, subject, options){
  const registries = [options && options.setting_choices, options && options.definitions,
    subject && subject.setting_choices, subject && subject.setting_definitions];
  const supplied = registries.find(r => r && r[key]);
  if (!supplied || !supplied[key]) return null;
  const declaration = supplied[key], choices = declaration.choices ?? declaration.values;
  const values = Array.isArray(choices) ? choices : Object.entries(choices || {}).map(([value, choice]) =>
    ({value, ...(typeof choice === 'string' ? {label: choice} : choice)}));
  if (!declaration.label || !values.length || values.some(x => !x || !x.value || !x.label)) return null;
  return {...declaration, values};
}
function agentSettingContainerRaw(container, key){
  if (!container || typeof container !== 'object') return undefined;
  if (Object.prototype.hasOwnProperty.call(container, key)) return container[key];
  for (const k of ['effective_settings', 'agent_settings', 'settings']) {
    const inner = container[k];
    if (inner && typeof inner === 'object' && Object.prototype.hasOwnProperty.call(inner, key)) return inner[key];
  }
  return undefined;
}
function agentSettingRaw(subject, key){
  for (const k of ['effective_settings', 'agent_settings', 'settings']) {
    const container = subject && subject[k];
    if (container && typeof container === 'object' && Object.prototype.hasOwnProperty.call(container, key)) return container[key];
  }
  return agentSettingContainerRaw(subject, key);
}
function agentSettingParameterRaw(subject, key){
  const params = subject && (subject.parameters || subject.agent_parameters || subject.step_parameters);
  for (const container of [params, params && params.agent_settings, params && params.settings]) {
    if (container && typeof container === 'object' && Object.prototype.hasOwnProperty.call(container, key)) return container[key];
  }
  return undefined;
}
function agentSettingValue(raw){
  if (typeof raw === 'string') return raw;
  if (!raw || typeof raw !== 'object') return '';
  return String(raw.value ?? raw.mode ?? raw.effective ?? raw.setting ?? '');
}
function agentSettingSource(raw, fallback){
  const source = raw && typeof raw === 'object' ? String(raw.source || raw.origin || '') : '';
  return ({agent: 'profile', agent_profile: 'profile', workflow_parameter: 'workflow', run_override: 'run'})[source] || source || fallback || 'profile';
}
function agentSettingReason(member, key, raw){
  if (raw && typeof raw === 'object' && raw.reason) return String(raw.reason);
  for (const container of [member && member.parameter_reasons, member && member.reasons,
    member && member.parameters && member.parameters.reasons]) {
    if (container && container[key]) return String(container[key]);
  }
  return '';
}
function agentSettingEntry(key, raw, subject, options = {}){
  const value = agentSettingValue(raw); if (!value) return null;
  const def = agentSettingDefinition(key, subject, options); if (!def) return null;
  const values = def.values, current = values.find(x => x.value === value);
  if (!current) return null;
  return {key, value, label: (raw && raw.label) || current.label,
    meaning: (raw && raw.meaning) || current.meaning || def.description || '', definition: def, values,
    source: agentSettingSource(raw, options.source), reason: options.reason || agentSettingReason(subject, key, raw),
    recorded: !!(options.recorded || (raw && raw.recorded)),
    profileId: options.profileId || (raw && raw.profile_id) || (subject && (subject.profile_id || subject.id)) || ''};
}
function agentSettingEntries(subject, options = {}){
  return AGENT_SETTING_KEYS.map(key => agentSettingEntry(key, agentSettingRaw(subject, key), subject, options)).filter(Boolean);
}
function agentSettingChip(entry, options = {}){
  const def = entry.definition, name = def.label;
  const chip = el('span', 'as-chip'); chip.tabIndex = 0; chip.dataset.part = 'agent-setting';
  chip.dataset.setting = entry.key; chip.dataset.value = entry.value; chip.dataset.source = entry.source;
  chip.setAttribute('aria-label', name + ' · ' + entry.label + '. ' + (AGENT_SOURCE_WORDS[entry.source] || entry.source) + '. Show details.');
  chip.append(el('span', 'as-k', name), el('span', null, '·'), el('span', 'as-v', entry.label));
  if (entry.source === 'run') chip.append(el('span', 'as-run', 'run'));
  const tip = el('div', 'as-tooltip'); tip.id = 'agent-setting-tip-' + (++agentSettingTipId); tip.setAttribute('role', 'tooltip'); tip.hidden = true;
  tip.append(el('h5', null, name + ': ' + entry.label), el('p', null, entry.meaning));
  const scale = el('div', 'as-scale'); scale.setAttribute('aria-label', name + ' scale');
  for (const v of entry.values) { const one = el('span', null, v.label || v.value); if (v.value === entry.value) one.setAttribute('aria-current', 'true'); scale.append(one); }
  const source = el('p', 'as-meta', AGENT_SOURCE_WORDS[entry.source] || entry.source);
  if (options.profileLink && entry.source === 'profile' && entry.profileId) {
    source.append(' '); const a = el('a', null, 'Open Agent profile'); a.href = '#agent-profiles/' + encodeURIComponent(entry.profileId); source.append(a);
  }
  if (entry.recorded) source.append(' · recorded with this run');
  tip.append(scale, source);
  if (entry.reason) tip.append(el('p', 'as-reason', (entry.source === 'workflow' ? 'Workflow reason: ' : 'Reason: ') + entry.reason));
  chip.setAttribute('aria-describedby', tip.id);
  let hideTimer = 0, observer = null;
  const place = () => {
    if (tip.hidden) return;
    const r = chip.getBoundingClientRect(), margin = 8, gap = 8;
    tip.style.width = Math.min(320, innerWidth - margin * 2) + 'px';
    const h = Math.min(tip.scrollHeight, innerHeight - margin * 2), w = Math.min(tip.scrollWidth, innerWidth - margin * 2);
    const left = Math.max(margin, Math.min(r.left, innerWidth - w - margin));
    const below = r.bottom + gap, top = below + h <= innerHeight - margin ? below : Math.max(margin, r.top - h - gap);
    tip.style.left = Math.round(left) + 'px'; tip.style.top = Math.round(top) + 'px'; tip.style.maxHeight = Math.min(440, innerHeight - margin * 2) + 'px';
  };
  const outside = e => {
    if (e.target !== chip && !chip.contains(e.target) && !tip.contains(e.target)) hide();
  };
  const hide = () => {
    clearTimeout(hideTimer); hideTimer = 0; tip.hidden = true;
    if (agentSettingOpenTip === hide) agentSettingOpenTip = null;
    removeEventListener('scroll', place, true); removeEventListener('resize', place);
    document.removeEventListener('pointerdown', outside, true);
    if (observer) { observer.disconnect(); observer = null; }
    tip.remove();
  };
  const show = () => {
    clearTimeout(hideTimer); if (!tip.hidden) { place(); return; }
    if (agentSettingOpenTip && agentSettingOpenTip !== hide) agentSettingOpenTip();
    agentSettingOpenTip = hide; document.body.append(tip); tip.hidden = false; place();
    addEventListener('scroll', place, true); addEventListener('resize', place);
    document.addEventListener('pointerdown', outside, true);
    observer = new MutationObserver(() => { if (!chip.isConnected) hide(); }); observer.observe(document.body, {childList: true, subtree: true});
  };
  const later = () => { clearTimeout(hideTimer); hideTimer = setTimeout(() => {
    if (document.activeElement !== chip && !chip.contains(document.activeElement) && !tip.contains(document.activeElement)) hide();
  }, 100); };
  chip.addEventListener('mouseenter', show); chip.addEventListener('mouseleave', later);
  tip.addEventListener('mouseenter', () => clearTimeout(hideTimer)); tip.addEventListener('mouseleave', later);
  chip.addEventListener('focus', show); chip.addEventListener('blur', e => { if (!tip.contains(e.relatedTarget)) later(); });
  tip.addEventListener('focusout', e => { if (!tip.contains(e.relatedTarget) && e.relatedTarget !== chip) later(); });
  chip.addEventListener('click', e => { e.preventDefault(); e.stopPropagation(); show(); });
  const dismiss = () => { hide(); chip.focus(); hide(); };
  chip.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); dismiss(); }
    else if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); show(); }
    else if (e.key === 'Tab' && !e.shiftKey && !tip.hidden) {
      const first = tip.querySelector('a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex="0"]');
      if (first) { e.preventDefault(); e.stopPropagation(); first.focus(); }
    }
  });
  tip.addEventListener('keydown', e => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); dismiss(); }
    else if (e.key === 'Tab' && e.shiftKey) { e.preventDefault(); e.stopPropagation(); chip.focus(); }
  });
  return chip;
}
function agentSettingsGroup(subject, options = {}){
  const group = el('div', 'as-chips'); group.dataset.part = options.part || 'agent-settings';
  if (options.label) group.setAttribute('aria-label', options.label);
  const entries = options.entries || agentSettingEntries(subject, options);
  for (const entry of entries) group.append(agentSettingChip(entry, options));
  return group;
}
function workflowAgentSettingEntries(member, profile, options = {}){
  const settingChoices = options.setting_choices || (member && member.setting_choices) || (profile && profile.setting_choices);
  return AGENT_SETTING_KEYS.map(key => {
    const effective = agentSettingContainerRaw(member, key);
    const parameter = agentSettingParameterRaw(member, key);
    const inherited = agentSettingRaw(profile, key);
    let raw = effective !== undefined ? effective : parameter !== undefined ? parameter : inherited;
    const declaredSource = member && member.sources && member.sources[key];
    if (typeof raw === 'string' && declaredSource) raw = {value: raw, source: declaredSource};
    const source = parameter !== undefined ? 'workflow' : options.source || 'profile';
    const reason = agentSettingReason(member, key, effective !== undefined ? effective : parameter);
    return agentSettingEntry(key, raw, member || profile, {...options, setting_choices: settingChoices, source, reason,
      profileId: (profile && profile.id) || (member && member.profile) || options.profileId});
  }).filter(Boolean);
}
function agentIndependenceWarning(member, entries){
  const communication = entries.find(x => x.key === 'communication');
  const direct = member && (member.non_blind_warning || member.independence_warning || member.review_warning);
  const nonBlind = communication && communication.source === 'workflow' && communication.value !== 'blind';
  const flagged = member && nonBlind && (member.independent_review === false || member.review_independent === false ||
    member.review === true || member.judging === true || member.review_or_judging === true || member.independent_review_required === true);
  if (!direct && !flagged) return null;
  const badge = el('span', 'as-warning', typeof direct === 'string' && direct ? direct : 'Not Blind · review is no longer independent');
  badge.dataset.part = 'non-blind-warning'; return badge;
}
function workflowAgentSettings(member, profile, options = {}){
  const box = el('div', 'as-workflow'); box.dataset.part = options.part || 'workflow-agent-settings';
  const entries = workflowAgentSettingEntries(member, profile || {}, options);
  if (entries.length) box.append(agentSettingsGroup(member, {...options, entries}));
  const warning = agentIndependenceWarning(member, entries); if (warning) box.append(warning);
  return box;
}
function runAgentSettingsPanel(lv){
  if (typeof workflowAgentSettings !== 'function') return null;
  const team = lv.team || lv.agent_team || {};
  let agents = lv.agent_settings || lv.effective_agent_settings || team.agent_settings || lv.agents || team.agents || team.members || [];
  if (!Array.isArray(agents) && agents && typeof agents === 'object') agents = Object.entries(agents).map(([id, a]) => ({id, ...(a || {})}));
  const warnings = new Map((lv.review_warnings || team.review_warnings || []).map(w => [w.agent, w.message]));
  const list = el('ul', 'agent-settings-list');
  for (const a of agents || []) {
    const aid = a.id || a.agent || a.profile;
    const member = {...a, non_blind_warning: a.non_blind_warning || warnings.get(aid)};
    const settings = workflowAgentSettings(member, a.profile_settings || a, {source: 'profile', recorded: true, profileLink: true,
      setting_choices: lv.setting_choices || team.setting_choices || a.setting_choices});
    if (!settings.childNodes.length) continue;
    const li = el('li'); li.dataset.agent = a.id || a.agent || a.profile || '';
    li.append(el('span', 'nm', a.name || a.label || a.agent || a.profile || a.id), settings); list.append(li);
  }
  if (!list.childNodes.length) return null;
  const details = el('details', 'agent-settings-details run-agent-settings'); details.dataset.part = 'run-agent-settings';
  details.append(el('summary', null, 'Agents and settings used in this run'), list); return details;
}

const agentSettingFormRecords = new Map();
function agentSettingsForm(id, record, profile, onChange, options = {}){
  agentSettingFormRecords.set(id, record);
  const box = el('div', 'as-form'); box.id = id; box.dataset.part = options.part || 'custom-agent-settings';
  box.append(el('h4', null, 'Agent settings'));
  const previews = el('div', 'as-preview'); previews.dataset.part = options.previewPart || 'custom-agent-settings-preview';
  const keys = options.keys || AGENT_SETTING_KEYS;
  let registry = options.setting_choices || profile.setting_choices;
  const inheritedRaw = key => {
    const defaults = options.defaults || profile.setting_defaults || {};
    const declared = agentSettingRaw(defaults, key); if (declared !== undefined) return declared;
    if (key === 'web_search' && profile.web_search && profile.web_search.default) {
      const value = profile.web_search.default; return {...profile.web_search, value, mode: value};
    }
    return undefined;
  };
  const unavailableReason = choice => choice.reason || choice.unavailable_reason ||
    ((choice.meaning ? choice.meaning + ' ' : '') + 'Not available in this build.');
  const update = () => {
    const effective = {};
    for (const key of keys) {
      const saved = agentSettingValue(record[key]), chosen = saved || agentSettingValue(inheritedRaw(key));
      if (chosen) effective[key] = {value: chosen, source: 'profile'};
      const hint = document.getElementById(id + '-' + key + '-hint'); if (!hint) continue;
      const def = agentSettingDefinition(key, profile, options), current = def && def.values.find(x => x.value === chosen);
      hint.textContent = !current ? '' : current.available === false ? unavailableReason(current) : saved ? (current.meaning || '') :
        'Use the template/home profile default: ' + current.label + '. ' + (current.meaning || '');
    }
    previews.textContent = '';
    const labels = agentSettingsGroup({effective_settings: effective, setting_choices: registry},
      {...options, setting_choices: registry, part: 'custom-agent-preview-labels'});
    previews.append(el('span', null, 'Live label preview'), labels); previews.hidden = !labels.childNodes.length;
  };
  for (const key of keys) {
    const def = agentSettingDefinition(key, profile, options); if (!def) continue;
    const field = el('fieldset', 'as-field'); field.dataset.setting = key;
    field.append(el('legend', null, def.label), el('p', 'as-form-purpose', def.description || ''));
    const seg = el('div', 'as-seg'); seg.setAttribute('role', 'radiogroup'); seg.setAttribute('aria-label', def.label);
    const hint = el('p', 'as-choice-hint'); hint.id = id + '-' + key + '-hint'; seg.setAttribute('aria-describedby', hint.id);
    const selected = agentSettingValue(record[key]);
    for (const choice of [{value: '', label: 'Profile default', available: true}, ...def.values]) {
      const input = el('input'); input.type = 'radio'; input.name = id + '-' + key; input.value = choice.value; input.id = id + '-' + key + '-' + (choice.value || 'default');
      input.checked = selected === choice.value; input.disabled = choice.available === false;
      const label = el('label'); label.htmlFor = input.id;
      if (input.disabled) {
        label.title = unavailableReason(choice); label.tabIndex = 0;
        label.onfocus = label.onmouseenter = () => { hint.textContent = unavailableReason(choice); };
        label.onblur = label.onmouseleave = update;
      }
      input.onchange = () => { if (!input.checked) return; record[key] = choice.value; update(); if (onChange) onChange(); };
      label.append(input, choice.label); seg.append(label);
    }
    field.append(seg, hint, customErrSafe((options.errorPrefix || id) + '-' + key + '-err')); box.append(field);
  }
  if (!box.querySelector('.as-field')) { box.hidden = true; return box; }
  box.setValues = values => {
    for (const key of keys) {
      record[key] = agentSettingValue(values && values[key]);
      for (const input of box.querySelectorAll('input[name="' + id + '-' + key + '"]')) input.checked = input.value === record[key];
    }
    update();
  };
  box.append(previews); box.updateProfile = p => {
    profile = p || {}; registry = options.setting_choices || profile.setting_choices;
    options = {...options, defaults: profile.setting_defaults}; update();
  }; update();
  return box;
}
const agentProfileSettingDrafts = new Map();
// Downloads, Communication and Interrupts for a non-custom profile, saved with the editor's Save.
// Web search keeps its own control and store; custom agents keep their shared full form.
function agentProfileSettingsControl(p, onChange, settingChoices){
  const keys = ['downloads', 'communication', 'interrupts'];
  const raw = () => Object.fromEntries(keys.map(key => [key,
    agentSettingValue(p.profile_settings && p.profile_settings[key] !== undefined ? p.profile_settings[key] : p[key])]));
  let saved = raw();
  const draft = agentProfileSettingDrafts.get(p.id), record = draft ? {...draft} : {...saved};
  const box = el('div', 'aprof-agent-settings'); box.id = 'aprof-settings-' + p.id;
  box.dataset.part = 'profile-agent-settings-control';
  const changed = () => {
    if (box.dirty()) agentProfileSettingDrafts.set(p.id, {...record}); else agentProfileSettingDrafts.delete(p.id);
    if (onChange) onChange();
  };
  const form = agentSettingsForm('aprof-settings-form-' + p.id, record,
    {...p, setting_choices: settingChoices || p.setting_choices}, changed,
    {keys, setting_choices: settingChoices || p.setting_choices, part: 'profile-agent-settings-form',
      previewPart: 'profile-agent-settings-preview', errorPrefix: 'aprof-settings-' + p.id});
  box.append(form);
  box.dirty = () => keys.some(key => record[key] !== saved[key]);
  box.reset = () => { form.setValues(saved); agentProfileSettingDrafts.delete(p.id); };
  box.save = async () => {
    if (!box.dirty()) return {ok: true};
    const values = Object.fromEntries(keys.map(key => [key, record[key]]));
    const r = await post('/api/agent-settings/profile', {profile: p.id, values})
      .catch(e => ({ok: false, error: String(e)}));
    if (r.ok) {
      saved = {...values}; form.setValues(saved); agentProfileSettingDrafts.delete(p.id);
      p.profile_settings = {...saved}; for (const key of keys) p[key] = saved[key];
    }
    return r;
  };
  return box;
}
function customErrSafe(id){
  return typeof customErr === 'function' ? customErr(id) : el('span', 'field-error');
}

// The custom-agent editor's older record helper predates shared Downloads. Extend its payload after
// every page part has loaded, keeping that editor and this registry-driven form in sync.
addEventListener('load', () => {
  if (typeof customRecordOf === 'function') {
    const recordOf = customRecordOf;
    customRecordOf = a => {
      const out = recordOf(a);
      if (out && a && Object.prototype.hasOwnProperty.call(a, 'downloads')) out.downloads = agentSettingValue(a.downloads);
      return out;
    };
  }
  if (typeof api === 'function') {
    const request = api;
    api = (path, options) => {
      if (path === '/api/custom/agents' && options && options.method === 'POST' && options.body) {
        const record = agentSettingFormRecords.get('agent-new-settings');
        const body = JSON.parse(options.body);
        if (record && body.downloads === undefined) body.downloads = agentSettingValue(record.downloads);
        options = {...options, body: JSON.stringify(body)};
      }
      return request(path, options);
    };
  }
}, {once: true});
