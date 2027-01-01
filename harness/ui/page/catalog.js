// harness/ui/page/catalog.js
// Purpose: The Catalog page (#catalog; the home has no shelf buttons, as the mockup has it): its
//   shelves as tabs, one shelf shown at a time with its blurb and (on a shelf that
//   has them) its groups, each entry a card with View workflow and View graph, and, for an entry
//   not installed on this computer, its size and Install: the install runs in the background, one
//   at a time, its progress on the card (a thin bar with its percent or phase), an error in plain
//   words with Try again (entryInstall*, also used by the plan card, page/plan.js). A card for an entry
//   not installed is greyed (theme tokens only; Install stays at full strength). An installed entry
//   whose installation is its own has a quiet Uninstall on its card and in View workflow's footer,
//   asked inline first ("Uninstall Godogen? It frees about 2.1 GB. …"); afterwards its card says Not
//   installed with Install again (entryUninstall*). Each "View …" opens
//   a pop-up over the Catalog: View graph (#catalog/<id>/graph) draws the entry's own steps with
//   Haskap's ring around them; View workflow (#catalog/<id>) is the entry's project on GitHub (its
//   mark, owner / repo, linked at the pinned version), what it does, and its rows: pinned
//   version (a commit with no tag behind a details), licence, who made it, its risk in a word
//   (never the tier's code) with what that means for it under the word, in dim text, what is
//   optional (catalogOptional), and its accounts (needed, optional, billed outside your
//   spending limit); its "Works best with" line (catalogWorksBest, on its card too: a GPU, a
//   companion entry linked to its page, your own programs and how to add them); its own account
//   with its vendor (Sign in, run in a sandbox: page/entry_setup.js entrySigninBox). Where an entry runs is not listed (adapters are to make
//   entries work on every major system); an entry this computer cannot run has Install off
//   with the reason beside it before it is pressed (install_block), and the longer reason in
//   View workflow's footer (install_block_why). Two looks, never mixed: an entry that can't
//   work without something (a sign-in, an account, a licence to accept, a GPU: its needs,
//   harness.ui.catalog_needs) has an amber "Needs from you: a Steam account" badge under its
//   name (the theme's warning tone), quiet with a ringed check once met, drawn from
//   the same needs as its Setup's "Before it can run" group, where each unmet need has its
//   action (Sign in to Steam, Connect, the licence's Accept) and what Haskap holds back until it
//   is done (catalogNeeds; page/entry_setup.js entryBeforeGroup); what one feature needs
//   (Hermes's bots) is an optional line in the theme's highlight colour marked with a ringed plus, on its card
//   and as View workflow's Optional row after Risk, with where that feature is once a bot is
//   connected (catalogFeatureNeeds, catalogOptional). Within each group the entries that need
//   nothing come first, then those with a requirement, each by stars (the server's order, kept
//   as it is here). At the top,
//   All · Agents · Skill packs filters the cards, keeping each shelf's groups and that order, and
//   is remembered by this browser only (catalogFilter*).
// Used by: index.html (render, the popstate handler: catalogKeep); reads GET
//   /api/catalog, /api/catalog/<id>/graph and /api/catalog/installs, and posts
//   /api/catalog/<id>/install, /api/catalog/<id>/uninstall and /api/catalog/leftovers/<id>/remove
//   (harness.ui.entries_routes,
//   harness.entries.install_queue: the files are the installer's to remove, never this page's), and
//   GET /api/entry-runs (harness.ui.host_runs). Nothing here starts a run. Graphs are drawn by page/graph.js
//   (window.HaskapGraph.mountGraph); pop-ups are index.html's sheet().

