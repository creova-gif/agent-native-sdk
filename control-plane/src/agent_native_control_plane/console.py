"""Zero-build operator console shell (T11b.5, spec §4 view inventory).

``GET /console`` serves a single self-contained HTML page; all data comes
from the session-authed JSON API (same-origin ``fetch`` carries the
``ans_session`` cookie). No build step, no external assets — the CSP is
``default-src 'none'`` + inline script/style, matching the SDK's
governance-console posture.

Views implemented (spec §4): Login (§4.1 incl. session-expired
interstitial + lockout envelope), Fleet grid (§4.3) with the
empty-fleet connect panel (§4.2 lite — org-key mint + copy-once warning),
Records drill (§4.6 paging), Org Keys (§4.7 mint/list for
owner/operator; hidden for auditor), forced-rotation gate, and
logout. Approvals/Billing views follow with their backing surfaces.
"""

from __future__ import annotations

from typing import Final

from fastapi import APIRouter, Response

_CSP: Final[str] = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "connect-src 'self'; "
    "img-src 'self' data:; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'self'"
)

_PAGE: Final[str] = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AgentNative Control Plane</title>
<style>
:root { color-scheme: light dark; --acc:#2563eb; --err:#b91c1c; --ok:#047857;
  --mut:#6b7280; --bd:#d1d5db; }
* { box-sizing: border-box; }
body { margin:0; font-family: ui-sans-serif, system-ui, sans-serif;
  max-width: 72rem; margin-inline:auto; padding:1rem; }
h1 { font-size:1.4rem; } h2 { font-size:1.1rem; }
nav { display:flex; gap:.5rem; align-items:center; border-bottom:1px solid var(--bd);
  padding-bottom:.75rem; margin-bottom:1rem; flex-wrap:wrap; }
nav button { background:none; border:none; padding:.4rem .7rem; cursor:pointer;
  border-radius:.375rem; font:inherit; color:inherit; }
nav button[aria-current] { background:var(--acc); color:#fff; }
nav .sp { flex:1; }
.badge { font-size:.75rem; border:1px solid var(--bd); border-radius:999px;
  padding:.15rem .6rem; color:var(--mut); }
.card { border:1px solid var(--bd); border-radius:.5rem; padding:1rem;
  margin-bottom:.75rem; cursor:pointer; }
.card:hover { border-color:var(--acc); }
.grid { display:grid; grid-template-columns:repeat(auto-fill,minmax(20rem,1fr)); gap:.75rem; }
table { width:100%; border-collapse:collapse; font-size:.85rem; }
th, td { text-align:left; padding:.4rem .5rem; border-bottom:1px solid var(--bd);
  vertical-align:top; word-break:break-all; }
th { color:var(--mut); font-weight:600; }
input, select { padding:.45rem .6rem; border:1px solid var(--bd); border-radius:.375rem;
  font:inherit; width:100%; margin-bottom:.5rem; background:transparent; color:inherit; }
button.act { background:var(--acc); border:none; color:#fff; padding:.5rem 1rem;
  border-radius:.375rem; cursor:pointer; font:inherit; }
button.act:disabled { opacity:.5; cursor:default; }
.mut { color:var(--mut); } .err { color:var(--err); } .ok { color:var(--ok); }
.mono { font-family: ui-monospace, monospace; font-size:.8rem; }
.secret-box { border:1px dashed var(--err); border-radius:.375rem; padding:.75rem;
  margin:.5rem 0; }
.notice { border-left:3px solid var(--acc); padding:.5rem .75rem; margin:.75rem 0;
  background: color-mix(in srgb, var(--acc) 8%, transparent); }
.warn { border-left-color: var(--err); background: color-mix(in srgb, var(--err) 8%, transparent); }
[hidden] { display:none !important; }
.sr-only { position:absolute; width:1px; height:1px; overflow:hidden; clip:rect(0 0 0 0); }
</style>
</head>
<body>
<h1 class="sr-only">AgentNative Control Plane</h1>
<div id="app" aria-live="polite">Loading&hellip;</div>
<script>
"use strict";
const app = document.getElementById("app");
let me = null, nav = "fleet";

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
  let t = (b.error_code || res.status) + " — " + (b.message || "request failed");
  if (b.retry_after_seconds) t += " (retry in " + b.retry_after_seconds + "s)";
  return t;
}
function esc(s) { const d = document.createElement("div"); d.textContent = s == null ? "" : String(s); return d.innerHTML; }
function el(html) { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstChild; }

/* ---------- Chrome ---------- */
function shell(inner) {
  app.innerHTML = "";
  const n = el(`<nav aria-label="Primary">
    <strong>Control Plane</strong>
    <button data-v="fleet" aria-current="page">Fleet</button>
    <button data-v="keys">Org Keys</button>
    <button data-v="pull">Pull Topology</button>
    <button data-v="audit">Audit</button>
    <button data-v="quarantine">Quarantine</button>
    <button data-v="actuate">Actuate</button>
    <button data-v="team">Team</button>
    <span class="sp"></span>
    <span class="badge" id="role-badge"></span>
    <button data-v="logout">Log out</button></nav>`);
  const keysBtn = n.querySelector('[data-v="keys"]');
  const pullBtn = n.querySelector('[data-v="pull"]');
  const teamBtn = n.querySelector('[data-v="team"]');
  const actBtn = n.querySelector('[data-v="actuate"]');
  if (me && me.role === "auditor") { keysBtn.hidden = true; pullBtn.hidden = true; actBtn.hidden = true; }
  if (me && me.role !== "owner") teamBtn.hidden = true;
  n.querySelector('[data-v="logout"]').addEventListener("click", async () => {
    await api("/v1/auth/logout", { method: "POST" }); location.reload();
  });
  n.querySelector('[data-v="fleet"]').addEventListener("click", () => { nav = "fleet"; render(); });
  keysBtn.addEventListener("click", () => { nav = "keys"; render(); });
  pullBtn.addEventListener("click", () => { nav = "pull"; render(); });
  n.querySelector('[data-v="audit"]').addEventListener("click", () => { nav = "audit"; render(); });
  teamBtn.addEventListener("click", () => { nav = "team"; render(); });
  n.querySelector('[data-v="actuate"]').addEventListener("click", () => { nav = "actuate"; render(); });
  n.querySelector('[data-v="quarantine"]').addEventListener("click", () => { nav = "quarantine"; render(); });
  n.querySelector("#role-badge").textContent = me ? me.email + " · " + me.role : "";
  app.appendChild(n);
  const main = el(`<main id="view"></main>`);
  main.appendChild(inner);
  app.appendChild(main);
  return main;
}

/* ---------- Login / rotate ---------- */
function loginView(kind) {
  app.innerHTML = "";
  const v = el(`<main class="card" style="max-width:26rem;margin:4rem auto;cursor:default">
    <h1 style="font-size:1.2rem">Control Plane sign-in</h1>
    <p id="li-note" class="mut"></p>
    <form id="lf">
      <label>Email <input name="email" type="email" required autocomplete="username"></label>
      <label>Secret <input name="secret" type="password" required autocomplete="current-password"></label>
      <button class="act" type="submit">Sign in</button>
    </form>
    <p id="li-err" class="err" role="alert"></p></main>`);
  const note = v.querySelector("#li-note");
  if (kind === "expired") note.textContent = "Your session expired — sign in again to continue.";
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
  const v = el(`<main class="card" style="max-width:26rem;margin:4rem auto;cursor:default">
    <h1 style="font-size:1.2rem">Rotate credential</h1>
    <p class="warn notice">This credential must be rotated before continuing —
    an admin-held secret does not authorize work.</p>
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
        `<div class="secret-box"><p><strong>New secret — copy once, it cannot be retrieved again.</strong></p>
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
  const wrap = el("<div></div>");
  if (!clusters.length) {
    wrap.appendChild(el(`<section class="notice" aria-label="Connect a cluster">
      <h2>Connect your first cluster</h2>
      <ol><li>Mint a per-org ingestion key below (copy-once).</li>
      <li>Set it on the SDK: <span class="mono">AGENT_SDK_EGRESS_KEY</span> +
      <span class="mono">AGENT_SDK_EGRESS_URL</span>.</li>
      <li>The cluster card appears when the first egress batch lands.</li></ol>
      ${me.role === "auditor" ? "<p class='mut'>Auditors cannot mint keys — ask an owner/operator.</p>" : ""}
      </section>`));
    if (me.role !== "auditor") wrap.appendChild(mintPanel("org-a"));
  } else {
    const g = el(`<div class="grid" role="list"></div>`);
    for (const c of clusters) {
      g.appendChild(el(`<div class="card" role="listitem" tabindex="0"
        data-cl="${esc(c.cluster_id)}">
        <h2 class="mono" style="font-size:1rem">${esc(c.cluster_id)}</h2>
        <p class="mut">${esc(c.cluster_instance_id)}</p>
        <p>${c.committed_records} records · ${c.events_total} events
        ${c.pending_quarantined ? ` · <span class="err">${c.pending_quarantined} quarantined</span>` : ""}</p>
        <p class="mut">${esc(c.last_event_at || "no events yet")}</p></div>`));
    }
    g.addEventListener("click", (e) => {
      const card = e.target.closest("[data-cl]"); if (card) drill(card.dataset.cl);
    });
    g.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { const card = e.target.closest("[data-cl]"); if (card) drill(card.dataset.cl); }
    });
    wrap.appendChild(el("<h2>Clusters</h2>")); wrap.appendChild(g);
    wrap.appendChild(el(`<h2>Orgs</h2><table><thead><tr><th>org_id</th><th>records</th>
      <th>events</th><th>clusters</th></tr></thead><tbody>${
      orgs.map(o => `<tr><td class="mono">${esc(o.org_id)}</td><td>${o.committed_records}</td>
        <td>${o.events_total}</td><td class="mono">${esc(o.clusters.join(", "))}</td></tr>`).join("")
      }</tbody></table>`));
  }
  main.innerHTML = ""; main.appendChild(wrap);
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
    out.innerHTML = `<div class="secret-box"><p><strong>Copy-once — this key
      cannot be retrieved again.</strong> Scope it to
      <span class="mono">X-Org-Id: ${esc(r.body.org_id || "")}</span>.</p>
      <p class="mono">${esc(r.body.secret)}</p></div>`;
  });
  return p;
}

