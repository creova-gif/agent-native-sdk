"""Zero-build operator console shell (T11b.5, spec §4 view inventory).

``GET /console`` serves a single self-contained HTML page; all data comes
from the session-authed JSON API (same-origin ``fetch`` carries the
``ans_session`` cookie). No build step, no external assets: the CSP is
``default-src 'none'`` + inline script/style, matching the SDK's
governance-console posture.

Views implemented (spec §4): Login (§4.1 incl. session-expired
interstitial + lockout envelope), Fleet grid (§4.3) with the
empty-fleet connect ceremony (§4.2: topology note, copy-once key mint,
config snippet, listening wait state with 60 s dead-air diagnostic +
test-event affordance, first-event payoff deep-link),
Cluster Detail (§4.5 health header + tabbed panes), Org Keys (§4.7 mint/list for
owner/operator; hidden for auditor), Billing (§4.9/§4.10: license
state + entitlement usage, install/uninstall, monthly usage, webhook
history; owner-only), forced-rotation gate, and logout. Approvals
(§4.4: expiry-ordered TTL countdowns, amber under 120 s,
pending/consumed/expired pills) under Govern; Egress (§4.8 —
buffer-state banner, gap-marker reconciliation, the raw event
stream) under Observe.
"""

from __future__ import annotations

from importlib.resources import files as _pkg_files
from typing import Final

from fastapi import APIRouter, Response

from agent_native_control_plane import __version__

_CSP: Final[str] = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "connect-src 'self'; "
    "img-src 'self' data:; "
    "font-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)

# Brand fonts bundled in the wheel (latin subsets); same-origin serving
# keeps the strict CSP: no external font hosts are ever contacted.
_FONT_FILES: Final[frozenset[str]] = frozenset({
    "jetbrains-mono-latin.woff2",
    "ibm-plex-sans-latin.woff2",
    "ibm-plex-sans-condensed-400-latin.woff2",
    "ibm-plex-sans-condensed-500-latin.woff2",
    "ibm-plex-sans-condensed-600-latin.woff2",
    "ibm-plex-sans-condensed-700-latin.woff2",
})

_PAGE: Final[str] = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AgentNative Control Plane</title>
<style>
/* AgentNative design system (Paper file tokens): dark console register.
   Neutral dark ramp (#0D0F12/#16191E) blended with the console's
   green-tint card surfaces (#131B16/#1C2620) per the brand kit; amber
   #F0A93B is the action accent, preview-blue #6E9BFF marks dry-runs.
   Brand fonts ship in the wheel and are served same-origin (the CSP
   forbids external hosts); local() wins when the family is installed. */
@font-face { font-family:"IBM Plex Sans"; font-weight:100 700; font-display:swap;
  src:local("IBM Plex Sans"),url("/console/fonts/ibm-plex-sans-latin.woff2") format("woff2"); }
@font-face { font-family:"JetBrains Mono"; font-weight:100 800; font-display:swap;
  src:local("JetBrains Mono"),url("/console/fonts/jetbrains-mono-latin.woff2") format("woff2"); }
@font-face { font-family:"IBM Plex Sans Condensed"; font-weight:400; font-display:swap;
  src:local("IBM Plex Sans Condensed"),url("/console/fonts/ibm-plex-sans-condensed-400-latin.woff2") format("woff2"); }
@font-face { font-family:"IBM Plex Sans Condensed"; font-weight:500; font-display:swap;
  src:local("IBM Plex Sans Condensed Medium"),url("/console/fonts/ibm-plex-sans-condensed-500-latin.woff2") format("woff2"); }
@font-face { font-family:"IBM Plex Sans Condensed"; font-weight:600; font-display:swap;
  src:local("IBM Plex Sans Condensed SemiBold"),url("/console/fonts/ibm-plex-sans-condensed-600-latin.woff2") format("woff2"); }
@font-face { font-family:"IBM Plex Sans Condensed"; font-weight:700; font-display:swap;
  src:local("IBM Plex Sans Condensed Bold"),url("/console/fonts/ibm-plex-sans-condensed-700-latin.woff2") format("woff2"); }
:root {
  --bg:#0D0F12; --surface:#131B16; --surface2:#1C2620; --border:#2A2F37;
  --line:#1C2620;
  --ink:#E8EAED; --ink2:#9AA3AD; --muted:#9AA3AD; --faint:#7C8B83;
  --acc:#F0A93B; --acc-ink:#F0A93B; --acc-deep:#B96F05;
  --ok:#4FBF82; --err:#E0655C; --err-deep:#A93226; --warn:#F0A93B; --info:#6E9BFF; --prev:#6E9BFF;
  --r-sm:6px; --r-md:10px; --r-lg:16px;
  color-scheme: dark;
}
* { box-sizing: border-box; }
html, body { height:100%; }
body { margin:0; background:var(--bg); color:var(--ink);
  font:400 14px/1.55 "IBM Plex Sans","IBM Plex",system-ui,-apple-system,"Segoe UI",sans-serif; }
#app { display:grid; grid-template-columns:224px minmax(0,1fr); min-height:100vh; }
.mono, code, pre { font-family:"JetBrains Mono","IBM Plex Mono",ui-monospace,SFMono-Regular,Menlo,monospace; }
h1, h2, .display, .side nav button { font-family:"IBM Plex Sans Condensed","IBM Plex Sans",system-ui,sans-serif; }
/* ---------- sidebar ---------- */
.side { display:flex; flex-direction:column; border-right:1px solid var(--border);
  padding:14px 12px; position:sticky; top:0; height:100vh; }
.brand { display:flex; gap:10px; align-items:center; padding:6px 8px 20px; }
.mark { width:18px; height:18px; border-radius:5px; background:#E8930C; flex:none;
  position:relative; }
.mark::after { content:""; position:absolute; inset:5px; border-radius:2px;
  background:var(--bg); }
.brand b { font-family:"IBM Plex Sans Condensed","IBM Plex Sans",sans-serif;
  font-size:17px; font-weight:600; letter-spacing:.02em; line-height:1.2; }
.brand small { display:block; color:var(--muted); font-size:11px; font-weight:400;
  font-family:"JetBrains Mono","IBM Plex Mono",ui-monospace,monospace; }
.sec { font-size:11px; letter-spacing:.09em; color:var(--faint); margin:16px 8px 6px;
  font-weight:500; text-transform:uppercase;
  font-family:"JetBrains Mono",ui-monospace,monospace; }
.side nav { display:flex; flex-direction:column; gap:2px; margin-bottom:4px; }
.side nav button { text-align:left; background:none; border:none; color:var(--ink2);
  font:inherit; font-family:"IBM Plex Sans Condensed","IBM Plex Sans",sans-serif;
  font-size:15px; font-weight:500; letter-spacing:.02em;
  padding:6px 10px; border-radius:8px; cursor:pointer; }
.side nav button:hover { background:var(--surface); color:var(--ink); }
.side nav button[aria-current] { background:var(--surface2); color:var(--ink); }
.foot { margin-top:auto; padding:12px 8px 2px; border-top:1px solid var(--border);
  color:var(--faint); font-size:11px; line-height:1.7;
  font-family:"JetBrains Mono","IBM Plex Mono",ui-monospace,monospace; }
/* ---------- topbar ---------- */
.wrap { display:flex; flex-direction:column; min-width:0; }
.top { display:flex; align-items:center; gap:12px; height:54px; padding:0 24px;
  border-bottom:1px solid var(--border); flex:none; }
.crumbs { color:var(--muted); font-size:13px;
  font-family:"JetBrains Mono","IBM Plex Mono",ui-monospace,monospace; }
.crumbs b { color:var(--ink2); font-weight:500; }
.sp { flex:1; }
.chip { display:inline-flex; align-items:center; gap:7px; border:1px solid var(--border);
  border-radius:999px; padding:4px 12px; font-size:12px; color:var(--ink2);
  font-family:"JetBrains Mono","IBM Plex Mono",ui-monospace,monospace; }
.dot { width:7px; height:7px; border-radius:50%; background:var(--muted);
  display:inline-block; flex:none; }
.dot.ok { background:var(--ok); } .dot.err { background:var(--err); }
.dot.warn { background:var(--warn); } .dot.prev { background:var(--prev); }
.dot.info { background:var(--info); }
.avatar { width:30px; height:30px; border-radius:50%; background:var(--surface2);
  border:1px solid var(--border); display:grid; place-items:center; font-size:11px;
  color:var(--ink2); font-weight:600; }
/* ---------- main ---------- */
main { padding:28px 32px 72px; max-width:1120px; width:100%; }
h1 { font-size:30px; font-weight:600; letter-spacing:.01em; margin:0 0 22px; }
h2 { font-size:17px; font-weight:600; letter-spacing:.02em; margin:26px 0 12px; }
table { width:100%; border-collapse:collapse; font-size:13px; }
th { text-align:left; color:var(--faint); font-weight:500; font-size:11px;
  letter-spacing:.04em; padding:10px 16px 10px 0;
  border-bottom:1px solid var(--line); }
td { padding:12px 16px 12px 0; border-bottom:1px solid var(--line);
  vertical-align:top; color:var(--ink2); word-break:break-word; }
td.mono { color:var(--acc-ink); }
.mut { color:var(--muted); } .err { color:var(--err); } .ok { color:var(--ok); }
.card { background:var(--surface); border:1px solid var(--border);
  border-radius:var(--r-md); padding:16px 18px; margin-bottom:12px; cursor:pointer; }
.card:hover { border-color:#3A4A40; }
.card h2 { margin-top:0; }
.grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(300px,1fr)); gap:12px; }
.notice { border-left:2px solid var(--acc); padding:10px 14px; margin:14px 0;
  background:rgba(240,169,59,.06); }
.warn { border-left-color:var(--warn); background:rgba(240,169,59,.07); }
.secret-box { border:1px dashed var(--warn); border-radius:var(--r-sm);
  padding:12px 14px; margin:10px 0; background:rgba(240,169,59,.05);
  word-break:break-all; }
input, select { background:var(--surface); border:1px solid var(--border);
  color:var(--ink); border-radius:var(--r-sm); padding:8px 10px; font:inherit;
  font-size:13px; width:100%; margin:4px 0 12px; min-height:44px; }
input[type=checkbox], input[type=radio] { width:auto; min-height:0; margin:0 8px 0 0; }
input:focus, select:focus { outline:1px solid var(--acc); border-color:var(--acc); }
label { display:block; font-size:12px; color:var(--muted); }
fieldset { border:1px solid var(--border); border-radius:var(--r-sm); margin:0 0 12px;
  padding:10px 12px 4px; }
legend { font-size:12px; color:var(--muted); padding:0 6px; }
button { font:inherit; font-size:13px; cursor:pointer; border-radius:var(--r-sm);
  border:1px solid var(--border); background:var(--surface); color:var(--ink2);
  padding:7px 14px; min-height:44px; }