// The badges' marks as CSS masks, each shape with its glyph cut out of it (as page/status.js draws a
// state's), so the mark takes the colour it is painted in and the glyph is the ground behind it, in
// every theme: warn, a round-cornered triangle with "!"; check, a ring with the start page's
// own check (index.html doneCheck: Connect GitHub and Choose a repository once done); more, the same
// ring with a plus, for something optional that can be added. The ringed two are in their line's own
// text colour. They are custom properties (--mk-warn,
// --mk-check, --mk-more), which page/notifications.js's "needs you" mark uses too.
const BADGE_MARKS = (() => {
  const url = (shape, cut) => 'url("data:image/svg+xml,' + encodeURIComponent("<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'>"
    + "<mask id='m' maskUnits='userSpaceOnUse' x='0' y='0' width='24' height='24'><rect width='24' height='24' fill='#fff'/><g fill='none' stroke='#000' stroke-linecap='round' stroke-linejoin='round'>" + cut + '</g></mask>'
    + "<g mask='url(#m)'>" + shape + '</g></svg>').replace(/'/g, '%27') + '")';
  const ring = glyph => url("<circle cx='12' cy='12' r='11'/>", "<circle cx='12' cy='12' r='9' fill='#000' stroke='none'/>" + glyph);
  return {
    warn: url("<path d='M12 4.2L21 20H3Z' stroke='#000' stroke-width='4.4' stroke-linejoin='round'/>", "<path d='M12 8v6.1M12 18.7v.01' stroke-width='3.3'/>"),
    check: ring("<path d='M4.5 12.9L9.7 18 19.6 6.2' stroke='#fff' stroke-width='3.6' transform='translate(12 12) scale(.6) translate(-12 -12.1)'/>"),
    more: ring("<path d='M12 7.6v8.8M7.6 12h8.8' stroke='#fff' stroke-width='2.2'/>"),
  };
})();
const CATALOG_CSS = `
:root{--mk-warn:${BADGE_MARKS.warn};--mk-check:${BADGE_MARKS.check};--mk-more:${BADGE_MARKS.more}}
.cat-page{display:grid;gap:18px;width:100%;min-width:0}.cat-page>h2{margin:0}.cat-lead{color:var(--dim);margin:0}
.tabs.cat-tabs{display:flex;flex-wrap:wrap;width:100%;max-width:none;box-sizing:border-box;overflow:visible}
.tabs.cat-tabs button{flex:1 1 auto;white-space:nowrap}
.cat-shelf{display:grid;gap:10px;min-width:0}.cat-shelf p.cat-blurb{margin:0;color:var(--dim);font-size:13px}
.cat-shelf h4.cat-group{margin:8px 0 -2px;font-size:11.5px;font-weight:650;letter-spacing:.06em;text-transform:uppercase;color:var(--faint)}
.cat-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(250px,100%),1fr));gap:12px}
.cat-card{display:flex;flex-direction:column;gap:7px;border:1px solid var(--line);border-radius:var(--r-card);padding:12px;background:var(--raised);min-width:0;text-align:start;color:inherit}
.cat-card h4{margin:0;font-size:15px;overflow-wrap:anywhere}.cat-card p{margin:0;font-size:13px}
.cat-card-acts{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin-top:auto;padding-top:4px}
.cat-card-acts .dim{font-size:12px}
/* Why Install is off on this computer, beside it (said before it is pressed). */
.cat-install-why{font-size:12px;color:var(--ink);overflow-wrap:anywhere;min-width:0}
/* "Works best with": one quiet line on the card and in View workflow. */
.cat-card p.cat-works,.cat-entry p.cat-works{font-size:12.5px;color:var(--dim);overflow-wrap:anywhere}
.cat-entry p.cat-works{margin:12px 0 0;font-size:13.5px;line-height:1.5}
.cat-works-label{color:var(--ink);font-weight:550}
.cat-works .cat-works-link{font-size:inherit;padding:0;min-height:0}
.cat-card.cat-card-off p.cat-works{color:var(--faint)}
.cat-facts details summary{cursor:pointer;color:var(--ink)}
.cat-facts details .mono{display:block;margin-top:3px;color:var(--dim)}
/* An account's line in View workflow and Setup: billed outside the limit, in plain words. */
.cat-meta{display:flex;flex-wrap:wrap;gap:4px 12px;font-size:12px;color:var(--dim)}
/* A card for an entry not installed here, greyed by the theme's own tokens (never opacity on the
   card, which would dim Install too): the page's ground under it, a notch below a card's raised
   one, a softer edge, its title and words dim. Install stays at full strength: it is the action. */
.cat-card.cat-card-off{background:var(--bg);border-color:var(--line-soft);color:var(--dim)}
.cat-card.cat-card-off h4{color:var(--dim);font-weight:550}
.cat-card.cat-card-off>p,.cat-card.cat-card-off .cat-meta{color:var(--faint)}
.cat-card.cat-card-off [data-part=catalog-install-button]{color:var(--ink);background:var(--raised);border-color:var(--faint)}
/* Uninstall: quiet, a small text button after "Installed" on the card, a ghost one in View
   workflow's footer; asked inline first. */
.cat-meta .cat-uninstall{font-size:12px;color:var(--dim);font-weight:500;text-decoration:none}
.cat-meta .cat-uninstall:hover:not(:disabled),.cat-meta .cat-uninstall:focus-visible{color:var(--ink);text-decoration:underline}
.entry-uninstall-ask{display:grid;gap:8px;font-size:13px;min-width:0}
.entry-uninstall-ask p{margin:0;color:var(--ink);overflow-wrap:anywhere}
.entry-uninstall-ask .problem{margin:0}
.entry-uninstall-acts{display:flex;flex-wrap:wrap;gap:6px}
.cat-pop-foot{display:flex;flex-wrap:wrap;align-items:center;justify-content:flex-end;gap:8px;margin:20px 0 0;font-size:13px;color:var(--dim)}
.cat-pop-foot:empty{display:none}
.cat-pop-foot .entry-uninstall-ask{flex:1 1 100%}
.cat-pop-foot .entry-uninstall-acts{justify-content:flex-end}
/* What an entry no longer in the catalog left here (catalogLeftBehind). */
.cat-left{margin-top:28px}
.cat-left-what{flex:1 1 240px;min-width:0;overflow-wrap:anywhere}
.cat-left-what p{margin:2px 0 0;font-size:13px}
.cat-left-acts{display:flex;flex-wrap:wrap;align-items:center;gap:8px;min-width:0}
.modal.cat-pop .sheet{width:min(820px,100%);max-height:min(86vh,860px);max-height:min(86dvh,860px);border-radius:min(18px,var(--r-cap))}
.modal.cat-pop.cat-pop-wide .sheet{width:min(1240px,100%)}
.cat-pop-head{display:flex;align-items:flex-start;gap:12px;padding:18px 20px 0}
.modal.cat-pop .cat-pop-head h3{flex:1;min-width:0;padding:0;border:0;font-size:20px;overflow-wrap:anywhere}
.cat-pop-credit{margin:0;padding:6px 20px 0;font-size:13px;color:var(--dim);overflow-wrap:anywhere}
.modal.cat-pop .sheet>.body{padding:14px 20px 18px;gap:12px;min-height:0}
.modal.cat-pop .foot2{display:none}
.cat-pop-graph{display:flex;flex-direction:column;height:min(68vh,720px);height:min(68dvh,720px);min-height:300px}
/* The graph's pop-up: a fixed height, the graph taking what the choice above it leaves, so the
   body has nothing to scroll (a scrolled body hid the choice's heading under the credit line);
   on a window too short for the graph's least height it still scrolls. */
.modal.cat-pop.cat-pop-wide .sheet{height:min(86vh,860px);height:min(86dvh,860px)}
.modal.cat-pop.cat-pop-wide .sheet>.body{display:flex;flex-direction:column;flex:1 1 auto}
.modal.cat-pop.cat-pop-wide .cat-pop-graph{flex:1 1 auto;height:auto;min-height:260px}
.cat-graph-point{display:grid;gap:4px;font-size:13.5px}.cat-graph-point select{width:100%;max-width:100%;font:inherit}
/* View workflow (the mockup's W2): the project as GitHub titles it, the description, the
   "Needs from you" box when it has a hard requirement (the one box inside), a thin line, then
   its rows; sized to them. */
.modal.cat-pop.cat-pop-doc .sheet{width:min(560px,100%)}
.modal.cat-pop.cat-pop-doc .sheet>.body{padding-top:8px}
.cat-entry{display:grid;min-width:0}
.gh-mark{width:18px;height:18px;flex:none;fill:currentColor}
.gh-mark.sm{width:15px;height:15px}
.cat-repo{display:inline-flex;align-items:center;gap:8px;justify-self:start;max-width:100%;font-size:15px;color:var(--ink);text-decoration:none}
.cat-repo>span{min-width:0;overflow-wrap:anywhere}
.cat-repo b{font-weight:600}.cat-repo:hover b,.cat-repo:focus-visible b{text-decoration:underline}
.cat-repo-owner{color:var(--dim)}.cat-repo-slash,.cat-repo-go,.cat-repo-host{color:var(--faint)}
.cat-entry>p.cat-desc{margin:12px 0 0;font-size:15px;text-wrap:pretty}
.cat-sep{height:1px;background:var(--line-soft);margin:18px 0 0}
.cat-facts{display:grid;grid-template-columns:max-content minmax(0,1fr);gap:9px 22px;font-size:14px;margin:16px 0 0}.cat-facts dt{color:var(--dim)}.cat-facts dd{margin:0;min-width:0;overflow-wrap:anywhere}
.cat-facts .mono{font-family:var(--mono);font-size:13px}
.cat-facts p.cat-risk-about{margin:3px 0 0;font-size:13px;line-height:1.5;color:var(--dim);text-wrap:pretty}
.entry-install{display:grid;gap:5px;font-size:12.5px;min-width:0}.entry-install:empty{display:none}
.entry-install-bar{height:4px;border-radius:min(2px,var(--r-cap));background:var(--line-soft);overflow:hidden}
.entry-install-bar>span{display:block;height:100%;width:0;background:var(--accent);border-radius:min(2px,var(--r-cap));transition:width .4s ease}
.entry-install-bar.waiting>span{width:30%;opacity:.45;animation:entry-install-wait 1.4s ease-in-out infinite alternate}
@keyframes entry-install-wait{from{transform:translateX(0)}to{transform:translateX(233%)}}
[dir=rtl] .entry-install-bar.waiting>span{animation-name:entry-install-wait-rtl}
@keyframes entry-install-wait-rtl{from{transform:translateX(0)}to{transform:translateX(-233%)}}
.entry-install-said{color:var(--dim);overflow-wrap:anywhere}
.entry-install .problem{margin:0}.entry-install-retry{justify-self:start}
@media(max-width:620px){.modal.cat-pop{padding:12px}.cat-pop-head{padding:14px 14px 0}.cat-pop-credit{padding:4px 14px 0}
  .modal.cat-pop .sheet>.body{padding:10px 14px 14px}.cat-facts{gap:9px 16px}}
/* All · Agents · Skill packs: the app's segmented control (the model menu's Effort, page/composer_models.js). */
.cat-filter{display:grid;gap:8px;justify-items:start;min-width:0}
.cat-seg{display:inline-flex;max-width:100%;overflow-x:auto;padding:2px;border-radius:min(9px,var(--r-cap));background:var(--panel);box-shadow:inset 0 0 0 1px var(--line-soft)}
.cat-seg button{flex:none;min-height:30px;margin:0;padding:0 12px;border:0;border-radius:min(7px,var(--r-cap));background:transparent;color:var(--dim);
  font:inherit;font-size:13px;font-weight:500;cursor:pointer;white-space:nowrap;transition:none}
.cat-seg button:not([aria-pressed=true]):hover:not(:disabled){color:var(--ink);background:transparent}
/* The chosen one is tinted and ringed in the theme's accent, so it reads in every theme (a raised
   surface alone can match the panel). */
.cat-seg button[aria-pressed=true],.cat-seg button[aria-pressed=true]:hover:not(:disabled){background:color-mix(in srgb,var(--accent) 18%,var(--raised));color:var(--ink);font-weight:600;box-shadow:inset 0 0 0 1.5px color-mix(in srgb,var(--accent) 70%,transparent)}
.cat-seg button:focus-visible{outline:2px solid var(--link);outline-offset:-2px}
/* A notice in an entry's View workflow: what to know before using it. */
.cat-notice{margin:10px 0 0;padding:10px 12px;border:1px solid color-mix(in srgb,var(--st-warning) 40%,var(--line));border-radius:var(--r-box);background:color-mix(in srgb,var(--st-warning) 7%,transparent);font-size:13px;line-height:1.5}
/* Needs from you ("Needs from you: a Steam account"): amber, the theme's warning tone, with the
   warning triangle (--mk-warn), on a card and as View workflow's box; its words are ink mixed with
   the warning tone on an opaque amber tint, so they read in every theme. Every kind of need looks
   the same (ARTEX's machine too). The mark keeps clear of the pill's round end. Once met, a quiet
   chip with the ringed check (--mk-check: "Unity account connected") and quiet rows; a box with
   every need met turns quiet too. */
.cat-needs{display:flex;flex-wrap:wrap;gap:5px;min-width:0}
.cat-need{display:inline-flex;align-items:center;gap:8px;max-width:100%;box-sizing:border-box;padding-block:2px;padding-inline:10px 12px;border:1px solid color-mix(in srgb,var(--st-warning) 70%,var(--line));
  border-radius:min(999px,var(--r-pill));background:color-mix(in srgb,var(--st-warning) 14%,var(--raised));color:color-mix(in srgb,var(--st-warning) 40%,var(--ink));font-size:12.5px;font-weight:600;line-height:1.4;overflow-wrap:anywhere}
.cat-need::before,.cat-needbox>summary>h5::before,.cat-optional::before{content:"";flex:none;width:20px;height:20px;background:var(--st-warning);
  -webkit-mask:var(--mk-warn) center/contain no-repeat;mask:var(--mk-warn) center/contain no-repeat}
.cat-need.met{border-color:var(--line-soft);background:transparent;color:var(--dim);font-weight:500}
.cat-need.met::before{width:16px;background:currentColor;-webkit-mask-image:var(--mk-check);mask-image:var(--mk-check)}
@media(forced-colors:active){.cat-need::before,.cat-needbox>summary>h5::before,.cat-optional::before,.notif-mark{forced-color-adjust:none;background:CanvasText!important}}
/* Its Setup's "Before it can run" group while a need is unmet (page/entry_setup.js): a box in
   the warning tone, its heading with the badge's triangle. */
.es-group.cat-needbox{padding:12px 14px;border:1.5px solid color-mix(in srgb,var(--st-warning) 70%,var(--line));border-radius:var(--r-box);
  background:color-mix(in srgb,var(--st-warning) 10%,var(--raised));color:var(--ink)}
.cat-needbox>summary>h5{display:flex;align-items:center;gap:8px;color:color-mix(in srgb,var(--st-warning) 40%,var(--ink))}
.cat-needbox p.cat-needs-until{margin:0;font-size:12.5px;line-height:1.45;color:color-mix(in srgb,var(--st-warning) 30%,var(--dim));overflow-wrap:anywhere}
.es-row>.cat-need-why{flex:1 1 100%;font-size:12.5px;color:var(--dim)}
/* Optional ("Optional: messaging from your phone needs a Telegram bot, …"): what one feature
   needs, never the whole entry, in the theme's highlight colour (its accent, a third ink so it
   reads at 4.5:1 on its soft tint in every theme, Terminal's and Parchment's too), marked with a
   ringed plus (--mk-more), and with the ringed check once one is connected; the mark is centred on
   the first line. */
.cat-card p.cat-optional,.cat-entry .cat-optional,.aw-card p.cat-optional,.aw-agent .cat-optional{display:flex;gap:8px;align-items:flex-start;margin:0;padding:6px 9px;border-radius:min(8px,var(--r-cap));background:var(--accent-soft);
  color:color-mix(in srgb,var(--accent) 65%,var(--ink));font-size:12.5px;line-height:1.45;overflow-wrap:anywhere;min-width:0}
.cat-card.cat-card-off>p.cat-optional{color:color-mix(in srgb,var(--accent) 65%,var(--ink))}
.cat-optional::before{width:16px;height:1lh;background:currentColor;-webkit-mask-image:var(--mk-more);mask-image:var(--mk-more)}
.cat-optional.met::before{-webkit-mask-image:var(--mk-check);mask-image:var(--mk-check)}
.cat-card p.cat-runby,.cat-entry p.cat-runby{color:var(--dim);font-size:12.5px;line-height:1.45;margin:2px 0 0;text-wrap:pretty}
.cat-entry .cat-optional,.aw-agent .cat-optional{padding:8px 10px;font-size:13.5px;line-height:1.5}.cat-optional>span{min-width:0}
.cat-optional .cat-optional-go{font:inherit;font-weight:600;color:inherit;background:none;border:0;padding:0;min-height:0;text-decoration:underline;cursor:pointer}
.cat-optional .cat-optional-go:focus-visible{outline:2px solid var(--link);outline-offset:2px}
/* Why Install is off here, in full, in View workflow's footer. */
.cat-pop-foot p.cat-install-blocked-why{flex:1 1 100%;margin:0;color:var(--ink);overflow-wrap:anywhere}
`;
(() => { const s = document.createElement('style'); s.id = 'catalog-css'; s.textContent = CATALOG_CSS; document.head.append(s); })();

// The catalog as last read (GET /api/catalog), or null.
let catalogData = null;
// The shelf the Catalog page opens on next (chosen on the home page), or ''.
let catalogShelf = '';
// The shelf whose tab was last chosen on the Catalog page, or '' (its first).
let catalogTab = '';
// The open pop-up: {id, kind ('graph' or 'workflow'), dismiss(back)}, or null.
let catalogPop = null;
// The catalog's answer that is on its way, or came a moment ago, for an opening that is near, or null.
let catalogSoon = null;
// Reads the catalog once per page view (the next render reads it again).
async function catalogLoad(){
  const soon = catalogSoon; catalogSoon = null;
  catalogData = (soon && await soon) || await api('/api/catalog');
  return catalogData;
}
// The first opening after a start takes a slow computer a second or two: reading begins when the person rests on
// the Catalog's link, with the pointer or the keyboard, or presses it, not once the page is there. What was read
// so and not opened in three seconds is let go.
const CATALOG_REST_MS = 80;
function catalogAhead(){
  if (catalogData || catalogSoon || view.kind === 'catalog') return;
  const soon = catalogSoon = api('/api/catalog').catch(() => null);
  soon.then(() => setTimeout(() => { if (catalogSoon === soon) catalogSoon = null; }, 3000));
}
(() => {
  const nav = document.getElementById('nav-catalog'); if (!nav) return;
  let rest = 0;
  for (const ev of ['pointerenter', 'focus']) nav.addEventListener(ev, () => { clearTimeout(rest); rest = setTimeout(catalogAhead, CATALOG_REST_MS); });
  for (const ev of ['pointerleave', 'blur']) nav.addEventListener(ev, () => clearTimeout(rest));
  nav.addEventListener('pointerdown', catalogAhead);
})();

// An entry's risk as a person reads it: "Low", "Medium", "High" or "Very high" (never its tier's
// code: harness.entries.tiers.RISK_NAMES, sent as risk.name).
function catalogRisk(r){ return (r && r.name) || ''; }

// The GitHub mark, drawn inline (nothing is loaded from GitHub). cls: more classes ('sm').
const GH_MARK = 'M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0016 8c0-4.42-3.58-8-8-8z';
function ghMark(cls){
  const ns = 'http://www.w3.org/2000/svg', svg = document.createElementNS(ns, 'svg'), p = document.createElementNS(ns, 'path');
  svg.setAttribute('viewBox', '0 0 16 16'); svg.setAttribute('class', 'gh-mark' + (cls ? ' ' + cls : ''));
  svg.setAttribute('aria-hidden', 'true'); svg.setAttribute('focusable', 'false');
  p.setAttribute('d', GH_MARK); svg.append(p); return svg;
}
// Returns: repository address url as {host, owner, name} ("github.com", "htdt", "godogen").
function repoParts(url){
  try {
    const u = new URL(url), bits = u.pathname.replace(/\.git$/, '').split('/').filter(Boolean);
    return {host: u.hostname, owner: bits[0] || '', name: bits.slice(1).join('/')};
  } catch (err) { return {host: '', owner: '', name: String(url || '')}; }
}
// The project's line, as GitHub titles a repository: its mark (or the host's name, off GitHub),
// "owner / repo" with the repo bold and the owner dimmed, and ↗; it links to credit's repository
// at the pinned version (credit.pinned_url), in a new tab.
function catalogRepoLine(credit){
  const c = credit || {}, p = repoParts(c.repo), a = el('a', 'cat-repo');
  a.href = c.pinned_url || c.repo; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.dataset.part = 'entry-repo';
  const gh = p.host === 'github.com';
  a.append(gh ? ghMark() : el('span', 'cat-repo-host', p.host));
  const slug = el('span');
  if (p.owner && p.name) slug.append(el('span', 'cat-repo-owner', p.owner), el('span', 'cat-repo-slash', ' / '), el('b', null, p.name));
  else slug.append(el('b', null, p.name || p.owner || c.repo || ''));
  a.append(slug, el('span', 'cat-repo-go', '↗'));
  const what = p.owner && p.name ? p.owner + '/' + p.name : c.repo, site = gh ? 'GitHub' : p.host;
  a.setAttribute('aria-label', c.version ? T('{name} on {site}, at {version} (opens in a new tab)', {name: what, site, version: c.version})
    : T('{name} on {site} (opens in a new tab)', {name: what, site}));
  return a;
}

// An entry's licence as its credit line says it: "MIT", "CC BY-NC 4.0 · non-free" or "MIT · needs
// Claude Code" (its area, harness/entries/areas.py), or the licence alone from an older server.
function catalogLicence(c){ return (c && (c.licence_line || c.licence)) || ''; }

// An entry's pinned version in words: its tag ("v1.4.2"), or "Pinned commit" when it is pinned to a
// commit with no tag (the commit itself is behind a details in View workflow, never on a card).
function catalogVersion(c){
  const v = (c && c.version) || '';
  return c && c.commit && v && c.commit.startsWith(v) ? T('Pinned commit') : v;
}

// The "Works best with" line of entry e (its works_best: a GPU it uses when there is one, a
// companion entry, the person's own programs), the same on its card and in View workflow; full:
// View workflow's, which says what works without the programs and how to add them. A companion is
// a link that opens its own View workflow. Returns the element, or null when there is nothing.
function catalogWorksBest(e, full){
  const parts = e.works_best || [];
  if (!parts.length) return null;
  const p = el('p', 'cat-works'); p.dataset.part = 'catalog-works-best';
  p.append(el('span', 'cat-works-label', T('Works best with:') + ' '));
  parts.forEach((x, i) => {
    if (i) p.append(' · ');
    const s = el('span'); s.dataset.kind = x.kind;
    if (x.kind === 'companion' && x.entry) {
      const [before, after] = String(x.text).split(x.name);
      const a = el('button', 'link small cat-works-link', x.name); a.type = 'button'; a.dataset.part = 'catalog-works-companion';
      a.dataset.entry = x.entry; a.setAttribute('aria-label', T('Open {name}’s page', {name: x.name}));
      a.onclick = ev => { ev.stopPropagation(); catalogPopOpen(x.entry, 'workflow', true); };
      s.append(before || '', a, after || '');
    } else if (x.kind === 'tools' && !full) s.append(String(x.text).split('. ')[0].replace(/\.$/, ''));
    else s.append(String(x.text).replace(/\.$/, ''));
    p.append(s);
  });
  p.append('.');
  const tools = parts.find(x => x.kind === 'tools' && x.how);
  if (full && tools) { const how = el('span', 'cat-works-how', ' ' + tools.how); how.dataset.part = 'catalog-works-how'; p.append(how); }
  return p;
}

// A met need's words (harness.ui.catalog_needs "done": "✓ Steam account connected") without the
// typed tick: the badge draws the check itself.
function catalogDone(text){ return String(text || '').replace(/^✓\s*/, ''); }

// The card's badges of what entry e can't work without (its needs, harness.ui.catalog_needs):
// "Needs from you: a Steam account" in amber (its triangle drawn by CSS, so the words are the
// badge's text), "This computer needs a GPU" for what the computer needs, or, once met, a quiet
// "Steam account connected" with the ringed check. Returns the element, or null for an entry that needs nothing.
function catalogNeeds(e){
  const needs = e.needs || [];
  if (!needs.length) return null;
  const box = el('div', 'cat-needs'); box.dataset.part = 'catalog-needs';
  box.setAttribute('role', 'list'); box.setAttribute('aria-label', T('What {name} needs', {name: e.name}));
  for (const n of needs) {
    const met = !!(n.met && n.done);
    const b = el('span', 'cat-need' + (met ? ' met' : ''), met ? catalogDone(n.done) : n.text);
    b.dataset.part = 'catalog-need'; b.dataset.kind = n.kind || ''; b.dataset.met = String(met);
    b.setAttribute('role', 'listitem');
    box.append(b);
  }
  return box;
}
// The action of entry e's unmet need n in its Setup's Before it can run group:
// a vendor sign-in, Sign in to <vendor> (presses its Setup's own Sign in: the vendor's sign-in in
// a sandbox of its own); a required account, Connect <account> (its Setup's Connect pop-up).
// An account is connected whenever (its Setup shows it with Connect before the entry is installed
// too). Only a sandbox sign-in waits for install: its button is off until then, said why beside
// it. A licence has no button here: its text and Accept are right below, in Setup. A GPU
// or what the computer can't give has no action. Returns the nodes ([] for none).
function catalogNeedAction(e, n){
  let words = '', go = null, off = '';
  if (n.kind === 'signin') {
    const a = e.signin || {};
    words = T('Sign in to {name}', {name: a.vendor || a.name || e.name});
    if (!e.installed || !a.can_sign_in) off = T('Install it first; then you can sign in here.');
    go = b => catalogSetupGo(b, '[data-part=catalog-account]', '[data-part=entry-signin-button]', true);
  } else if (n.kind === 'account') {
    const a = (e.accounts || []).find(x => x.id === n.account) || {};
    words = T('Connect {name}', {name: a.name || n.account});
    // An account is connected whenever, before the entry is installed too (its Setup shows it
    // with Connect even then): no "install it first".
    go = b => catalogSetupGo(b, '[data-part=entry-account][data-account="' + n.account + '"]', '[data-part=entry-account-connect]', true);
  } else return [];
  const b = el('button', 'small', words); b.type = 'button'; b.dataset.part = 'catalog-need-action'; b.dataset.kind = n.kind;
  b.onclick = () => go(b);
  if (!off) return [b];
  b.disabled = true;
  const why = el('span', 'cat-need-why', off); why.id = 'cat-need-why-' + e.id + '-' + n.kind; why.dataset.part = 'catalog-need-why';
  b.setAttribute('aria-describedby', why.id);
  return [b, why];
}
// Takes the person from control `from` in an entry's View workflow to the part `sel` of its
// Setup (drawn a moment after the page, so it is waited for, up to 4 s): scrolled into view,
// with focus on its first `then` (its Sign in, Connect, the licence's text) or on the part
// itself; click: that control is pressed too, the same as pressing it in Setup. Returns nothing.
async function catalogSetupGo(from, sel, then, click){
  const page = from.closest('[data-part=catalog-entry]');
  if (!page) return;
  // sel may be a list of selectors tried in order (the first that matches wins), so a Connect
  // link finds the service group once installed and the plain Accounts group before it is.
  const sels = Array.isArray(sel) ? sel : [sel];
  const find = () => { for (const s of sels) { const m = page.querySelector(s); if (m) return m; } return null; };
  let at = find();
  for (let i = 0; !at && i < 40; i++) { await new Promise(r => setTimeout(r, 100)); at = find(); }
  if (!at) return;
  // Opens the sections it is in, if the person closed them.
  for (let d = at.closest('details.es-fold'); d; d = d.parentElement && d.parentElement.closest('details.es-fold')) d.open = true;
  const target = (then && at.querySelector(then)) || at;
  if (target === at && !at.hasAttribute('tabindex')) at.tabIndex = -1;
  at.scrollIntoView({block: 'center'});
  target.focus({preventScroll: true});
  if (click && target !== at && !target.disabled) target.click();
}
// Says that entry e's need of kind ('signin', 'licence') is now met (or not): its badge on its
// card and the box in its open View workflow are drawn again (signed in at its vendor, its
// licence accepted in its Setup: page/entry_setup.js). Returns nothing.
function catalogNeedMet(e, kind, met){
  const n = (e.needs || []).find(x => x.kind === kind);
  if (!n || !!n.met === !!met) return;
  n.met = !!met; catalogCardRedraw(e);
}
// The card's optional lines of what one feature of entry e needs (its feature_needs), never a
// need of the whole entry: "Optional: messaging from your phone needs a Telegram bot, Discord
// bot or Slack app." in the theme's highlight colour, or, once one is connected, "Messaging
// from your phone: Telegram bot connected."; one it does nothing without (optional: false, the
// agents' web search) says it without "Optional:". Returns the elements ([] for none).
function catalogFeatureNeeds(e){
  return (e.feature_needs || []).map(f => {
    const met = !!(f.met && f.done);
    const p = el('p', 'cat-optional' + (met ? ' met' : '')); p.dataset.part = 'catalog-feature-need'; p.dataset.met = String(met);
    p.append(el('span', null, met ? catalogDone(f.done) + '.' : f.optional === false || f.bills ? f.text + '.' : T('Optional: {what}.', {what: f.text.charAt(0).toLowerCase() + f.text.slice(1)})));
    return p;
  });
}
// The words of the Setup link an optional line of View workflow offers, by what its Setup has to
// do next (a feature need's setup), and the part of Setup it takes the person to.
// (The accounts are in the service group once installed, else the plain Accounts group before it
// is, so the selector is tried in that order: whichever Setup drew, so Connect works whenever.)
const CATALOG_OPTIONAL_GO = {
  connect: [T('Connect one in Setup'), ['[data-part=entry-setup-accounts][data-kind=service]', '[data-part=entry-setup-accounts]'], '[data-part=entry-account-connect]'],
  choose: [T('Choose who in Setup'), ['[data-part=entry-setup-accounts][data-kind=service]', '[data-part=entry-setup-accounts]'], '[data-part=entry-account-who-change], [data-part=entry-account-connect]'],
  turn_on: [T('Turn it on in Setup'), '[data-part=entry-setup-services]', 'button']};
// The name of the row catalogOptional draws: Optional, or Needs when the only line is of something
// e does nothing without (optional: false).
function catalogOptionalName(e){ return (e.feature_needs || []).every(f => f.optional === false) ? T('Needs') : T('Optional'); }
// View workflow's Optional row of entry e (after Risk), one line per feature need: "Messaging
// from your phone needs a Telegram bot, Discord bot or Slack app. Hermes works without it.
// Connect one in Setup" (the link scrolls to its Setup's accounts for those bots and gives the
// first Connect focus; before it is installed it says Setup has them once it is), or, once one
// is connected, "Messaging from your phone: Telegram bot connected." with where the feature
// is (never that it is running: it starts on its own only with a bot and who may use it). A plan
// that can search is connected in Settings, whether or not e is installed ("Connect one in
// Settings" closes the pop-up and opens Models); paid web search is turned on or changed there too
// (its row), and the plan searches go through is chosen there ("Web search: uses your Claude plan.
// OpenAI refused web search on your ChatGPT plan. Change it in Settings"). One whose search bills a key now says so without "Optional".
// Returns the element, or null when no feature needs anything.
function catalogOptional(e){
  const fs = e.feature_needs || [];
  if (!fs.length) return null;
  const box = el('div'); box.dataset.part = 'catalog-optional';
  for (const f of fs) {
    const met = !!(f.met && f.done);
    const p = el('p', 'cat-optional' + (met ? ' met' : '')); p.dataset.part = 'catalog-optional-line'; p.dataset.met = String(met);
    const s = el('span', null, (met ? catalogDone(f.done) : f.text) + '.' + (f.state ? ' ' + f.state : '') + (met || !f.without ? '' : ' ' + f.without + '.'));
    const go = CATALOG_OPTIONAL_GO[f.setup];
    if (f.setup === 'plan' || f.setup === 'paid' || f.setup === 'search') {
      const paid = f.setup === 'paid', search = f.setup === 'search';
      const a = el('button', 'cat-optional-go', search ? T('Change it in Settings') : paid ? (f.bills ? T('Change it in Settings') : T('Turn it on in Settings')) : T('Connect one in Settings')); a.type = 'button'; a.dataset.part = 'catalog-optional-go';
      a.onclick = () => { if (catalogPop) catalogPop.dismiss(false); const m = a.closest('.modal'); if (m) m.remove(); open('settings', 'models', paid ? 'paid-search' : search ? 'web-search' : undefined); };
      s.append(' ', a);
    } else if (go && (e.installed || f.setup === 'connect' || f.setup === 'choose')) {
      // An account is connected whenever (its Setup shows it before the entry is installed too),
      // so Connect / Choose who is offered without waiting for install; only turning a service on
      // waits for it.
      const a = el('button', 'cat-optional-go', go[0]); a.type = 'button'; a.dataset.part = 'catalog-optional-go';
      a.onclick = () => catalogSetupGo(a, go[1], go[2], false);
      s.append(' ', a);
    } else if (f.kind === 'companion' && f.entry && !met) {
      // The entry that gives the feature what it needs: its own View workflow.
      const a = el('button', 'cat-optional-go', T('Open {name}', {name: f.companion})); a.type = 'button'; a.dataset.part = 'catalog-optional-go'; a.dataset.entry = f.entry;
      a.onclick = () => catalogPopOpen(f.entry, 'workflow', true);
      s.append(' ', a);
    } else if (go) s.append(' ' + T('Its Setup has this once {name} is installed.', {name: e.name}));
    p.append(s); box.append(p);
  }
  return box;
}

// ---- Installing an entry (POST /api/catalog/<id>/install: harness.entries.install_queue) ----

// The installs asked for in this Haskap (GET /api/catalog/installs, by entry), and who follows them:
// each listener fn(jobs) is called after each read, and is dropped when it returns false. Read every
// 1.5 s while one is queued or installing and someone follows.
const entryInstalls = {jobs: {}, fns: new Set(), timer: null};
// Adds listener fn and reads the installs soon. Returns nothing.
function entryInstallsOn(fn){ entryInstalls.fns.add(fn); entryInstallsTick(200); }
// Reads the installs after delay ms (once at a time), tells each listener, and reads again while
// one is under way.
function entryInstallsTick(delay){
  if (entryInstalls.timer) return;
  entryInstalls.timer = setTimeout(async () => {
    entryInstalls.timer = null;
    let r = null;
    try { r = await api('/api/catalog/installs'); } catch (e) { r = null; }
    if (r && r.installs) entryInstalls.jobs = r.installs;
    for (const fn of [...entryInstalls.fns]) {
      let keep = false; try { keep = fn(entryInstalls.jobs) !== false; } catch (e) { console.error(e); }
      if (!keep) entryInstalls.fns.delete(fn);
    }
    const going = Object.values(entryInstalls.jobs).some(j => j.state === 'queued' || j.state === 'installing');
    if (entryInstalls.fns.size && (going || !r)) entryInstallsTick(1500);
  }, delay);
}
// Asks Haskap to install entry id. Returns its job ({entry, state, ...}) or {error} (no room: said with
// the numbers; or it could not be reached).
async function entryInstallStart(id){
  const r = await post('/api/catalog/' + encodeURIComponent(id) + '/install', {}).catch(e => reachError(e));
  if (r && r.state) entryInstalls.jobs[id] = r;
  return r || {error: T('It could not be installed.')};
}
// Whether job j is queued or installing.
const entryInstallGoing = j => !!j && (j.state === 'queued' || j.state === 'installing');
// Fills box with job j of the entry named name: a thin bar with its percent (or a moving one while
// it waits or its share is not known) and what it is doing ("Installing Godogen… 40% · Downloading
// it"), or its error with Try again (retry()). An installed or absent job leaves box empty.
function entryInstallShow(box, j, name, retry){
  box.textContent = '';
  if (!j || j.state === 'installed') return;
  if (j.state === 'failed') {
    const p = el('div', 'problem', sentence(j.error || T('It could not be installed.'))); p.dataset.part = 'entry-install-error';
    p.setAttribute('role', 'alert');
    const again = el('button', 'ghost small entry-install-retry', T('Try again')); again.type = 'button'; again.dataset.part = 'entry-install-retry';
    again.onclick = () => { again.disabled = true; retry(); };
    box.append(p, again); return;
  }
  const pct = j.state === 'installing' && j.percent != null ? Math.max(0, Math.min(100, j.percent)) : null;
  const bar = el('div', 'entry-install-bar' + (pct == null ? ' waiting' : '')); bar.dataset.part = 'entry-install-bar';
  bar.setAttribute('role', 'progressbar'); bar.setAttribute('aria-label', T('Installing {name}', {name}));
  bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100');
  if (pct != null) bar.setAttribute('aria-valuenow', String(pct));
  const fill = el('span'); if (pct != null) fill.style.width = pct + '%'; bar.append(fill);
  const said = j.state === 'queued'
    ? (j.position > 1 ? T('Waiting to install {name} ({n} in line)…', {name, n: j.position}) : T('Waiting to install {name}…', {name}))
    : (pct != null ? T('Installing {name}… {n}%', {name, n: pct}) : T('Installing {name}…', {name}))
      + (j.phase && j.phase !== 'Starting' ? ' · ' + j.phase : '');
  const line = el('div', 'entry-install-said'); uiSay(line, said, true); uiInStep(line); line.dataset.part = 'entry-install-said'; line.setAttribute('role', 'status');
  box.append(bar, line);
}
// The entries uninstalled on this page (their cards say Install again).
const entryUninstalled = new Set();
// Whether entry e is installed and its installation is one Uninstall removes.
const entryCanUninstall = e => !!(e && e.installed && e.removable);
// Asks in box whether to uninstall entry e: "Uninstall Godogen? It frees about 2.1 GB. You can
// install it again any time.", with Uninstall and Cancel (focus on Cancel; Escape is Cancel too).
// Uninstall posts /api/catalog/<id>/uninstall; once done, e says it is not installed and done()
// is called; a refusal (a run that uses it, its install under way) is said in box, in Haskap's
// words. back(): Cancel, putting back what box showed.
function entryUninstallAsk(box, e, done, back){
  box.textContent = '';
  const ask = el('div', 'entry-uninstall-ask'); ask.dataset.part = 'entry-uninstall-ask';
  ask.setAttribute('role', 'group'); ask.setAttribute('aria-label', T('Uninstall {name}', {name: e.name}));
  const frees = (e.size || {}).frees || (e.size || {}).words;
  const q = el('p', null, T('Uninstall {name}?', {name: e.name}) + (frees ? ' ' + T('It frees {size}.', {size: frees}) : '')
    + ' ' + T('You can install it again any time.'));
  q.dataset.part = 'entry-uninstall-question';
  const said = el('div'); said.dataset.part = 'entry-uninstall-said';
  const acts = el('div', 'entry-uninstall-acts');
  const yes = el('button', 'small', T('Uninstall')); yes.type = 'button'; yes.dataset.part = 'entry-uninstall-confirm';
  yes.setAttribute('aria-label', T('Uninstall {name}', {name: e.name}));
  const no = el('button', 'ghost small', T('Cancel')); no.type = 'button'; no.dataset.part = 'entry-uninstall-cancel';
  no.onclick = () => back();
  ask.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape' || yes.disabled) return;
    ev.preventDefault(); ev.stopPropagation(); back();
  });
  yes.onclick = async () => {
    yes.disabled = true; no.disabled = true; said.className = 'entry-install-said'; said.removeAttribute('role');
    uiSay(said, T('Uninstalling {name}…', {name: e.name})); said.setAttribute('role', 'status');
    const r = await post('/api/catalog/' + encodeURIComponent(e.id) + '/uninstall', {}).catch(err => reachError(err));
    if (!r || r.error || r.state !== 'not_installed') {
      said.className = 'problem'; said.setAttribute('role', 'alert');
      said.textContent = sentence((r && r.error) || T('{name} could not be uninstalled.', {name: e.name}));
      yes.disabled = false; no.disabled = false; return;
    }
    e.installed = false; e.install = null; if (r.size) e.size = r.size;
    entryUninstalled.add(e.id);
    done(r);
  };
  acts.append(yes, no); ask.append(q, said, acts); box.append(ask);
  setTimeout(() => { if (no.isConnected) no.focus(); }, 0);
}
// Draws entry e's card again where it is on the Catalog page, as e now says. focus: a part of
// the new card to give focus ('install': its Install button). Returns nothing.
function catalogCardRedraw(e, focus){
  const old = document.querySelector('#thread [data-part=catalog-card][data-entry="' + e.id + '"]');
  if (!old) return;
  const c = catalogCard(e); old.replaceWith(c);
  const f = focus === 'install' ? c.querySelector('[data-part=catalog-install-button]') : null;
  if (f) f.focus();
}

