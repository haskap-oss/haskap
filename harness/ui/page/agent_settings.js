// harness/ui/page/agent_settings.js
// Purpose: Shared agent-setting labels and tooltips (Downloads, Communication, Interrupts),
//   shown where a workflow's agent says them. Web search has no setting: it is on for every
//   agent that can search, with no search limit. Only shown here: the saved values keep
//   applying as saved, and no page edits them now (an agent's own editor, which did, is gone).
// Used by: inlined into the page by harness.ui.server.page_bytes; page/graph.js agent details
//   (workflowAgentSettings).
const AGENT_SETTINGS_CSS = `
.as-chips{display:flex;flex-wrap:wrap;gap:5px;align-items:center;min-width:0;margin-top:4px}
.as-chip{position:relative;display:inline-flex;align-items:center;gap:4px;width:max-content;max-width:100%;padding:2px 7px;
  border:1px solid var(--line);border-radius:min(6px,var(--r-cap));background:var(--panel);color:var(--ink);font-size:12px;font-weight:400;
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
.as-tooltip .as-scale span{flex:1 1 auto;text-align:center;padding:3px 6px;border:1px solid transparent;border-radius:min(6px,var(--r-cap));background:var(--panel);color:var(--dim);font-size:11px}
.as-tooltip .as-scale span[aria-current=true]{background:var(--accent);color:var(--on-accent);font-weight:600}
.as-tooltip .as-meta{color:var(--dim)}.as-tooltip .as-reason{color:var(--ink)}
.as-warning{display:inline-flex;align-items:center;width:max-content;max-width:100%;margin-top:5px;padding:2px 7px;border:1px solid var(--st-warning);
  border-radius:min(6px,var(--r-cap));color:var(--st-warning);background:var(--raised);font-size:12px;font-weight:600;line-height:1.4}
@media(max-width:520px){.as-tooltip{width:calc(100vw - 16px)}}
`;
(() => { const s = document.createElement('style'); s.id = 'agent-settings-css'; s.textContent = AGENT_SETTINGS_CSS; document.head.append(s); })();

const AGENT_SETTING_KEYS = ['downloads', 'communication', 'interrupts'];
const AGENT_SOURCE_WORDS = {profile: T('From the agent profile'), workflow: T('Set by this workflow'), run: T('Changed for this run'), recorded: T('Recorded for this run')};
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
  chip.setAttribute('aria-label', T('{name} · {value}. {source}. Show details.', {name, value: entry.label, source: AGENT_SOURCE_WORDS[entry.source] || entry.source}));
  chip.append(el('span', 'as-k', name), el('span', null, '·'), el('span', 'as-v', entry.label));
  if (entry.source === 'run') chip.append(el('span', 'as-run', T('run')));
  const tip = el('div', 'as-tooltip'); tip.id = 'agent-setting-tip-' + (++agentSettingTipId); tip.setAttribute('role', 'tooltip'); tip.hidden = true;
  tip.append(el('h5', null, name + ': ' + entry.label), el('p', null, entry.meaning));
  const scale = el('div', 'as-scale'); scale.setAttribute('aria-label', T('{name} scale', {name}));
  for (const v of entry.values) { const one = el('span', null, v.label || v.value); if (v.value === entry.value) one.setAttribute('aria-current', 'true'); scale.append(one); }
  const source = el('p', 'as-meta', AGENT_SOURCE_WORDS[entry.source] || entry.source);
  if (entry.recorded) source.append(' · ' + T('recorded with this run'));
  tip.append(scale, source);
  if (entry.reason) tip.append(el('p', 'as-reason', entry.source === 'workflow' ? T('Workflow reason: {reason}', {reason: entry.reason}) : T('Reason: {reason}', {reason: entry.reason})));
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
  const badge = el('span', 'as-warning', typeof direct === 'string' && direct ? direct : T('Not Blind · review is no longer independent'));
  badge.dataset.part = 'non-blind-warning'; return badge;
}
function workflowAgentSettings(member, profile, options = {}){
  const box = el('div', 'as-workflow'); box.dataset.part = options.part || 'workflow-agent-settings';
  const entries = workflowAgentSettingEntries(member, profile || {}, options);
  if (entries.length) box.append(agentSettingsGroup(member, {...options, entries}));
  const warning = agentIndependenceWarning(member, entries); if (warning) box.append(warning);
  return box;
}