button:hover { color:var(--ink); border-color:#3A4A40; }
button.act { background:var(--acc-deep); border-color:transparent; color:#fff;
  font-weight:500; }
button.act:hover { background:#E8930C; color:#12151A; }
button.danger { background:var(--err-deep); border-color:transparent; color:#fff;
  font-weight:500; }
button.danger:hover { background:var(--err); color:#1A0A08; }
button:disabled { opacity:.45; cursor:default; }
/* §5.11: visible keyboard focus on every interactive element (2.4.7). */
button:focus-visible, a:focus-visible, [tabindex]:focus-visible {
  outline:2px solid var(--acc); outline-offset:2px; }
td a { display:inline-flex; align-items:center; min-height:44px; }
.side nav button, .kpal li { min-height:44px; }
.pill { display:inline-flex; align-items:center; gap:7px; font-size:12.5px; }
.badge { font-size:11px; border:1px solid var(--border); border-radius:999px;
  padding:2px 10px; color:var(--muted);
  font-family:"JetBrains Mono","IBM Plex Mono",ui-monospace,monospace; }
/* §5.9 transaction detail (a149): actions table + LIFO rollback rail. */
.txdetail { display:grid; grid-template-columns:minmax(0,1.5fr) minmax(260px,1fr);
  gap:16px; margin-top:14px; }
.rail { background:var(--surface2); border:1px solid var(--border);
  border-radius:var(--r-md); padding:14px 16px; display:flex;
  flex-direction:column; gap:10px; }
.lifo-step { display:flex; gap:10px; align-items:flex-start;
  background:var(--surface); border:1px solid var(--line);
  border-radius:var(--r-sm); padding:9px 12px; }
.lifo-num { flex:none; background:var(--err-deep); color:#fff;
  border-radius:var(--r-sm); padding:1px 7px; font-weight:600;
  font-family:"JetBrains Mono","IBM Plex Mono",ui-monospace,monospace;
  font-size:11px; }
.irrev-box { border:1px solid var(--warn); border-radius:var(--r-sm);
  padding:9px 12px; font-size:12px; color:var(--warn); line-height:1.6; }
.rail .actions { display:flex; gap:8px; margin-top:auto; }
@media (max-width:900px) { .txdetail { grid-template-columns:1fr; } }
.kbd-sel { outline:2px solid var(--acc); outline-offset:-2px; }
.kpal { position:fixed; inset:0; background:rgba(4,8,6,.6); z-index:60;
  display:flex; align-items:flex-start; justify-content:center; padding-top:14vh; }
.kpal>div { background:var(--surface); border:1px solid var(--border);
  border-radius:var(--r-md); width:min(560px,92vw); padding:14px;
  max-height:70vh; overflow:auto; }
.kpal li { list-style:none; padding:7px 10px; border-radius:var(--r-sm);
  cursor:pointer; }
.kpal li.on, .kpal li:hover { background:var(--surface2); }
.diff { display:grid; grid-template-columns:1fr 1fr; gap:.6rem; }
.diff pre { max-height:38vh; overflow:auto; font-size:.74rem; margin:0; }
pre { background:var(--surface); border:1px solid var(--border);
  border-radius:var(--r-sm); padding:12px; overflow:auto; font-size:12px; }
.centered { grid-column: 1 / -1; align-self: start; max-width:400px;
  width:100%; margin:9vh auto 0; }
.centered .brand { padding:0 0 22px; }
[hidden] { display:none !important; }
.sr-only { position:absolute; width:1px; height:1px; overflow:hidden;
  clip:rect(0 0 0 0); }
/* §5.11/D35: responsive: desktop-primary views degrade gracefully under
   768px (sidebar collapses to a horizontal strip, cards stack, tables
   become labelled card lists); Approvals/Billing/Settings get the same
   treatment: they are all single-column card + table layouts. */
@media (max-width: 767px) {
  #app { grid-template-columns:1fr; }
  .side { position:static; height:auto; border-right:0;
    border-bottom:1px solid var(--border); padding:8px 12px;
    flex-direction:row; align-items:center; gap:8px; overflow-x:auto; }
  .brand { padding:4px 8px 4px 0; flex:none; }
  .sec { margin:0 2px; flex:none; }
  .side nav { flex-direction:row; gap:4px; margin:0; }
  .side nav button { white-space:nowrap; }
  .foot { display:none; }
  .top { height:auto; min-height:54px; flex-wrap:wrap; padding:8px 14px;
    row-gap:8px; }
  main { padding:18px 14px 56px; }
  .diff { grid-template-columns:1fr; }
  .kpal { padding-top:8vh; }
  /* tables → card lists: each row becomes a bordered card; td::before
     renders the column header injected by the data-label observer. */
  table, thead, tbody, tr, td { display:block; }
  thead { position:absolute; width:1px; height:1px; overflow:hidden;
    clip:rect(0 0 0 0); }
  tbody tr { border:1px solid var(--border); border-radius:var(--r-sm);
    padding:4px 12px; margin-bottom:10px; }
  td { border:0; padding:8px 0; display:flex; justify-content:space-between;
    align-items:baseline; gap:14px; }
  td::before { content:attr(data-label); color:var(--faint); font-size:11px;
    letter-spacing:.04em; flex:none; padding-top:2px; }
  td[data-label=""]::before { content:none; }
}
</style>
</head>
<body>
<h1 class="sr-only">AgentNative Control Plane</h1>
<div id="app">Loading&hellip;</div>
<script>
"use strict";
const PLANE_VERSION = "__PLANE_VERSION__";
const app = document.getElementById("app");
let me = null, nav = "fleet";

/* §5.11: every td gets its column header as data-label so the ≤768px
   card-list collapse keeps field names. Runs on #app (stable root —
   shell() rebuilds <main> each render) on every mutation. */
new MutationObserver(() => {
  app.querySelectorAll("table").forEach(t => {
    const heads = Array.from(t.querySelectorAll("thead th"),
      h => h.textContent.trim());
    t.querySelectorAll("tbody tr").forEach(tr =>
      Array.from(tr.children).forEach((td, i) => {
        if (!td.hasAttribute("data-label")) {
          td.setAttribute("data-label", heads[i] || "");
        }
      }));
  });
}).observe(app, { childList: true, subtree: true });

/* ---------- API ---------- */
async function api(path, opts) {
  const r = await fetch(path, Object.assign({ credentials: "same-origin",
    headers: { "content-type": "application/json" } }, opts || {}));
  let body = null;
  try { body = await r.json(); } catch (_) { /* no body */ }
  return { status: r.status, body: body };
}
function errText(res) {
  const b = res.body || {};
  let t = (b.error_code || res.status) + ": " + (b.message || "request failed");
  if (b.retry_after_seconds) t += " (retry in " + b.retry_after_seconds + "s)";
  return t;
}
function esc(s) { const d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
function el(html) { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstChild; }

/* ---------- Chrome ---------- */
function initials(email) {
  const base = (email || "?").split("@")[0];
  return base.slice(0, 2).toUpperCase();
}
function statusPill(s) {
  const cls = /confirm|commit|^active$|healthy|consum/i.test(s) ? "ok"
    : /roll|abort|error|fail|disable|revoked|denied|expir/i.test(s) ? "err"
    : /paus|pend|preview|quarantin|suspend/i.test(s) ? "warn"
    : "";
  return `<span class="pill"><span class="dot ${cls}" aria-hidden="true"></span>${esc(s)}</span>`;
}
function ago(iso) {
  if (!iso) return "never";
  const secs = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (secs < 60) return Math.floor(secs) + "s ago";
  if (secs < 3600) return Math.floor(secs / 60) + "m ago";
  if (secs < 86400) return Math.floor(secs / 3600) + "h ago";
  return Math.floor(secs / 86400) + "d ago";
}
/* §5.2: reversibility coverage renders by class, never as a flat %.
   "unknown" counts committed records emitted before the payload field. */
function covText(c) {
  const cov = c.reversibility_coverage || {};
  const rev = cov.reversible || 0, comp = cov.compensatable || 0,
    irrev = cov.irreversible || 0;
  const unk = Math.max(0, (c.committed_records || 0) - rev - comp - irrev);
  return `rev ${rev} · comp ${comp} · irrev ${irrev}` + (unk ? ` · unknown ${unk}` : "");
}
function revPill(v) {
  if (!v) return '<span class="mut">&ndash;</span>';
  const cls = v === "reversible" ? "ok" : v === "compensatable" ? "warn" : "err";
  return `<span class="pill"><span class="dot ${cls}"></span>${esc(v)}</span>`;
}
/* §5.1/D30: mutation affordances do a fresh-read at click time; when the
   cluster is stale the first click demands a confirm round-trip instead of
   silently mutating on data that may have moved. */
const _staleConfirms = {};
async function staleGate(clusterId, out) {
  const r = await api("/v1/clusters");
  const c = r.status === 200
    ? (r.body.clusters || []).find(x => x.cluster_id === clusterId) : null;
  if (!c || !c.stale) return true;
  if ((Date.now() - (_staleConfirms[clusterId] || 0)) < 30000) {
    delete _staleConfirms[clusterId]; return true;
  }
  _staleConfirms[clusterId] = Date.now();
  out.innerHTML = `<p class="err">Stale data: last ingest ${
    c.ingest_lag_seconds != null ? Math.round(c.ingest_lag_seconds) + "s ago" : "never seen"
  } exceeds the freshness budget (&sect;5.1). Mutating on a stale view requires a
  fresh-read confirm: click Invoke again within 30s to proceed anyway.</p>`;
  return false;
}
const NAV_ITEMS = [
  { sec: "Govern", items: [
    ["fleet", "Fleet"], ["connect", "Connect"],
    ["approvals", "Approvals"], ["keys", "Org keys"],
    ["pull", "Pull topology"],
    ["actuate", "Actuate"], ["billing", "Billing"], ["team", "Team"]] },
  { sec: "Observe", items: [["audit", "Audit"], ["quarantine", "Quarantine"],
    ["egress", "Egress"], ["alerts", "Alerts"]] },
  { sec: "System", items: [["settings", "Settings"]] },
];
function visibleNav() {
  const isAud = me && me.role === "auditor";
  const isOwner = me && me.role === "owner";
  return NAV_ITEMS.map(s => ({ sec: s.sec, items: s.items.filter(([v]) =>
    !(isAud && (v === "keys" || v === "pull" || v === "actuate" || v === "billing" || v === "connect"))
      && !(!isOwner && (v === "team" || v === "billing"))) }));
}
function shell(inner) {
  app.innerHTML = "";
  const side = el(`<div class="side">
    <div class="brand"><span class="mark" aria-hidden="true"></span>
      <b>agent-native-sdk<small>control plane</small></b></div></div>`);
  for (const s of visibleNav()) {
    side.appendChild(el(`<p class="sec">${s.sec}</p>`));
    const n = el(`<nav aria-label="${s.sec}"></nav>`);
    for (const [v, label] of s.items) {
      const b = el(`<button data-v="${v}">${label}</button>`);
      if (v === nav) b.setAttribute("aria-current", "page");
      b.addEventListener("click", () => { nav = v; render(); });
      n.appendChild(b);
    }
    side.appendChild(n);
  }
  side.appendChild(el(`<div class="foot">${esc(PLANE_VERSION)} · WCAG 2.1 AA</div>`));
  const wrap = el(`<div class="wrap"><header class="top">
    <span class="crumbs"><b>/console</b> · ${esc(nav)}</span>
    <span class="sp"></span>
    <span class="chip" id="health-chip"><span class="dot" aria-hidden="true"></span>connecting</span>
    <span class="chip">${esc(me.email)} · ${esc(me.role)}</span>
    <span class="avatar" aria-hidden="true">${esc(initials(me.email))}</span>
    <button id="lo" title="Log out">Log out</button></header>
    <main id="view"></main></div>`);
  wrap.querySelector("#lo").addEventListener("click", async () => {
    await api("/v1/auth/logout", { method: "POST" }); location.reload();
  });
  app.appendChild(side);
  app.appendChild(wrap);
  const main = wrap.querySelector("#view");
  main.appendChild(inner);
  api("/v1/health").then(r => {
    const c = wrap.querySelector("#health-chip");
    if (!c) return;
    const ok = r.status === 200 && (r.body || {}).status !== "degraded";
    c.innerHTML = `<span class="dot ${ok ? "ok" : "warn"}" aria-hidden="true"></span>${ok ? "healthy" : "degraded"}`;
    // §7.8: in-app banner on degraded ingest/health.
    if (!ok && !wrap.querySelector("#degraded-banner")) {
      main.prepend(el(`<section class="notice warn" role="alert" id="degraded-banner">
        <p><strong>Plane degraded</strong>: ingestion or storage is not
        healthy. Records shown may be stale; mutating actions are
        unaffected but data freshness is not guaranteed.</p></section>`));
    }
  }).catch(() => {});
  return main;
}

/* ---------- Login / rotate ---------- */
function brandHead() {
  return `<div class="brand"><span class="mark" aria-hidden="true"></span>
    <b>agent-native-sdk<small>control plane</small></b></div>`;
}
function loginView(kind) {
  app.innerHTML = "";
  const v = el(`<main class="card centered" style="cursor:default">
    ${brandHead()}
    <h1 style="font-size:20px">Sign in</h1>
    <p id="li-note" class="mut"></p>
    <form id="lf">
      <label>Email <input name="email" type="email" required autocomplete="username"></label>
      <label>Secret <input name="secret" type="password" required autocomplete="current-password"></label>
      <button class="act" type="submit">Sign in</button>
    </form>
    <p id="li-err" class="err" role="alert"></p></main>`);
  const note = v.querySelector("#li-note");
  if (kind === "expired") note.textContent = "Your session expired: sign in again to continue.";
  else if (kind === "required") note.textContent = "Sign in with your operator credential.";
  v.querySelector("#lf").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const r = await api("/v1/auth/login", { method: "POST",
      body: JSON.stringify({ email: fd.get("email"), secret: fd.get("secret") }) });
    if (r.status === 200) { location.reload(); return; }
    v.querySelector("#li-err").textContent = errText(r);
  });
  app.appendChild(v);
}

function rotateView() {
  app.innerHTML = "";
  const v = el(`<main class="card centered" style="cursor:default">
    ${brandHead()}
    <h1 style="font-size:20px">Rotate credential</h1>
    <p class="warn notice">This credential must be rotated before continuing. An admin-held secret does not authorize work.</p>
    <form id="rf">
      <label>Current secret <input name="secret" type="password" required autocomplete="current-password"></label>
      <button class="act" type="submit">Rotate</button></form>
    <p id="rt-out"></p><p id="rt-err" class="err" role="alert"></p></main>`);
  v.querySelector("#rf").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const r = await api("/v1/auth/rotate", { method: "POST",
      body: JSON.stringify({ secret: fd.get("secret") }) });
    if (r.status === 200) {
      v.querySelector("#rt-out").innerHTML =
        `<div class="secret-box"><p><strong>New secret: copy once, it cannot be retrieved again.</strong></p>
         <p class="mono">${esc(r.body.secret)}</p></div>
         <button class="act" id="rt-go">Continue</button>`;
      v.querySelector("#rt-go").addEventListener("click", () => location.reload());
      return;
    }
    v.querySelector("#rt-err").textContent = errText(r);
  });
  app.appendChild(v);
}

