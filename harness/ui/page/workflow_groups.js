// harness/ui/page/workflow_groups.js
// Purpose: Groups built-in and custom workflows by their declared categories wherever they are listed.
// Used by: index.html Workflows, page/stack.js and page/myworkflows.js.
const WORKFLOW_GROUP_CSS = `
.wf-category{min-width:0}.wf-category>h3{margin:14px 0 4px;font-size:1.05rem}.wf-category>.wf-category-blurb{margin:0 0 10px;color:var(--dim);font-size:.9rem}
.wf-category>h3.wf-category-head{display:flex;align-items:center;gap:8px;flex-wrap:wrap}.wf-category-head>button{flex:0 0 auto}.wf-category-toggle{padding:0;min-width:20px;min-height:24px;color:var(--dim)}
.wf-category-body{min-width:0}.wf-category-body[hidden]{display:none}.wf-category-empty{grid-column:1/-1;margin:0;color:var(--dim)}
`;
(() => { const s = document.createElement('style'); s.id = 'workflow-group-css'; s.textContent = WORKFLOW_GROUP_CSS; document.head.append(s); })();

// Returns: category records with their items in registry order; empty groups omitted unless asked.
function workflowGroups(items, categories, keepEmpty=false){
  const byId = new Map(items.map(x => [x.id, x]));
  return (categories || []).map(c => ({...c, items: (c.ids || []).map(id => byId.get(id)).filter(Boolean)}))
    .filter(c => keepEmpty || c.items.length);
}

// Draws each category with a heading, its optional blurb and its items. groupRender can add controls.
function workflowCategorySections(items, categories, render, groupRender, keepEmpty=false){
  const frag = document.createDocumentFragment();
  for (const c of workflowGroups(items, categories, keepEmpty)) {
    const sec = el('section', 'wf-category'); sec.dataset.category = c.id; sec.setAttribute('role', 'group');
    sec.setAttribute('aria-label', c.title);
    if (groupRender) sec.append(groupRender(c));
    else {
      sec.append(el('h3', null, c.title));
      if (c.blurb) sec.append(el('p', 'wf-category-blurb', c.blurb));
    }
    const body = el('div', 'wf-category-body tcards'); body.dataset.categoryBody = c.id;
    body.hidden = !!c.collapsed;
    for (const item of c.items) body.append(render(item));
    if (!c.items.length) body.append(el('p', 'wf-category-empty', 'No workflows here yet. Use Move to category in a workflow’s ⋯ menu.'));
    sec.append(body); frag.append(sec);
  }
  return frag;
}

// Returns: optgroup elements for a select, with the same category and item order.
function workflowCategoryOptions(items, categories, label){
  return workflowGroups(items, categories).map(c => {
    const group = el('optgroup'); group.label = c.title;
    for (const item of c.items) group.append(new Option(label(item), item.id));
    return group;
  });
}

// Returns: "Research: A, B · Build: C" for a plan summary, in declared category order.
function workflowCategoryLine(ids, categories, label){
  return workflowGroups((ids || []).map(id => ({id})), categories)
    .map(c => c.title + ': ' + c.items.map(x => label(x.id)).join(', ')).join(' · ');
}