// The words of an entry's state on this computer and its size, said alike on every card:
// "Installed · about 2.1 GB" or "Not installed · about 2.1 GB" ("· size not known" when it was
// never measured), with what its machine pulls for one that has an appliance ("Not installed ·
// about 23 MB · about 9.5 GB on its machine": ARTEX); one installed only on its machine
// (e.on_machine: ARTEX on Windows) says "Installed on its machine at its first run · …", and one
// this computer's Linux VM installs (e.in_vm: jcode on Windows) the same of the Linux VM.
function entryInstallWords(e){
  const s = e.size || {}, size = (s.words || T('size not known')) + entryMachineSize(s);
  if (e.on_machine) return T('Installed on its machine at its first run · {size}', {size});
  if (e.in_vm) return T('Installed in the Linux VM at its first run · {size}', {size});
  return e.installed ? T('Installed · {size}', {size}) : T('Not installed · {size}', {size});
}
// Returns: " · about 9.5 GB on its machine" for size s (harness.entries.sizes estimate) of an entry
// whose images the machine it runs on pulls, else ''.
function entryMachineSize(s){
  return s.machine_words ? ' · ' + T('{size} on its machine', {size: s.machine_words}) : '';
}

// One entry's card on a shelf: name, its amber "Needs from you" badges under it (catalogNeeds),
// what it does, credit, its risk ("Risk: Low") and whether installed, with its size (and
// a quiet Uninstall after "Installed" when it can be), its optional line (catalogFeatureNeeds),
// with View workflow and View graph (each a pop-up; View graph disabled, said why, when it is not
// drawn), and Install (Install again once uninstalled here) for one not installed, its progress
// under them; that card greyed (.cat-card-off). Where it runs is not said.
function catalogCard(e){
  const c = el('div', 'cat-card' + (e.installed ? '' : ' cat-card-off')); c.dataset.entry = e.id; c.dataset.part = 'catalog-card';
  c.dataset.installed = String(!!e.installed); c.dataset.kind = e.kind || '';
  // Drawn again (installed, uninstalled): it keeps the filter's choice.
  const page = document.querySelector('#thread [data-part=catalog]');
  if (page) { const f = CATALOG_FILTERS.find(x => x[0] === catalogFilterNow()); if (f && !f[2](c.dataset.kind)) c.hidden = true; }
  c.append(el('h4', null, e.name));
  // What it can't work without, under its name, where it is seen first.
  const needs = catalogNeeds(e); if (needs) c.append(needs);
  c.append(el('p', null, e.summary));
  // What runs what, for an entry that needs a vendor's program.
  if (e.run_by) { const rb = el('p', 'cat-runby', e.run_by); rb.dataset.part = 'catalog-run-by'; c.append(rb); }
  const meta = el('div', 'cat-meta');
  const inst = el('span', null, entryInstallWords(e)); inst.dataset.part = 'catalog-installed';
  meta.append(el('span', null, catalogVersion(e.credit) + ' · ' + catalogLicence(e.credit)),
    el('span', null, T('Risk: {risk}', {risk: catalogRisk(e.risk)})), inst);
  const box = el('div', 'entry-install'); box.dataset.part = 'catalog-install';
  if (entryCanUninstall(e)) {
    const un = el('button', 'link small cat-uninstall', T('Uninstall')); un.type = 'button'; un.dataset.part = 'catalog-uninstall';
    un.setAttribute('aria-label', T('Uninstall {name}', {name: e.name}));
    un.onclick = () => {
      un.hidden = true;
      entryUninstallAsk(box, e, () => catalogCardRedraw(e, 'install'),
        () => { box.textContent = ''; un.hidden = false; un.focus(); });
    };
    meta.append(un);
  }
  const acts = el('div', 'cat-card-acts');
  const wf = el('button', 'ghost small', T('View workflow')); wf.type = 'button'; wf.dataset.view = 'workflow';
  wf.setAttribute('aria-label', T('View workflow of {name}', {name: e.name})); wf.onclick = () => catalogPopOpen(e.id, 'workflow', true);
  const gr = el('button', 'ghost small', T('View graph')); gr.type = 'button'; gr.dataset.view = 'graph';
  gr.setAttribute('aria-label', T('View graph of {name}', {name: e.name}));
  acts.append(wf, gr);
  if (!e.installed) {
    const again = entryUninstalled.has(e.id);
    const ins = el('button', 'small', again ? T('Install again') : T('Install')); ins.type = 'button'; ins.dataset.part = 'catalog-install-button';
    const size = (e.size || {}).words;
    ins.setAttribute('aria-label', again ? (size ? T('Install {name} again, {size}', {name: e.name, size: e.size.words}) : T('Install {name} again', {name: e.name}))
      : size ? T('Install {name}, {size}', {name: e.name, size: e.size.words}) : T('Install {name}', {name: e.name}));
    // Starts its install (or Try again's), then follows it on the card.
    const go = async () => {
      ins.disabled = true;
      const j = await entryInstallStart(e.id);
      if (j.error) { ins.disabled = false; entryInstallShow(box, {state: 'failed', error: j.error}, e.name, go); return; }
      catalogFollow(c, e, ins, box, go, j);
    };
    ins.onclick = go;
    if (e.install_block) {
      // This computer cannot run it (its platform, or a display, container or browser it cannot
      // give): Install is off before it is pressed, and says why beside it.
      ins.disabled = true; ins.dataset.blocked = '1';
      const why = el('span', 'cat-install-why', e.install_block); why.id = 'cat-noinstall-' + e.id; why.dataset.part = 'catalog-install-blocked';
      why.title = e.install_block_why || e.install_block;
      ins.setAttribute('aria-describedby', why.id);
      acts.append(ins, why);
    } else {
      if (e.licence_accept && !e.licence_accept.accepted) {
        // A licence to accept first (its Setup, in its pop-up): Install opens it to read.
        ins.textContent = T('Read licence to install'); ins.dataset.needsLicence = '1';
        ins.setAttribute('aria-label', T('Read and accept {licence} to install {name}', {licence: e.licence_accept.title, name: e.name}));
        ins.onclick = () => catalogPopOpen(e.id, 'workflow', true);
      }
      acts.append(ins);
      if (e.install) catalogFollow(c, e, ins, box, go, e.install);
    }
  } else if ((e.needs || []).some(n => n.from_you && !n.met)) {
    // Installed (or nothing to install: Unreal Engine is the person's own) but still needing
    // something from the person: its licence to read and accept, or an account or folder to
    // give. One button opens its Setup, where each is done.
    const lic = (e.needs || []).some(n => n.kind === 'licence' && !n.met);
    const set = el('button', 'small', lic ? T('Read licence') : T('Set up')); set.type = 'button';
    set.dataset.part = 'catalog-setup-button';
    set.setAttribute('aria-label', lic ? T('Read and accept the licence of {name}', {name: e.name}) : T('Set up {name}', {name: e.name}));
    set.onclick = () => catalogPopOpen(e.id, 'workflow', true);
    acts.append(set);
  }
  if (e.has_graph) gr.onclick = () => catalogPopOpen(e.id, 'graph', true);
  else {
    gr.disabled = true;
    const why = el('span', 'dim', T('Its graph is not drawn yet')); why.id = 'cat-nograph-' + e.id; why.dataset.part = 'catalog-no-graph';
    gr.setAttribute('aria-describedby', why.id); acts.append(why);
  }
  const best = catalogWorksBest(e, false);
  // What one feature needs, optional, right after the meta row (as the mockup has it).
  c.append(meta, ...catalogFeatureNeeds(e));
  if (best) c.append(best);
  c.append(acts, box);
  return c;
}

