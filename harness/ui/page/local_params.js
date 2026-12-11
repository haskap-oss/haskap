// harness/ui/page/local_params.js
// Purpose: Settings → Models → Local model, the per-model advanced generation settings: for each
//   model the connection serves (the one Haskap runs, or each name on the person's own server), a
//   fold with Thinking budget (Auto / a number of tokens / Off), Temperature, Top-p, Top-k, Min-p
//   and Max output tokens. Every field defaults to Auto, meaning UNSET — Haskap injects nothing
//   except its existing thinking guard, exactly today's behaviour; only a field the person sets is
//   applied, and it overrides what the calling agent put there (harness.runtime.proxy, the local
//   chat path only). A field the runtime does not read (Top-k, Min-p and thinking on Ollama's
//   OpenAI endpoint) is greyed with a line saying so; an own server whose runtime is unnamed shows
//   those with a caveat instead. Each field says its real effect in one plain line, and is checked
//   against its range before it is saved.
// Used by: index.html localActions (drawn under the Local model card when it is connected).
//
// Reads r.local.advanced (harness.providers.local_models.params_view, in connections.route_entry)
// and writes through POST /api/providers/local/params {model, values}. Served after index.html, so
// it uses the page's helpers (el, post, sentence, announce) and settings_kit.js (setFold, setRow,
// setLink).
const LOCAL_PARAMS_CSS = `
.lp-wrap{display:grid;gap:8px;margin:10px 0 0}
.lp-wrap > h4{margin:0;font-size:13px;font-weight:600}
.lp-field{display:grid;gap:3px}
.lp-field label{font-size:13px;font-weight:500}
.lp-field .lp-in{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.lp-field input,.lp-field select{min-height:30px;font-size:13px;padding:0 8px;max-width:180px}
.lp-field input:disabled,.lp-field select:disabled{opacity:.5;cursor:not-allowed}
.lp-eff{font-size:12px;color:var(--dim);margin:0}
.lp-off[data-off=true] .lp-eff{font-style:italic}
.lp-range{font-size:12px;color:var(--dim)}
.lp-foot{display:flex;align-items:center;gap:10px;flex-wrap:wrap;margin-top:4px}
.lp-err{color:var(--st-failed);font-size:12.5px;margin:0;flex-basis:100%}
.lp-pill{font-size:10.5px;letter-spacing:.04em;text-transform:uppercase;font-weight:600;padding:2px 7px;border-radius:999px;white-space:nowrap}
.lp-pill.run{background:var(--accent);color:var(--on-accent)}
.lp-pill:not(.run){border:1px solid var(--line);color:var(--dim);background:var(--raised)}
`;
(() => { const s = document.createElement('style'); s.id = 'local-params-css'; s.textContent = LOCAL_PARAMS_CSS; document.head.append(s); })();

// Human labels for the sampling field ids and the input step for each.
const LP_LABELS = {temperature: T('Temperature'), top_p: 'Top-p', top_k: 'Top-k', min_p: 'Min-p',
  max_output_tokens: T('Max output tokens')};
const LP_STEP = {temperature: '0.1', top_p: '0.05', top_k: '1', min_p: '0.01', max_output_tokens: '1'};

// Returns: a short summary of a model's saved settings ("Temperature 0.7 · Thinking off", or
// "All Auto" when nothing is set).
function lpSummary(vals){
  const v = vals || {}, parts = [];
  if ('thinking' in v) parts.push(v.thinking === 'off' ? T('Thinking off') : T('Thinking {n}', {n: v.thinking}));
  for (const id of Object.keys(LP_LABELS)) if (id in v) parts.push(LP_LABELS[id] + ' ' + v[id]);
  return parts.length ? parts.join(' · ') : T('All Auto');
}