/* ---------- Records drill ---------- */
async function drill(clusterId) {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  // records are org-scoped — resolve which orgs this cluster reports (§4.6)
  const og = await api("/v1/orgs");
  if (og.status === 401) return gate(og);
  if (og.status !== 200) { main.innerHTML = `<p class="err">${esc(errText(og))}</p>`; return; }
  const mine = og.body.orgs.filter(o => o.clusters.includes(clusterId));
  if (!mine.length) {
    main.innerHTML = `<p class="mut">Cluster <span class="mono">${esc(clusterId)}</span> has no org data yet.</p>`;
    return;
  }
  let org = mine[0].org_id;
  const back = el(`<p><button class="act" id="bk">&larr; Fleet</button>
    <button class="act" id="more" style="margin-left:.5rem">Load more</button></p>`);
  const head = el(`<h2>Records — <span class="mono">${esc(clusterId)}</span></h2>`);
  const selWrap = el("<p></p>");
  if (mine.length > 1) {
    const sel = el(`<label>Org <select id="osel">${
      mine.map(o => `<option value="${esc(o.org_id)}">${esc(o.org_id)}</option>`).join("")
    }</select></label>`);
    sel.querySelector("#osel").addEventListener("change", (e) => {
      org = e.target.value; since = 0; tbl.querySelector("tbody").innerHTML = ""; load();
    });
    selWrap.appendChild(sel);
  }
  let since = 0;
  const tbl = el(`<table><thead><tr><th>seq</th><th>org</th><th>kind</th><th>state</th>
    <th>idempotency_key</th></tr></thead><tbody></tbody></table>`);
  const status = el("<p class='mut'></p>");
  back.querySelector("#bk").addEventListener("click", () => { nav = "fleet"; render(); });
  back.querySelector("#more").addEventListener("click", load);
  main.innerHTML = ""; main.appendChild(back); main.appendChild(head);
  main.appendChild(selWrap); main.appendChild(tbl); main.appendChild(status);
  async function load() {
    const r = await api("/v1/records?org_id=" + encodeURIComponent(org)
      + "&cluster_id=" + encodeURIComponent(clusterId)
      + "&limit=50&since_seq=" + since);
    if (r.status === 401) return gate(r);
    if (r.status !== 200) { status.innerHTML = `<span class="err">${esc(errText(r))}</span>`; return; }
    const tb = tbl.querySelector("tbody");
    for (const x of r.body.records) tb.appendChild(el(`<tr><td>${x.record_seq ?? ""}</td>
      <td class="mono">${esc(x.org_id)}</td><td>${esc(x.kind)}</td>
      <td>${esc(x.state)}</td><td class="mono">${esc(x.idempotency_key || "")}</td></tr>`));
    since = r.body.next_since_seq || since;
    status.textContent = r.body.quarantined_pending
      ? r.body.quarantined_pending + " event(s) pending in quarantine (recent ingest)" : "";
    if (!r.body.next_since_seq) back.querySelector("#more").disabled = true;
  }
  await load();
}