/* ---------- Fleet ---------- */
async function fleetView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const [cl, og] = await Promise.all([api("/v1/clusters"), api("/v1/orgs")]);
  if (cl.status === 401 || og.status === 401) return gate(cl.status === 401 ? cl : og);
  if (cl.status !== 200 || og.status !== 200) {
    main.innerHTML = `<p class="err" role="alert">${esc(errText(cl.status !== 200 ? cl : og))}</p>`;
    return;
  }
  const clusters = cl.body.clusters, orgs = og.body.orgs;
  const wrap = el("<div><h1>Fleet</h1></div>");
  if (!clusters.length) {
    if (me.role !== "auditor") return connectView();
    wrap.appendChild(el(`<section class="notice" aria-label="Empty fleet">
      <h2>No clusters yet</h2>
      <p class='mut'>Auditors cannot mint keys: ask an owner/operator to run
      the connect ceremony.</p></section>`));
  } else {
    const g = el(`<div class="grid" role="list"></div>`);
    const defaults = clusters.filter(c => c.cluster_id === "default");
    if (defaults.length > 1) {
      wrap.appendChild(el(`<section class="notice" role="alert">
        <h2>${statusPill("warn")} Ungrouped clusters</h2>
        <p class="mut">${defaults.length} clusters report
        <span class="mono">cluster_id="default"</span>. Rename each at its
        SDK config: they are never silently merged (§5.4).</p></section>`));
    }
    for (const c of clusters) {
      g.appendChild(el(`<div class="card" role="listitem" tabindex="0"
        data-cl="${esc(c.cluster_id)}">
        <h2 class="mono" style="font-size:1rem">${esc(c.cluster_id)}</h2>
        <p class="mut">${esc(c.cluster_instance_id)}</p>
        <p>${c.committed_records} records · ${c.events_total} events
        ${c.pending_quarantined ? ` · ${statusPill(c.pending_quarantined + " quarantined")}` : ""}
        ${c.stale ? ` · ${statusPill("stale")}` : ""}</p>
        <p class="mut">${esc(covText(c))}</p>
        <p class="mut">${esc(c.last_event_at || "no events yet")}</p></div>`));
    }
    g.addEventListener("click", (e) => {
      const card = e.target.closest("[data-cl]"); if (card) drill(card.dataset.cl);
    });
    g.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { const card = e.target.closest("[data-cl]"); if (card) drill(card.dataset.cl); }
    });
    wrap.appendChild(el("<h2>Clusters</h2>")); wrap.appendChild(g);
    wrap.appendChild(el(`<div><h2>Orgs</h2><table><thead><tr><th>org_id</th><th>records</th>
      <th>events</th><th>clusters</th></tr></thead><tbody>${
      orgs.map(o => `<tr><td class="mono">${esc(o.org_id)}</td><td>${o.committed_records}</td>
        <td>${o.events_total}</td><td class="mono">${esc(o.clusters.join(", "))}</td></tr>`).join("")
      }</tbody></table></div>`));
  }
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Connect ceremony (§4.2, D31) ---------- */
function connectView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const wrap = el("<div><h1>Connect a cluster</h1></div>");
  wrap.appendChild(el(`<p class="mut">The identity contract is asymmetric:
    <code>cluster_id</code> lives at the SDK (the wire identity); the plane
    name is a display label. Push is the default: the SDK flushes its egress
    outbox here; pull means this plane polls a reachable instance instead
    (run that under Pull topology).</p>`));

  // 2 · org-key mint (copy-once)
  const mint = el(`<section class="card" style="cursor:default">
    <h2>1 · Mint an ingestion key</h2>
    <form id="cc-mint"><label>Org id
      <input name="org_id" required pattern="[A-Za-z0-9_.\-]{1,128}" value="org-a"></label>
    <button class="act" type="submit">Mint key</button></form>
    <div id="cc-out"></div></section>`);
  wrap.appendChild(mint);
  const steps = el("<div></div>");
  wrap.appendChild(steps);
  mint.querySelector("#cc-mint").addEventListener("submit", async (e) => {
    e.preventDefault();
    const org = new FormData(e.target).get("org_id");
    const r = await api("/v1/keys", { method: "POST",
      body: JSON.stringify({ org_id: org }) });
    const out = mint.querySelector("#cc-out");
    if (r.status !== 200) { out.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return; }
    const secret = r.body.secret;
    out.innerHTML = `<div class="secret-box"><p><strong>Copy-once: this key
      cannot be retrieved again.</strong> It binds to
      <span class="mono">X-Org-Id: ${esc(org)}</span>; a key minted for
      <span class="mono">"default"</span> reports under the ungrouped org.</p>
      <p class="mono">${esc(secret)}</p></div>`;
    mint.querySelector("button").disabled = true;
    ceremonyAfterMint(steps, org, secret);
  });
  main.innerHTML = ""; main.appendChild(wrap);
}

function ceremonyAfterMint(steps, org, secret) {
  // 3 · config snippet: identity at the SDK (D25)
  steps.innerHTML = "";
  steps.appendChild(el(`<section class="card" style="cursor:default">
    <h2>2 · Configure the SDK</h2>
    <pre class="mono" style="white-space:pre-wrap">AgentNativeSDK(
    app_name="your-app",
    egress_db_path="./sdk_egress_queue.db",
    cluster_id="prod-1",          # wire identity: pick a stable id
)
# env
AGENT_SDK_EGRESS_URL=${esc(location.origin)}
AGENT_SDK_EGRESS_KEY=${esc(secret.slice(0, 12))}…  # the key above</pre>
    <p class="mut">Poll the plane when ready: or leave this open and the
    listener below catches the first batch.</p></section>`));

  // 4 · listening wait state: elapsed timer + dead-air diagnostic
  const wait = el(`<section class="card" style="cursor:default">
    <h2>3 · Listening for the first event</h2>
    <p id="cc-timer"><span class="dot warn"></span> waiting: 0s elapsed</p>
    <div id="cc-dead"></div>
    <p><button class="act" id="cc-skip">Skip to fleet</button></p></section>`);
  steps.appendChild(wait);
  const t0 = Date.now();
  const timer = wait.querySelector("#cc-timer");
  const dead = wait.querySelector("#cc-dead");
  let timerId = setInterval(async () => {
    const secs = Math.floor((Date.now() - t0) / 1000);
    timer.innerHTML = `<span class="dot warn"></span> waiting: ${secs}s elapsed`;
    if (secs >= 60 && !dead.innerHTML) {
      dead.innerHTML = `<p class="mut">No events yet: check:</p>
        <ul class="mut"><li><code>egress_db_path</code> set on the SDK?</li>
        <li><code>AGENT_SDK_EGRESS_URL</code> points at this plane?</li>
        <li>the key scoped <code>ingest-write</code> for <code>${esc(org)}</code>?</li>
        <li>the SDK process is running and committed a keyed mutation?</li></ul>
        <p><button class="act" id="cc-test">Send test event</button>
        <span class="mut" id="cc-test-out"></span></p>`;
      dead.querySelector("#cc-test").addEventListener("click", async () => {
        const tr = await fetch("/v1/ingest/events", { method: "POST",
          headers: { "content-type": "application/json",
            "authorization": `Bearer ${secret}` },
          body: JSON.stringify({
            schema_version: "agent-sdk-egress/1",
            cluster_instance_id: "connect-ceremony",
            batch_id: "connect-test-" + Date.now(),
            events: [{
              event_uuid: crypto.randomUUID(),
              schema_version: "agent-sdk-egress/1",
              kind: "record.committed",
              state: "COMMIT_CONFIRMED",
              org_id: org,
              cluster_instance_id: "connect-ceremony",
              cluster_id: "connect-test",
              occurred_at: new Date().toISOString(),
              idempotency_key: "connect-test",
              record_seq: 1,
              payload: { action_name: "connect_test",
                note: "sent by the connect ceremony" },
            }]}) });
        dead.querySelector("#cc-test-out").textContent =
          tr.ok ? " sent." : ` ${tr.status} ${await tr.text()}`;
      });
    }
    const cr = await api(`/v1/clusters?org_id=${encodeURIComponent(org)}`);
    if (cr.status === 200 && (cr.body.clusters || []).length) {
      clearInterval(timerId);
      payoff(steps, cr.body.clusters[0], org);
    }
  }, 4000);
  wait.querySelector("#cc-skip").addEventListener("click", () => {
    clearInterval(timerId); nav = "fleet"; render();
  });
}

function payoff(steps, cluster, org) {
  // 5–6 · first-event confirmation + cluster identity echo
  steps.appendChild(el(`<section class="card" style="cursor:default" aria-live="polite">
    <h2>${statusPill("connected")} First batch received</h2>
    <p><b class="mono">${esc(cluster.cluster_id)}</b> reported
      ${cluster.events_total} event(s): the wire identity is
      <code>cluster_id</code>; set a display name at the SDK, not here.</p>
    <p><button class="act" id="cc-drill">View first records</button></p>
    </section>`));
  steps.querySelector("#cc-drill").addEventListener("click", () =>
    drill(cluster.cluster_id));
}

function mintPanel(orgId) {
  const p = el(`<section class="card" style="cursor:default" aria-label="Mint org key">
    <h2>Mint ingestion key</h2>
    <form id="mk"><label>Org id <input name="org_id" required pattern="[A-Za-z0-9_.\\-]{1,128}"
      value="${esc(orgId)}"></label>
    <button class="act" type="submit">Mint key</button></form>
    <div id="mk-out"></div></section>`);
  p.querySelector("#mk").addEventListener("submit", async (e) => {
    e.preventDefault();
    const r = await api("/v1/keys", { method: "POST",
      body: JSON.stringify({ org_id: new FormData(e.target).get("org_id") }) });
    const out = p.querySelector("#mk-out");
    if (r.status !== 200) { out.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return; }
    out.innerHTML = `<div class="secret-box"><p><strong>Copy-once: this key
      cannot be retrieved again.</strong> Scope it to
      <span class="mono">X-Org-Id: ${esc(r.body.org_id || "")}</span>.</p>
      <p class="mono">${esc(r.body.secret)}</p></div>`;
  });
  return p;
}