// Shows job j of entry e on its card c (Install hidden while it is queued or installing), and
// follows it there until it ends: installed, the card is drawn again as installed; failed, its error
// with Try again (go). Stops once the card is no longer on the page.
function catalogFollow(c, e, ins, box, go, j){
  const show = job => {
    if (job && job.state === 'installed') {
      e.installed = true; e.install = null; e.size = e.size || {}; entryUninstalled.delete(e.id);
      if (c.isConnected) c.replaceWith(catalogCard(e));
      return false;
    }
    ins.hidden = entryInstallGoing(job); ins.disabled = entryInstallGoing(job);
    entryInstallShow(box, job, e.name, go);
    return entryInstallGoing(job);
  };
  // Drawn now (the card may not be on the page yet); then followed while it is.
  if (show(j)) entryInstallsOn(jobs => c.isConnected ? show(jobs[e.id]) : false);
}

// ---- All · Agents · Skill packs ----
// The filters, in order: id, words, and whether an entry of kind k is shown under it.
const CATALOG_FILTERS = [['all', T('All'), () => true], ['agents', T('Agents'), k => k !== 'skill-pack'],
  ['packs', T('Skill packs'), k => k === 'skill-pack']];
// The filter chosen, remembered by this browser only ('catalog-filter'; 'all' when storage is
// closed to the page or holds something else).
function catalogFilterNow(){
  let v = 'all';
  try { v = localStorage.getItem('catalog-filter') || 'all'; } catch (e) { v = 'all'; }
  return CATALOG_FILTERS.some(f => f[0] === v) ? v : 'all';
}
function catalogFilterKeep(v){ try { localStorage.setItem('catalog-filter', v); } catch (e) { /* this page only */ } }
// The control (a group of pressed buttons, as the model menu's Effort is), for page.
function catalogFilterBar(page){
  const box = el('div', 'cat-filter'); box.dataset.part = 'catalog-filter';
  const seg = el('div', 'cat-seg'); seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', T('Show'));
  for (const [id, words] of CATALOG_FILTERS) {
    const b = el('button', null, words); b.type = 'button'; b.dataset.filter = id;
    b.onclick = () => { catalogFilterKeep(id); catalogFilterApply(page, id); };
    seg.append(b);
  }
  box.append(seg);
  return box;
}
// Shows only the cards filter id names on the Catalog page drawn, each shelf and group keeping its
// order (most stars first): a group with none shown loses its heading, a shelf with none its tab,
// and each tab counts what it shows; the chosen shelf moves to the first one left when it has none.
function catalogFilterApply(page, id){
  const show = (CATALOG_FILTERS.find(f => f[0] === id) || CATALOG_FILTERS[0])[2];
  for (const b of page.querySelectorAll('[data-part=catalog-filter] [data-filter]')) b.setAttribute('aria-pressed', String(b.dataset.filter === id));
  let first = '';
  for (const sec of page.querySelectorAll('[data-part=catalog-shelf]')) {
    if (sec.dataset.shelf === 'custom') continue;   // (The person's own: always there.)
    let n = 0;
    for (const grid of sec.querySelectorAll('.cat-grid')) {
      let k = 0;
      for (const c of grid.querySelectorAll('[data-part=catalog-card]')) { const on = show(c.dataset.kind || ''); c.hidden = !on; if (on) k++; }
      grid.hidden = !k; n += k;
      const head = grid.dataset.group ? sec.querySelector('h4.cat-group[data-group="' + grid.dataset.group + '"]') : null;
      if (head) head.hidden = !k;
    }
    const tab = page.querySelector('[data-part=catalog-tabs] [role=tab][data-tab="' + sec.dataset.shelf + '"]');
    if (tab) { tab.hidden = !n; const cnt = tab.querySelector('.tab-count'); if (cnt) cnt.textContent = '(' + n + ')'; }
    if (n && !first) first = sec.dataset.shelf;
  }
  const at = page.querySelector('[data-part=catalog-tabs] [role=tab][aria-selected=true]');
  if ((!at || at.hidden) && first) catalogSelect(first, false);
}

