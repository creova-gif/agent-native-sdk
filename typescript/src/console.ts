import type { ConsoleRenderOptions } from "./types.ts";

export const CONSOLE_CSP_POLICY =
  "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

export function escapeHtml(raw: string): string {
  return raw
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function renderConsoleHtml(opts: ConsoleRenderOptions): string {
  const safeAppName = escapeHtml(opts.appName);
  const safeAppVersion = escapeHtml(opts.appVersion);
  const safeMode = escapeHtml(opts.mode);

  return `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>${safeAppName} v${safeAppVersion} | Agent Governance Console</title>
  <style>
    :root {
      --bg-primary: #0F172A;
      --bg-surface: #1E293B;
      --bg-elevated: #0B1120;
      --border-subtle: #334155;
      --text-primary: #F8FAFC;
      --text-secondary: #CBD5E1;
      --accent-sky: #38BDF8;
      --accent-emerald: #10B981;
      --accent-amber: #FBBF24;
      --accent-rose: #FB7185;
      color-scheme: dark;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      font-family: ui-sans-serif, system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background-color: var(--bg-primary);
      color: var(--text-primary);
      line-height: 1.5;
    }
    a, button, input {
      transition: background-color 150ms ease, border-color 150ms ease, color 150ms ease;
    }
    a:focus-visible, button:focus-visible, input:focus-visible, dialog:focus-visible {
      outline: 3px solid var(--accent-sky);
      outline-offset: 2px;
    }
    .skip-link {
      position: absolute;
      left: -9999px;
      top: 0.5rem;
      z-index: 1000;
      padding: 0.6rem 1rem;
      background: var(--accent-sky);
      color: var(--bg-primary);
      font-weight: 700;
      border-radius: 0.375rem;
      text-decoration: none;
    }
    .skip-link:focus {
      left: 0.75rem;
    }
    header[role="banner"] {
      background: var(--bg-surface);
      border-bottom: 1px solid var(--border-subtle);
      padding: 1rem 1.5rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
    }
    .brand-group {
      display: flex;
      align-items: center;
      gap: 0.75rem;
      flex-wrap: wrap;
    }
    .brand-group h1 {
      margin: 0;
      font-size: 1.25rem;
      font-weight: 700;
    }
    .badge {
      display: inline-flex;
      align-items: center;
      padding: 0.2rem 0.6rem;
      border-radius: 9999px;
      font-size: 0.75rem;
      font-weight: 700;
      letter-spacing: 0.03em;
      text-transform: uppercase;
      border: 1px solid var(--border-subtle);
      background: var(--bg-elevated);
      color: var(--accent-sky);
    }
    .badge-healthy {
      color: var(--accent-emerald);
      border-color: var(--accent-emerald);
    }
    nav {
      background: var(--bg-elevated);
      border-bottom: 1px solid var(--border-subtle);
      padding: 0.75rem 1.5rem;
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      justify-content: space-between;
      gap: 1rem;
    }
    .nav-links {
      display: flex;
      gap: 1rem;
      flex-wrap: wrap;
      list-style: none;
      margin: 0;
      padding: 0;
    }
    .nav-links a {
      color: var(--accent-sky);
      text-decoration: none;
      font-weight: 600;
      font-size: 0.9rem;
    }
    .nav-links a:hover {
      text-decoration: underline;
    }
    .auth-controls {
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.6rem;
    }
    .auth-controls label {
      font-size: 0.8rem;
      color: var(--text-secondary);
      font-weight: 600;
    }
    input[type="text"], input[type="password"] {
      background: var(--bg-primary);
      color: var(--text-primary);
      border: 1px solid var(--border-subtle);
      border-radius: 0.375rem;
      padding: 0.4rem 0.65rem;
      font-size: 0.875rem;
    }
    button {
      cursor: pointer;
      background: var(--accent-sky);
      color: var(--bg-primary);
      border: 1px solid transparent;
      border-radius: 0.375rem;
      padding: 0.45rem 0.85rem;
      font-size: 0.875rem;
      font-weight: 700;
    }
    button.btn-secondary {
      background: var(--bg-surface);
      color: var(--text-primary);
      border-color: var(--border-subtle);
    }
    button.btn-danger {
      background: var(--accent-rose);
      color: var(--bg-primary);
    }
    main#main-content {
      max-width: 1280px;
      margin: 0 auto;
      padding: 1.5rem;
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 1.25rem;
    }
    .status-bar {
      grid-column: 1 / -1;
      background: var(--bg-surface);
      border-left: 4px solid var(--accent-emerald);
      padding: 0.75rem 1rem;
      border-radius: 0.375rem;
      color: var(--text-secondary);
      font-size: 0.9rem;
    }
    .card {
      background: var(--bg-surface);
      border: 1px solid var(--border-subtle);
      border-radius: 0.5rem;
      padding: 1.25rem;
    }
    .card-wide {
      grid-column: 1 / -1;
    }
    .card h2 {
      margin-top: 0;
      margin-bottom: 0.75rem;
      font-size: 1.05rem;
      color: var(--accent-sky);
    }
    .kpi-grid {
      display: grid;
      grid-template-columns: repeat(3, minmax(0, 1fr));
      gap: 0.75rem;
    }
    .kpi-box {
      background: var(--bg-elevated);
      border: 1px solid var(--border-subtle);
      border-radius: 0.375rem;
      padding: 0.75rem;
    }
    .kpi-label {
      display: block;
      font-size: 0.75rem;
      color: var(--text-secondary);
    }
    .kpi-value {
      font-size: 1.35rem;
      font-weight: 700;
      color: var(--text-primary);
    }
    table {
      width: 100%;
      border-collapse: collapse;
      font-size: 0.875rem;
    }
    th, td {
      text-align: left;
      padding: 0.6rem 0.5rem;
      border-bottom: 1px solid var(--border-subtle);
      vertical-align: top;
    }
    th {
      color: var(--text-secondary);
      font-weight: 600;
    }
    dialog#rollback-dialog {
      background: var(--bg-surface);
      color: var(--text-primary);
      border: 1px solid var(--accent-sky);
      border-radius: 0.5rem;
      padding: 1.25rem;
      max-width: 640px;
      width: 92vw;
    }
    dialog#rollback-dialog::backdrop {
      background: rgba(15, 23, 42, 0.82);
    }
    #rollback-preview-box {
      background: var(--bg-elevated);
      border: 1px solid var(--border-subtle);
      border-radius: 0.375rem;
      padding: 0.85rem;
      overflow-x: auto;
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 0.8rem;
      color: var(--text-secondary);
      max-height: 280px;
    }
    .dialog-actions {
      display: flex;
      justify-content: flex-end;
      gap: 0.75rem;
      margin-top: 1rem;
    }
    @media (max-width: 960px) {
      main#main-content {
        grid-template-columns: 1fr;
        padding: 1rem;
      }
      .kpi-grid {
        grid-template-columns: repeat(2, minmax(0, 1fr));
      }
      header[role="banner"], nav {
        padding: 0.85rem 1rem;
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
  <a class="skip-link" href="#main-content">Skip to main content</a>
  <header role="banner">
    <div class="brand-group">
      <h1>${safeAppName}</h1>
      <span class="badge">v${safeAppVersion}</span>
      <span class="badge" id="gateway-mode-badge">mode: ${safeMode}</span>
      <span class="badge badge-healthy" id="health-badge">probe: checking</span>
    </div>
    <div>
      <button type="button" id="refresh-btn">Refresh Telemetry</button>
    </div>
  </header>
  <nav aria-label="Agent control plane navigation and tenant credentials">
    <ul class="nav-links">
      <li><a href="#telemetry-section">Telemetry</a></li>
      <li><a href="#approvals-section">Dry-Run Approvals</a></li>
      <li><a href="#records-section">Mutation Ledger</a></li>
      <li><a href="/llms.txt">llms.txt</a></li>
      <li><a href="/mcp/tools.json">tools.json</a></li>
      <li><a href="/mcp/health">health</a></li>
    </ul>
    <div class="auth-controls">
      <label for="org-input">Tenant</label>
      <input id="org-input" type="text" value="default" autocomplete="off">
      <label for="token-input">Bearer / API Key</label>
      <input id="token-input" type="password" placeholder="Optional JWT or API key" autocomplete="off">
    </div>
  </nav>
  <main id="main-content" tabindex="-1">
    <div id="console-status" class="status-bar" role="status" aria-live="polite">
      Ready. Inspecting tenant governance state for ${safeAppName}.
    </div>
    <section id="telemetry-section" class="card" aria-labelledby="telemetry-heading">
      <h2 id="telemetry-heading">Tenant Diagnostics &amp; Self-Healing</h2>
      <div class="kpi-grid">
        <div class="kpi-box"><span class="kpi-label">Total Requests</span><span class="kpi-value" id="kpi-total">0</span></div>
        <div class="kpi-box"><span class="kpi-label">Dry-Runs</span><span class="kpi-value" id="kpi-dry">0</span></div>
        <div class="kpi-box"><span class="kpi-label">Replays</span><span class="kpi-value" id="kpi-replays">0</span></div>
        <div class="kpi-box"><span class="kpi-label">Validation 422s</span><span class="kpi-value" id="kpi-errors">0</span></div>
        <div class="kpi-box"><span class="kpi-label">Self-Healed</span><span class="kpi-value" id="kpi-healed">0</span></div>
        <div class="kpi-box"><span class="kpi-label">Rollbacks</span><span class="kpi-value" id="kpi-rollbacks">0</span></div>
      </div>
    </section>
    <section id="approvals-section" class="card" aria-labelledby="approvals-heading">
      <h2 id="approvals-heading">Active X-Dry-Run Approvals</h2>
      <table>
        <thead>
          <tr><th>Action</th><th>Method &amp; Path</th><th>TTL (s)</th></tr>
        </thead>
        <tbody id="approvals-tbody">
          <tr><td colspan="3">No active dry-run approvals.</td></tr>
        </tbody>
      </table>
    </section>
    <section id="records-section" class="card card-wide" aria-labelledby="records-heading">
      <h2 id="records-heading">Idempotent Mutation Ledger &amp; Compensating Rollbacks</h2>
      <table>
        <thead>
          <tr><th>Idempotency Key</th><th>Action</th><th>Transaction</th><th>Status</th><th>Governance</th></tr>
        </thead>
        <tbody id="records-tbody">
          <tr><td colspan="5">No recorded mutations for selected tenant.</td></tr>
        </tbody>
      </table>
    </section>
  </main>
  <dialog id="rollback-dialog" aria-labelledby="rollback-dialog-title">
    <h2 id="rollback-dialog-title">Confirm Compensating Rollback</h2>
    <p id="rollback-dialog-desc">Review non-destructive rollback preview before executing compensating action.</p>
    <pre id="rollback-preview-box">Loading preview...</pre>
    <div class="dialog-actions">
      <button type="button" class="btn-secondary" id="rollback-cancel-btn">Cancel</button>
      <button type="button" class="btn-danger" id="rollback-confirm-btn">Execute Rollback</button>
    </div>
  </dialog>
  <script>
    (function () {
      const orgInput = document.getElementById("org-input");
      const tokenInput = document.getElementById("token-input");
      const statusEl = document.getElementById("console-status");
      const healthBadge = document.getElementById("health-badge");
      const approvalsBody = document.getElementById("approvals-tbody");
      const recordsBody = document.getElementById("records-tbody");
      const dialog = document.getElementById("rollback-dialog");
      const previewBox = document.getElementById("rollback-preview-box");
      const cancelBtn = document.getElementById("rollback-cancel-btn");
      const confirmBtn = document.getElementById("rollback-confirm-btn");
      const refreshBtn = document.getElementById("refresh-btn");
      let pendingRollbackKey = null;
      let lastTriggerElement = null;

      function buildHeaders() {
        const h = { "Accept": "application/json" };
        const org = (orgInput.value || "").trim();
        if (org.length > 0) {
          h["X-Org-Id"] = org;
        }
        const tok = (tokenInput.value || "").trim();
        if (tok.length > 0) {
          if (tok.split(".").length === 3 || /^bearer\\s+/i.test(tok)) {
            h["Authorization"] = /^bearer\\s+/i.test(tok) ? tok : "Bearer " + tok;
          } else {
            h["X-API-Key"] = tok;
          }
        }
        return h;
      }

      function announce(msg) {
        statusEl.textContent = msg;
      }

      function closeRollbackDialog() {
        pendingRollbackKey = null;
        if (dialog && typeof dialog.close === "function" && dialog.open) {
          dialog.close();
        }
        if (lastTriggerElement && typeof lastTriggerElement.focus === "function") {
          lastTriggerElement.focus();
        }
      }

      async function openRollbackPreview(idemKey, triggerEl) {
        lastTriggerElement = triggerEl;
        pendingRollbackKey = idemKey;
        previewBox.textContent = "Fetching rollback preview...";
        if (dialog && typeof dialog.showModal === "function") {
          dialog.showModal();
        }
        try {
          const res = await fetch("/mcp/rollback/" + encodeURIComponent(idemKey) + "/preview", {
            headers: buildHeaders()
          });
          const data = await res.json();
          previewBox.textContent = JSON.stringify(data, null, 2);
        } catch (err) {
          previewBox.textContent = "Failed to load preview: " + String(err);
        }
      }

      async function confirmRollback() {
        if (!pendingRollbackKey) {
          return;
        }
        const keyToRollback = pendingRollbackKey;
        try {
          const res = await fetch("/mcp/rollback/" + encodeURIComponent(keyToRollback), {
            method: "POST",
            headers: buildHeaders()
          });
          const body = await res.json();
          announce("Rollback result for " + keyToRollback + ": " + String(body.status || res.status));
          closeRollbackDialog();
          await refreshAll();
        } catch (err) {
          announce("Rollback failed: " + String(err));
        }
      }

      async function refreshAll() {
        const headers = buildHeaders();
        try {
          const healthRes = await fetch("/mcp/health");
          if (healthRes.ok) {
            const health = await healthRes.json();
            healthBadge.textContent = "probe: " + String(health.status) + " (" + String(health.registered_actions) + " tools)";
          }
          const diagRes = await fetch("/mcp/diagnostics", { headers });
          if (!diagRes.ok) {
            announce("Authentication or governance error (" + String(diagRes.status) + ") loading tenant telemetry.");
            return;
          }
          const diag = await diagRes.json();
          document.getElementById("kpi-total").textContent = String(diag.total_requests);
          document.getElementById("kpi-dry").textContent = String(diag.dry_runs);
          document.getElementById("kpi-replays").textContent = String(diag.idempotent_replays);
          document.getElementById("kpi-errors").textContent = String(diag.validation_errors);
          document.getElementById("kpi-healed").textContent = String(diag.self_healed_count);
          document.getElementById("kpi-rollbacks").textContent = String(diag.rollbacks);

          const appRes = await fetch("/mcp/approvals", { headers });
          const appJson = appRes.ok ? await appRes.json() : { approvals: [] };
          approvalsBody.replaceChildren();
          if (!appJson.approvals || appJson.approvals.length === 0) {
            const tr = document.createElement("tr");
            const td = document.createElement("td");
            td.colSpan = 3;
            td.textContent = "No active dry-run approvals.";
            tr.appendChild(td);
            approvalsBody.appendChild(tr);
          } else {
            for (const item of appJson.approvals) {
              const tr = document.createElement("tr");
              const c1 = document.createElement("td");
              c1.textContent = String(item.actionName);
              const c2 = document.createElement("td");
              c2.textContent = String(item.method) + " " + String(item.path);
              const c3 = document.createElement("td");
              c3.textContent = String(item.ttl_remaining_seconds);
              tr.append(c1, c2, c3);
              approvalsBody.appendChild(tr);
            }
          }

          const recRes = await fetch("/mcp/records", { headers });
          const recJson = recRes.ok ? await recRes.json() : { records: [] };
          recordsBody.replaceChildren();
          if (!recJson.records || recJson.records.length === 0) {
            const tr = document.createElement("tr");
            const td = document.createElement("td");
            td.colSpan = 5;
            td.textContent = "No recorded mutations for selected tenant.";
            tr.appendChild(td);
            recordsBody.appendChild(tr);
          } else {
            for (const rec of recJson.records) {
              const tr = document.createElement("tr");
              const kTd = document.createElement("td");
              kTd.textContent = String(rec.idempotencyKey);
              const aTd = document.createElement("td");
              aTd.textContent = String(rec.actionName);
              const txTd = document.createElement("td");
              txTd.textContent = rec.transactionId ? String(rec.transactionId) : "-";
              const stTd = document.createElement("td");
              stTd.textContent = rec.rolledBack ? "rolled_back" : "committed";
              const actTd = document.createElement("td");
              if (rec.reversible && !rec.rolledBack) {
                const btn = document.createElement("button");
                btn.type = "button";
                btn.className = "btn-secondary";
                btn.textContent = "Preview & Rollback";
                btn.addEventListener("click", function () {
                  openRollbackPreview(String(rec.idempotencyKey), btn);
                });
                actTd.appendChild(btn);
              } else {
                actTd.textContent = "n/a";
              }
              tr.append(kTd, aTd, txTd, stTd, actTd);
              recordsBody.appendChild(tr);
            }
          }
          announce("Updated governance telemetry for tenant '" + String(diag.org_id) + "'.");
        } catch (err) {
          announce("Telemetry refresh error: " + String(err));
        }
      }

      refreshBtn.addEventListener("click", function () { void refreshAll(); });
      cancelBtn.addEventListener("click", closeRollbackDialog);
      confirmBtn.addEventListener("click", function () { void confirmRollback(); });
      dialog.addEventListener("close", function () {
        if (lastTriggerElement && typeof lastTriggerElement.focus === "function") {
          lastTriggerElement.focus();
        }
      });
      void refreshAll();
    })();
  </script>
</body>
</html>`;
}