/* ---------- Records drill ---------- */
/* ---------- Cluster detail (§4.5): Records pane pages per §4.6 ---------- */
let curCluster = null, curPull = null;
async function drill(clusterId) {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const [cl, og, pc, gr] = await Promise.all([
    api("/v1/clusters"), api("/v1/orgs"), api("/v1/pull/clusters"),
    api(`/v1/actuate/clusters/${encodeURIComponent(clusterId)}/grants`)]);
  for (const r of [cl, og]) {
    if (r.status === 401) return gate(r);
    if (r.status !== 200) { main.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return; }
  }
  const row = (cl.body.clusters || []).find(c => c.cluster_id === clusterId);
  const mine = og.body.orgs.filter(o => o.clusters.includes(clusterId));
  const pull = pc.status === 200
    ? (pc.body.pull_clusters || []).find(c => c.cluster_id === clusterId) : null;
  curCluster = clusterId; curPull = pull;
  // §7.4: effective actuate scope shown in the health pane: the
  // customer always sees exactly what the plane can invoke here.
  const grants = gr.status === 200 ? (gr.body.grants || []) : [];
  const activeActions = [...new Set(
    grants.filter(g => g.status === "active")
      .flatMap(g => g.allowed_actions || []))].sort();
  const scopeLine = pull === null
    ? "actuate: not pull-registered: no control surface"
    : gr.status === 403
      ? "actuate scope: owner-scope: sign in as owner to view"
      : activeActions.length
        ? "actuate scope: " + activeActions.join(" · ")
        : "actuate: OFF: no active grants (default posture, §7.4)";
  if (!row && !mine.length) {
    main.innerHTML = `<p class="mut">Cluster <span class="mono">${esc(clusterId)}</span> has no data yet.</p>`;
    return;
  }

  // health header: topology badge, last-ingest age, buffer state, alerts (§4.5 first)
  const degraded = pull && pull.status !== "active";
  const head = el(`<section class="card" style="cursor:default">
    <h1 style="margin:0"><span class="mono">${esc(clusterId)}</span>
      ${statusPill(degraded ? "degraded" : pull ? "pull active" : "push")}</h1>
    <p class="mut" style="margin:.4rem 0 0">
      last event ${row ? ago(row.last_event_at) : "never"} ·
      ${row ? row.events_total : 0} events ·
      ${row ? row.committed_records : 0} records ·
      ${row ? row.pending_quarantined : 0} quarantined ·
      ${row ? row.gap_markers : 0} gap markers
      ${row ? " · " + esc(covText(row)) : ""}</p>
    ${row && row.stale ? `<div class="notice" role="alert"><p><strong>Stale data</strong>:
      ingest lag exceeds the freshness budget (&sect;5.1/D30). Mutation
      affordances on this cluster will require a fresh-read confirm.</p></div>` : ""}
    ${pull ? `<p class="${degraded ? "err" : "mut"}" style="margin:.4rem 0 0">
      pull: ${esc(pull.status)} · since_seq ${pull.since_seq}
      ${pull.last_error ? " · " + esc(pull.last_error) : ""}
      ${degraded ? ': credential/rotate actions under Pull topology (owner)' : ""}
      · <a class="mono" href="${esc(pull.endpoint_url)}/mcp/console" target="_blank"
        rel="noopener">embedded console ↗</a></p>` : ""}
    <p class="mut" style="margin:.4rem 0 0">${esc(scopeLine)}</p>
  </section>`);

  const back = el(`<p><button class="act" id="bk">&larr; Fleet</button></p>`);
  back.querySelector("#bk").addEventListener("click", () => { nav = "fleet"; render(); });

  // tabbed panes (§4.5 second): Records / Approvals / Egress buffer
  const tabs = el(`<div style="display:flex;gap:.4rem;margin:.8rem 0">
    ${["records", "approvals", "egress", "manifests"].map(t =>
      `<button class="act" data-tab="${t}" id="tab-${t}"
        style="${t === "records" ? "" : "opacity:.55"}">${t}</button>`).join("")}
    </div>`);
  const pane = el("<div></div>");
  let org = mine.length ? mine[0].org_id : (pull ? pull.org_id : "");
  const selWrap = el("<p></p>");
  if (mine.length > 1) {
    const sel = el(`<label>Org <select id="osel">${
      mine.map(o => `<option value="${esc(o.org_id)}">${esc(o.org_id)}</option>`).join("")
    }</select></label>`);
    sel.querySelector("#osel").addEventListener("change", (e) => {
      org = e.target.value; renderPane(activeTab);
    });
    selWrap.appendChild(sel);
  }
  let activeTab = "records";
  tabs.querySelectorAll("button").forEach(b => b.addEventListener("click", () => {
    activeTab = b.dataset.tab;
    tabs.querySelectorAll("button").forEach(x =>
      x.style.opacity = x.dataset.tab === activeTab ? "1" : ".55");
    renderPane(activeTab);
  }));

  main.innerHTML = "";
  main.appendChild(back); main.appendChild(head);
  // §6.6: pull-gated embedded-SDK diagnostics consumption: gateway health,
  // tenant counters, and actions_by_reversibility rendered by class (§5.2)
  if (pull) {
    const diag = el(`<section class="card" style="cursor:default">
      <h2>Embedded diagnostics</h2><p class="mut" id="dg-out">Loading&hellip;</p></section>`);
    main.appendChild(diag);
    const out = diag.querySelector("#dg-out");
    Promise.all([
      api(`/v1/actuate/clusters/${encodeURIComponent(clusterId)}/invoke`,
        { method: "POST", body: JSON.stringify({ action: "cluster.health" }) }),
      api(`/v1/actuate/clusters/${encodeURIComponent(clusterId)}/invoke`,
        { method: "POST", body: JSON.stringify({ action: "cluster.diagnostics" }) }),
    ]).then(([h, d]) => {
      const hh = h.status === 200 && h.body.ok ? (h.body.result || {}) : null;
      const dd = d.status === 200 && d.body.ok ? (d.body.result || {}) : null;
      if (!hh && !dd) {
        out.innerHTML = `<span class="err">${esc(
          (h.body && (h.body.message || h.body.error)) || errText(h))}</span>`;
        return;
      }
      out.className = "";
      const cov = dd && dd.actions_by_reversibility || {};
      out.innerHTML = `${
        hh ? `<p>${statusPill(hh.status || "?")} <span class="mono">${
          esc(hh.app_name || "")} ${esc(hh.app_version || "")}</span>
          <span class="mut">· ${esc(hh.mode || "")} · store ${esc(hh.store_backend || "?")}
          ${hh.store_healthy === false ? "(unhealthy)" : ""} · ${
          hh.registered_actions ?? "?"} actions · up ${Math.round((hh.uptime_seconds || 0) / 60)}m</span></p>` : ""}
        ${dd ? `<p class="mut">${dd.total_requests ?? 0} requests · ${
          dd.dry_runs ?? 0} dry-runs · ${dd.idempotent_replays ?? 0} replays · ${
          dd.rollbacks ?? 0} rollbacks · ${dd.self_healed_count ?? 0} self-healed</p>
          <p class="mut">actions: rev ${cov.reversible ?? 0} · comp ${
          cov.compensatable ?? 0} · irrev ${cov.irreversible ?? 0} · unknown ${
          cov.unknown ?? 0}</p>` : ""}`;
    });
  }
  main.appendChild(selWrap); main.appendChild(tabs); main.appendChild(pane);

  async function renderPane(tab) {
    pane.innerHTML = "<p class='mut'>Loading&hellip;</p>";
    if (tab === "records") return recordsPane();
    if (tab === "approvals") return approvalsPane();
    if (tab === "manifests") return manifestsPane();
    return egressPane();
  }

  async function recordsPane() {
    pane.innerHTML = "";
    const more = el(`<p><button class="act" id="more">Load more</button></p>`);
    const tbl = el(`<table><thead><tr><th>seq</th><th>org</th><th>kind</th><th>state</th>
      <th>class</th><th>idempotency_key</th><th></th></tr></thead><tbody></tbody></table>`);
    const status = el("<p class='mut'></p>");
    // §4.6 third tier: JSONL export + checksum manifest (agent-sdk-audit-export/1)
    const exp = el(`<p><a class="act mono" href="/v1/records/export?org_id=${
      encodeURIComponent(org)}&cluster_id=${encodeURIComponent(clusterId)}"
      download>Export JSONL ↓</a>
      <span class="mut">: manifest-signed, verify via /v1/exports/{id}</span></p>`);
    pane.appendChild(tbl); pane.appendChild(status); pane.appendChild(exp); pane.appendChild(more);
    let since = 0;
    more.querySelector("#more").addEventListener("click", () => load());
    async function load() {
      const r = await api("/v1/records?org_id=" + encodeURIComponent(org)
        + "&cluster_id=" + encodeURIComponent(clusterId)
        + "&limit=50&since_seq=" + since);
      if (r.status === 401) return gate(r);
      if (r.status !== 200) { status.innerHTML = `<span class="err">${esc(errText(r))}</span>`; return; }
      const tb = tbl.querySelector("tbody");
      for (const x of r.body.records) {
        // §5.9: deep link into the cluster's embedded console with record context
        const deep = pull && x.idempotency_key
          ? `<a class="mono" href="${esc(pull.endpoint_url)}/mcp/console?record=${
              encodeURIComponent(x.idempotency_key)}" target="_blank"
              rel="noopener" title="open in embedded console">↗</a>` : "";
        tb.appendChild(el(`<tr tabindex="0"
          data-ik="${esc(x.idempotency_key || "")}">
          <td>${x.record_seq ?? ""}</td>
          <td class="mono">${esc(x.org_id)}</td><td>${esc(x.kind)}</td>
          <td>${statusPill(x.state)}</td><td>${revPill(x.payload && x.payload.reversibility)}</td>
          <td class="mono">${esc(x.idempotency_key || "")}</td>
          <td>${deep}</td></tr>`));
      }
      since = r.body.next_since_seq || since;
      status.textContent = r.body.quarantined_pending
        ? r.body.quarantined_pending + " event(s) pending in quarantine (recent ingest)" : "";
      if (!r.body.next_since_seq) more.querySelector("#more").disabled = true;
    }
    await load();
  }

  async function approvalsPane() {
    const r = await api("/v1/approvals?org_id=" + encodeURIComponent(org));
    if (r.status === 401) return gate(r);
    if (r.status !== 200) { pane.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return; }
    const rows = (r.body.approvals || []).filter(a => a.cluster_id === clusterId);
    pane.innerHTML = rows.length ? "" : `<p class="mut">No approvals for
      <span class="mono">${esc(clusterId)}</span>.</p>`;
    if (!rows.length) return;
    const tbl = el(`<table><thead><tr><th>action</th><th>actor</th><th>state</th>
      <th>TTL</th><th>fingerprint</th></tr></thead><tbody></tbody></table>`);
    const tb = tbl.querySelector("tbody");
    for (const a of rows) tb.appendChild(el(`<tr>
      <td>${esc(a.action_name)}</td><td class="mono">${esc(a.actor_sub || "")}</td>
      <td>${statusPill(a.state)}</td>
      <td class="mono">${a.state === "pending" ? Math.round(a.ttl_remaining_seconds) + "s" : "–"}</td>
      <td class="mono">${esc((a.request_fingerprint || "").slice(0, 12))}…</td></tr>`));
    pane.appendChild(tbl);
  }

  // §4.5 manifests pane: pull-gated: reads the cluster's embedded
  // manifest registry through the actuate path (manifest.get/diff)
  async function manifestsPane() {
    pane.innerHTML = "";
    if (!pull) {
      pane.appendChild(el(`<p class="mut">Manifests live in the cluster's
        embedded SDK: this cluster is push-only. Register pull topology +
        grant <span class="mono">manifest.get</span> to view them.</p>`));
      return;
    }
    const nameIn = el(`<p><label>Manifest <input id="mname" value="tools"
      style="width:10rem"></label>
      <button class="act" id="mget" style="margin-left:.5rem">Fetch</button></p>`);
    const out = el("<div></div>");
    pane.appendChild(nameIn); pane.appendChild(out);
    nameIn.querySelector("#mget").addEventListener("click", async () => {
      out.innerHTML = "<p class='mut'>Loading&hellip;</p>";
      const name = nameIn.querySelector("#mname").value.trim() || "tools";
      const r = await api("/v1/actuate/clusters/" + encodeURIComponent(clusterId)
        + "/invoke", { method: "POST", body: JSON.stringify({
          action: "manifest.get", target: name }) });
      if (r.status === 401) return gate(r);
      if (r.status !== 200 || !r.body.ok) {
        out.innerHTML = `<p class="err">${esc(
          (r.body && (r.body.message || r.body.error)) || errText(r))}</p>`;
        return;
      }
      const m = r.body.result || {};
      const vers = m.versions || [];
      out.innerHTML = "";
      out.appendChild(el(`<p>current: ${m.current
        ? `<span class="mono">${esc(m.current.version)}</span> ·
          ${esc(m.current.state)} · by ${esc(m.current.actor || "–")}
          ${m.current.published_at ? ` · ${ago(m.current.published_at)}` : ""}`
        : "<span class='mut'>none published</span>"}</p>`));
      if (!vers.length) {
        out.appendChild(el(`<p class="mut">No published versions of
          <span class="mono">${esc(name)}</span>.</p>`));
        return;
      }
      const tbl = el(`<table><thead><tr><th>version</th><th>state</th>
        <th>actor</th><th>published</th></tr></thead><tbody></tbody></table>`);
      const tb = tbl.querySelector("tbody");
      for (const v of vers) tb.appendChild(el(`<tr>
        <td class="mono">${esc(v.version)}</td><td>${statusPill(v.state)}</td>
        <td class="mono">${esc(v.actor || "–")}</td>
        <td class="mut">${v.published_at ? ago(v.published_at) : "–"}</td></tr>`));
      out.appendChild(tbl);
      if (vers.length > 1) {
        const opts = vers.map(v => `<option value="${esc(v.version)}">${esc(v.version)}</option>`).join("");
        const dform = el(`<p><label>diff <select id="dbase">${opts}</select>
          &rarr; <select id="dtarget">${opts}</select></label>
          <button class="act" id="dgo" style="margin-left:.5rem">Diff</button></p>`);
        const dout = el(`<pre class="mono" style="max-height:16rem;overflow:auto"></pre>`);
        out.appendChild(dform); out.appendChild(dout);
        // default the diff to last-but-one → latest published
        dform.querySelector("#dbase").value = vers[vers.length - 2].version;
        dform.querySelector("#dtarget").value = vers[vers.length - 1].version;
        dform.querySelector("#dgo").addEventListener("click", async () => {
          const dr = await api("/v1/actuate/clusters/" + encodeURIComponent(clusterId)
            + "/invoke", { method: "POST", body: JSON.stringify({
              action: "manifest.diff", target: name,
              query: { base: dform.querySelector("#dbase").value,
                       target: dform.querySelector("#dtarget").value } }) });
          dout.textContent = dr.status === 200 && dr.body.ok
            ? JSON.stringify(dr.body.result && dr.body.result.diff, null, 2)
            : (dr.body && (dr.body.message || dr.body.error)) || errText(dr);
        });
      }
    });
  }

  async function egressPane() {
    const r = await api("/v1/events?org_id=" + encodeURIComponent(org)
      + "&cluster_id=" + encodeURIComponent(clusterId) + "&limit=50");
    if (r.status === 401) return gate(r);
    if (r.status !== 200) { pane.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return; }
    pane.innerHTML = "";
    const ev = r.body.events || [];
    const banner = el(`<p class="mut">${row && row.gap_markers ?
      row.gap_markers + " gap marker(s): delivery gaps are explicit, never interpolated. " : ""}
      ${ev.length} event(s).</p>`);
    pane.appendChild(banner);
    if (!ev.length) return;
    const tbl = el(`<table><thead><tr><th>seq</th><th>kind</th><th>state</th>
      <th>occurred_at</th></tr></thead><tbody></tbody></table>`);
    const tb = tbl.querySelector("tbody");
    for (const e of ev) tb.appendChild(el(`<tr><td>${e.seq ?? ""}</td>
      <td class="mono">${esc(e.kind)}</td><td>${statusPill(e.state)}</td>
      <td class="mono">${esc(e.occurred_at)}</td></tr>`));
    pane.appendChild(tbl);
  }

  await renderPane("records");
}