// Shows shelf id on the Catalog page drawn: its tab chosen, the other shelves hidden. focus: the
// tab takes focus.
function catalogSelect(id, focus){
  const page = document.querySelector('#thread [data-part=catalog]');
  if (!page) return;
  const tabs = [...page.querySelectorAll('[data-part=catalog-tabs] [role=tab]')];
  if (!tabs.some(b => b.dataset.tab === id && !b.hidden)) return;
  catalogTab = id;
  for (const b of tabs) {
    const on = b.dataset.tab === id;
    b.setAttribute('aria-selected', String(on)); b.tabIndex = on ? 0 : -1;
    if (on && focus) b.focus();
  }
  for (const s of page.querySelectorAll('[data-part=catalog-shelf]')) s.hidden = s.dataset.shelf !== id;
}

// The Catalog page (#catalog): its shelves as tabs (the Agents page's tab list, .tabs.wf-tabs;
// the arrow keys, Home and End move between them), each tab a short name with its count and the
// shelf's title on hover; one shelf shown at a time with its blurb and its cards, under its
// groups' names on a shelf that has groups. At #catalog/<id> and #catalog/<id>/graph the same
// page with that entry's pop-up open over it (catalogPopOpen).
async function renderCatalog(entryId, tab){
  const mine = renderSeq;
  if (catalogPop) catalogPop.dismiss(false);
  $('#title').textContent = T('Catalog');
  const page = el('div', 'cat-page'); page.dataset.part = 'catalog';
  page.append(el('h2', null, T('Catalog')),
    el('p', 'cat-lead', T('Popular open-source projects, run exactly as their authors made them. Every one runs in its own sandbox, on your connections and within your spending limit, and nothing it makes is kept until you approve it.')));
  $('#thread').append(page);
  let data;
  try { data = await uiWait(page, catalogLoad()); } catch (e) { if (e.message !== 'locked') page.append(el('div', 'problem', T('Could not load the catalog: {error}', {error: e.message}))); return; }
  if (mine !== renderSeq) return;
  const byId = Object.fromEntries((data.entries || []).map(e => [e.id, e]));
  const full = (data.shelves || []).filter(s => s.count);
  const tabs = el('div', 'tabs wf-tabs cat-tabs'); tabs.setAttribute('role', 'tablist'); tabs.setAttribute('aria-label', T('Shelves'));
  tabs.dataset.part = 'catalog-tabs';
  if (full.length) page.append(catalogFilterBar(page), tabs);
  for (const s of full) {
    const b = el('button', null, (s.short || s.title) + ' '); b.type = 'button'; b.setAttribute('role', 'tab');
    b.id = 'cat-tab-' + s.id; b.dataset.tab = s.id; b.title = s.title; b.setAttribute('aria-controls', 'cat-shelf-' + s.id);
    b.append(el('span', 'tab-count', '(' + s.count + ')'));
    b.onclick = () => catalogSelect(s.id, false);
    tabs.append(b);
    const sec = el('section', 'cat-shelf'); sec.id = 'cat-shelf-' + s.id; sec.dataset.shelf = s.id; sec.dataset.part = 'catalog-shelf';
    sec.setAttribute('role', 'tabpanel'); sec.setAttribute('aria-labelledby', b.id);
    sec.append(el('p', 'cat-blurb', s.blurb));
    for (const g of s.groups || []) {
      const ids = g.entries.filter(id => byId[id]);
      if (!ids.length) continue;
      if (g.title) { const gh = el('h4', 'cat-group', g.title); gh.dataset.group = g.id; sec.append(gh); }
      const grid = el('div', 'cat-grid'); if (g.id) grid.dataset.group = g.id;
      for (const id of ids) grid.append(catalogCard(byId[id]));
      sec.append(grid);
    }
    page.append(sec);
  }
  // The person's custom entries, in a section of their own after the shelves (page/custom_entries.js):
  // one of the Experiments (index.html experimentsOn), so not there while they are off.
  if (full.length && typeof ceShelf === 'function' && experimentsOn()) { ceShelf(page, tabs); full.push({id: 'custom'}); }
  tabs.addEventListener('keydown', ev => {
    const all = [...tabs.querySelectorAll('[role=tab]:not([hidden])')], at = all.indexOf(document.activeElement);
    if (at < 0) return;
    const step = uiNextKey(ev);   // the next tab is to the left on a right-to-left page
    const to = step ? (at + step + all.length) % all.length : {Home: 0, End: all.length - 1}[ev.key];
    if (to == null) return;
    ev.preventDefault(); catalogSelect(all[to].dataset.tab, true);
  });
  for (const u of data.unreadable || []) page.append(el('div', 'problem', T('The entry {id} could not be read: {why}', {id: u.id, why: u.why})));
  catalogLeftBehind(page, data.left_behind || []);
  const asked = catalogShelf; catalogShelf = '';
  const start = [asked, catalogTab].find(id => full.some(s => s.id === id)) || (full[0] || {}).id;
  if (start) catalogSelect(start, !!asked);
  // The filter this browser chose last (All when none), over the shelves just drawn.
  if (full.length) catalogFilterApply(page, catalogFilterNow());
  if (entryId) catalogPopOpen(entryId, tab === 'graph' ? 'graph' : 'workflow', false);
}

