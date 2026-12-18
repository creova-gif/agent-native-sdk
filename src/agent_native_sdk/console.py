"""Zero-build WCAG 2.1 AA Governance & Inspector Console and redacted tenant inspection payloads."""

from __future__ import annotations

import html
import time
from typing import TYPE_CHECKING, Any, Final

from agent_native_sdk.models import normalize_org_id
from agent_native_sdk.security import redact_sensitive_data
from agent_native_sdk.store import IdempotencyStore, StoredIdempotencyRecord

if TYPE_CHECKING:
    from agent_native_sdk.sdk import AgentNativeSDK


def parse_records_limit(raw_limit: str | None) -> int:
    """Parse optional query limit parameter with safe fallback to 50."""
    if raw_limit is None:
        return 50
    try:
        return int(raw_limit)
    except ValueError:
        return 50


def serialize_redacted_record(record: StoredIdempotencyRecord) -> dict[str, Any]:
    """Serialize an idempotency record with sensitive payloads redacted and lease/header secrets omitted."""
    return {
        "org_id": record.org_id,
        "idempotency_key": record.idempotency_key,
        "transaction_id": record.transaction_id,
        "action_name": record.action_name,
        "method": record.method,
        "path": record.path,
        "request_fingerprint": record.request_fingerprint,
        "request_payload": redact_sensitive_data(record.request_payload),
        "pre_state_snapshot": redact_sensitive_data(record.pre_state_snapshot),
        "status_code": record.status_code,
        "response_body": redact_sensitive_data(record.response_body),
        "response_media_type": record.response_media_type,
        "rolled_back": record.rolled_back,
        "status": record.status,
        "expires_at": record.expires_at,
        "created_at": record.created_at,
    }


def build_records_payload(
    store: IdempotencyStore,
    org_id: str,
    *,
    limit: int = 50,
) -> dict[str, Any]:
    """Build tenant-scoped redacted records response for GET /mcp/records."""
    org = normalize_org_id(org_id)
    records = store.list_recent_records(org_id=org, limit=limit)
    return {
        "org_id": org,
        "records": [serialize_redacted_record(rec) for rec in records],
    }


def _serialize_approval_item(item: dict[str, Any], now: float) -> dict[str, Any]:
    expires_at = float(item["expires_at"])
    return {
        "org_id": str(item["org_id"]),
        "request_fingerprint": str(item["request_fingerprint"]),
        "expires_at": expires_at,
        "created_at": float(item["created_at"]),
        "ttl_remaining_seconds": round(max(0.0, expires_at - now), 1),
    }


def build_approvals_payload(store: IdempotencyStore, org_id: str) -> dict[str, Any]:
    """Build tenant-scoped active dry-run approvals response for GET /mcp/approvals."""
    org = normalize_org_id(org_id)
    now = time.time()
    approvals = store.list_active_approvals(org_id=org)
    return {
        "org_id": org,
        "approvals": [_serialize_approval_item(item, now) for item in approvals],
    }