/* ---------- Keys ---------- */
async function keysView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const r = await api("/v1/keys");
  if (r.status === 401) return gate(r);
  if (r.status === 403) { main.innerHTML = `<p class="err" role="alert">${esc(errText(r))}</p>`; return; }
  if (r.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(r))}</p>`; return; }
  const wrap = el("<div><h2>Org keys</h2></div>");
  wrap.appendChild(el(`<table><thead><tr><th>key_id</th><th>org</th><th>scopes</th>
    <th>created</th><th>revoked</th></tr></thead><tbody>${
    r.body.keys.map(k => `<tr><td class="mono">${esc(k.key_id)}</td><td class="mono">${esc(k.org_id)}</td>
      <td>${esc((k.scopes || []).join(", "))}</td><td>${esc(k.created_at)}</td>
      <td>${esc(k.revoked_at || "—")}</td></tr>`).join("")}</tbody></table>`));
  if (me.role !== "auditor") wrap.appendChild(mintPanel(""));
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Pull topology ---------- */
async function pullView() {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const r = await api("/v1/pull/clusters");
  if (r.status === 401) return gate(r);
  if (r.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(r))}</p>`; return; }
  const wrap = el("<div><h2>Pull clusters</h2></div>");
  const pcs = r.body.pull_clusters || [];
  if (!pcs.length) {
    wrap.appendChild(el(`<section class="notice"><p class="mut">No pull clusters
      registered. Pull mode is for clusters that can't reach the plane — register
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
        <td>${esc(p.status)}</td><td>${p.since_seq}</td>
        <td class="mut">${esc(p.last_polled_at || "never")}</td>
        <td class="${p.last_error ? "err" : "mut"}">${esc(p.last_error || "—")}</td>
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
  const wrap = el("<div><h2>Operator audit</h2></div>");
  const rows = r.body.audit || [];
  if (!rows.length) {
    wrap.appendChild(el("<p class='mut'>No audit entries yet.</p>"));
  } else {
    wrap.appendChild(el(`<table><thead><tr><th>seq</th><th>occurred_at</th>
      <th>actor</th><th>action</th><th>target</th><th>org</th><th>detail</th>
      </tr></thead><tbody>${
      rows.map(a => `<tr><td>${a.seq}</td><td class="mut">${esc(a.occurred_at)}</td>
        <td class="mono">${esc(a.actor)}</td><td class="mono">${esc(a.action)}</td>
        <td class="mono">${esc(a.target)}</td><td class="mono">${esc(a.org_id || "—")}</td>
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
  const wrap = el("<div><h2>Operators</h2></div>");
  const tbl = el(`<table><thead><tr><th>email</th><th>role</th><th>state</th>
    <th>created</th><th>actions</th></tr></thead><tbody></tbody></table>`);
  const tb = tbl.querySelector("tbody");
  for (const o of r.body.operators || []) {
    const row = el(`<tr><td class="mono">${esc(o.email)}</td>
      <td>${esc(o.role)}</td>
      <td>${o.disabled_at ? "<span class='err'>disabled</span>" : (o.must_rotate ? "<span class='mut'>pending rotation</span>" : "active")}</td>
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
    <p class="mut">Copy-once — the invitee must rotate on first login.</p>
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
    out.innerHTML = `<div class="secret-box"><p><strong>Copy-once — this secret cannot be retrieved again.</strong></p>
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
  const wrap = el("<div><h2>Actuate grants</h2></div>");
  if (!clusters.length) {
    wrap.appendChild(el(`<section class="notice"><p class="mut">No pull clusters —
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
        <td>${esc(g.status)}${g.revoked_at ? " <span class='mut'>@ " + esc(g.revoked_at) + "</span>" : ""}</td>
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
      const res = await api(`/v1/actuate/clusters/${encodeURIComponent(sel.value)}/invoke`,
        { method: "POST", body: JSON.stringify({ action, target }) });
      out.innerHTML = `<pre class="mono">${esc(JSON.stringify(res.body, null, 2))}</pre>`;
    });
    body.appendChild(inv);
  }
  await grantTable();
  main.innerHTML = ""; main.appendChild(wrap);
}

/* ---------- Quarantine ---------- */
async function quarantineView(orgId) {
  const main = shell(el("<div><p class='mut'>Loading&hellip;</p></div>"));
  const og = await api("/v1/orgs");
  if (og.status === 401) return gate(og);
  if (og.status !== 200) { main.innerHTML = `<p class="err" role="alert">${esc(errText(og))}</p>`; return; }
  const orgs = (og.body.orgs || []).map(o => o.org_id);
  const wrap = el("<div><h2>Quarantined events</h2></div>");
  if (!orgs.length) {
    wrap.appendChild(el("<p class='mut'>No orgs yet.</p>"));
    main.innerHTML = ""; main.appendChild(wrap); return;
  }
  wrap.appendChild(el(`<p class="mut">PENDING events older than the quarantine
    window — held until their egress stream reaches a terminal state.</p>`));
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
        <td class="mono">${esc(q.idempotency_key || "—")}</td>
        <td class="mono mut">${esc(JSON.stringify(q.payload || {}).slice(0, 120))}</td></tr>`).join("")
      }</tbody></table>`));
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
  if (nav === "quarantine") return quarantineView();
  return fleetView();
}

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

    @router.get("/console", include_in_schema=False)
    async def console() -> Response:
        return Response(
            content=_PAGE,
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