/* ---------- Keys ---------- */
async function keysView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const r = await api("/v1/keys");
  if (r.status === 401) return gate(r);
  if (r.status === 403) { main.innerHTML = `<p class="err" role="alert">${esc(errText(r))}</p>`; return; }
  if (r.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(r))}</p>`; return; }
  const wrap = el("<div><h1>Org keys</h1></div>");
  wrap.appendChild(el(`<table><thead><tr><th>key_id</th><th>org</th><th>scopes</th>
    <th>created</th><th>revoked</th></tr></thead><tbody>${
    r.body.keys.map(k => `<tr><td class="mono">${esc(k.key_id)}</td><td class="mono">${esc(k.org_id)}</td>
      <td>${esc((k.scopes || []).join(", "))}</td><td>${esc(k.created_at)}</td>
      <td>${esc(k.revoked_at || "–")}</td></tr>`).join("")}</tbody></table>`));
  if (me.role !== "auditor") wrap.appendChild(mintPanel(""));
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Pull topology ---------- */
async function pullView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const r = await api("/v1/pull/clusters");
  if (r.status === 401) return gate(r);
  if (r.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(r))}</p>`; return; }
  const wrap = el("<div><h1>Pull topology</h1></div>");
  const pcs = r.body.pull_clusters || [];
  if (!pcs.length) {
    wrap.appendChild(el(`<section class="notice"><p class="mut">No pull clusters
      registered. Pull mode is for clusters that can't reach the plane: register
      one via <span class="mono">POST /v1/pull/clusters</span> and the plane polls
      its egress feed.</p></section>`));
  } else {
    const tbl = el(`<table><thead><tr><th>cluster_id</th><th>org</th><th>endpoint</th>
      <th>status</th><th>since_seq</th><th>last poll</th><th>last error</th><th></th>
      </tr></thead><tbody></tbody></table>`);
    const tb = tbl.querySelector("tbody");
    for (const p of pcs) {
      const row = el(`<tr><td class="mono">${esc(p.cluster_id)}</td>
        <td class="mono">${esc(p.org_id)}</td><td class="mono">${esc(p.endpoint_url)}</td>
        <td>${statusPill(p.status)}</td><td>${p.since_seq}</td>
        <td class="mut">${esc(p.last_polled_at || "never")}</td>
        <td class="${p.last_error ? "err" : "mut"}">${esc(p.last_error || "–")}</td>
        <td></td></tr>`);
      const cell = row.querySelector("td:last-child");
      const b = el(`<button>${p.status === "paused" ? "Resume" : "Suspend"}</button>`);
      b.addEventListener("click", async () => {
        b.disabled = true;
        const res = await api(`/v1/pull/clusters/${encodeURIComponent(p.cluster_id)}/${p.status === "paused" ? "resume" : "suspend"}`,
          { method: "POST" });
        if (res.status !== 200) { cell.innerHTML = `<span class="err">${esc(errText(res))}</span>`; return; }
        pullView();
      });
      cell.appendChild(b);
      tb.appendChild(row);
    }
    wrap.appendChild(tbl);
  }
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Audit ---------- */
async function auditView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const r = await api("/v1/audit");
  if (r.status === 401) return gate(r);
  if (r.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(r))}</p>`; return; }
  const wrap = el("<div><h1>Operator audit</h1></div>");
  const rows = r.body.audit || [];
  if (!rows.length) {
    wrap.appendChild(el("<p class='mut'>No audit entries yet.</p>"));
  } else {
    wrap.appendChild(el(`<table><thead><tr><th>seq</th><th>occurred_at</th>
      <th>actor</th><th>action</th><th>target</th><th>org</th><th>detail</th>
      </tr></thead><tbody>${
      rows.map(a => `<tr><td>${a.seq}</td><td class="mut">${esc(a.occurred_at)}</td>
        <td class="mono">${esc(a.actor)}</td><td class="mono">${esc(a.action)}</td>
        <td class="mono">${esc(a.target)}</td><td class="mono">${esc(a.org_id || "–")}</td>
        <td class="mono mut">${esc(a.detail_json || "")}</td></tr>`).join("")
      }</tbody></table>`));
  }
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Team (owner only) ---------- */
async function teamView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const r = await api("/v1/auth/users");
  if (r.status === 401) return gate(r);
  if (r.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(r))}</p>`; return; }
  const wrap = el("<div><h1>Operators</h1></div>");
  const tbl = el(`<table><thead><tr><th>email</th><th>role</th><th>state</th>
    <th>created</th><th>actions</th></tr></thead><tbody></tbody></table>`);
  const tb = tbl.querySelector("tbody");
  for (const o of r.body.operators || []) {
    const row = el(`<tr><td class="mono">${esc(o.email)}</td>
      <td>${esc(o.role)}</td>
      <td>${statusPill(o.disabled_at ? "disabled" : (o.must_rotate ? "pending rotation" : "active"))}</td>
      <td class="mut">${esc(o.created_at)}</td><td></td></tr>`);
    const cell = row.querySelector("td:last-child");
    if (o.operator_id !== me.operator_id) {
      const togg = el(`<button>${o.disabled_at ? "Enable" : "Disable"}</button>`);
      togg.addEventListener("click", async () => {
        togg.disabled = true;
        const res = await api(`/v1/auth/users/${encodeURIComponent(o.operator_id)}/${o.disabled_at ? "enable" : "disable"}`,
          { method: "POST" });
        if (res.status !== 200) { cell.innerHTML = `<span class="err">${esc(errText(res))}</span>`; return; }
        teamView();
      });
      cell.appendChild(togg);
      const sel = el(`<select aria-label="Set role"><option value="">role&hellip;</option>
        ${["owner","operator","auditor"].filter(x => x !== o.role).map(x => `<option value="${x}">${x}</option>`).join("")}</select>`);
      sel.addEventListener("change", async () => {
        if (!sel.value) return;
        const res = await api(`/v1/auth/users/${encodeURIComponent(o.operator_id)}/role`,
          { method: "POST", body: JSON.stringify({ role: sel.value }) });
        if (res.status !== 200) { cell.innerHTML = `<span class="err">${esc(errText(res))}</span>`; return; }
        teamView();
      });
      cell.appendChild(sel);
    } else {
      cell.appendChild(el(`<span class="mut">(you)</span>`));
    }
    tb.appendChild(row);
  }
  wrap.appendChild(tbl);
  const mint = el(`<section class="card" style="cursor:default" aria-label="Mint operator">
    <h2>Mint operator credential</h2>
    <p class="mut">Copy-once: the invitee must rotate on first login.</p>
    <label>Email <input id="tm-email" type="email" required></label>
    <label>Role <select id="tm-role"><option>operator</option><option>auditor</option><option>owner</option></select></label>
    <button id="tm-go">Mint</button><div id="tm-out"></div></section>`);
  mint.querySelector("#tm-go").addEventListener("click", async () => {
    const out = mint.querySelector("#tm-out");
    const email = mint.querySelector("#tm-email").value.trim();
    const role = mint.querySelector("#tm-role").value;
    if (!email) { out.innerHTML = "<p class='err'>email required</p>"; return; }
    const res = await api("/v1/auth/users", { method: "POST",
      body: JSON.stringify({ email, role }) });
    if (res.status !== 200) { out.innerHTML = `<p class="err">${esc(errText(res))}</p>`; return; }
    out.innerHTML = `<div class="secret-box"><p><strong>Copy-once: this secret cannot be retrieved again.</strong></p>
      <p class="mono">${esc(res.body.secret)}</p></div>`;
    tb.innerHTML = ""; teamView();
  });
  wrap.appendChild(mint);
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Actuate ---------- */
async function actuateView(clusterId) {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const [pc, ac] = await Promise.all([
    api("/v1/pull/clusters"), api("/v1/actuate/actions")]);
  if (pc.status === 401) return gate(pc);
  if (pc.status !== 200 || ac.status !== 200) {
    main.innerHTML = `<p class="err" role="alert">${esc(errText(pc.status !== 200 ? pc : ac))}</p>`; return;
  }
  const clusters = pc.body.pull_clusters || [];
  const actions = (ac.body.actions || []).map(a => a.action);
  const readOnly = Object.fromEntries((ac.body.actions || []).map(
    a => [a.action, !!a.read_only]));
  const wrap = el("<div><h1>Actuate grants</h1></div>");
  if (!clusters.length) {
    wrap.appendChild(el(`<section class="notice"><p class="mut">No pull clusters.
      actuate needs a reachable customer endpoint. Register one under
      <strong>Pull Topology</strong> first.</p></section>`));
    main.innerHTML = ""; main.appendChild(wrap); return;
  }
  const sel = el(`<select aria-label="Cluster">${clusters.map(c =>
    `<option value="${esc(c.cluster_id)}">${esc(c.cluster_id)} (${esc(c.org_id)})</option>`).join("")}</select>`);
  wrap.appendChild(sel);
  const body = el("<div></div>"); wrap.appendChild(body);
  sel.addEventListener("change", () => actuateView(sel.value));
  if (clusterId) sel.value = clusterId;

  async function grantTable() {
    const r = await api(`/v1/actuate/clusters/${encodeURIComponent(sel.value)}/grants`);
    if (r.status !== 200) { body.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return; }
    body.innerHTML = "";
    const gs = r.body.grants || [];
    const tbl = el(`<table><thead><tr><th>grant</th><th>actions</th><th>status</th>
      <th>created</th><th></th></tr></thead><tbody></tbody></table>`);
    const tb = tbl.querySelector("tbody");
    for (const g of gs) {
      const row = el(`<tr><td class="mono">${esc(g.grant_id)}</td>
        <td class="mono">${esc((g.allowed_actions || []).join(", "))}</td>
        <td>${statusPill(g.status)}${g.overlap_until ? " <span class='mut'>rotating out · until " + esc(g.overlap_until) + "</span>" : ""}${g.revoked_at ? " <span class='mut'>@ " + esc(g.revoked_at) + "</span>" : ""}</td>
        <td class="mut">${esc(g.created_at)}</td><td></td></tr>`);
      const cell = row.querySelector("td:last-child");
      if (g.status === "active" || g.status === "suspended") {
        const t = el(`<button>${g.status === "suspended" ? "Resume" : "Suspend"}</button>`);
        t.addEventListener("click", async () => {
          t.disabled = true;
          const res = await api(`/v1/actuate/grants/${encodeURIComponent(g.grant_id)}/${g.status === "suspended" ? "resume" : "suspend"}`,
            { method: "POST" });
          if (res.status !== 200) { cell.innerHTML = `<span class="err">${esc(errText(res))}</span>`; return; }
          actuateView(sel.value);
        });
        cell.appendChild(t);
        if (g.status === "active" && !g.overlap_until) {
          const ro = el(`<button>Rotate</button>`);
          ro.addEventListener("click", () => rotateForm(g));
          cell.appendChild(ro);
        }
        const rv = el(`<button>Revoke</button>`);
        rv.addEventListener("click", async () => {
          rv.disabled = true;
          const res = await api(`/v1/actuate/grants/${encodeURIComponent(g.grant_id)}`,
            { method: "DELETE" });
          if (res.status !== 200) { cell.innerHTML = `<span class="err">${esc(errText(res))}</span>`; return; }
          actuateView(sel.value);
        });
        cell.appendChild(rv);
      }
      tb.appendChild(row);
    }
    body.appendChild(tbl);

    function rotateForm(g) {
      const prior = body.querySelector("#rot-card");
      if (prior) prior.remove();
      const card = el(`<section class="card" id="rot-card" style="cursor:default"
        aria-label="Rotate grant">
        <h2>Rotate <span class="mono">${esc(g.grant_id)}</span></h2>
        <p class="mut">Mints a successor grant with the new customer key; the old
        credential stays invocable for the overlap window (§7.4), then lapses.</p>
        <label>New customer API key <input id="rot-secret" type="password" autocomplete="off"></label>
        <label>Overlap seconds <input id="rot-overlap" type="number" value="60" min="0" max="86400"></label>
        <button id="rot-go">Rotate</button><div id="rot-out"></div></section>`);
      body.insertBefore(card, body.children[1] || null);
      card.querySelector("#rot-go").addEventListener("click", async () => {
        const out = card.querySelector("#rot-out");
        const secret = card.querySelector("#rot-secret").value;
        const overlap = parseInt(card.querySelector("#rot-overlap").value || "60", 10);
        if (!secret) { out.innerHTML = "<p class='err'>secret required</p>"; return; }
        const res = await api(`/v1/actuate/grants/${encodeURIComponent(g.grant_id)}/rotate`,
          { method: "POST", body: JSON.stringify({ secret, overlap_seconds: overlap }) });
        if (res.status !== 200) { out.innerHTML = `<p class="err">${esc(errText(res))}</p>`; return; }
        actuateView(sel.value);
      });
    }

    // §7.4 rotate-on-leave: revoke every grant on the cluster
    const rall = el(`<button>Revoke all grants (rotate-on-leave)</button>`);
    rall.addEventListener("click", async () => {
      if (rall.dataset.arm !== "1") {
        rall.dataset.arm = "1";
        rall.textContent = "Confirm: revokes every grant on this cluster";
        return;
      }
      rall.disabled = true;
      const res = await api(`/v1/actuate/clusters/${encodeURIComponent(sel.value)}/grants/revoke-all`,
        { method: "POST" });
      if (res.status !== 200) { body.appendChild(el(`<p class="err">${esc(errText(res))}</p>`)); return; }
      actuateView(sel.value);
    });
    body.appendChild(rall);

    const mint = el(`<section class="card" style="cursor:default" aria-label="New grant">
      <h2>New grant</h2>
      <p class="mut">Encrypts the customer API key against the pull KEK;
      <span class="mono">rollback.all</span> is off the default allowlist.</p>
      <label>Customer API key <input id="ag-secret" type="password" autocomplete="off"></label>
      <fieldset><legend>Allowed actions</legend><div id="ag-acts"></div></fieldset>
      <button id="ag-go">Create grant</button><div id="ag-out"></div></section>`);
    const acts = mint.querySelector("#ag-acts");
    for (const a of actions) {
      acts.appendChild(el(`<label class="mono"><input type="checkbox" value="${esc(a)}"
        ${a === "rollback.all" ? "" : "checked"}> ${esc(a)}</label>`));
    }
    mint.querySelector("#ag-go").addEventListener("click", async () => {
      const out = mint.querySelector("#ag-out");
      const secret = mint.querySelector("#ag-secret").value;
      const allowed = [...acts.querySelectorAll("input:checked")].map(i => i.value);
      if (!secret || !allowed.length) { out.innerHTML = "<p class='err'>secret + at least one action required</p>"; return; }
      const res = await api(`/v1/actuate/clusters/${encodeURIComponent(sel.value)}/grants`,
        { method: "POST", body: JSON.stringify({ secret, allowed_actions: allowed }) });
      if (res.status !== 200) { out.innerHTML = `<p class="err">${esc(errText(res))}</p>`; return; }
      out.innerHTML = `<p class="mut">Grant <span class="mono">${esc(res.body.grant.grant_id)}</span> active.</p>`;
      grantTable();
    });
    body.appendChild(mint);

    const inv = el(`<section class="card" style="cursor:default" aria-label="Invoke">
      <h2>Invoke</h2>
      <label>Action <select id="ai-action">${actions.map(a => `<option>${esc(a)}</option>`).join("")}</select></label>
      <label>Target <input id="ai-target" placeholder="record or transaction id"></label>
      <button id="ai-go">Invoke</button><div id="ai-out"></div></section>`);
    inv.querySelector("#ai-go").addEventListener("click", async () => {
      const out = inv.querySelector("#ai-out");
      const action = inv.querySelector("#ai-action").value;
      const target = inv.querySelector("#ai-target").value.trim() || null;
      if (!readOnly[action] && !(await staleGate(sel.value, out))) return;
      const res = await api(`/v1/actuate/clusters/${encodeURIComponent(sel.value)}/invoke`,
        { method: "POST", body: JSON.stringify({ action, target }) });
      out.innerHTML = `<pre class="mono">${esc(JSON.stringify(res.body, null, 2))}</pre>`;
    });
    body.appendChild(inv);

    // §5.9/a149 — transaction detail: actions table + LIFO rollback rail.
    const txd = el(`<section class="card" style="cursor:default" aria-label="Transaction detail">
      <h2>Transaction detail</h2>
      <label>Transaction id <input id="td-tx" placeholder="tx_&hellip;"></label>
      <button id="td-load" class="act">Load rollback preview</button>
      <div id="td-out"></div></section>`);
    const tdOut = txd.querySelector("#td-out");
    async function loadTxDetail() {
      const tx = txd.querySelector("#td-tx").value.trim();
      if (!tx) { tdOut.innerHTML = `<p class="err">Enter a transaction id.</p>`; return; }
      tdOut.innerHTML = `<p class="mut">Loading preview&hellip;</p>`;
      const res = await api(`/v1/actuate/clusters/${encodeURIComponent(sel.value)}/invoke`,
        { method: "POST", body: JSON.stringify({ action: "rollback.transaction.preview", target: tx }) });
      if (res.status !== 200 || !res.body || res.body.ok !== true || !res.body.result) {
        tdOut.innerHTML = `<p class="err">${esc(errText(res.status === 200 ? { body: res.body } : res))}${res.body && res.body.error ? " · " + esc(res.body.error) : ""}</p>`;
        return;
      }
      const p = res.body.result;
      const steps = p.steps || [];
      const irrev = p.reversible === false || steps.some(s => s.reversible === false);
      const warns = p.warnings || [];
      const grid = el(`<div class="txdetail"><div></div><div></div></div>`);
      const tbl = el(`<table><thead><tr><th>seq</th><th>action</th><th>target</th>
        <th>state</th><th>compensating</th></tr></thead><tbody></tbody></table>`);
      const tb = tbl.querySelector("tbody");
      // API returns steps LIFO-ordered (seq DESC); the actions table
      // shows commit order.
      [...steps].reverse().forEach((s, i) => {
        tb.appendChild(el(`<tr><td class="mono">${i + 1}</td>
          <td class="mono">${esc(s.action_name)}</td>
          <td class="mut">${esc(s.method)} ${esc(s.path)}</td>
          <td><span class="pill"><span class="dot ok"></span>committed</span></td>
          <td class="mut">${esc(s.action_name)} ${s.reversible ? "" : '<span class="err">(irreversible)</span>'}</td></tr>`));
      });
      if (!steps.length) {
        tb.appendChild(el(`<tr><td colspan="5" class="mut">No committed actions in this transaction — nothing would roll back.</td></tr>`));
      }
      grid.children[0].appendChild(el(`<p class="mut mono" style="font-size:11px">tx <span style="color:var(--acc-ink)">${esc(tx)}</span> · ${p.would_rollback_count ?? steps.length} step(s) in scope · key/record ledger via actuate relay</p>`));
      grid.children[0].appendChild(tbl);
      const rail = el(`<div class="rail"><h2 style="margin:0">Rollback preview</h2>
        <p class="mut" style="font-size:12px;margin:0">LIFO order · compensating actions · executes nothing until confirmed</p></div>`);
      const lifoWrap = el("<div></div>");
      // Rail numbering is rollback execution order — steps arrive LIFO.
      steps.forEach((s, i) => {
        lifoWrap.appendChild(el(`<div class="lifo-step"><span class="lifo-num">${i + 1}</span>
          <div><div class="mono">${esc(s.action_name)}</div>
          <div class="mut" style="font-size:11px">${esc(s.idempotency_key || "")} · ${s.reversible ? "reversible" : "irreversible"}</div></div></div>`));
      });
      rail.appendChild(lifoWrap);
      if (irrev || warns.length) {
        rail.appendChild(el(`<div class="irrev-box">◆ irreversible effects${warns.length ? " · " + esc(warns.join(" · ")) : " · compensation restores data state only; external side effects cannot be recalled."}</div>`));
      }
      const acts = el(`<div class="actions"><button class="danger" id="td-exec">Execute rollback</button>
        <button id="td-cancel">Cancel</button></div>`);
      acts.querySelector("#td-cancel").addEventListener("click", () => { tdOut.innerHTML = ""; });
      acts.querySelector("#td-exec").addEventListener("click", async (ev) => {
        ev.preventDefault();
        const out2 = el("<div></div>");
        if (!(await staleGate(sel.value, out2))) { tdOut.appendChild(out2); return; }
        const res2 = await api(`/v1/actuate/clusters/${encodeURIComponent(sel.value)}/invoke`,
          { method: "POST", body: JSON.stringify({ action: "rollback.transaction", target: tx }) });
        const ok = res2.status === 200 && res2.body && res2.body.ok;
        tdOut.innerHTML = `<p class="${ok ? "ok" : "err"}" role="alert">rollback ${ok ? "executed" : "failed"}: ${esc(JSON.stringify((res2.body && (res2.body.result || res2.body.error)) || res2.body))}</p>`;
        if (ok) loadTxDetail();
      });
      rail.appendChild(acts);
      grid.children[1].appendChild(rail);
      tdOut.innerHTML = ""; tdOut.appendChild(grid);
    }
    txd.querySelector("#td-load").addEventListener("click", loadTxDetail);
    txd.querySelector("#td-tx").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") loadTxDetail();
    });
    body.appendChild(txd);
  }
  await grantTable();
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Billing ---------- */
async function billingView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const [lic, use, evs, trk, dun, recon] = await Promise.all([
    api("/v1/billing/license"), api("/v1/billing/usage"), api("/v1/billing/events"),
    api("/v1/billing/tracks"), api("/v1/billing/dunning"),
    api("/v1/billing/reconciliation")]);
  if (lic.status === 401) return gate(lic);
  const wrap = el("<div><h1>Billing</h1></div>");
  if (lic.status === 403) {
    wrap.appendChild(el(`<section class="notice"><p class="mut">Billing is
      owner-scope: this role cannot see entitlement or usage data.</p></section>`));
    main.innerHTML = ""; main.appendChild(wrap); return;
  }
  if (lic.status !== 200) {
    main.innerHTML = `<p class="err" role="alert">${esc(errText(lic))}</p>`; return;
  }
  const L = lic.body || {};

  // §5.8: dunning banner: grace countdown and/or suspension with the
  // 90-day retention date; ingest/export continue throughout.
  for (const d of (dun.status === 200 && Array.isArray(dun.body) ? dun.body : [])) {
    if (d.state === "grace") {
      wrap.appendChild(el(`<section class="notice warn" role="alert">
        <p><strong>Payment failed</strong>: org <span class="mono">${esc(d.org_id)}</span>
        has ${esc(Math.max(0, Math.ceil((new Date(d.grace_until) - Date.now()) / 86400000)))} days
        of grace remaining (until ${esc(d.grace_until)}). Control-actuate
        suspends when grace lapses; ingest and export continue.</p></section>`));
    } else if (d.state === "suspended") {
      wrap.appendChild(el(`<section class="notice warn" role="alert">
        <p><strong>Dunning suspension</strong>: org <span class="mono">${esc(d.org_id)}</span>
        is read-only (control-actuate suspended). Data is retained until
        ${esc(d.retention_until || "deletion per retention policy")};
        export remains available throughout.</p></section>`));
    }
  }

  // §5.7 PERSUADE: track selection renders pre-paywall (no active
  // license): named objections inline, proof links, risk reversal.
  // All prices come from billing config via /v1/billing/tracks.
  if (L.state !== "active" && trk.status === 200 && trk.body) {
    const T = trk.body;
    const cents = t => t.price_cents == null ? "contact us"
      : "$" + (t.price_cents / 100).toLocaleString() + "/" +
        (t.period === "year" ? "yr" : "mo");
    const pick = el(`<section class="card" style="cursor:default"
      aria-label="Choose a track"><h2>Choose a track</h2>
      <div class="grid"></div></section>`);
    const grid = pick.querySelector(".grid");
    const flat = el(`<div class="card" style="cursor:default">
      <h2 style="font-size:13px">Self-hosted flat</h2>
      <p class="mut">Annual license · offline-signed · priced per cluster band.</p>
      ${(T.flat_bands || []).length
        ? `<ul>${T.flat_bands.map(b => `<li><b>${cents(b)}</b>
            <span class="mut">${esc(b.name)}</span></li>`).join("")}</ul>`
        : `<p class="mut">Priced per cluster band: contact for current
            band pricing.</p>`}
      <p class="mut"><b>Will this phone home?</b> No. The flat key
        verifies offline (Ed25519), no telemetry is required.</p>
      <p class="mut"><b>Can I self-host?</b> Yes. This track is designed
        for self-hosted deployments.</p>
      <p class="mut"><b>Risk reversal:</b> documented ${T.refund_window_days}-day
        refund window.</p></div>`);
    const met = el(`<div class="card" style="cursor:default">
      <h2 style="font-size:13px">Metered</h2>
      <p class="mut">Usage-priced · ${T.trial_days}-day trial.</p>
      <ul>${(T.metered_tiers || []).map(t => `<li><b>${cents(t)}</b>
        <span class="mut">${esc(t.name)}</span></li>`).join("")}</ul>
      <p class="mut"><b>What if I outgrow it?</b> The metered upgrade
        path keeps every record, grant, and key: no migration.</p>
      <p class="mut"><b>Risk reversal:</b> ${T.trial_days}-day metered
        trial before first invoice.</p></div>`);
    grid.appendChild(flat); grid.appendChild(met);
    const proof = [];
    if (T.benchmark_url) proof.push(`<a href="${esc(T.benchmark_url)}"
      target="_blank" rel="noopener">published benchmark table ↗</a>`);
    if (T.eval_report_url) proof.push(`<a href="${esc(T.eval_report_url)}"
      target="_blank" rel="noopener">EvalReportCard ↗</a>`);
    pick.appendChild(el(`<p class="mut">${proof.length ? "Proof: " +
      proof.join(" · ") : "Proof: run benchmarks/run_benchmarks.py: " +
      "the EvalReportCard ships in this repo."}</p>`));
    wrap.appendChild(pick);
  }

  const card = el(`<section class="card" style="cursor:default" aria-label="License">
    <h2>Flat license</h2></section>`);
  if (L.state === "none") {
    card.appendChild(el(`<p class="mut">No license installed: self-host
      flat track (offline-signed, no phone-home).</p>`));
  } else {
    card.appendChild(el(`<p>${statusPill(L.state)} <span class="mono">${esc(L.license_id)}</span>
      <span class="mut">· expires ${esc(L.expires_at)} · scope ${esc(L.org_scope)}</span></p>`));
    card.appendChild(el(`<div class="grid">
      <div class="card" style="cursor:default"><b>Seats</b><p class="mut">${L.seats_used} / ${L.seats} used</p></div>
      <div class="card" style="cursor:default"><b>Clusters</b><p class="mut">${L.clusters_used} / ${L.clusters} used</p></div>
    </div>`));
    if (L.state === "grace") {
      card.appendChild(el(`<div class="notice"><p><strong>Grace window</strong>:
        the license expired less than 14 days ago. Install a renewal to
        stay entitled.</p></div>`));
    }
    const un = el(`<button>Uninstall license</button>`);
    un.addEventListener("click", async () => {
      un.disabled = true;
      const res = await api("/v1/billing/license", { method: "DELETE" });
      if (res.status !== 200) { card.appendChild(el(`<p class="err">${esc(errText(res))}</p>`)); return; }
      billingView();
    });
    card.appendChild(un);
  }
  wrap.appendChild(card);

  const inst = el(`<section class="card" style="cursor:default" aria-label="Install license">
    <h2>Install license</h2>
    <p class="mut">Paste the <span class="mono">ans_lic_</span> key issued
    for this deployment: verified offline against the configured
    verifier key.</p>
    <label>License key <input id="bl-key" autocomplete="off" placeholder="ans_lic_…"></label>
    <button id="bl-go">Verify &amp; install</button><div id="bl-out"></div></section>`);
  inst.querySelector("#bl-go").addEventListener("click", async () => {
    const out = inst.querySelector("#bl-out");
    const key = inst.querySelector("#bl-key").value.trim();
    if (!key) { out.innerHTML = "<p class='err'>license key required</p>"; return; }
    const res = await api("/v1/billing/license",
      { method: "POST", body: JSON.stringify({ license_key: key }) });
    if (res.status !== 200) { out.innerHTML = `<p class="err">${esc(errText(res))}</p>`; return; }
    billingView();
  });
  wrap.appendChild(inst);

  const useCard = el(`<section class="card" style="cursor:default" aria-label="Usage">
    <h2>Metered usage</h2></section>`);
  if (use.status === 200 && (use.body.rows || []).length) {
    const U = use.body;
    useCard.appendChild(el(`<p class="mut">${esc(U.month)}: derived from
      ingested events (deduped).</p>`));
    useCard.appendChild(el(`<table><thead><tr><th>org</th><th>events</th>
      <th>committed records</th></tr></thead><tbody>${
      U.rows.map(r => `<tr><td class="mono">${esc(r.org_id)}</td>
        <td>${r.events_total}</td><td>${r.committed_records}</td></tr>`).join("")
      }</tbody></table>`));
  } else {
    useCard.appendChild(el(`<p class="mut">No usage this month.</p>`));
  }
  wrap.appendChild(useCard);

  // §7.7 reconciliation: customer-visible under-count line items
  if (recon.status === 200 && (recon.body.rows || []).length) {
    const R = recon.body;
    const card = el(`<section class="card" style="cursor:default"
      aria-label="Reconciliation">
      <h2>Reconciliation</h2>
      <p class="mut">${esc(R.month)}: ingest-vs-expected cross-check.
      Under-counts are line items, never silently corrected (§4.8/DD-4a);
      flagged at &gt;${(R.threshold * 100).toFixed(1)}%.</p></section>`);
    card.appendChild(el(`<table><thead><tr><th>org</th><th>events</th>
      <th>committed</th><th>gap markers</th><th>quarantined</th>
      <th>discrepancy</th></tr></thead><tbody>${
      R.rows.map(r => `<tr>
        <td class="mono">${esc(r.org_id)}</td>
        <td>${r.events_total}</td><td>${r.committed_records}</td>
        <td>${r.gap_markers}</td><td>${r.pending_quarantined}</td>
        <td>${r.flagged ? "<span class='warn'>" : ""}${(r.discrepancy_ratio * 100).toFixed(2)}%${r.flagged ? " flagged</span>" : ""}</td></tr>`).join("")
      }</tbody></table>`));
    wrap.appendChild(card);
  }

  if (evs.status === 200 && (evs.body.length || evs.body.events)) {
    const rows = Array.isArray(evs.body) ? evs.body : (evs.body.events || []);
    if (rows.length) {
      wrap.appendChild(el(`<section class="card" style="cursor:default" aria-label="Billing events">
        <h2>Webhook events</h2>
        <table><thead><tr><th>event</th><th>type</th><th>live</th><th>received</th>
        </tr></thead><tbody>${
        rows.map(e => `<tr><td class="mono">${esc(e.event_id)}</td>
          <td class="mono">${esc(e.event_type)}</td>
          <td>${e.livemode ? "live" : "test"}</td>
          <td class="mut">${esc(e.received_at)}</td></tr>`).join("")
        }</tbody></table></section>`));
    }
  }
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Quarantine ---------- */
async function quarantineView(orgId) {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const og = await api("/v1/orgs");
  if (og.status === 401) return gate(og);
  if (og.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(og))}</p>`; return; }
  const orgs = (og.body.orgs || []).map(o => o.org_id);
  const wrap = el("<div><h1>Quarantined events</h1></div>");
  if (!orgs.length) {
    wrap.appendChild(el("<p class='mut'>No orgs yet.</p>"));
    main.innerHTML = ""; main.appendChild(wrap); return;
  }
  wrap.appendChild(el(`<p class="mut">PENDING events older than the quarantine
    window: held until their egress stream reaches a terminal state.</p>`));
  const sel = el(`<select aria-label="Org">${orgs.map(o =>
    `<option value="${esc(o)}">${esc(o)}</option>`).join("")}</select>`);
  wrap.appendChild(sel);
  const body = el("<div></div>"); wrap.appendChild(body);
  sel.addEventListener("change", () => quarantineView(sel.value));
  if (orgId) sel.value = orgId;

  const r = await api(`/v1/quarantine?org_id=${encodeURIComponent(sel.value)}`);
  if (r.status === 401) return gate(r);
  if (r.status !== 200) { body.innerHTML = `<p class="err">${esc(errText(r))}</p>`; main.innerHTML = ""; main.appendChild(wrap); return; }
  const rows = r.body.quarantined || [];
  if (!rows.length) {
    body.appendChild(el("<p class='mut'>Nothing held.</p>"));
  } else {
    body.appendChild(el(`<table><thead><tr><th>event</th><th>kind</th>
      <th>cluster</th><th>occurred_at</th><th>idempotency_key</th><th>payload</th>
      </tr></thead><tbody>${
      rows.map(q => `<tr><td class="mono">${esc(q.event_uuid)}</td>
        <td class="mono">${esc(q.kind)}</td><td class="mono">${esc(q.cluster_id)}</td>
        <td class="mut">${esc(q.occurred_at)}</td>
        <td class="mono">${esc(q.idempotency_key || "–")}</td>
        <td class="mono mut">${esc(JSON.stringify(q.payload || {}).slice(0, 120))}</td></tr>`).join("")
      }</tbody></table>`));
  }
  main.innerHTML = ""; main.appendChild(wrap);
}

async function approvalsView(state) {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const r = await api("/v1/approvals" + (state ? `?state=${state}` : ""));
  if (r.status === 401) return gate(r);
  const wrap = el("<div><h1>Approvals</h1></div>");
  if (r.status !== 200) {
    wrap.appendChild(el(`<p class="err" role="alert">${esc(errText(r))}</p>`));
    main.innerHTML = ""; main.appendChild(wrap); return;
  }
  wrap.appendChild(el(`<p class="mut">Dry-run approval grants: expiry-ordered;
    amber under 120s remaining. A grant shows <b>consumed</b> when a committed
    record carries its request fingerprint.</p>`));
  const sel = el(`<select aria-label="State"><option value="">all states</option>
    <option>pending</option><option>consumed</option><option>expired</option></select>`);
  if (state) sel.value = state;
  sel.addEventListener("change", () => approvalsView(sel.value || undefined));
  wrap.appendChild(sel);
  const rows = r.body.approvals || [];
  if (!rows.length) {
    wrap.appendChild(el(`<p class="mut">No approvals: this queue fills when
      agents dry-run gated mutations. <a href="#" id="ap-rec">View records</a></p>`));
  } else {
    wrap.appendChild(el(`<table><thead><tr><th>status</th><th>action</th>
      <th>org</th><th>cluster</th><th>fingerprint</th><th>TTL</th>
      <th>granted</th><th>consumed</th></tr></thead><tbody>${
      rows.map(a => {
        const ttl = Math.floor(a.ttl_remaining_seconds);
        const ttlCls = a.state === "pending" && ttl < 120 ? "warn" : "";
        const exp = a.state === "expired" ? " style='text-decoration:line-through'" : "";
        return `<tr><td>${statusPill(a.state)}</td>
        <td${exp}><b>${esc(a.action_name)}</b> <span class="mut">${esc(a.method)} ${esc(a.path)}</span></td>
        <td class="mono">${esc(a.org_id)}</td><td class="mono">${esc(a.cluster_id)}</td>
        <td class="mono mut" title="${esc(a.request_fingerprint)}">${esc(a.request_fingerprint.slice(0, 12))}…</td>
        <td${ttlCls ? ` class="${ttlCls}"` : ""}>${a.state === "expired" ? "expired" : ttl + "s"}</td>
        <td class="mut">${esc(a.granted_at)}</td>
        <td class="mut">${esc(a.consumed_at || "–")}</td></tr>`;
      }).join("")}</tbody></table>`));
  }
  const rec = wrap.querySelector("#ap-rec");
  if (rec) rec.addEventListener("click", (e) => { e.preventDefault(); nav = "records"; render(); });
  main.innerHTML = ""; main.appendChild(wrap);
}

async function egressView(orgId, clusterId, kind) {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const og = await api("/v1/orgs");
  if (og.status === 401) return gate(og);
  if (og.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(og))}</p>`; return; }
  const orgs = (og.body.orgs || []).map(o => o.org_id);
  const wrap = el("<div><h1>Egress stream</h1></div>");
  if (!orgs.length) {
    wrap.appendChild(el("<p class='mut'>No orgs yet.</p>"));
    main.innerHTML = ""; main.appendChild(wrap); return;
  }
  wrap.appendChild(el(`<p class="mut">The wire as the plane provably saw it:
    every kind and state, newest first. <code>gap.marker</code> rows mark
    dropped-capacity windows needing reconciliation.</p>`));

  const orgSel = el(`<select aria-label="Org">${orgs.map(o =>
    `<option value="${esc(o)}">${esc(o)}</option>`).join("")}</select>`);
  if (orgId) orgSel.value = orgId;
  const cg = await api(`/v1/clusters?org_id=${encodeURIComponent(orgSel.value)}`);
  const clusters = (cg.body || {}).clusters || [];
  const clSel = el(`<select aria-label="Cluster"><option value="">all clusters</option>${
    clusters.map(c => `<option value="${esc(c.cluster_id)}">${esc(c.cluster_id)}</option>`).join("")
  }</select>`);
  if (clusterId) clSel.value = clusterId;
  const kindSel = el(`<select aria-label="Kind"><option value="">all kinds</option>
    <option>record.committed</option><option>approval.granted</option>
    <option>gap.marker</option></select>`);
  if (kind) kindSel.value = kind;
  const bar = el(`<div style="display:flex;gap:8px;margin:12px 0"></div>`);
  bar.appendChild(orgSel); bar.appendChild(clSel); bar.appendChild(kindSel);
  wrap.appendChild(bar);
  const body = el("<div></div>"); wrap.appendChild(body);
  orgSel.addEventListener("change", () => egressView(orgSel.value));
  clSel.addEventListener("change", () => egressView(orgSel.value, clSel.value || undefined, kindSel.value || undefined));
  kindSel.addEventListener("change", () => egressView(orgSel.value, clSel.value || undefined, kindSel.value || undefined));

  let url = `/v1/events?org_id=${encodeURIComponent(orgSel.value)}`;
  if (clSel.value) url += `&cluster_id=${encodeURIComponent(clSel.value)}`;
  if (kindSel.value) url += `&kind=${encodeURIComponent(kindSel.value)}`;
  const r = await api(url);
  if (r.status === 401) return gate(r);
  if (r.status !== 200) { body.innerHTML = `<p class="err">${esc(errText(r))}</p>`; main.innerHTML = ""; main.appendChild(wrap); return; }

  // Buffer-state banner: derived from counters the plane honestly sees.
  if (r.body.gap_markers > 0) {
    const b = el(`<section class="card"><p>${statusPill("saturated")}
      <b>${r.body.gap_markers} gap marker(s)</b>: the SDK buffer dropped
      events in this window. Counts in this stream are under-counted;
      reconcile before treating them as billing truth.</p></section>`);
    body.appendChild(b);
  } else if (r.body.quarantined_pending > 0) {
    body.appendChild(el(`<section class="card"><p>${statusPill("held")}
      ${r.body.quarantined_pending} pending event(s) past the quarantine
      bound: held until markers arrive.</p></section>`));
  } else {
    body.appendChild(el(`<section class="card"><p>${statusPill("draining")}
      Stream healthy: no gaps, nothing held.</p></section>`));
  }

  const rows = r.body.events || [];
  if (!rows.length) {
    body.appendChild(el("<p class='mut'>Buffer empty: all events flushed.</p>"));
  } else {
    body.appendChild(el(`<table><thead><tr><th>occurred</th><th>kind</th>
      <th>state</th><th>event</th><th>cluster</th><th>seq</th><th>payload</th>
      </tr></thead><tbody>${
      rows.map(e => `<tr><td class="mut">${esc(e.occurred_at)}</td>
        <td class="mono">${esc(e.kind)}</td><td>${statusPill(e.state)}</td>
        <td class="mono">${esc(e.event_uuid.slice(0, 8))}…</td>
        <td class="mono">${esc(e.cluster_id)}</td>
        <td>${e.record_seq ?? "–"}</td>
        <td class="mono mut">${esc(JSON.stringify(e.payload || {}).slice(0, 80))}</td>
      </tr>`).join("")}</tbody></table>`));
  }
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Boot / gates ---------- */
function gate(res) {
  const code = (res.body || {}).error_code;
  if (code === "SESSION_EXPIRED") return loginView("expired");
  return loginView("required");
}