// The entries no longer in the catalog that left something on this computer (harness.entries
// .leftovers), at the end of the page: each one's name, what it left and the space it takes, with
// Remove, asked inline first ("Remove its installation?"; focus on Cancel). Posts
// /api/catalog/<id>/remove-leftover; nothing is drawn when none did.
function catalogLeftBehind(page, left){
  if (!left.length) return;
  const sec = el('section', 'cat-left'); sec.dataset.part = 'catalog-left-behind';
  const h = el('h4', 'cat-group', T('No longer in the catalog')); h.id = 'cat-left-h'; sec.setAttribute('aria-labelledby', h.id);
  const list = el('div', 'set-card');
  sec.append(h, el('p', 'cat-blurb', T('Haskap no longer offers these, so no new plan can use them. What they left on this computer stays until you remove it.')), list);
  for (const x of left) {
    const row = el('div', 'set-row'); row.dataset.part = 'catalog-left'; row.dataset.entry = x.id;
    const what = x.installed && x.signin ? T('its installation and its saved sign-in')
      : x.installed ? T('its installation') : x.signin ? T('its saved sign-in') : '';
    const main = el('div', 'cat-left-what'); main.append(el('b', null, x.name), el('p', 'dim', x.size ? T('No longer available. Left here: {what}, {size}.', {what, size: x.size})
      : T('No longer available. Left here: {what}.', {what})));
    const acts = el('div', 'cat-left-acts');
    const idle = focus => {
      acts.textContent = '';
      const b = el('button', 'ghost small', T('Remove')); b.type = 'button'; b.dataset.part = 'catalog-left-remove'; b.setAttribute('aria-label', T('Remove what {name} left here', {name: x.name}));
      b.onclick = ask; acts.append(b); if (focus) b.focus();
    };
    const ask = () => {
      acts.textContent = '';
      const said = el('span', 'dim', x.signin ? T('Remove {what}? You would sign in again elsewhere.', {what}) : T('Remove {what}?', {what}));
      const yes = el('button', 'small', T('Remove')); yes.type = 'button'; yes.dataset.part = 'catalog-left-confirm'; yes.setAttribute('aria-label', T('Remove what {name} left here', {name: x.name}));
      const no = el('button', 'ghost small', T('Cancel')); no.type = 'button'; no.dataset.part = 'catalog-left-cancel';
      no.onclick = () => idle(true);
      acts.onkeydown = ev => { if (ev.key === 'Escape') { ev.stopPropagation(); idle(true); } };
      yes.onclick = async () => {
        yes.disabled = no.disabled = true;
        const out = await post('/api/catalog/' + encodeURIComponent(x.id) + '/remove-leftover', {}).catch(e => reachError(e));
        if (!out || out.error) { idle(true); const p = el('p', 'problem', (out && out.error) || T('It could not be removed.')); p.setAttribute('role', 'alert'); acts.prepend(p); return; }
        row.remove(); announce(T('Removed what {name} left here.', {name: x.name}));
        if (!list.children.length) sec.remove();
      };
      acts.append(said, yes, no); no.focus();
    };
    idle(false); row.append(main, acts); list.append(row);
  }
  page.append(sec);
}