// Draws the advanced generation settings for every model of the connection into box.
// adv is r.local.advanced (params_view); redraw(msg) re-reads the whole card; msg is its status
// line. Returns nothing (an empty connection draws nothing).
function localParamsSection(box, adv, redraw, msg){
  if (!adv || !adv.ready || !(adv.models || []).length) return;
  box.classList.add('lp-wrap'); box.dataset.part = 'local-advanced';
  box.append(el('h4', null, T('Advanced generation settings')));
  const fields = adv.fields || [], think = adv.thinking || {supported: false};
  const params = adv.params || {};

  // One model's fold: its fields, a Save and a Reset to Auto.
  const modelFold = name => {
    const vals = params[name] || {};
    // The model the connection runs now is marked Running; the rest are downloaded models kept
    // with their own saved settings, so switching which one runs loses none of them.
    const running = (adv.running || '') === name;
    const label = [el('span', 'lm-name', name)];
    if (adv.running) label.push(el('span', 'lp-pill' + (running ? ' run' : ''),
      running ? T('Running') : T('Downloaded')));
    const sum = el('span', 'set-d'); sum.id = 'lp-sum-' + name; sum.textContent = lpSummary(vals);
    const {fold, body} = setFold(label, [sum],
      {id: 'lp-' + name, tag: 'div'});
    fold.dataset.part = 'local-advanced-model'; fold.dataset.model = name;
    const err = el('p', 'lp-err'); err.id = 'lp-err-' + name; err.hidden = true; err.setAttribute('role', 'alert');
    const inputs = {};

    // Thinking budget: Auto / Off / a number of tokens (the number field shows for "Set a budget").
    const tWrap = el('div', 'lp-field lp-off'); tWrap.dataset.off = String(!think.supported);
    const tLabel = el('label', null, T('Thinking budget')); tLabel.htmlFor = 'lp-think-mode-' + name;
    const mode = el('select'); mode.id = 'lp-think-mode-' + name;
    for (const [v, w] of [['auto', T('Auto')], ['set', T('Set a budget')], ['off', T('Off')]]) mode.append(new Option(w, v));
    const tNum = el('input'); tNum.type = 'number'; tNum.id = 'lp-think-num-' + name; tNum.min = '1';
    tNum.max = String(think.max || 1000000); tNum.step = '1'; tNum.placeholder = T('tokens');
    const cur = vals.thinking;
    mode.value = cur === 'off' ? 'off' : (typeof cur === 'number' ? 'set' : 'auto');
    tNum.value = typeof cur === 'number' ? String(cur) : '';
    tNum.hidden = mode.value !== 'set';
    mode.disabled = tNum.disabled = !think.supported;
    const tSays = think.supported ? setSays(think.says || {}, mode.value) : null;
    mode.onchange = () => { tNum.hidden = mode.value !== 'set'; if (tSays) tSays.say(mode.value); if (mode.value === 'set') tNum.focus(); };
    const tIn = el('div', 'lp-in'); tIn.append(mode, tNum);
    const tEff = el('p', 'lp-eff'); tEff.append(tSays || T('This runtime does not read a thinking control on its OpenAI endpoint, so it stays on Auto.'));
    tWrap.append(tLabel, tIn, tEff);
    body.append(tWrap);
    inputs.thinking = () => mode.value === 'auto' ? null : mode.value === 'off' ? 'off' : tNum.value.trim();

    // Each sampling field.
    for (const f of fields) {
      const wrap = el('div', 'lp-field lp-off'); wrap.dataset.off = String(!f.supported);
      const inp = el('input'); inp.type = 'number'; inp.id = 'lp-' + f.id + '-' + name;
      inp.min = String(f.min); inp.max = String(f.max); inp.step = LP_STEP[f.id] || '1';
      inp.placeholder = T('Auto'); inp.disabled = !f.supported;
      if (f.id in vals) inp.value = String(vals[f.id]);
      const lab = el('label', null, LP_LABELS[f.id] || f.id); lab.htmlFor = inp.id;
      const row = el('div', 'lp-in'); row.append(inp, el('span', 'lp-range', f.min + ' – ' + f.max));
      const eff = f.supported
        ? (f.effect + (f.unsure ? ' ' + T('Sent only if your server reads it (llama.cpp and vLLM do; Ollama ignores it).') : ''))
        : T('This runtime does not read this field on its OpenAI endpoint.');
      wrap.append(lab, row, el('p', 'lp-eff', eff));
      body.append(wrap);
      inputs[f.id] = () => inp.value.trim();
    }

    // Collects the set fields; returns null and shows an error on a value out of range.
    const collect = () => {
      err.hidden = true; err.textContent = '';
      const out = {};
      const t = inputs.thinking();
      if (t === 'off') out.thinking = 'off';
      else if (t !== null) { const n = Number(t); if (!Number.isInteger(n) || n < 1 || n > (think.max || 1000000)) {
        err.hidden = false; err.textContent = T('Thinking budget must be a whole number of tokens, or Off.'); return null; }
        out.thinking = n; }
      for (const f of fields) {
        if (!f.supported) continue;
        const raw = inputs[f.id](); if (raw === '') continue;
        const n = Number(raw);
        const bad = Number.isNaN(n) || n < f.min || n > f.max || (f.type === 'int' && !Number.isInteger(n));
        if (bad) { err.hidden = false;
          const range = {setting: LP_LABELS[f.id] || f.id, min: f.min, max: f.max};
          err.textContent = f.type === 'int' ? T('{setting} must be a whole number between {min} and {max}.', range)
            : T('{setting} must be between {min} and {max}.', range);
          return null; }
        out[f.id] = n;
      }
      return out;
    };

    const save = el('button', 'primary', T('Save')); save.type = 'button'; save.id = 'lp-save-' + name;
    save.onclick = async () => {
      const values = collect(); if (values === null) return;
      save.disabled = true; msg.textContent = T('Saving {name}’s settings…', {name});
      const res = await post('/api/providers/local/params', {model: name, values})
        .catch(e => ({ok: false, error: String(e)}));
      save.disabled = false;
      if (!res.ok) { err.hidden = false; err.textContent = sentence(res.error || T('Not saved.')); return; }
      await redraw('');
      notifySaved(T('Saved {name}’s generation settings.', {name}) + ' ' + lpSummary(res.saved),
        {announce: T('Saved generation settings for {name}.', {name})});
    };
    const reset = setLink(T('Reset to Auto')); reset.id = 'lp-reset-' + name;
    reset.hidden = !Object.keys(vals).length;
    reset.onclick = async () => {
      reset.disabled = true; msg.textContent = T('Clearing {name}’s settings…', {name});
      const res = await post('/api/providers/local/params', {model: name, values: {}})
        .catch(e => ({ok: false, error: String(e)}));
      if (!res.ok) { reset.disabled = false; err.hidden = false; err.textContent = sentence(res.error || T('Not cleared.')); return; }
      announce(T('Cleared generation settings for {name}.', {name}));
      await redraw(T('{name} is back to Auto on every field.', {name}));
    };
    const foot = el('div', 'lp-foot'); foot.append(save, reset, err);
    body.append(foot);
    return fold;
  };

  for (const name of adv.models) box.append(modelFold(name));
}