async function render() {
  if (nav === "keys") return keysView();
  if (nav === "pull") return pullView();
  if (nav === "audit") return auditView();
  if (nav === "team") return teamView();
  if (nav === "actuate") return actuateView();
  if (nav === "billing") return billingView();
  if (nav === "quarantine") return quarantineView();
  if (nav === "approvals") return approvalsView();
  if (nav === "egress") return egressView();
  if (nav === "connect") return connectView();
  if (nav === "alerts") return alertsView();
  if (nav === "settings") return settingsView();
  return fleetView();
}

/* ---------- Alerts (§5.3 triage) ---------- */
async function alertsView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const r = await api("/v1/alerts");
  if (r.status === 401) return gate(r);
  if (r.status !== 200) { main.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return; }
  const alerts = r.body.alerts || [];
  const wrap = el("<div><h1>Alerts</h1></div>");
  if (!alerts.length) {
    wrap.appendChild(el(`<p class="mut">No alerts: conditions evaluated are
      gap markers, quarantine backlog, approval TTL &lt;120s, pull loss,
      stale clusters, billing failures.</p>`));
  } else {
    const tbl = el(`<table><thead><tr><th>condition</th><th>cluster</th>
      <th>org</th><th>detail</th><th>state</th><th>fired</th><th></th></tr></thead>
      <tbody></tbody></table>`);
    const tb = tbl.querySelector("tbody");
    for (const a of alerts) {
      const tr = el(`<tr><td>${statusPill(a.condition)}</td>
        <td class="mono">${esc(a.cluster_id || "–")}</td>
        <td class="mono">${esc(a.org_id || "–")}</td>
        <td>${esc(a.detail)}</td><td>${statusPill(a.state)}</td>
        <td class="mono">${esc(ago(a.fired_at))}</td><td></td></tr>`);
      const cell = tr.lastElementChild;
      const go = el(`<button class="act">Open</button>`);
      go.addEventListener("click", () => {
        if (a.deep_link === "cluster" && a.cluster_id) drill(a.cluster_id);
        else if (a.deep_link === "egress") { nav = "egress"; render(); }
        else if (a.deep_link === "approvals") { nav = "approvals"; render(); }
        else if (a.deep_link === "billing") { nav = "billing"; render(); }
      });
      cell.appendChild(go);
      if (a.state === "open") {
        const ack = el(`<button class="act" style="margin-left:.4rem;opacity:.7">Ack</button>`);
        ack.addEventListener("click", async () => {
          const ar = await api(`/v1/alerts/${encodeURIComponent(a.alert_id)}/ack`,
            { method: "POST" });
          if (ar.status === 200) alertsView();
        });
        cell.appendChild(ack);
      }
      tb.appendChild(tr);
    }
    wrap.appendChild(tbl);
  }
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Settings (§4.11) ---------- */
async function settingsView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const wrap = el("<div><h1>Settings</h1></div>");
  // operator profile + session
  wrap.appendChild(el(`<section class="card" style="cursor:default">
    <h2>Operator</h2>
    <p>${esc(me.email)} · ${statusPill(me.role)}</p>
    <p class="mut">Server-side session: idle 12h, absolute 7d. Role changes
    revoke sessions.</p></section>`));
  // data residency (§7.2): honest display of the local store
  wrap.appendChild(el(`<section class="card" style="cursor:default">
    <h2>Data residency</h2>
    <p class="mut">Self-hosted: governance metadata stays in this deployment's
    store (SQLite/Postgres per PLANE_DSN). Raw snapshots never leave the
    customer VPC (§7.4 redacted-minimal pull envelope).</p></section>`));
  // alert destinations (owner-only per §7.3)
  if (me.role === "owner") {
    const dsec = el(`<section class="card" style="cursor:default">
      <h2>Alert destinations</h2><div id="dest-list"></div>
      <form id="dest-add"><label>Webhook URL (https only: §7.3 SSRF rules)
        <input name="url" required placeholder="https://hooks.example.dev/x"></label>
      <button class="act" type="submit">Add destination</button>
      <p class="mut" id="dest-msg"></p></form></section>`);
    wrap.appendChild(dsec);
    const list = dsec.querySelector("#dest-list");
    const msg = dsec.querySelector("#dest-msg");
    async function dests() {
      const r = await api("/v1/alerts/destinations");
      if (r.status !== 200) { list.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return; }
      const ds = r.body.destinations || [];
      list.innerHTML = ds.length ? "" : `<p class="mut">No destinations;
        alerts render here and on the Alerts view only.</p>`;
      for (const d of ds) {
        const row = el(`<p class="mono" style="font-size:.85rem">
          ${statusPill(d.enabled ? "enabled" : "disabled")} ${esc(d.url)} </p>`);
        const tog = el(`<button class="act">${d.enabled ? "Disable" : "Enable"}</button>`);
        tog.addEventListener("click", async () => {
          await api(`/v1/alerts/destinations/${d.dest_id}/toggle`, { method: "POST" });
          dests();
        });
        const del = el(`<button class="act" style="margin-left:.4rem;opacity:.7">Remove</button>`);
        del.addEventListener("click", async () => {
          await api(`/v1/alerts/destinations/${d.dest_id}`, { method: "DELETE" });
          dests();
        });
        row.appendChild(tog); row.appendChild(del);
        list.appendChild(row);
      }
    }
    dsec.querySelector("#dest-add").addEventListener("submit", async (e) => {
      e.preventDefault();
      const url = new FormData(e.target).get("url");
      const r = await api("/v1/alerts/destinations",
        { method: "POST", body: JSON.stringify({ url }) });
      if (r.status === 200) { e.target.reset(); msg.textContent = ""; dests(); }
      else msg.innerHTML = `<span class="err">${esc(errText(r))}</span>`;
    });
    dests();
    // danger zone (§7.2)
    const dz = el(`<section class="card" style="cursor:default;border-color:var(--err)">
      <h2>Danger zone</h2>
      <p class="mut">Delete an org's tenant data: ingest events, keys, pull
      registrations + credentials, actuate grants, alerts. Audit-logged as
      <code>tenant.delete</code>. Irreversible.</p>
      <form id="dz-form"><label>Org id to delete
        <input name="org_id" required></label>
      <label>Type the org id to confirm
        <input name="confirm" required></label>
      <button class="danger" type="submit">Delete org data</button>
      <p id="dz-msg"></p></form></section>`);
    wrap.appendChild(dz);
    dz.querySelector("#dz-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const r = await api("/v1/admin/delete-org-data", { method: "POST",
        body: JSON.stringify({ org_id: fd.get("org_id"), confirm: fd.get("confirm") }) });
      const m = dz.querySelector("#dz-msg");
      m.innerHTML = r.status === 200
        ? `<span class="mut">deleted: ${esc(JSON.stringify(r.body.deleted))}</span>`
        : `<span class="err">${esc(errText(r))}</span>`;
    });
  } else {
    wrap.appendChild(el(`<p class="mut">Alert destinations and the danger
      zone are owner-only (§7.3).</p>`));
  }
  // audit export
  wrap.appendChild(el(`<p><a class="mono" href="/v1/audit?limit=1000" download
    style="color:var(--acc-ink)">Export operator audit log →</a></p>`));
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Keyboard map (§5.10, D34) ---------- */
function typing() {
  const t = document.activeElement;
  return t && /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName);
}
function kbdRows() {
  return [...document.querySelectorAll("tbody tr, .card[data-cl]")];
}
function selRow() { return document.querySelector(".kbd-sel"); }
function moveSel(dir) {
  const rows = kbdRows();
  if (!rows.length) return;
  const cur = rows.indexOf(selRow());
  const next = cur < 0 ? (dir > 0 ? 0 : rows.length - 1)
    : Math.min(rows.length - 1, Math.max(0, cur + dir));
  if (selRow()) selRow().classList.remove("kbd-sel");
  rows[next].classList.add("kbd-sel");
  rows[next].scrollIntoView({ block: "nearest" });
}