// The pop-up of entry id over the Catalog page: kind 'graph' (View graph, #catalog/<id>/graph) or
// 'workflow' (View workflow, #catalog/<id>). Its name and Close (View graph: its credit line too:
// pinned version, licence, run unmodified, its repository), then what it shows; the entry's shelf is the one
// shown behind it. pushed: opened from its card (its address is pushed, so Back closes it); else
// opened from its address. Escape, Close or a click outside close it, and focus goes back to the
// card's button. An entry the catalog does not list (or, for its graph, has none drawn) leaves
// the Catalog's address.
function catalogPopOpen(id, kind, pushed){
  if (catalogPop) catalogPop.dismiss(false);
  // An entry's old id (one replaced since: android-sdk) opens the entry that replaced it.
  const now = ((catalogData || {}).replaced || {})[id];
  if (now) { id = now; if (!pushed) history.replaceState(null, '', '#catalog/' + id + (kind === 'graph' ? '/graph' : '')); }
  const e = ((catalogData || {}).entries || []).find(x => x.id === id);
  if (!e || (kind === 'graph' && !e.has_graph)) {
    if (!pushed) history.replaceState(null, '', '#catalog');
    view = {kind: 'catalog', id: '', tab: '', task: ''};
    return;
  }
  const want = '#catalog/' + id + (kind === 'graph' ? '/graph' : '');
  if (pushed) { history.pushState(null, '', want); view = {kind: 'catalog', id, tab: kind === 'graph' ? 'graph' : '', task: ''}; }
  if (e.shelf) catalogSelect(e.shelf, false);
  const s = sheet(e.name, 'cat-pop' + (kind === 'graph' ? ' cat-pop-wide' : ' cat-pop-doc'));
  const sh = s.wrap.querySelector('.sheet'); sh.dataset.entry = id;
  sh.dataset.part = kind === 'graph' ? 'entry-graph-sheet' : 'entry-workflow-sheet';
  const title = sh.querySelector('h3'), head = el('div', 'cat-pop-head');
  title.replaceWith(head);
  const close = el('button', 'ghost small', T('Close')); close.type = 'button'; close.dataset.part = 'catalog-pop-close';
  head.append(title, close);
  let handle = null, gone = false;
  if (kind === 'graph') {
    // View graph keeps its credit line (version · licence · run unmodified · repository).
    const credit = el('p', 'cat-pop-credit'); credit.dataset.part = 'entry-credit-line';
    const repo = el('a', null, e.credit.repo); repo.href = e.credit.repo; repo.target = '_blank'; repo.rel = 'noopener noreferrer';
    credit.append(catalogVersion(e.credit) + ' · ' + catalogLicence(e.credit) + ' · ' + T('run unmodified') + ' · ', repo);
    head.after(credit);
    const pick = el('div'), box = el('div', 'cat-pop-graph'); box.dataset.part = 'entry-graph-box';
    s.body.append(pick, box);
    catalogGraphMount(box, id, pick).then(r => { if (r && gone) r.destroy(); else if (r) handle = r; });
  } else catalogWorkflow(s.body, e);
  // Removes the pop-up (its address already left); unless back is false, focus goes back to the
  // card's button.
  const dismiss = back => {
    if (gone) return; gone = true; catalogPop = null;
    if (handle) handle.destroy();
    s.close();
    const b = document.querySelector('[data-part=catalog-card][data-entry="' + id + '"] [data-view=' + kind + ']');
    if (b && back !== false) b.focus();
  };
  // Closes it as a person does: its address goes back to the Catalog's.
  const shut = () => {
    if (gone) return;
    if (pushed && location.hash === want) { history.back(); return; }
    history.replaceState(null, '', '#catalog'); view = {kind: 'catalog', id: '', tab: '', task: ''};
    dismiss();
  };
  close.onclick = shut;
  s.wrap.onclick = ev => { if (ev.target === s.wrap) shut(); };
  // Escape the graph did not take (its details, its full screen) closes the pop-up; sheet()'s own
  // handler on the backdrop is not reached.
  sh.addEventListener('keydown', ev => {
    if (ev.key !== 'Escape' || ev.defaultPrevented) return;
    ev.preventDefault(); ev.stopPropagation(); shut();
  });
  setTimeout(() => { if (!gone) close.focus(); }, 0);
  catalogPop = {id, kind, dismiss};
}

// Draws the graph of entry id in box (GET /api/catalog/<id>/graph) with page/graph.js, filling
// box, fitted, as a preview that is never polled or remembered; a choice of entry point is put in
// pick when it has more than one, and choosing one draws its graph afresh. Returns: a handle
// {destroy()} of whichever graph is drawn, or null when it could not be read (said in box).
async function catalogGraphMount(box, id, pick){
  const read = point => api('/api/catalog/' + encodeURIComponent(id) + '/graph' + (point ? '?entry_point=' + encodeURIComponent(point) : ''));
  let g;
  try { g = await read(''); }
  catch (err) { if (err.message !== 'locked') box.append(el('div', 'problem', T('Could not load its graph: {error}', {error: err.message}))); return null; }
  if (g.error) { box.append(el('div', 'problem', g.error)); return null; }
  box.textContent = '';
  // Fitted (fit): Fit's view once the pop-up has its size, and again whenever that changes.
  const opts = {key: 'catalog-graph-' + id, preview: true, poll: false, fill: true, fit: true};
  const draw = data => window.HaskapGraph.mountGraph(box, data, opts);
  let now = draw(g);
  if ((g.entry_points || []).length > 1) {
    const lab = el('label', 'cat-graph-point'); lab.append(el('span', 'dim', T('What it does')));
    const sel = el('select'); sel.dataset.part = 'catalog-graph-point';
    for (const p of g.entry_points) { const o = el('option', null, p.summary || p.id); o.value = p.id; sel.append(o); }
    sel.value = g.entry_point;
    sel.onchange = async () => {
      const next = await read(sel.value).catch(() => null);
      if (!next || next.error || !document.contains(box)) return;
      // Another entry point's graph is laid out afresh (an update would keep each card that both
      // graphs have where the last one put it, as a live run's graph does).
      now.destroy(); now = draw(next);
    };
    lab.append(sel); pick.append(lab);
  }
  return {destroy: () => now.destroy()};
}