_CONSOLE_HTML_TEMPLATE: Final[str] = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%%APP_NAME%% — Agent Governance Console</title>
<style>
:root {
  --bg-canvas: #0F172A;
  --bg-card: #1E293B;
  --bg-elevated: #0B1120;
  --border-slate: #334155;
  --text-primary: #F8FAFC;
  --text-secondary: #CBD5E1;
  --accent-sky: #38BDF8;
  --accent-emerald: #10B981;
  --accent-amber: #F59E0B;
  --accent-rose: #F43F5E;
}
*, *::before, *::after {
  box-sizing: border-box;
}
body {
  margin: 0;
  background-color: var(--bg-canvas);
  color: var(--text-primary);
  font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  font-size: 15px;
  line-height: 1.5;
  font-variant-numeric: tabular-nums;
}
.skip-link {
  position: absolute;
  left: 12px;
  top: -64px;
  z-index: 1000;
  background: var(--accent-sky);
  color: var(--bg-canvas);
  font-weight: 700;
  padding: 10px 16px;
  border-radius: 6px;
  text-decoration: none;
  min-height: 40px;
}
.skip-link:focus,
.skip-link:focus-visible {
  top: 12px;
  outline: 2px solid #F8FAFC;
  outline-offset: 2px;
}
a:focus-visible,
button:focus-visible,
input:focus-visible,
select:focus-visible,
textarea:focus-visible,
summary:focus-visible,
pre:focus-visible,
[tabindex]:focus-visible {
  outline: 2px solid #38BDF8;
  outline-offset: 2px;
}
.console-header {
  background: var(--bg-card);
  border-bottom: 1px solid var(--border-slate);
  padding: 16px 24px;
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  justify-content: space-between;
  gap: 16px;
}
.brand-group {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.brand-title {
  margin: 0;
  font-size: 1.25rem;
  font-weight: 700;
  color: var(--text-primary);
}
.badge {
  display: inline-flex;
  align-items: center;
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 0.78rem;
  font-weight: 700;
  letter-spacing: 0.03em;
  text-transform: uppercase;
  border: 1px solid var(--border-slate);
  background: var(--bg-elevated);
  color: var(--text-secondary);
}
.badge-enforcing, .badge-committed {
  border-color: var(--accent-emerald);
  color: #6EE7B7;
}
.badge-shadow, .badge-in-flight {
  border-color: var(--accent-amber);
  color: #FCD34D;
}
.badge-disabled, .badge-rolled-back {
  border-color: var(--accent-rose);
  color: #FDA4AF;
}
.badge-sky {
  border-color: var(--accent-sky);
  color: var(--accent-sky);
}
.header-controls {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 12px;
}
.field-group {
  display: flex;
  flex-direction: column;
  gap: 4px;
}
.field-group label {
  font-size: 0.8rem;
  font-weight: 600;
  color: var(--text-secondary);
}
input, select, textarea {
  background: var(--bg-elevated);
  color: var(--text-primary);
  border: 1px solid var(--border-slate);
  border-radius: 6px;
  padding: 8px 12px;
  min-height: 40px;
  font-size: 0.92rem;
  font-family: inherit;
  font-variant-numeric: tabular-nums;
}
textarea {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.86rem;
  width: 100%;
  resize: vertical;
}
.btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 6px;
  min-height: 40px;
  padding: 8px 16px;
  border-radius: 6px;
  border: 1px solid var(--border-slate);
  background: var(--bg-elevated);
  color: var(--text-primary);
  font-size: 0.9rem;
  font-weight: 600;
  cursor: pointer;
  transition: background-color 120ms ease, border-color 120ms ease;
}
.btn:hover {
  border-color: var(--accent-sky);
}
.btn[aria-busy="true"] {
  opacity: 0.72;
  cursor: progress;
}
.btn-sky {
  background: var(--accent-sky);
  border-color: var(--accent-sky);
  color: var(--bg-canvas);
}
.btn-emerald {
  background: var(--accent-emerald);
  border-color: var(--accent-emerald);
  color: var(--bg-canvas);
}
.btn-rose {
  background: var(--accent-rose);
  border-color: var(--accent-rose);
  color: var(--bg-canvas);
}
.console-nav {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  padding: 10px 24px;
  background: var(--bg-elevated);
  border-bottom: 1px solid var(--border-slate);
}
.console-nav a {
  display: inline-flex;
  align-items: center;
  min-height: 40px;
  padding: 8px 12px;
  border-radius: 6px;
  color: var(--text-secondary);
  text-decoration: none;
  font-weight: 600;
  font-size: 0.9rem;
}
.console-nav a:hover {
  color: var(--text-primary);
  background: var(--bg-card);
}
.status-banner {
  margin: 16px 24px 0;
  padding: 10px 14px;
  border-radius: 6px;
  background: var(--bg-card);
  border: 1px solid var(--border-slate);
  color: var(--text-secondary);
  font-size: 0.9rem;
}
.status-banner[data-tone="error"] {
  border-color: var(--accent-rose);
  color: #FECDD3;
}
.status-banner[data-tone="success"] {
  border-color: var(--accent-emerald);
  color: #A7F3D0;
}
.console-main {
  padding: 16px 24px 40px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 20px;
}
.panel {
  background: var(--bg-card);
  border: 1px solid var(--border-slate);
  border-radius: 10px;
  padding: 20px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.panel-wide {
  grid-column: 1 / -1;
}
.panel h2 {
  margin: 0;
  font-size: 1.08rem;
  color: var(--text-primary);
}
.panel-sub {
  margin: 0;
  color: var(--text-secondary);
  font-size: 0.88rem;
}
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
.kpi-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-slate);
  border-radius: 8px;
  padding: 12px 14px;
}
.kpi-label {
  font-size: 0.78rem;
  color: var(--text-secondary);
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
}
.kpi-value {
  margin-top: 4px;
  font-size: 1.65rem;
  font-weight: 700;
  color: var(--text-primary);
  font-variant-numeric: tabular-nums;
}
.playground-grid {
  display: grid;
  grid-template-columns: minmax(260px, 1fr) minmax(300px, 1.4fr);
  gap: 16px;
}
.catalog-list {
  display: flex;
  flex-direction: column;
  gap: 8px;
  max-height: 360px;
  overflow-y: auto;
}
.catalog-item {
  width: 100%;
  text-align: left;
  justify-content: space-between;
  padding: 10px 12px;
}
.catalog-item[aria-current="true"] {
  border-color: var(--accent-sky);
}
.action-row {
  display: flex;
  flex-wrap: wrap;
  align-items: flex-end;
  gap: 10px;
}
.code-view {
  margin: 0;
  padding: 12px;
  background: var(--bg-elevated);
  border: 1px solid var(--border-slate);
  border-radius: 6px;
  color: var(--text-secondary);
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.82rem;
  overflow-x: auto;
  max-height: 300px;
  white-space: pre-wrap;
  word-break: break-word;
}
.empty-state {
  padding: 18px;
  border: 1px dashed var(--border-slate);
  border-radius: 8px;
  color: var(--text-secondary);
  background: var(--bg-elevated);
}
.data-list {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.record-card {
  background: var(--bg-elevated);
  border: 1px solid var(--border-slate);
  border-radius: 8px;
  padding: 12px 14px;
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.record-header {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  font-size: 0.84rem;
}
details summary {
  cursor: pointer;
  color: var(--accent-sky);
  font-weight: 600;
  padding: 8px 0;
  min-height: 40px;
}
dialog {
  background: var(--bg-card);
  color: var(--text-primary);
  border: 1px solid var(--accent-sky);
  border-radius: 10px;
  padding: 24px;
  max-width: 560px;
  width: calc(100% - 32px);
}
dialog::backdrop {
  background: rgba(15, 23, 42, 0.82);
}
.dialog-actions {
  display: flex;
  justify-content: flex-end;
  gap: 10px;
  margin-top: 18px;
}
@media (max-width: 960px) {
  .console-main {
    grid-template-columns: 1fr;
  }
  .kpi-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .playground-grid {
    grid-template-columns: 1fr;
  }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.01ms !important;
    animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important;
    scroll-behavior: auto !important;
  }
}
</style>
</head>
<body>
<a href="#main-content" class="skip-link">Skip to main content</a>

<header role="banner" class="console-header">
  <div class="brand-group">
    <h1 class="brand-title">%%APP_NAME%%</h1>
    <span class="badge">v%%APP_VERSION%%</span>
    <span id="mode-badge" class="badge badge-%%GATEWAY_MODE%%">mode: %%GATEWAY_MODE%%</span>
  </div>
  <div class="header-controls">
    <div class="field-group">
      <label for="org-id-input">Tenant (X-Org-Id)</label>
      <input id="org-id-input" type="text" value="default" autocomplete="off" spellcheck="false">
    </div>
    <div class="field-group">
      <label for="api-key-input">Bearer / X-API-Key (memory only)</label>
      <input id="api-key-input" type="password" placeholder="Optional API token" autocomplete="off">
    </div>
    <button id="refresh-btn" type="button" class="btn btn-sky" aria-keyshortcuts="r">Refresh (R)</button>
  </div>
</header>

<nav aria-label="Console sections" class="console-nav">
  <a href="#panel-kpis">1. Telemetry &amp; KPIs</a>
  <a href="#panel-playground">2. Dry-Run Playground</a>
  <a href="#panel-approvals">3. Pending Approvals (TTL)</a>
  <a href="#panel-timeline">4. LIFO Record Timeline</a>
</nav>

<div id="status-banner" role="status" aria-live="polite" class="status-banner">
  Governance console ready. Press / to filter actions or R to refresh tenant state.
</div>

<main id="main-content" tabindex="-1" class="console-main">
  <section id="panel-kpis" aria-labelledby="heading-kpis" class="panel">
    <div>
      <h2 id="heading-kpis">Telemetry &amp; Self-Healing KPIs</h2>
      <p class="panel-sub">Live tenant counters from <span class="mono">GET /mcp/diagnostics</span> &amp; <span class="mono">GET /mcp/metrics</span>.</p>
    </div>
    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="kpi-label">total_requests</div>
        <div id="kpi-total_requests" class="kpi-value">0</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">self_healed_count</div>
        <div id="kpi-self_healed_count" class="kpi-value">0</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">dry_runs</div>
        <div id="kpi-dry_runs" class="kpi-value">0</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">idempotent_replays</div>
        <div id="kpi-idempotent_replays" class="kpi-value">0</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">validation_errors</div>
        <div id="kpi-validation_errors" class="kpi-value">0</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-label">rollbacks</div>
        <div id="kpi-rollbacks" class="kpi-value">0</div>
      </div>
    </div>
  </section>

  <section id="panel-approvals" aria-labelledby="heading-approvals" class="panel">
    <div>
      <h2 id="heading-approvals">Pending Dry-Run Approvals (TTL Inspector)</h2>
      <p class="panel-sub">Active tenant approvals from <span class="mono">GET /mcp/approvals</span>.</p>
    </div>
    <div id="approvals-container" class="empty-state">
      No active dry-run approvals for this tenant. Run an X-Dry-Run preview to mint a TTL token.
    </div>
  </section>

  <section id="panel-playground" aria-labelledby="heading-playground" class="panel panel-wide">
    <div>
      <h2 id="heading-playground">Action Catalog &amp; Live Dry-Run Playground</h2>
      <p class="panel-sub">Inspect schemas from <span class="mono">GET /mcp/tools.json</span> and execute via <span class="mono">POST /mcp/rpc</span>.</p>
    </div>
    <div class="playground-grid">
      <div class="field-group">
        <label for="tool-search">Filter Actions (Press /)</label>
        <input id="tool-search" type="search" placeholder="Search action name, method, or path..." aria-keyshortcuts="/">
        <div id="tool-catalog" class="catalog-list" role="list" aria-label="Registered agent actions"></div>
      </div>
      <div class="data-list">
        <div class="field-group">
          <label for="tool-select">Selected Tool</label>
          <select id="tool-select"></select>
        </div>
        <div class="action-row">
          <div class="field-group" style="flex:1">
            <label for="idem-key-input">Idempotency-Key</label>
            <input id="idem-key-input" type="text" autocomplete="off">
          </div>
          <div class="field-group" style="flex:1">
            <label for="tx-id-input">X-Agent-Transaction-Id</label>
            <input id="tx-id-input" type="text" placeholder="Optional tx group" autocomplete="off">
          </div>
        </div>
        <div class="field-group">
          <label for="payload-editor">Arguments Payload (JSON)</label>
          <textarea id="payload-editor" rows="6" spellcheck="false">{}</textarea>
        </div>
        <div class="action-row">
          <button id="dry-run-btn" type="button" class="btn btn-sky" aria-busy="false">Preview (X-Dry-Run: true)</button>
          <button id="live-run-btn" type="button" class="btn btn-emerald" aria-busy="false">Execute Live (tools/call)</button>
          <button id="copy-curl-btn" type="button" class="btn">Copy JSON-RPC cURL</button>
        </div>
        <pre id="playground-output" class="code-view" tabindex="0" aria-label="Execution diff and field hints">Select a tool to inspect examplePayload, planned_changes, state_diff, or field_hints.</pre>
      </div>
    </div>
  </section>

  <section id="panel-timeline" aria-labelledby="heading-timeline" class="panel panel-wide">
    <div>
      <h2 id="heading-timeline">Tenant LIFO Transaction &amp; Record Timeline</h2>
      <p class="panel-sub">Redacted audit log from <span class="mono">GET /mcp/records</span> with non-destructive rollback previews.</p>
    </div>
    <div class="action-row">
      <div class="field-group">
        <label for="status-filter">Status</label>
        <select id="status-filter">
          <option value="ALL">ALL</option>
          <option value="COMMITTED">COMMITTED</option>
          <option value="ROLLED_BACK">ROLLED_BACK</option>
          <option value="IN_FLIGHT">IN_FLIGHT</option>
        </select>
      </div>
      <div class="field-group" style="flex:1;max-width:360px">
        <label for="tx-filter">Filter Tx</label>
        <input id="tx-filter" type="search" placeholder="Filter by transaction_id or key..." autocomplete="off">
      </div>
    </div>
    <div id="records-container" class="empty-state">
      No mutations recorded for this tenant yet.
    </div>
  </section>
</main>

<dialog id="rollback-dialog" aria-labelledby="rollback-dialog-title" aria-describedby="rollback-dialog-desc">
  <h2 id="rollback-dialog-title">Confirm Compensating Rollback</h2>
  <p id="rollback-dialog-desc">This operation will invoke the compensating rollback handler and restore the pre-mutation state snapshot.</p>
  <pre id="rollback-preview-box" class="code-view" tabindex="0" aria-label="Rollback preview impact">Loading non-destructive rollback preview...</pre>
  <div class="dialog-actions">
    <button id="dialog-cancel-btn" type="button" class="btn">Cancel (Esc)</button>
    <button id="dialog-confirm-btn" type="button" class="btn btn-rose" aria-busy="false">Confirm Rollback</button>
  </div>
</dialog>

<script>
(function () {
  var state = {
    apiKey: "",
    tools: [],
    selectedTool: null,
    records: [],
    currentOrg: "default",
    pendingRollbackUrl: null,
    pendingRollbackLabel: "",
    lastFocusedTrigger: null
  };

  var orgInput = document.getElementById("org-id-input");
  var keyInput = document.getElementById("api-key-input");
  var refreshBtn = document.getElementById("refresh-btn");
  var banner = document.getElementById("status-banner");
  var searchInput = document.getElementById("tool-search");
  var catalogEl = document.getElementById("tool-catalog");
  var toolSelect = document.getElementById("tool-select");
  var idemInput = document.getElementById("idem-key-input");
  var txInput = document.getElementById("tx-id-input");
  var payloadEditor = document.getElementById("payload-editor");
  var dryRunBtn = document.getElementById("dry-run-btn");
  var liveRunBtn = document.getElementById("live-run-btn");
  var copyCurlBtn = document.getElementById("copy-curl-btn");
  var playgroundOut = document.getElementById("playground-output");
  var approvalsContainer = document.getElementById("approvals-container");
  var statusFilter = document.getElementById("status-filter");
  var txFilter = document.getElementById("tx-filter");
  var recordsContainer = document.getElementById("records-container");
  var dialog = document.getElementById("rollback-dialog");
  var dialogDesc = document.getElementById("rollback-dialog-desc");
  var previewBox = document.getElementById("rollback-preview-box");
  var dialogCancelBtn = document.getElementById("dialog-cancel-btn");
  var dialogConfirmBtn = document.getElementById("dialog-confirm-btn");

  function freshIdemKey() {
    return "console-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 7);
  }

  function setStatus(msg, tone) {
    banner.textContent = msg;
    banner.setAttribute("data-tone", tone || "info");
  }

  function isDialogOpen() {
    return Boolean(dialog.open || dialog.hasAttribute("open"));
  }

  function buildHeaders(extra) {
    var headers = { "Accept": "application/json" };
    var orgVal = (orgInput.value || "").trim();
    if (orgVal) {
      headers["X-Org-Id"] = orgVal;
    }
    if (state.apiKey) {
      headers["Authorization"] = "Bearer " + state.apiKey;
      headers["X-API-Key"] = state.apiKey;
    }
    if (extra) {
      Object.keys(extra).forEach(function (k) { headers[k] = extra[k]; });
    }
    return headers;
  }

  function selectToolByName(name) {
    var found = state.tools.find(function (t) { return t.name === name; }) || null;
    state.selectedTool = found;
    if (found) {
      toolSelect.value = found.name;
      payloadEditor.value = JSON.stringify(found.examplePayload || {}, null, 2);
      idemInput.value = freshIdemKey();
    }
    renderCatalog();
  }

  function renderCatalog() {
    var q = (searchInput.value || "").trim().toLowerCase();
    catalogEl.textContent = "";
    var filtered = state.tools.filter(function (t) {
      if (!q) return true;
      return (t.name + " " + t.method + " " + t.path + " " + t.description).toLowerCase().indexOf(q) !== -1;
    });
    if (filtered.length === 0) {
      var empty = document.createElement("div");
      empty.className = "empty-state";
      empty.textContent = "No matching actions.";
      catalogEl.appendChild(empty);
      return;
    }
    filtered.forEach(function (tool) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn catalog-item";
      btn.setAttribute("role", "listitem");
      if (state.selectedTool && state.selectedTool.name === tool.name) {
        btn.setAttribute("aria-current", "true");
      }
      var titleSpan = document.createElement("span");
      titleSpan.textContent = tool.name + " (" + tool.method + " " + tool.path + ")";
      var flagSpan = document.createElement("span");
      flagSpan.className = "badge badge-sky";
      flagSpan.textContent = tool.annotations && tool.annotations.readOnlyHint ? "READ" : "MUTATE";
      btn.appendChild(titleSpan);
      btn.appendChild(flagSpan);
      btn.addEventListener("click", function () { selectToolByName(tool.name); });
      catalogEl.appendChild(btn);
    });
  }

  async function loadTools() {
    var resp = await fetch("/mcp/tools.json", { headers: buildHeaders() });
    if (!resp.ok) return;
    var manifest = await resp.json();
    state.tools = manifest.tools || [];
    toolSelect.textContent = "";
    state.tools.forEach(function (tool) {
      var opt = document.createElement("option");
      opt.value = tool.name;
      opt.textContent = tool.name + " — " + tool.method + " " + tool.path;
      toolSelect.appendChild(opt);
    });
    if (!state.selectedTool && state.tools.length > 0) {
      selectToolByName(state.tools[0].name);
    } else {
      renderCatalog();
    }
  }

  async function loadDiagnostics() {
    var resp = await fetch("/mcp/diagnostics", { headers: buildHeaders() });
    if (!resp.ok) {
      var err = await resp.json().catch(function () { return {}; });
      throw new Error(err.message || ("HTTP " + resp.status));
    }
    var data = await resp.json();
    if (data.org_id && state.apiKey) {
      orgInput.value = data.org_id;
    }
    ["total_requests", "self_healed_count", "dry_runs", "idempotent_replays", "validation_errors", "rollbacks"].forEach(function (k) {
      var el = document.getElementById("kpi-" + k);
      if (el) el.textContent = String(data[k] || 0);
    });
  }

  async function loadApprovals() {
    var resp = await fetch("/mcp/approvals", { headers: buildHeaders() });
    if (!resp.ok) return;
    var data = await resp.json();
    var list = data.approvals || [];
    approvalsContainer.textContent = "";
    if (list.length === 0) {
      approvalsContainer.className = "empty-state";
      approvalsContainer.textContent = "No active dry-run approvals for tenant '" + data.org_id + "'.";
      return;
    }
    approvalsContainer.className = "data-list";
    list.forEach(function (item) {
      var card = document.createElement("div");
      card.className = "record-card";
      var row = document.createElement("div");
      row.className = "record-header";
      var fp = document.createElement("span");
      fp.className = "mono";
      fp.textContent = "sha256:" + String(item.request_fingerprint).slice(0, 20) + "…";
      var ttl = document.createElement("span");
      ttl.className = "badge badge-sky";
      ttl.textContent = "TTL " + item.ttl_remaining_seconds + "s";
      row.appendChild(fp);
      row.appendChild(ttl);
      card.appendChild(row);
      approvalsContainer.appendChild(card);
    });
  }

  async function openRollbackModal(rollbackUrl, previewUrl, label) {
    state.lastFocusedTrigger = document.activeElement;
    state.pendingRollbackUrl = rollbackUrl;
    state.pendingRollbackLabel = label;
    dialogDesc.textContent = "Confirm compensating rollback for " + label + "? Review non-destructive LIFO impact below:";
    previewBox.textContent = "Loading rollback preview from " + previewUrl + "...";
    if (typeof dialog.showModal === "function") {
      dialog.showModal();
    } else {
      dialog.setAttribute("open", "open");
    }
    dialogCancelBtn.focus();
    try {
      var resp = await fetch(previewUrl, { headers: buildHeaders() });
      var previewData = await resp.json();
      previewBox.textContent = JSON.stringify({
        would_rollback_count: previewData.would_rollback_count,
        reversible: previewData.reversible,
        lifo_actions: previewData.lifo_actions,
        warnings: previewData.warnings,
        steps: previewData.steps
      }, null, 2);
    } catch (err) {
      previewBox.textContent = "Unable to load rollback preview: " + err.message;
    }
  }

  function closeRollbackModal() {
    state.pendingRollbackUrl = null;
    if (typeof dialog.close === "function" && dialog.open) {
      dialog.close();
    } else {
      dialog.removeAttribute("open");
    }
    if (state.lastFocusedTrigger && typeof state.lastFocusedTrigger.focus === "function") {
      state.lastFocusedTrigger.focus();
    }
    state.lastFocusedTrigger = null;
  }

  function renderRecords() {
    var statusVal = statusFilter.value || "ALL";
    var txQuery = (txFilter.value || "").trim().toLowerCase();
    var filtered = state.records.filter(function (rec) {
      var effStatus = rec.rolled_back ? "ROLLED_BACK" : rec.status;
      if (statusVal !== "ALL" && effStatus !== statusVal) return false;
      if (!txQuery) return true;
      var haystack = ((rec.transaction_id || "") + " " + rec.idempotency_key + " " + rec.action_name).toLowerCase();
      return haystack.indexOf(txQuery) !== -1;
    });
    recordsContainer.textContent = "";
    if (filtered.length === 0) {
      recordsContainer.className = "empty-state";
      recordsContainer.textContent = "No matching idempotency records for tenant '" + state.currentOrg + "'.";
      return;
    }
    recordsContainer.className = "data-list";
    filtered.forEach(function (rec) {
      var card = document.createElement("div");
      card.className = "record-card";
      var header = document.createElement("div");
      header.className = "record-header";
      var left = document.createElement("div");
      left.className = "brand-group";
      var badge = document.createElement("span");
      var effStatus = rec.rolled_back ? "ROLLED_BACK" : rec.status;
      badge.className = "badge " + (rec.rolled_back ? "badge-rolled-back" : (rec.status === "IN_FLIGHT" ? "badge-in-flight" : "badge-committed"));
      badge.textContent = effStatus;
      var title = document.createElement("strong");
      title.textContent = rec.action_name + " (" + rec.method + " " + rec.path + ")";
      var meta = document.createElement("span");
      meta.className = "mono";
      meta.textContent = "key=" + rec.idempotency_key + (rec.transaction_id ? " tx=" + rec.transaction_id : "");
      left.appendChild(badge);
      left.appendChild(title);
      left.appendChild(meta);
      header.appendChild(left);

      if (!rec.rolled_back && rec.status === "COMMITTED") {
        var btnGroup = document.createElement("div");
        btnGroup.className = "action-row";
        var encKey = encodeURIComponent(rec.idempotency_key);
        var rbBtn = document.createElement("button");
        rbBtn.type = "button";
        rbBtn.className = "btn btn-rose";
        rbBtn.textContent = "Rollback";
        rbBtn.addEventListener("click", function () {
          openRollbackModal("/mcp/rollback/" + encKey, "/mcp/rollback/" + encKey + "/preview", "key '" + rec.idempotency_key + "'");
        });
        btnGroup.appendChild(rbBtn);
        if (rec.transaction_id) {
          var encTx = encodeURIComponent(rec.transaction_id);
          var txBtn = document.createElement("button");
          txBtn.type = "button";
          txBtn.className = "btn";
          txBtn.textContent = "Rollback Tx";
          txBtn.addEventListener("click", function () {
            openRollbackModal(
              "/mcp/transactions/" + encTx + "/rollback",
              "/mcp/transactions/" + encTx + "/preview-rollback",
              "transaction '" + rec.transaction_id + "'"
            );
          });
          btnGroup.appendChild(txBtn);
        }
        header.appendChild(btnGroup);
      }
      card.appendChild(header);

      var details = document.createElement("details");
      var summary = document.createElement("summary");
      summary.textContent = "Inspect redacted pre_state_snapshot & payload";
      var pre = document.createElement("pre");
      pre.className = "code-view";
      pre.textContent = JSON.stringify({
        request_payload: rec.request_payload,
        pre_state_snapshot: rec.pre_state_snapshot,
        status_code: rec.status_code,
        response_body: rec.response_body
      }, null, 2);
      details.appendChild(summary);
      details.appendChild(pre);
      card.appendChild(details);
      recordsContainer.appendChild(card);
    });
  }

  async function loadRecords() {
    var resp = await fetch("/mcp/records", { headers: buildHeaders() });
    if (!resp.ok) return;
    var data = await resp.json();
    state.currentOrg = data.org_id || "default";
    state.records = data.records || [];
    renderRecords();
  }

  async function refreshAll() {
    try {
      await Promise.all([loadTools(), loadDiagnostics(), loadApprovals(), loadRecords()]);
      setStatus("Synchronized telemetry, approvals, and LIFO timeline.", "success");
    } catch (err) {
      setStatus("Authentication or refresh error: " + err.message, "error");
    }
  }

  function buildRpcBody(isDryRun) {
    var parsedArgs = JSON.parse(payloadEditor.value || "{}");
    var meta = { "X-Dry-Run": isDryRun };
    var orgVal = (orgInput.value || "").trim();
    if (orgVal) meta["X-Org-Id"] = orgVal;
    if (!isDryRun && idemInput.value.trim()) meta["Idempotency-Key"] = idemInput.value.trim();
    if (txInput.value.trim()) meta["X-Agent-Transaction-Id"] = txInput.value.trim();
    return {
      jsonrpc: "2.0",
      id: Date.now(),
      method: "tools/call",
      params: { name: state.selectedTool.name, arguments: parsedArgs, _meta: meta }
    };
  }

  async function copyPlaygroundCurl() {
    if (!state.selectedTool) return;
    var rpcBody;
    try {
      rpcBody = buildRpcBody(true);
    } catch (err) {
      setStatus("Invalid JSON in playground editor: " + err.message, "error");
      return;
    }
    var origin = window.location.origin || "http://localhost:8000";
    var orgVal = (orgInput.value || "default").trim();
    var authFlag = state.apiKey ? " -H 'Authorization: Bearer $AGENT_API_KEY'" : "";
    var escapedJson = JSON.stringify(rpcBody).replace(/'/g, "'\\''");
    var curlCmd = "curl -X POST '" + origin + "/mcp/rpc' -H 'Content-Type: application/json' -H 'X-Org-Id: " + orgVal + "'" + authFlag + " -d '" + escapedJson + "'";
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(curlCmd);
        setStatus("Copied JSON-RPC cURL command to clipboard.", "success");
        return;
      } catch (_clipErr) {
        playgroundOut.textContent = curlCmd;
      }
    } else {
      playgroundOut.textContent = curlCmd;
    }
    setStatus("Rendered JSON-RPC cURL command in output pane.", "info");
  }

  async function executePlayground(isDryRun) {
    if (!state.selectedTool) return;
    var rpcBody;
    try {
      rpcBody = buildRpcBody(isDryRun);
    } catch (err) {
      setStatus("Invalid JSON in playground editor: " + err.message, "error");
      return;
    }
    var activeBtn = isDryRun ? dryRunBtn : liveRunBtn;
    activeBtn.setAttribute("aria-busy", "true");
    try {
      var resp = await fetch("/mcp/rpc", {
        method: "POST",
        headers: buildHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify(rpcBody)
      });
      var data = await resp.json();
      playgroundOut.textContent = JSON.stringify(data, null, 2);
      if (!isDryRun) idemInput.value = freshIdemKey();
      await refreshAll();
      setStatus((isDryRun ? "Dry-run preview" : "Live execution") + " completed for " + state.selectedTool.name + ".", resp.ok ? "success" : "error");
    } finally {
      activeBtn.setAttribute("aria-busy", "false");
    }
  }

  keyInput.addEventListener("input", function () { state.apiKey = keyInput.value.trim(); });
  orgInput.addEventListener("change", refreshAll);
  refreshBtn.addEventListener("click", refreshAll);
  searchInput.addEventListener("input", renderCatalog);
  statusFilter.addEventListener("change", renderRecords);
  txFilter.addEventListener("input", renderRecords);
  toolSelect.addEventListener("change", function () { selectToolByName(toolSelect.value); });
  dryRunBtn.addEventListener("click", function () { executePlayground(true); });
  liveRunBtn.addEventListener("click", function () { executePlayground(false); });
  copyCurlBtn.addEventListener("click", copyPlaygroundCurl);
  dialogCancelBtn.addEventListener("click", closeRollbackModal);
  dialogConfirmBtn.addEventListener("click", async function () {
    var targetUrl = state.pendingRollbackUrl;
    var label = state.pendingRollbackLabel;
    if (!targetUrl) {
      closeRollbackModal();
      return;
    }
    dialogConfirmBtn.setAttribute("aria-busy", "true");
    try {
      var resp = await fetch(targetUrl, { method: "POST", headers: buildHeaders() });
      var body = await resp.json().catch(function () { return {}; });
      closeRollbackModal();
      playgroundOut.textContent = JSON.stringify(body, null, 2);
      await refreshAll();
      setStatus("Rollback result for " + label + ": " + (body.status || resp.status), resp.ok ? "success" : "error");
    } finally {
      dialogConfirmBtn.setAttribute("aria-busy", "false");
    }
  });

  document.addEventListener("keydown", function (ev) {
    if (isDialogOpen()) {
      if (ev.key === "Escape") {
        ev.preventDefault();
        closeRollbackModal();
        return;
      }
      if (ev.key === "Tab") {
        var focusable = [previewBox, dialogCancelBtn, dialogConfirmBtn];
        var idx = focusable.indexOf(document.activeElement);
        ev.preventDefault();
        if (ev.shiftKey) {
          focusable[(idx <= 0 ? focusable.length : idx) - 1].focus();
        } else {
          focusable[(idx + 1) % focusable.length].focus();
        }
      }
      return;
    }
    var active = document.activeElement;
    var tag = active ? active.tagName : "";
    var isTyping = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (active && active.isContentEditable);
    if (isTyping || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (ev.key === "/") {
      ev.preventDefault();
      searchInput.focus();
    } else if (ev.key === "r" || ev.key === "R") {
      ev.preventDefault();
      refreshAll();
    }
  });

  // spec §5.9 — plane deep-links carry record context (?record=<key> / ?tx=<id>);
  // filter the timeline to it and render the location banner (D33 font fork noted).
  var ctxParams = new URLSearchParams(window.location.search);
  var ctxRecord = ctxParams.get("record") || ctxParams.get("tx");
  if (ctxRecord) {
    txFilter.value = ctxRecord;
  }
  idemInput.value = freshIdemKey();
  refreshAll().then(function () {
    if (ctxRecord) {
      setStatus("You're viewing this cluster's embedded console — deep-linked "
        + "from the control plane for '" + ctxRecord + "'.", "info");
      var timeline = document.getElementById("panel-timeline");
      if (timeline) timeline.scrollIntoView({ block: "start" });
    }
  });
})();
</script>
</body>
</html>
"""


def render_console_html(sdk: AgentNativeSDK) -> str:
    """Render the self-contained WCAG 2.1 AA HTML5 Governance & Inspector Console."""
    return (
        _CONSOLE_HTML_TEMPLATE.replace("%%APP_NAME%%", html.escape(sdk.app_name))
        .replace("%%APP_VERSION%%", html.escape(sdk.app_version))
        .replace("%%GATEWAY_MODE%%", html.escape(sdk.mode))
    )