let palette = null;
async function openPalette() {
  closeOverlays();
  const [cl, og] = await Promise.all([api("/v1/clusters"), api("/v1/orgs")]);
  if (cl.status !== 200 || og.status !== 200) return;
  const items = [];
  for (const c of cl.body.clusters || [])
    items.push({ label: "cluster " + c.cluster_id, go: () => drill(c.cluster_id) });
  for (const o of og.body.orgs || [])
    for (const c of o.clusters)
      items.push({ label: o.org_id + " → " + c,
        go: () => drill(c) });
  const views = ["fleet", "approvals", "keys", "pull", "actuate",
    "billing", "team", "audit", "quarantine", "egress", "connect"];
  for (const v of views) items.push({ label: "view " + v,
    go: () => { nav = v; render(); } });
  palette = el(`<div class="kpal" role="dialog" aria-label="Command palette">
    <div><input type="text" placeholder="clusters, orgs, views&hellip;"
      aria-label="Search" style="width:100%">
    <ul style="margin:.6rem 0 0;padding:0"></ul></div></div>`);
  const input = palette.querySelector("input"), ul = palette.querySelector("ul");
  let pick = 0;
  function list(q) {
    const hits = items.filter(i => i.label.toLowerCase().includes(q)).slice(0, 12);
    ul.innerHTML = "";
    hits.forEach((it, i) => {
      const li = el(`<li class="${i === pick ? "on" : ""}">${esc(it.label)}</li>`);
      li.addEventListener("click", () => { closeOverlays(); it.go(); });
      li._go = it.go; ul.appendChild(li);
    });
  }
  input.addEventListener("input", () => { pick = 0; list(input.value.toLowerCase()); });
  input.addEventListener("keydown", (e) => {
    const lis = [...ul.children];
    if (e.key === "ArrowDown" || e.key === "j" && e.ctrlKey) { pick = Math.min(pick + 1, lis.length - 1); list(input.value.toLowerCase()); }
    else if (e.key === "ArrowUp" || e.key === "k" && e.ctrlKey) { pick = Math.max(pick - 1, 0); list(input.value.toLowerCase()); }
    else if (e.key === "Enter" && lis[pick]) { closeOverlays(); lis[pick]._go(); }
    else if (e.key === "Escape") closeOverlays();
    else return;
    e.preventDefault(); e.stopPropagation();
  });
  palette.addEventListener("click", (e) => { if (e.target === palette) closeOverlays(); });
  document.body.appendChild(palette); list(""); input.focus();
}