// A row of facts (dt/dd) in list dl; returns its dd.
function catalogFact(dl, name, value){ dl.append(el('dt', null, name)); const dd = el('dd'); dd.append(value); dl.append(dd); return dd; }

// View workflow's pop-up body (into body), the mockup's W2, from entry e's card (GET
// /api/catalog): the project's line (catalogRepoLine), what it does, a thin line, then Pinned
// version (its tag, else its commit's first 7 characters), Licence (its name, " · non-free" when
// it is not free), Made by, Risk (its word, then under it what that means for this entry in dim
// text: the tier's sentence and the manifest's reasons, risk.about,
// harness.ui.entries_routes.risk_about), Optional (what one feature needs: catalogOptional) and
// its accounts. Where it runs is not listed. Then its Setup (page/entry_setup.js), on every
// entry: what only this entry needs, never in global Settings. How
// it runs is its graph's and Haskap's plan's. Its footer says why Install is off on this
// computer when it is, and has a quiet Uninstall when it can be (catalogWorkflowFoot).
function catalogWorkflow(body, e){
  const page = el('div', 'cat-entry'); page.dataset.part = 'catalog-entry'; page.dataset.entry = e.id;
  const c = e.credit || {};
  const desc = el('p', 'cat-desc', e.summary); desc.dataset.part = 'entry-summary';
  const dl = el('dl', 'cat-facts'); dl.dataset.part = 'catalog-credit';
  // Its tag; a commit with no tag is "A pinned commit", the commit itself behind a details.
  if (c.tag) catalogFact(dl, T('Pinned version'), el('span', 'mono', c.tag));
  else {
    const d = el('details'); d.dataset.part = 'catalog-pinned-commit';
    d.append(el('summary', null, T('A pinned commit')), el('span', 'mono', c.commit || c.version || ''));
    catalogFact(dl, T('Pinned version'), d);
  }
  catalogFact(dl, T('Licence'), c.licence_short || catalogLicence(c)).dataset.part = 'catalog-licence';
  if (c.authors) catalogFact(dl, T('Made by'), c.authors);
  // The vendor's program it needs (its requires): whose it is, and its own terms.
  for (const r of e.requires || []) {
    const dd = catalogFact(dl, T('Needs'), T('{name}, by {authors} ({licence})', {name: r.name, authors: r.authors, licence: r.licence_line})); dd.dataset.part = 'catalog-requires';
    dd.append(el('p', 'cat-risk-about', r.allows));
  }
  // Its parts under licences that are not free (Scientific Skills' rowan): each its own licence,
  // and Haskap asks before a plan uses one.
  for (const p of e.nonfree_parts || []) {
    const dd = catalogFact(dl, T('Includes'), T('{name}, by {authors} ({licence})', {name: p.name, authors: p.authors, licence: p.licence_line})); dd.dataset.part = 'catalog-nonfree-part';
    dd.append(el('p', 'cat-risk-about', p.allows));
  }
  // Its skills offered on some platforms only (Scientific Skills' deeptools, Linux (x86-64)):
  // where and how many, their names behind a details (never a run-on list), and whether this
  // computer offers them.
  const total = (e.skills || []).length;
  for (const g of e.platform_skills || []) {
    const dd = catalogFact(dl, T('Skills'), T('Only on {platforms}: {count} of its {total} skills', {platforms: g.platforms.join(', '), count: g.skills.length, total}));
    dd.dataset.part = 'catalog-platform-skills';
    const d = el('details'); d.append(el('summary', null, T('Which ones')), el('span', null, g.skills.join(', ')));
    dd.append(d);
    if (!g.here) { const off = el('p', 'cat-risk-about', T('Not offered on this computer.')); off.dataset.part = 'catalog-platform-skills-off'; dd.append(off); }
  }
  const risk = catalogFact(dl, T('Risk'), ''), word = el('span', null, catalogRisk(e.risk));
  word.dataset.part = 'catalog-risk'; risk.append(word);
  if ((e.risk || {}).about) {
    const about = el('p', 'cat-risk-about', e.risk.about); about.dataset.part = 'catalog-risk-about'; risk.append(about);
  }
  // What one feature needs (its gateway's bots), right after Risk: optional, never a need of
  // the entry, so its accounts are not listed again under Accounts.
  const optional = catalogOptional(e);
  if (optional) catalogFact(dl, catalogOptionalName(e), optional).dataset.part = 'catalog-optional-fact';
  // Its accounts, before it is installed too: the ones it needs, then one line of the optional
  // ones, and those billed outside the spending limit; no row when nothing is left to say.
  const accts = e.accounts || [];
  const feature = new Set((e.feature_needs || []).flatMap(f => f.accounts || []));
  const need = accts.filter(a => a.required), opt = accts.filter(a => !a.required && !feature.has(a.id));
  const billed = accts.filter(a => a.billed).map(a => a.name);
  if (need.length || opt.length || billed.length) {
    const dd = catalogFact(dl, T('Accounts'), ''); dd.dataset.part = 'catalog-accounts';
    if (need.length) dd.append(el('div', null, T('Needs your {names}.', {names: need.map(a => a.name).join(', ')})));
    // (Up to four names, else the first three and how many more.)
    const optNames = opt.map(a => a.name);
    if (opt.length) { const o = el('div', null, optNames.length <= 4 ? T('Optional: {names}', {names: optNames.join(', ')})
      : T('Optional: {names} and {n} more', {names: optNames.slice(0, 3).join(', '), n: optNames.length - 3})); o.dataset.part = 'catalog-accounts-optional'; dd.append(o); }
    if (billed.length) { const b = el('p', 'cat-risk-about', T('{names}: billed to your account, outside your spending limit.', {names: billed.join(', ')})); b.dataset.part = 'catalog-accounts-billed'; dd.append(b); }
  }
  const foot = el('div', 'cat-pop-foot'); foot.dataset.part = 'entry-workflow-foot';
  // What it can't work without: a box of its own after the description, before the thin line.
  page.append(catalogRepoLine(c), desc);
  if (e.run_by) { const rb = el('p', 'cat-runby', e.run_by); rb.dataset.part = 'catalog-run-by'; page.append(rb); }
  page.append(el('div', 'cat-sep'), dl);
  // What a person should know before using it (its manifest's notices), each in a notice box.
  for (const n of e.notices || []) { const p = el('p', 'cat-notice', n); p.dataset.part = 'catalog-notice'; p.setAttribute('role', 'note'); page.append(p); }
  // Its one Setup, on every entry, in the same five groups (page/entry_setup.js): Before it
  // can run (what it can't work without, each with its action), Optional features, Runs on its
  // own, Usage and billing (requests per run among them) and Storage.
  if (typeof drawEntrySetup === 'function') {
    const setupBox = el('div'); setupBox.dataset.part = 'catalog-setup'; page.append(setupBox); drawEntrySetup(setupBox, e);
  }
  body.append(page, foot);
  catalogWorkflowFoot(foot, e);
}

// View workflow's footer (foot) for entry e: for one not installed that this computer can't run,
// why Install is off here in full ("Install is off on this computer. Haskap can't run promptfoo
// on Mac (Apple silicon) yet.": install_block_why; its card has the short reason beside
// Install); a quiet Uninstall when it is installed and can be (entryCanUninstall), which asks
// inline first; once uninstalled it says so, and its card behind is drawn again as not
// installed. Empty otherwise.
function catalogWorkflowFoot(foot, e){
  foot.textContent = '';
  if (!e.installed && e.install_block) {
    const why = el('p', 'cat-install-blocked-why', T('Install is off on this computer.') + ' ' + sentence(e.install_block_why || e.install_block));
    why.dataset.part = 'catalog-install-blocked-why'; foot.append(why);
  }
  if (!entryCanUninstall(e)) return;
  const un = el('button', 'ghost small', T('Uninstall')); un.type = 'button'; un.dataset.part = 'entry-workflow-uninstall';
  un.setAttribute('aria-label', T('Uninstall {name}', {name: e.name}));
  un.onclick = () => entryUninstallAsk(foot, e, () => {
    catalogCardRedraw(e);
    foot.textContent = '';
    const said = el('span', null, T('{name} is uninstalled. Install it again from its card any time.', {name: e.name}));
    said.dataset.part = 'entry-workflow-uninstalled'; said.setAttribute('role', 'status'); said.tabIndex = -1;
    foot.append(said); said.focus();
  }, () => { catalogWorkflowFoot(foot, e); const b = foot.querySelector('button'); if (b) b.focus(); });
  foot.append(un);
}

// The popstate handler's question (index.html): moving between the Catalog page and one of its
// pop-ups (Back or Forward) opens or closes the pop-up over the page already drawn. Returns:
// true when it did so (nothing else to draw); false otherwise, with any open pop-up removed.
function catalogKeep(was, now){
  if (was.kind === 'catalog' && now.kind === 'catalog' && document.querySelector('#thread [data-part=catalog]')) {
    const kind = now.tab === 'graph' ? 'graph' : 'workflow';
    if (now.id) { if (!catalogPop || catalogPop.id !== now.id || catalogPop.kind !== kind) catalogPopOpen(now.id, kind, false); }
    else if (catalogPop) catalogPop.dismiss();
    return true;
  }
  if (catalogPop) catalogPop.dismiss(false);
  return false;
}