function closeOverlays() {
  if (palette) { palette.remove(); palette = null; }
  const m = document.querySelector(".kpal"); if (m) m.remove();
}

/* Cmd+Z: rollback preview (§5.10; preview always available to render,
   actuation pull-gated). §5.6: side-by-side JSON, field table fallback. */
async function previewModal(ik) {
  if (!ik) return;
  closeOverlays();
  const grants = curPull
    ? await api(`/v1/actuate/clusters/${encodeURIComponent(curCluster)}/grants`)
    : { status: 0 };
  const cover = grants.status === 200 && (grants.body.grants || []).find(
    g => g.status === "active" && (g.allowed_actions || []).includes("rollback.preview"));
  const box = el(`<div class="kpal" role="dialog" aria-label="Rollback preview">
    <div><h2 style="margin-top:0">Rollback preview
      <span class="mono mut" style="font-size:.75em">${esc(ik)}</span></h2>
      <div id="pv-body"><p class="mut">Loading&hellip;</p></div>
      <p><button class="act" id="pv-close">Close</button></p></div></div>`);
  box.querySelector("#pv-close").addEventListener("click", closeOverlays);
  box.addEventListener("click", (e) => { if (e.target === box) closeOverlays(); });
  document.body.appendChild(box);
  const body = box.querySelector("#pv-body");
  if (!cover) {
    body.innerHTML = `<p class="mut">Preview unavailable: rollback previews are
      pull-gated: this cluster is ${curPull ? "pull " + esc(curPull.status)
        : "push topology"} and has no active <code>rollback.preview</code>
      grant.</p>`;
    return;
  }
  const r = await api(`/v1/actuate/clusters/${encodeURIComponent(curCluster)}/invoke`,
    { method: "POST", body: JSON.stringify({ action: "rollback.preview", target: ik }) });
  if (r.status !== 200) {
    body.innerHTML = `<p class="err">${esc(errText(r))}</p>`; return;
  }
  const prev = r.body.result || r.body;
  const pre = prev.pre_state_snapshot ?? prev.snapshot ?? null;
  const post = prev.proposed ?? prev.post_state ?? prev.payload ?? null;
  if (pre && post && typeof pre === "object" && typeof post === "object") {
    body.innerHTML = `<div class="diff">
      <div><p class="mut">before</p><pre>${esc(JSON.stringify(pre, null, 2))}</pre></div>
      <div><p class="mut">after</p><pre>${esc(JSON.stringify(post, null, 2))}</pre></div>
    </div>`;
  } else {
    const rows = Object.entries(prev.preview || prev).filter(([, v]) =>
      typeof v !== "object" || v === null).slice(0, 20);
    body.innerHTML = `<p><span class="pill"><span class="dot warn"></span>
      non-JSON snapshot</span></p>
      <table><tbody>${rows.map(([k, v]) =>
        `<tr><td class="mono">${esc(String(k))}</td><td>${esc(String(v))}</td></tr>`).join("")}
      </tbody></table>`;
  }
}

document.addEventListener("keydown", (e) => {
  const meta = e.metaKey || e.ctrlKey;
  if (meta && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); return; }
  if (e.key === "Escape") { closeOverlays(); return; }
  if (typing() || meta || e.altKey) return;
  if (e.key === "/" ) {
    const f = document.querySelector("input:not([type=checkbox]):not([type=password])");
    if (f) { e.preventDefault(); f.focus(); }
    return;
  }
  if (e.key === "j" || e.key === "J") { moveSel(1); return; }
  if (e.key === "k" || e.key === "K") { moveSel(-1); return; }
  if (e.key === "Enter") {
    const r = selRow();
    if (r && r.dataset && r.dataset.cl) drill(r.dataset.cl);
    return;
  }
});
/* Cmd+Z (rollback preview) binds separately: the main handler returns early
   on meta chords. */
document.addEventListener("keydown", (e) => {
  if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "z") return;
  const r = selRow();
  if (r && r.dataset && r.dataset.ik) { e.preventDefault(); previewModal(r.dataset.ik); }
});

(async function boot() {
  const r = await api("/v1/auth/me");
  if (r.status !== 200) return gate(r);
  me = r.body.operator;
  if (me.must_rotate) return rotateView();
  render();
})();
</script>
</body>
</html>
"""


def create_console_router() -> APIRouter:
    router = APIRouter()

    @router.get("/console/fonts/{name}", include_in_schema=False)
    async def console_font(name: str) -> Response:
        if name not in _FONT_FILES:
            return Response(status_code=404)
        data = (
            _pkg_files("agent_native_control_plane")
            .joinpath("fonts", name)
            .read_bytes()
        )
        return Response(
            content=data,
            media_type="font/woff2",
            headers={
                "Cache-Control": "public, max-age=31536000, immutable",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/console", include_in_schema=False)
    async def console() -> Response:
        return Response(
            content=_PAGE.replace("__PLANE_VERSION__", __version__),
            media_type="text/html",
            headers={
                "Content-Security-Policy": _CSP,
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "no-referrer",
                "Cache-Control": "no-store",
            },
        )

    return router


__all__ = ["create_console_router"]
