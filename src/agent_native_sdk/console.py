"""Zero-build WCAG 2.1 AA Governance & Inspector Console and redacted tenant inspection payloads."""

from __future__ import annotations

import html
import importlib.resources
import json
import time
from typing import TYPE_CHECKING, Any, Final

from starlette.responses import Response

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


def parse_records_since_seq(raw: str | None) -> int | None:
    """Parse optional ``since_seq`` cursor; negative values clamp to 0."""
    if raw is None:
        return None
    try:
        return max(0, int(raw))
    except ValueError:
        return None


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
    since_seq: int | None = None,
) -> dict[str, Any]:
    """Build tenant-scoped redacted records response for GET /mcp/records.

    Without ``since_seq`` the response is the newest-first window (legacy
    shape). With ``since_seq`` it pages forward by sequence — the same
    ``iter_records_range`` primitive pull federation uses — and carries
    ``next_since_seq``/``gaps`` so callers can drain the ledger.
    """
    org = normalize_org_id(org_id)
    if since_seq is None:
        records = store.list_recent_records(org_id=org, limit=limit)
        return {
            "org_id": org,
            "records": [serialize_redacted_record(rec) for rec in records],
        }
    page = store.iter_records_range(org, seq_lo=since_seq, seq_hi=2**63 - 1, limit=limit)
    return {
        "org_id": org,
        "records": [serialize_redacted_record(rec) for rec in page.records],
        "next_since_seq": page.next_since_seq,
        "gaps": page.gaps,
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


# Brand fonts bundled in the wheel (latin subsets); same-origin serving keeps
# the strict CSP: no external font hosts are ever contacted.
_FONT_FILES: Final[frozenset[str]] = frozenset({
    "jetbrains-mono-latin.woff2",
    "ibm-plex-sans-latin.woff2",
    "ibm-plex-sans-condensed-400-latin.woff2",
    "ibm-plex-sans-condensed-500-latin.woff2",
    "ibm-plex-sans-condensed-600-latin.woff2",
    "ibm-plex-sans-condensed-700-latin.woff2",
})


def console_font_response(name: str) -> Response:
    """Serve a bundled woff2 font for the console (name whitelist, no traversal)."""
    if name not in _FONT_FILES:
        return Response(status_code=404)
    data = (
        importlib.resources.files("agent_native_sdk")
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


def _human_bytes(count: int) -> str:
    if count >= 1_048_576 and count % 1_048_576 == 0:
        return f"{count // 1_048_576} MiB"
    if count >= 1024 and count % 1024 == 0:
        return f"{count // 1024} KiB"
    return f"{count} B"


def _store_label(sdk: AgentNativeSDK) -> str:
    name = type(sdk.store).__name__
    return {
        "SQLiteIdempotencyStore": "SQLite WAL",
        "PostgresIdempotencyStore": "PostgreSQL",
        "RedisIdempotencyStore": "Redis",
        "InMemoryIdempotencyStore": "in-memory",
    }.get(name, name)


def _rate_limit_label(sdk: AgentNativeSDK) -> str:
    limiter = sdk.rate_limiter
    if limiter is None:
        return "unlimited (rate_limit_rps unset)"
    rpm = limiter.rps * 60.0
    rpm_text = str(int(rpm)) if rpm == int(rpm) else f"{rpm:g}"
    return f"{rpm_text} req/min · burst {limiter.burst} per tenant"


def _key_map(sdk: AgentNativeSDK) -> dict[str, str]:
    """Masked key tails (last 4 chars) → bound org; never leaks key material."""
    keys = sdk.api_keys or {}
    return {f"…{key[-4:]}": normalize_org_id(org) for key, org in keys.items()}


def _key_rows_html(sdk: AgentNativeSDK) -> str:
    rows = []
    for tail, org in _key_map(sdk).items():
        rows.append(
            '<div class="key-row"><span class="mono">'
            + html.escape(tail)
            + '</span><span class="key-state">● bound · '
            + html.escape(org)
            + "</span></div>"
        )
    if not rows:
        return (
            '<div class="key-row"><span class="mono">no api_keys configured</span>'
            '<span class="key-state key-state-muted">X-Org-Id header tenancy</span></div>'
        )
    return "".join(rows)


def _key_map_json(sdk: AgentNativeSDK) -> str:
    return json.dumps(_key_map(sdk)).replace("<", "\\u003c")


_CONSOLE_HTML_TEMPLATE: Final[str] = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%%APP_NAME%% — Agent Governance Console</title>
<style>
/* AgentNative brand kit (Paper canonical) — light product register; dark
   islands for request/terminal surfaces. Fonts serve same-origin under
   font-src 'self' (no external hosts); local() wins when installed. */
@font-face { font-family:"IBM Plex Sans"; font-weight:100 700; font-display:swap;
  src:local("IBM Plex Sans"),url("/mcp/fonts/ibm-plex-sans-latin.woff2") format("woff2"); }
@font-face { font-family:"JetBrains Mono"; font-weight:100 800; font-display:swap;
  src:local("JetBrains Mono"),url("/mcp/fonts/jetbrains-mono-latin.woff2") format("woff2"); }
@font-face { font-family:"IBM Plex Sans Condensed"; font-weight:400; font-display:swap;
  src:local("IBM Plex Sans Condensed"),url("/mcp/fonts/ibm-plex-sans-condensed-400-latin.woff2") format("woff2"); }
@font-face { font-family:"IBM Plex Sans Condensed"; font-weight:500; font-display:swap;
  src:local("IBM Plex Sans Condensed Medium"),url("/mcp/fonts/ibm-plex-sans-condensed-500-latin.woff2") format("woff2"); }
@font-face { font-family:"IBM Plex Sans Condensed"; font-weight:600; font-display:swap;
  src:local("IBM Plex Sans Condensed SemiBold"),url("/mcp/fonts/ibm-plex-sans-condensed-600-latin.woff2") format("woff2"); }
@font-face { font-family:"IBM Plex Sans Condensed"; font-weight:700; font-display:swap;
  src:local("IBM Plex Sans Condensed Bold"),url("/mcp/fonts/ibm-plex-sans-condensed-700-latin.woff2") format("woff2"); }
:root {
  --bg:#FFFFFF; --surface:#F5F6F7; --border:#E2E5E9;
  --ink:#12151A; --ink2:#4B525B; --mut:#6E7680; --faint:#A6ADB6;
  --bgd:#0D0F12; --surfd:#131B16; --raisd:#1C2620; --hovd:#18211B;
  --bordd:#2A2F37; --rowd:#1C2620; --strongd:#3A4A40;
  --inkd:#E8EAED; --ink2d:#9AA3AD;
  --acc:#E8930C; --accs:#B96F05; --accsub:#FBF1DE; --accink:#8A5A00; --accd:#F0A93B;
  --prev:#2F6FED; --prevink:#1E4FB8; --prevsub:#E5EDFB; --prevd:#6E9BFF;
  --ok:#1E8E4F; --oksub:#DCFCE7; --okd:#4FBF82;
  --err:#C0392B; --errd:#E0655C;
  --warn:#B96F05; --warnsub:#FEF3C7; --warnd:#FBBF24;
  --display:"IBM Plex Sans Condensed","IBM Plex Sans",sans-serif;
  --sans:"IBM Plex Sans",system-ui,sans-serif;
  --mono:"JetBrains Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
}
*, *::before, *::after { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--ink);
  font-family: var(--sans); font-size: 14px; line-height: 1.5;
  font-variant-numeric: tabular-nums;
}
.skip-link {
  position: absolute; left: 12px; top: -64px; z-index: 1000;
  background: var(--ink); color: #fff; font-weight: 600;
  padding: 10px 16px; border-radius: 8px; text-decoration: none; min-height: 40px;
}
.skip-link:focus, .skip-link:focus-visible { top: 12px; outline: 2px solid var(--prev); outline-offset: 2px; }
a:focus-visible, button:focus-visible, input:focus-visible, select:focus-visible,
textarea:focus-visible, summary:focus-visible, pre:focus-visible, [tabindex]:focus-visible {
  outline: 2px solid var(--prev); outline-offset: 2px;
}
.mono { font-family: var(--mono); }
.label {
  font-family: var(--mono); font-size: 10px; letter-spacing: .12em;
  text-transform: uppercase; color: var(--mut);
}
.console-header {
  background: var(--bg); border-bottom: 1px solid var(--border);
  padding: 0 24px; min-height: 56px;
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 16px;
}
.brand-group { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.brand-title {
  margin: 0; font-family: var(--display); font-size: 17px; font-weight: 600;
  color: var(--ink); letter-spacing: .01em;
}
.badge {
  display: inline-flex; align-items: center; padding: 3px 9px; border-radius: 6px;
  font-family: var(--mono); font-size: 10.5px; font-weight: 600; letter-spacing: .02em;
  border: 1px solid var(--border); background: var(--surface); color: var(--ink2);
}
.badge-acc { background: var(--accsub); border-color: transparent; color: var(--accink); }
.badge-prev { background: var(--prevsub); border-color: transparent; color: var(--prevink); }
.badge-ok { background: var(--oksub); border-color: transparent; color: var(--ok); }
.badge-warn { background: var(--warnsub); border-color: transparent; color: var(--warn); }
.badge-err { background: #FBE9E6; border-color: transparent; color: var(--err); }
.header-controls { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 12px; padding: 8px 0; }
.field-group { display: flex; flex-direction: column; gap: 4px; }
.field-group label { font-family: var(--mono); font-size: 10px; letter-spacing: .08em; color: var(--mut); text-transform: uppercase; }
input, select, textarea {
  background: var(--surface); color: var(--ink); border: 1px solid var(--border);
  border-radius: 8px; padding: 8px 12px; min-height: 36px; font-size: 12.5px;
  font-family: var(--sans); font-variant-numeric: tabular-nums;
}
textarea { font-family: var(--mono); font-size: 12px; width: 100%; resize: vertical; }
.btn {
  display: inline-flex; align-items: center; justify-content: center; gap: 6px;
  min-height: 36px; padding: 8px 16px; border-radius: 8px;
  border: 1px solid var(--border); background: var(--bg); color: var(--ink2);
  font-family: var(--mono); font-size: 12px; font-weight: 600; cursor: pointer;
  transition: border-color 120ms ease, background-color 120ms ease;
}
.btn:hover { border-color: var(--acc); }
.btn[aria-busy="true"] { opacity: .72; cursor: progress; }
.btn-acc { background: var(--acc); border-color: var(--acc); color: #fff; }
.btn-acc:hover { border-color: var(--accs); background: var(--accs); }
.btn-ink { background: var(--ink); border-color: var(--ink); color: #fff; }
.btn-prev { background: var(--prev); border-color: var(--prev); color: #fff; }
.btn-err { background: var(--err); border-color: var(--err); color: #fff; }
.console-nav {
  display: flex; flex-wrap: wrap; gap: 6px; padding: 8px 24px;
  background: var(--surface); border-bottom: 1px solid var(--border);
}
.console-nav a {
  display: inline-flex; align-items: center; min-height: 34px; padding: 6px 12px;
  border-radius: 8px; color: var(--ink2); text-decoration: none;
  font-family: var(--display); font-weight: 600; font-size: 13.5px; letter-spacing: .01em;
}
.console-nav a:hover { color: var(--ink); background: var(--bg); }
.status-banner {
  margin: 14px 24px 0; padding: 10px 14px; border-radius: 10px;
  background: var(--surface); border: 1px solid var(--border);
  color: var(--ink2); font-family: var(--mono); font-size: 11.5px;
}
.status-banner[data-tone="error"] { border-color: var(--err); color: var(--err); }
.status-banner[data-tone="success"] { border-color: var(--ok); color: var(--ok); }
.console-main { padding: 16px 24px 48px; display: flex; flex-direction: column; gap: 28px; }
.panel { display: flex; flex-direction: column; gap: 16px; }
.panel-head {
  display: flex; flex-wrap: wrap; align-items: center; gap: 12px;
  border-bottom: 1px solid var(--border); padding-bottom: 12px;
}
.panel-head h2 {
  margin: 0; font-family: var(--display); font-size: 16px; font-weight: 600; color: var(--ink);
}
.panel-head .sub { font-family: var(--mono); font-size: 11px; color: var(--mut); }
.panel-head .right { margin-left: auto; display: flex; gap: 8px; align-items: center; }
.chip {
  display: inline-flex; align-items: center; padding: 4px 10px; border-radius: 8px;
  border: 1px solid var(--border); font-family: var(--mono); font-size: 11px; color: var(--ink2);
}
.chip-acc { background: var(--accsub); border-color: transparent; color: var(--accink); font-weight: 600; }
.chip-prev { background: var(--prevsub); border-color: transparent; color: var(--prevink); font-weight: 600; }
.chip-ok { background: var(--oksub); border-color: transparent; color: var(--ok); font-weight: 600; }
.chip-warn { background: var(--warnsub); border-color: transparent; color: var(--warn); font-weight: 700; }
.card {
  background: var(--surface); border: 1px solid var(--border); border-radius: 12px;
  padding: 18px 20px; display: flex; flex-direction: column; gap: 12px;
}
.card-title { font-family: var(--display); font-size: 14px; font-weight: 600; color: var(--ink); }
.kpi-grid { display: grid; grid-template-columns: repeat(4, minmax(0,1fr)); gap: 16px; }
.kpi-card { background: var(--surface); border: 1px solid var(--border); border-radius: 12px; padding: 18px 20px; display: flex; flex-direction: column; gap: 6px; }
.kpi-num { font-family: var(--mono); font-size: 28px; font-weight: 700; line-height: 34px; font-variant-numeric: tabular-nums; color: var(--ink); }
.kpi-num.acc { color: var(--acc); } .kpi-num.prev { color: var(--prevink); }
.kpi-num.ok { color: var(--ok); } .kpi-num.err { color: var(--err); }
.kpi-sub { font-family: var(--mono); font-size: 10px; color: var(--mut); }
.split-row { display: grid; grid-template-columns: 1.4fr 1fr; gap: 20px; }
.chart-legend { display: flex; gap: 12px; font-family: var(--mono); font-size: 10px; color: var(--mut); }
.chart-bars { display: flex; align-items: flex-end; gap: 8px; height: 160px; padding-top: 8px; }
.chart-col { display: flex; flex-direction: column; flex: 1; gap: 4px; height: 100%; justify-content: flex-end; }
.chart-bar { border-radius: 3px 3px 0 0; min-height: 2px; }
.chart-x { font-family: var(--mono); font-size: 9px; color: var(--mut); text-align: center; }
.chart-val { font-family: var(--mono); font-size: 10px; color: var(--ink2); text-align: center; font-weight: 600; }
.dark-card {
  background: var(--bgd); border-radius: 12px; padding: 20px;
  display: flex; flex-direction: column; gap: 12px;
}
.dark-card .card-title { color: var(--inkd); }
.dark-pre {
  margin: 0; font-family: var(--mono); font-size: 10.5px; line-height: 1.9;
  color: var(--ink2d); white-space: pre-wrap; word-break: break-word;
  overflow-y: auto; max-height: 260px;
}
.dark-foot { font-family: var(--mono); font-size: 10px; color: var(--ink2d); margin-top: auto; }
/* aZU manifest explorer */
.explorer { display: grid; grid-template-columns: 340px minmax(0,1fr); gap: 0; border: 1px solid var(--border); border-radius: 12px; overflow: clip; background: var(--surface); }
.tool-list { border-right: 1px solid var(--border); padding: 16px; display: flex; flex-direction: column; gap: 8px; max-height: 560px; overflow-y: auto; background: var(--bg); }
.tool-list-head { padding: 0 4px 6px; }
.tool-row {
  width: 100%; text-align: left; display: flex; flex-direction: column; gap: 4px;
  padding: 10px 12px; border-radius: 10px; border: 1px solid transparent;
  background: transparent; cursor: pointer; font-family: inherit;
}
.tool-row:hover { background: var(--surface); }
.tool-row[aria-current="true"] { background: var(--surface); border-left: 3px solid var(--acc); padding-left: 9px; }
.tool-row .tname { font-family: var(--mono); font-size: 12px; font-weight: 600; color: var(--ink); }
.tool-row .tpath { font-family: var(--display); font-size: 11px; color: var(--mut); }
.tool-row .tmeta { display: flex; align-items: center; gap: 8px; }
.hint {
  display: inline-flex; padding: 2px 6px; border-radius: 4px;
  font-family: var(--mono); font-size: 9px; font-weight: 700; line-height: 12px;
}
.hint-warn { background: var(--warnsub); color: var(--warn); }
.hint-ok { background: var(--oksub); color: var(--ok); }
.hint-prev { background: var(--prevsub); color: var(--prevink); }
.tool-detail { padding: 24px 28px; display: flex; flex-direction: column; gap: 16px; min-width: 0; }
.tool-title-row { display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }
.tool-title { font-family: var(--mono); font-size: 20px; font-weight: 700; color: var(--ink); }
.tool-desc { color: var(--ink2); font-family: var(--display); font-size: 14px; line-height: 1.6; max-width: 640px; margin: 0; }
.detail-cards { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; }
.schema-view { margin: 0; font-family: var(--mono); font-size: 11.5px; line-height: 1.9; color: var(--ink); white-space: pre-wrap; word-break: break-word; }
.schema-view .sk { color: var(--accink); }
.anno-line { font-family: var(--mono); font-size: 11.5px; line-height: 1.7; color: var(--mut); }
.anno-line b { font-weight: 600; }
.anno-line .v-err { color: var(--err); font-weight: 600; }
.anno-line .v-warn { color: var(--warn); font-weight: 600; }
.anno-line .v-ok { color: var(--ok); font-weight: 600; }
.anno-line .v-ink { color: var(--ink); }
.action-row { display: flex; flex-wrap: wrap; align-items: flex-end; gap: 10px; }
.code-view {
  margin: 0; padding: 12px; background: var(--surface); border: 1px solid var(--border);
  border-radius: 8px; color: var(--ink2); font-family: var(--mono); font-size: 11px;
  overflow-x: auto; max-height: 300px; white-space: pre-wrap; word-break: break-word;
}
/* QI-0 dry-run preview */
.preview-shell { display: none; flex-direction: column; gap: 16px; }
.preview-shell[data-visible="true"] { display: flex; }
.preview-grid { display: grid; grid-template-columns: 1fr 1.2fr; gap: 24px; }
.req-line { display: flex; gap: 10px; align-items: baseline; }
.req-method { font-family: var(--mono); font-size: 12px; font-weight: 700; color: var(--okd); }
.req-path { font-family: var(--mono); font-size: 12px; color: var(--ink2d); word-break: break-all; }
.req-kv { font-family: var(--mono); font-size: 11.5px; line-height: 1.7; }
.req-kv .k { color: var(--accd); }
.req-kv .v { color: var(--inkd); }
.req-kv.dim { color: var(--ink2d); }
.req-body { border-top: 1px solid var(--rowd); padding-top: 10px; font-family: var(--mono); font-size: 11.5px; color: var(--ink2d); white-space: pre-wrap; word-break: break-word; }
.diff-table { border: 1px solid var(--border); border-radius: 12px; overflow: clip; background: var(--surface); }
.diff-row { display: grid; grid-template-columns: 170px 1fr 1fr; padding: 11px 18px; align-items: center; border-bottom: 1px solid var(--border); }
.diff-row:last-child { border-bottom: none; }
.diff-row.head { padding: 9px 18px; }
.diff-row.fx { background: #FAFBFC; }
.diff-cell { font-family: var(--mono); font-size: 12px; color: var(--ink); overflow-wrap: anywhere; }
.diff-cell.cur { color: var(--mut); }
.diff-cell.new { color: var(--prevink); font-weight: 600; }
.diff-cell.warn { color: var(--warn); font-weight: 600; }
.diff-note { font-family: var(--mono); font-size: 10.5px; color: var(--mut); line-height: 1.6; }
/* a14A tenancy */
.tenancy-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }
.ten-col { display: flex; flex-direction: column; gap: 16px; }
.tbl { border: 1px solid var(--border); border-radius: 12px; overflow: clip; background: var(--surface); }
.tbl-row { display: grid; grid-template-columns: 1.4fr 1fr 1fr 1.2fr; padding: 12px 18px; align-items: center; border-bottom: 1px solid var(--border); }
.tbl-row:last-child { border-bottom: none; }
.tbl-row.head { padding: 9px 18px; }
.tbl-cell { font-family: var(--mono); font-size: 12px; color: var(--ink); }
.tbl-cell.dim { color: var(--ink2); }
.tbl-cell .sub { display: block; font-size: 10px; color: var(--mut); }
.usage-wrap { display: flex; align-items: center; gap: 8px; }
.usage-track { flex: 1; height: 6px; border-radius: 3px; background: var(--border); }
.usage-fill { height: 6px; border-radius: 3px; background: var(--acc); }
.usage-pct { font-family: var(--mono); font-size: 11px; color: var(--ink2); min-width: 34px; }
.key-row {
  display: flex; align-items: center; justify-content: space-between;
  background: var(--bg); border-radius: 8px; padding: 10px 14px; font-size: 12px;
}
.key-state { font-family: var(--mono); font-size: 11.5px; font-weight: 600; color: var(--ok); }
.key-state-muted { color: var(--mut); font-weight: 400; }
.guard-row { display: flex; align-items: center; justify-content: space-between; }
.guard-row .gname { font-family: var(--display); font-size: 13px; color: var(--ink); }
.guard-row .gval { font-family: var(--mono); font-size: 12px; color: var(--ink); }
.guard-row .gval.acc { color: var(--accink); font-weight: 600; }
.mini-bars { display: flex; align-items: flex-end; gap: 6px; height: 72px; }
.mini-bar { flex: 1; border-radius: 4px; background: var(--accsub); border: 1px solid #EBD9B8; min-height: 4px; }
.mini-bar.hot { background: var(--err); border-color: transparent; opacity: .85; }
.mini-bar.now { background: var(--acc); border-color: transparent; }
/* UG-0 error contract */
.err-card { background: var(--surface); border-left: 4px solid var(--err); border-radius: 12px; padding: 18px 22px; display: flex; flex-direction: column; gap: 10px; }
.err-card.warn-card { border-left-color: var(--warn); }
.err-head { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.err-code { background: var(--err); color: #fff; border-radius: 6px; padding: 4px 10px; font-family: var(--mono); font-size: 11px; font-weight: 700; }
.err-code.warn { background: var(--warn); }
.err-name { font-family: var(--display); font-size: 15px; font-weight: 600; color: var(--ink); }
.err-trace { margin-left: auto; font-family: var(--mono); font-size: 10px; color: var(--mut); }
.err-line { font-family: var(--mono); font-size: 11.5px; line-height: 1.7; color: var(--mut); }
.err-line .k { color: var(--mut); }
.err-line .v { color: var(--ink); }
.err-line .v.ok { color: var(--ok); font-weight: 600; }
.err-chips { display: flex; gap: 8px; padding-top: 8px; border-top: 1px solid var(--border); flex-wrap: wrap; }
.doctor-line { display: flex; gap: 10px; font-family: var(--mono); font-size: 12px; line-height: 2; }
.doctor-mark { color: var(--okd); font-weight: 700; }
.doctor-mark.warn { color: var(--warnd); }
.doctor-mark.err { color: var(--errd); }
.doctor-text { color: var(--ink2d); }
/* records timeline */
.data-list { display: flex; flex-direction: column; gap: 10px; }
.record-card { background: var(--surface); border: 1px solid var(--border); border-radius: 10px; padding: 12px 16px; display: flex; flex-direction: column; gap: 8px; }
.record-header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
.empty-state { padding: 18px; border: 1px dashed var(--border); border-radius: 8px; color: var(--mut); background: var(--surface); font-family: var(--mono); font-size: 11.5px; }
details summary { cursor: pointer; color: var(--prevink); font-weight: 600; padding: 6px 0; min-height: 30px; font-family: var(--mono); font-size: 11px; }
dialog {
  background: var(--bgd); color: var(--inkd);
  border: 1px solid var(--bordd); border-radius: 12px;
  padding: 24px 28px; max-width: 860px; width: calc(100% - 32px);
}
dialog::backdrop { background: rgba(13,15,18,.78); }
.dlg-title { margin: 0 0 4px; font-family: var(--display); font-size: 17px; font-weight: 600; color: var(--inkd); }
.dlg-desc { margin: 0 0 16px; font-family: var(--mono); font-size: 11px; color: var(--ink2d); }
.dlg-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 20px; }
.lifo-list { display: flex; flex-direction: column; gap: 10px; }
.lifo-step { display: flex; gap: 10px; align-items: flex-start; background: var(--surfd); border: 1px solid var(--rowd); border-radius: 10px; padding: 11px 14px; }
.lifo-num { background: var(--err); color: #fff; border-radius: 6px; padding: 2px 7px; font-family: var(--mono); font-size: 11px; font-weight: 700; }
.lifo-name { font-family: var(--mono); font-size: 12px; color: var(--accd); }
.lifo-sub { font-family: var(--mono); font-size: 10.5px; color: var(--ink2d); }
.warn-box { background: var(--hovd); border-radius: 10px; padding: 12px; display: flex; flex-direction: column; gap: 6px; }
.warn-box .wt { font-family: var(--mono); font-size: 11px; font-weight: 600; color: var(--warnd); }
.warn-box .wb { font-family: var(--mono); font-size: 10.5px; color: var(--ink2d); line-height: 1.6; }
.dialog-actions { display: flex; justify-content: flex-end; gap: 10px; margin-top: 18px; }
.btn-dghost { background: transparent; border: 1px solid var(--strongd); color: var(--ink2d); }
@media (max-width: 1020px) {
  .kpi-grid { grid-template-columns: repeat(2, minmax(0,1fr)); }
  .split-row, .preview-grid, .tenancy-grid, .detail-cards, .dlg-grid { grid-template-columns: 1fr; }
  .explorer { grid-template-columns: 1fr; }
  .tool-list { border-right: none; border-bottom: 1px solid var(--border); max-height: 280px; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: 0.01ms !important; animation-iteration-count: 1 !important;
    transition-duration: 0.01ms !important; scroll-behavior: auto !important;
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
    <span id="mode-badge" class="badge badge-acc">mode: %%GATEWAY_MODE%%</span>
    <span class="sub mono" style="font-size:11px;color:var(--mut)">/mcp/tools.json · MCP 2025-03-26</span>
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
    <button id="refresh-btn" type="button" class="btn btn-acc" aria-keyshortcuts="r">Refresh (R)</button>
  </div>
</header>

<nav aria-label="Console sections" class="console-nav">
  <a href="#panel-observability">Observability</a>
  <a href="#panel-manifest">Tool manifest</a>
  <a href="#panel-preview">Dry-run preview</a>
  <a href="#panel-tenancy">Tenancy</a>
  <a href="#panel-errors">Error contract</a>
  <a href="#panel-timeline">Records</a>
</nav>

<div id="status-banner" role="status" aria-live="polite" class="status-banner">
  Governance console ready. Press / to filter tools or R to refresh tenant state.
</div>

<main id="main-content" tabindex="-1" class="console-main">

  <section id="panel-observability" aria-labelledby="heading-obs" class="panel">
    <div class="panel-head">
      <h2 id="heading-obs">Observability</h2>
      <span class="sub">/mcp/metrics · OpenMetrics</span>
      <span class="right">
        <span id="obs-tenant-chip" class="chip">tenant: default</span>
        <span class="chip chip-acc">Scrape target</span>
      </span>
    </div>
    <div class="kpi-grid">
      <div class="kpi-card">
        <div class="label">Total requests</div>
        <div id="kpi-total_requests" class="kpi-num acc">0</div>
        <div id="kpi-replays-sub" class="kpi-sub">0 idempotent replays</div>
      </div>
      <div class="kpi-card">
        <div class="label">Dry-run previews</div>
        <div id="kpi-dry_runs" class="kpi-num prev">0</div>
        <div id="kpi-dryrun-sub" class="kpi-sub">X-Dry-Run gated</div>
      </div>
      <div class="kpi-card">
        <div class="label">Self-healed errors</div>
        <div id="kpi-self_healed_count" class="kpi-num ok">0</div>
        <div id="kpi-heal-sub" class="kpi-sub">of 0 validation errors</div>
      </div>
      <div class="kpi-card">
        <div class="label">Rollbacks</div>
        <div id="kpi-rollbacks" class="kpi-num">0</div>
        <div id="kpi-rb-sub" class="kpi-sub">LIFO compensating</div>
      </div>
    </div>
    <div class="split-row">
      <div class="card">
        <div style="display:flex;align-items:center;justify-content:space-between">
          <div class="card-title">Records by outcome</div>
          <div class="chart-legend">
            <span><span style="color:var(--acc)">●</span> committed</span>
            <span><span style="color:var(--prev)">◌</span> preview</span>
            <span><span style="color:var(--err)">✕</span> rolled back</span>
            <span><span style="color:var(--warn)">◆</span> in flight</span>
          </div>
        </div>
        <div id="outcome-chart" class="chart-bars" role="img" aria-label="Record counts by outcome"></div>
      </div>
      <div class="dark-card">
        <div class="card-title">Live exposition · /mcp/metrics</div>
        <pre id="metrics-tail" class="dark-pre" tabindex="0" aria-label="Prometheus exposition tail">loading…</pre>
        <div class="dark-foot">tenant-scoped counters · org_id label cardinality capped · self-heal counter tracks 4xx→2xx retries</div>
      </div>
    </div>
  </section>

  <section id="panel-manifest" aria-labelledby="heading-manifest" class="panel">
    <div class="panel-head">
      <h2 id="heading-manifest">Tool manifest</h2>
      <span class="sub">/mcp/tools.json · MCP 2025-03-26</span>
      <span class="right">
        <button id="filter-all" type="button" class="chip" data-active="true">☰ all tools</button>
        <button id="filter-mut" type="button" class="chip" data-active="false">◆ mutating</button>
        <span id="tool-count-chip" class="chip chip-acc">— tools</span>
      </span>
    </div>
    <div class="explorer">
      <div class="tool-list">
        <div class="tool-list-head">
          <div class="label" id="tool-count-label">Tools · —</div>
        </div>
        <input id="tool-search" type="search" placeholder="Filter actions… ( / )" aria-label="Filter actions" aria-keyshortcuts="/">
        <div id="tool-catalog" role="list" aria-label="Registered agent actions"></div>
      </div>
      <div class="tool-detail">
        <div id="tool-detail-head" class="tool-title-row">
          <span id="tool-title" class="tool-title">select a tool</span>
        </div>
        <p id="tool-desc" class="tool-desc">Pick an action on the left to inspect its schema, annotations, and governance surface.</p>
        <div class="detail-cards">
          <div class="card" style="background:var(--bg)">
            <div class="label">Input schema</div>
            <pre id="tool-schema" class="schema-view" tabindex="0">{}</pre>
          </div>
          <div class="card" style="background:var(--bg)">
            <div class="label">Annotations</div>
            <div id="tool-annos"></div>
          </div>
        </div>
        <details id="call-details" open>
          <summary>Call via /mcp/rpc — arguments + governance headers</summary>
          <div style="display:flex;flex-direction:column;gap:10px;padding-top:6px">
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
              <label for="payload-editor">Arguments (JSON)</label>
              <textarea id="payload-editor" rows="6" spellcheck="false">{}</textarea>
            </div>
            <div class="action-row">
              <button id="dry-run-btn" type="button" class="btn btn-prev" aria-busy="false">Dry-run this tool</button>
              <button id="live-run-btn" type="button" class="btn btn-acc" aria-busy="false">Call via /mcp/rpc →</button>
              <button id="copy-curl-btn" type="button" class="btn">Copy JSON-RPC cURL</button>
            </div>
          </div>
        </details>
        <pre id="playground-output" class="code-view" tabindex="0" aria-label="Raw JSON-RPC response">Select a tool to inspect examplePayload, planned_changes, state_diff, or field_hints.</pre>
      </div>
    </div>
  </section>

  <section id="panel-preview" aria-labelledby="heading-preview" class="panel preview-shell" data-visible="false">
    <div class="panel-head">
      <h2 id="heading-preview">Dry-run preview</h2>
      <span class="chip chip-prev">◌ no mutations applied</span>
      <span class="right">
        <span id="preview-tx-chip" class="chip" style="display:none"></span>
        <button id="commit-btn" type="button" class="btn btn-ink">Commit preview →</button>
      </span>
    </div>
    <div class="preview-grid">
      <div class="ten-col">
        <div class="label" id="preview-req-label">Request</div>
        <div class="dark-card">
          <div class="req-line">
            <span id="preview-method" class="req-method">POST</span>
            <span id="preview-path" class="req-path">/mcp/rpc</span>
          </div>
          <div id="preview-headers" style="display:flex;flex-direction:column;gap:4px"></div>
          <pre id="preview-body" class="req-body">{}</pre>
        </div>
        <div id="preview-footnote" class="diff-note"></div>
        <div id="approvals-wrap" style="display:flex;flex-direction:column;gap:8px">
          <div class="label">Active approvals</div>
          <div id="approvals-container" class="empty-state">No active dry-run approvals for this tenant.</div>
        </div>
      </div>
      <div class="ten-col">
        <div class="label" id="preview-resp-label">Response · dry_run: true · state diff</div>
        <div id="diff-table" class="diff-table" role="table" aria-label="Dry-run state diff">
          <div class="diff-row head">
            <div class="diff-cell label" style="padding:0">Field</div>
            <div class="diff-cell label" style="padding:0">Current</div>
            <div class="diff-cell label" style="padding:0">Preview</div>
          </div>
          <div id="diff-rows"></div>
        </div>
        <div class="action-row">
          <button id="approve-btn" type="button" class="btn btn-acc" style="flex:1" aria-busy="false">Approve &amp; commit</button>
          <button id="discard-btn" type="button" class="btn" style="flex:1">Discard</button>
        </div>
        <div class="diff-note">Rollback available while the record is retained · LIFO order · preview-rollback shows impact before executing</div>
      </div>
    </div>
  </section>

  <section id="panel-tenancy" aria-labelledby="heading-tenancy" class="panel">
    <div class="panel-head">
      <h2 id="heading-tenancy">Tenancy &amp; guardrails</h2>
      <span class="sub">zero-trust · per-tenant isolation</span>
      <span class="right"><span id="tenancy-org-chip" class="chip chip-acc">org: default</span></span>
    </div>
    <div class="tenancy-grid">
      <div class="ten-col">
        <div class="label">Tenant · active scope</div>
        <div class="tbl" role="table" aria-label="Active tenant">
          <div class="tbl-row head">
            <div class="tbl-cell label" style="padding:0">Tenant</div>
            <div class="tbl-cell label" style="padding:0">Keys</div>
            <div class="tbl-cell label" style="padding:0">Req/min</div>
            <div class="tbl-cell label" style="padding:0">Burst pool used</div>
          </div>
          <div class="tbl-row">
            <div class="tbl-cell">
              <span id="tenant-org-name" style="font-weight:600">default</span>
              <span id="tenant-keys-sub" class="sub">0 keys bound</span>
            </div>
            <div id="tenant-keys-cell" class="tbl-cell dim">0 bound</div>
            <div id="tenant-rpm-cell" class="tbl-cell">—</div>
            <div class="tbl-cell">
              <div class="usage-wrap">
                <div class="usage-track"><div id="tenant-usage-fill" class="usage-fill" style="width:0%"></div></div>
                <span id="tenant-usage-pct" class="usage-pct">0%</span>
              </div>
            </div>
          </div>
        </div>
        <div class="label" style="margin-top:6px">Auth</div>
        <div class="card">
          <div style="display:flex;align-items:center;justify-content:space-between">
            <div class="card-title">API keys</div>
            <span class="mono" style="font-size:11px;color:var(--accink);font-weight:600">%%KEY_COUNT%% configured</span>
          </div>
          <div style="display:flex;flex-direction:column;gap:8px">
            %%KEY_ROWS%%
          </div>
          <div class="diff-note">Keys are constant-time compared · never logged · JWT auth supported per tenant · tails shown only, secrets stay server-side</div>
        </div>
      </div>
      <div class="ten-col">
        <div class="label">Rate limiting · token bucket</div>
        <div class="card">
          <div style="display:flex;align-items:center;justify-content:space-between">
            <div class="card-title"><span id="rl-org-label">default</span> — burst allowance</div>
            <span id="rl-line" class="mono" style="font-size:12px">%%RATE_LIMIT_LABEL%%</span>
          </div>
          <div class="usage-wrap" style="gap:10px">
            <div class="usage-track" style="height:10px;border-radius:5px"><div id="rl-usage-fill" class="usage-fill" style="height:10px;border-radius:5px;width:0%"></div></div>
            <span id="rl-usage-pct" class="usage-pct">0%</span>
          </div>
          <div style="background:var(--bg);border-radius:8px;padding:12px;display:flex;flex-direction:column;gap:6px">
            <div class="mono" style="font-size:11px;font-weight:600;color:var(--warn)">◆ 429 posture</div>
            <div class="diff-note">Rate-limit denials return <b>Retry-After</b> plus the error contract — agents self-correct in one turn; nothing is dropped silently.</div>
          </div>
        </div>
        <div class="label" style="margin-top:6px">Request guardrails</div>
        <div class="card" style="gap:12px">
          <div class="guard-row"><span class="gname">Max body size</span><span class="gval">%%MAX_BODY_LABEL%%</span></div>
          <div class="guard-row"><span class="gname">Dry-run approval TTL</span><span class="gval">%%DRY_RUN_TTL_LABEL%% · single-use</span></div>
          <div class="guard-row"><span class="gname">In-flight lease TTL</span><span class="gval">%%IN_FLIGHT_TTL_LABEL%%</span></div>
          <div class="guard-row"><span class="gname">Idempotency store</span><span class="gval acc">%%STORE_TYPE_LABEL%%</span></div>
          <div class="guard-row"><span class="gname">Audit export</span><span class="gval acc">SHA-256 checksum manifest</span></div>
        </div>
      </div>
    </div>
  </section>

  <section id="panel-errors" aria-labelledby="heading-errors" class="panel">
    <div class="panel-head">
      <h2 id="heading-errors">Error contract</h2>
      <span class="sub">every 4xx/5xx is self-healing</span>
      <span class="right"><span id="contract-status-chip" class="chip">probe: idle</span></span>
    </div>
    <div class="tenancy-grid">
      <div class="ten-col">
        <div class="label">Live probe · POST /mcp/rpc (invalid params)</div>
        <div id="probe-card" class="err-card">
          <div class="err-head">
            <span id="probe-status" class="err-code">—</span>
            <span id="probe-name" class="err-name">run a refresh to probe the contract</span>
          </div>
          <div id="probe-lines"></div>
          <div class="err-chips">
            <span class="chip chip-acc">agent recovers in one turn</span>
            <span class="chip">no human in the loop</span>
          </div>
        </div>
        <div class="label" style="margin-top:6px">429 · per-tenant rate limit</div>
        <div class="err-card warn-card">
          <div class="err-head">
            <span class="err-code warn">429</span>
            <span class="err-name">tenant_rate_limited</span>
          </div>
          <div class="err-line"><span class="k">"fix"</span>: <span class="v">"Retry after Retry-After seconds."</span> · <span class="k">"retryable"</span>: <span class="v ok">true</span> · header <span class="v" style="color:var(--accink);font-weight:600">Retry-After</span></div>
        </div>
      </div>
      <div class="ten-col">
        <div class="label">Doctor · live checks</div>
        <div class="dark-card" style="flex:1">
          <div class="req-line">
            <span style="width:10px;height:10px;border-radius:50%;background:#3A4A40"></span>
            <span style="width:10px;height:10px;border-radius:50%;background:#3A4A40"></span>
            <span style="width:10px;height:10px;border-radius:50%;background:#3A4A40"></span>
            <span class="mono" style="font-size:10px;color:var(--ink2d);margin-left:8px">console checks — %%APP_NAME%%</span>
          </div>
          <div id="doctor-lines"></div>
          <div class="dark-foot">Every console capability has an API equivalent · contract fields verified against live responses</div>
        </div>
      </div>
    </div>
  </section>

  <section id="panel-timeline" aria-labelledby="heading-timeline" class="panel">
    <div class="panel-head">
      <h2 id="heading-timeline">Records · LIFO timeline</h2>
      <span class="sub">redacted audit log from /mcp/records</span>
      <span class="right">
        <select id="status-filter" aria-label="Filter by status" style="min-height:32px">
          <option value="ALL">ALL</option>
          <option value="COMMITTED">COMMITTED</option>
          <option value="ROLLED_BACK">ROLLED_BACK</option>
          <option value="IN_FLIGHT">IN_FLIGHT</option>
        </select>
        <input id="tx-filter" type="search" placeholder="Filter tx / key…" aria-label="Filter by transaction or key" style="min-height:32px;max-width:240px">
      </span>
    </div>
    <div id="records-container" class="empty-state">No mutations recorded for this tenant yet.</div>
  </section>
</main>

<dialog id="rollback-dialog" aria-labelledby="rollback-dialog-title" aria-describedby="rollback-dialog-desc">
  <h2 id="rollback-dialog-title" class="dlg-title">Rollback preview</h2>
  <p id="rollback-dialog-desc" class="dlg-desc">LIFO order · compensating actions · executes nothing until confirmed</p>
  <div class="dlg-grid">
    <div>
      <div class="label" style="color:var(--ink2d);margin-bottom:8px;display:block">Actions in scope</div>
      <pre id="rollback-preview-box" class="dark-pre" tabindex="0" aria-label="Rollback preview impact" style="background:var(--surfd);border:1px solid var(--rowd);border-radius:10px;padding:12px;max-height:300px">Loading non-destructive rollback preview…</pre>
    </div>
    <div style="display:flex;flex-direction:column;gap:14px">
      <div id="lifo-steps" class="lifo-list"></div>
      <div id="lifo-warnings" class="warn-box" style="display:none">
        <div class="wt">◆ irreversible effects</div>
        <div id="lifo-warnings-body" class="wb"></div>
      </div>
    </div>
  </div>
  <div class="dialog-actions">
    <button id="dialog-cancel-btn" type="button" class="btn btn-dghost">Cancel (Esc)</button>
    <button id="dialog-confirm-btn" type="button" class="btn btn-err" aria-busy="false">Execute rollback</button>
  </div>
</dialog>

<script>
(function () {
  var KEY_MAP = %%KEY_MAP_JSON%%;
  var state = {
    apiKey: "", tools: [], selectedTool: null, records: [],
    diagnostics: {}, approvals: [],
    currentOrg: "default",
    pendingRollbackUrl: null, pendingRollbackLabel: "",
    lastFocusedTrigger: null,
    lastDryRun: null,
    toolFilter: "all",
    probe: null
  };

  function el(id) { return document.getElementById(id); }
  var orgInput = el("org-id-input"), keyInput = el("api-key-input"),
      refreshBtn = el("refresh-btn"), banner = el("status-banner"),
      searchInput = el("tool-search"), catalogEl = el("tool-catalog"),
      toolTitle = el("tool-title"), toolDesc = el("tool-desc"),
      toolSchema = el("tool-schema"), toolAnnos = el("tool-annos"),
      toolDetailHead = el("tool-detail-head"), toolCountLabel = el("tool-count-label"),
      toolCountChip = el("tool-count-chip"),
      filterAll = el("filter-all"), filterMut = el("filter-mut"),
      idemInput = el("idem-key-input"), txInput = el("tx-id-input"),
      payloadEditor = el("payload-editor"),
      dryRunBtn = el("dry-run-btn"), liveRunBtn = el("live-run-btn"),
      copyCurlBtn = el("copy-curl-btn"), playgroundOut = el("playground-output"),
      approvalsContainer = el("approvals-container"),
      statusFilter = el("status-filter"), txFilter = el("tx-filter"),
      recordsContainer = el("records-container"),
      previewShell = el("panel-preview"), commitBtn = el("commit-btn"),
      approveBtn = el("approve-btn"), discardBtn = el("discard-btn"),
      previewTxChip = el("preview-tx-chip"),
      dialog = el("rollback-dialog"), dialogDesc = el("rollback-dialog-desc"),
      previewBox = el("rollback-preview-box"), lifoSteps = el("lifo-steps"),
      lifoWarnings = el("lifo-warnings"), lifoWarningsBody = el("lifo-warnings-body"),
      dialogCancelBtn = el("dialog-cancel-btn"), dialogConfirmBtn = el("dialog-confirm-btn");

  function freshIdemKey() {
    return "console-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 7);
  }
  function setStatus(msg, tone) {
    banner.textContent = msg;
    banner.setAttribute("data-tone", tone || "info");
  }
  function isDialogOpen() { return Boolean(dialog.open || dialog.hasAttribute("open")); }
  function esc(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function buildHeaders(extra) {
    var headers = { "Accept": "application/json" };
    var orgVal = (orgInput.value || "").trim();
    if (orgVal) headers["X-Org-Id"] = orgVal;
    if (state.apiKey) {
      headers["Authorization"] = "Bearer " + state.apiKey;
      headers["X-API-Key"] = state.apiKey;
    }
    if (extra) Object.keys(extra).forEach(function (k) { headers[k] = extra[k]; });
    return headers;
  }
  function keysBoundTo(org) {
    var n = 0;
    Object.keys(KEY_MAP).forEach(function (t) { if (KEY_MAP[t] === org) n++; });
    return n;
  }

  /* ---------- tool manifest explorer (aZU) ---------- */
  function selectToolByName(name) {
    var found = state.tools.find(function (t) { return t.name === name; }) || null;
    state.selectedTool = found;
    renderCatalog();
    renderToolDetail();
    if (found) {
      payloadEditor.value = JSON.stringify(found.examplePayload || {}, null, 2);
      idemInput.value = freshIdemKey();
    }
  }
  function hintBadge(text, cls) {
    return '<span class="hint ' + cls + '">' + esc(text) + "</span>";
  }
  function renderCatalog() {
    var q = (searchInput.value || "").trim().toLowerCase();
    catalogEl.textContent = "";
    var filtered = state.tools.filter(function (t) {
      if (state.toolFilter === "mut" && (t.annotations || {}).readOnlyHint) return false;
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
      btn.className = "tool-row";
      btn.setAttribute("role", "listitem");
      if (state.selectedTool && state.selectedTool.name === tool.name) {
        btn.setAttribute("aria-current", "true");
      }
      var ann = tool.annotations || {};
      var meta = document.createElement("div");
      meta.className = "tmeta";
      var nameSpan = document.createElement("span");
      nameSpan.className = "tname";
      nameSpan.textContent = tool.name;
      meta.appendChild(nameSpan);
      if (ann.readOnlyHint) {
        meta.insertAdjacentHTML("beforeend", hintBadge("read-only", "hint-ok"));
      } else if (ann.destructiveHint) {
        meta.insertAdjacentHTML("beforeend", hintBadge("◆ destructive", "hint-warn"));
      } else {
        meta.insertAdjacentHTML("beforeend", hintBadge("mutating", "hint-prev"));
      }
      var pathSpan = document.createElement("span");
      pathSpan.className = "tpath";
      pathSpan.textContent = tool.method + " " + tool.path;
      btn.appendChild(meta);
      btn.appendChild(pathSpan);
      btn.addEventListener("click", function () { selectToolByName(tool.name); });
      catalogEl.appendChild(btn);
    });
  }
  function annoLine(k, v, cls) {
    return '<div class="anno-line">' + esc(k) + ': <span class="' + (cls || "v-ink") + '">' + esc(v) + "</span></div>";
  }
  function boolCls(b) { return b ? "v-ok" : "v-err"; }
  function renderToolDetail() {
    var t = state.selectedTool;
    toolDetailHead.querySelectorAll(".hint").forEach(function (n) { n.remove(); });
    if (!t) {
      toolTitle.textContent = "select a tool";
      toolDesc.textContent = "Pick an action on the left to inspect its schema, annotations, and governance surface.";
      toolSchema.textContent = "{}";
      toolAnnos.textContent = "";
      return;
    }
    toolTitle.textContent = t.name;
    var ann = t.annotations || {};
    var chips = "";
    if (ann.destructiveHint) chips += hintBadge("◆ destructiveHint", "hint-warn");
    if (ann.supportsDryRun) chips += hintBadge("supportsDryRun", "hint-prev");
    if (ann.supportsRollback) chips += hintBadge("supportsRollback", "hint-ok");
    if (ann.readOnlyHint) chips += hintBadge("readOnlyHint", "hint-ok");
    toolDetailHead.insertAdjacentHTML("beforeend", chips);
    toolDesc.textContent = t.description || "";
    var schema = t.inputSchema || {};
    var pretty = JSON.stringify(schema, null, 2) || "{}";
    toolSchema.innerHTML = esc(pretty).replace(/&quot;([A-Za-z0-9_-]+)&quot;:/g,
      '<span class="sk">&quot;$1&quot;</span>:');
    var revCls = t.reversibility === "reversible" ? "v-ok" : (t.reversibility === "compensatable" ? "v-warn" : "v-err");
    toolAnnos.innerHTML =
      annoLine("method", t.method + " " + t.path) +
      annoLine("readOnlyHint", String(!!ann.readOnlyHint), boolCls(!!ann.readOnlyHint)) +
      annoLine("destructiveHint", String(!!ann.destructiveHint), ann.destructiveHint ? "v-warn" : "v-ok") +
      annoLine("idempotentHint", String(!!ann.idempotentHint), boolCls(!!ann.idempotentHint)) +
      annoLine("supportsDryRun", String(!!ann.supportsDryRun), boolCls(!!ann.supportsDryRun)) +
      annoLine("reversibility", t.reversibility || "irreversible", revCls) +
      annoLine("rollbackConfidence", String(t.rollbackConfidence != null ? t.rollbackConfidence : 0)) +
      annoLine("requiredHeaders", (t.requiredHeaders || []).join(", ") || "—") +
      annoLine("tenant scope", orgInput.value.trim() || "default");
  }

  /* ---------- observability (aZT) ---------- */
  function setKpi(id, val) { el(id).textContent = String(val == null ? 0 : val); }
  function renderKpis() {
    var d = state.diagnostics;
    setKpi("kpi-total_requests", d.total_requests);
    setKpi("kpi-dry_runs", d.dry_runs);
    setKpi("kpi-self_healed_count", d.self_healed_count);
    setKpi("kpi-rollbacks", d.rollbacks);
    el("kpi-replays-sub").textContent = (d.idempotent_replays || 0) + " idempotent replays";
    el("kpi-heal-sub").textContent = "of " + (d.validation_errors || 0) + " validation errors";
    var cov = d.actions_by_reversibility || {};
    var rev = (cov.reversible || 0) + (cov.compensatable || 0);
    el("kpi-rb-sub").textContent = rev + " reversible/compensatable actions";
    el("kpi-dryrun-sub").textContent = "X-Dry-Run gated";
    el("obs-tenant-chip").textContent = "tenant: " + (d.org_id || state.currentOrg);
    el("tenancy-org-chip").textContent = "org: " + (d.org_id || state.currentOrg);
    var org = d.org_id || state.currentOrg;
    el("tenant-org-name").textContent = org;
    var bound = keysBoundTo(org);
    el("tenant-keys-sub").textContent = bound + " keys bound";
    el("tenant-keys-cell").textContent = bound + " bound";
    el("rl-org-label").textContent = org;
    if (d.rate_limit_per_minute != null) {
      el("tenant-rpm-cell").textContent = String(d.rate_limit_per_minute);
    } else {
      el("tenant-rpm-cell").textContent = "unlimited";
    }
    var pct = 0;
    if (d.rate_limit_burst != null && d.burst_tokens_remaining != null && d.rate_limit_burst > 0) {
      pct = Math.max(0, Math.min(100, Math.round((1 - d.burst_tokens_remaining / d.rate_limit_burst) * 100)));
    }
    el("tenant-usage-fill").style.width = pct + "%";
    el("tenant-usage-pct").textContent = pct + "%";
    el("rl-usage-fill").style.width = pct + "%";
    el("rl-usage-pct").textContent = pct + "%";
  }
  function renderOutcomeChart() {
    var wrap = el("outcome-chart");
    wrap.textContent = "";
    var committed = 0, rolled = 0, inflight = 0;
    state.records.forEach(function (r) {
      if (r.rolled_back) rolled++;
      else if (r.status === "IN_FLIGHT") inflight++;
      else if (r.status === "COMMITTED") committed++;
    });
    var previews = state.diagnostics.dry_runs || 0;
    var cols = [
      { label: "committed", n: committed, color: "var(--acc)" },
      { label: "preview", n: previews, color: "var(--prev)" },
      { label: "rolled back", n: rolled, color: "var(--err)" },
      { label: "in flight", n: inflight, color: "var(--warn)" }
    ];
    var max = Math.max.apply(null, cols.map(function (c) { return c.n; }).concat([1]));
    cols.forEach(function (c) {
      var col = document.createElement("div");
      col.className = "chart-col";
      var val = document.createElement("div");
      val.className = "chart-val"; val.textContent = String(c.n);
      var bar = document.createElement("div");
      bar.className = "chart-bar";
      bar.style.background = c.color;
      bar.style.height = Math.max(2, Math.round((c.n / max) * 100)) + "%";
      var lab = document.createElement("div");
      lab.className = "chart-x"; lab.textContent = c.label;
      col.appendChild(val); col.appendChild(bar); col.appendChild(lab);
      wrap.appendChild(col);
    });
  }

  /* ---------- dry-run preview (QI-0) ---------- */
  function fmtVal(v) {
    if (v === undefined) return "—";
    if (typeof v === "string") return '"' + v + '"';
    return JSON.stringify(v);
  }
  function diffPairs(diff) {
    var rows = [];
    function emit(field, v, depth) {
      if (v && typeof v === "object" && !Array.isArray(v)) {
        var cur = v.current !== undefined ? v.current : (v.from !== undefined ? v.from : v.before);
        var nxt = v.preview !== undefined ? v.preview : (v.to !== undefined ? v.to : v.after);
        if (cur !== undefined || nxt !== undefined) {
          rows.push({ field: field, cur: cur, next: nxt, fx: false });
          return;
        }
        if (depth < 2) {
          Object.keys(v).forEach(function (sub) { emit(field + "." + sub, v[sub], depth + 1); });
          return;
        }
      }
      rows.push({ field: field, cur: undefined, next: v, fx: false });
    }
    Object.keys(diff || {}).forEach(function (k) { emit(k, diff[k], 0); });
    return rows;
  }
  function renderDryRunPreview(result) {
    var t = state.selectedTool || {};
    previewShell.setAttribute("data-visible", "true");
    el("preview-req-label").textContent = "Request · " + (t.method || "POST") + " " + (t.path || "/mcp/rpc");
    el("preview-method").textContent = t.method || "POST";
    el("preview-path").textContent = t.path || "/mcp/rpc";
    var hdr = el("preview-headers");
    hdr.innerHTML =
      '<div class="req-kv"><span class="k">"X-Dry-Run"</span>: <span class="v">"true"</span></div>' +
      (txInput.value.trim() ? '<div class="req-kv"><span class="k">"X-Agent-Transaction-Id"</span>: <span class="v">"' + esc(txInput.value.trim()) + '"</span></div>' : "") +
      '<div class="req-kv dim">"Idempotency-Key": "' + esc(idemInput.value.trim() || "—") + '"</div>' +
      '<div class="req-kv dim">"X-Org-Id": "' + esc(orgInput.value.trim() || "default") + '"</div>' +
      (state.apiKey ? '<div class="req-kv dim">"Authorization": "Bearer …"</div>' : "");
    el("preview-body").textContent = payloadEditor.value || "{}";
    if (txInput.value.trim()) {
      previewTxChip.style.display = "";
      previewTxChip.textContent = txInput.value.trim();
    } else {
      previewTxChip.style.display = "none";
    }
    el("preview-resp-label").textContent = "Response 200 · dry_run: true · state diff";
    var rowsEl = el("diff-rows");
    rowsEl.textContent = "";
    var rows = diffPairs(result.state_diff);
    (result.planned_changes || []).forEach(function () {});
    if (rows.length === 0 && (result.planned_changes || []).length === 0) {
      rows.push({ field: "state", cur: "unchanged", next: "no field-level diff reported", fx: false });
    }
    rows.forEach(function (r) {
      var div = document.createElement("div");
      div.className = "diff-row" + (r.fx ? " fx" : "");
      div.innerHTML = '<div class="diff-cell">' + esc(r.field) + '</div>' +
        '<div class="diff-cell cur">' + esc(fmtVal(r.cur)) + '</div>' +
        '<div class="diff-cell new">→ ' + esc(fmtVal(r.next)) + "</div>";
      rowsEl.appendChild(div);
    });
    (result.planned_changes || []).forEach(function (c) {
      var div = document.createElement("div");
      div.className = "diff-row fx";
      div.innerHTML = '<div class="diff-cell" style="color:var(--mut)">planned</div>' +
        '<div class="diff-cell cur">—</div>' +
        '<div class="diff-cell new">' + esc(String(c)) + "</div>";
      rowsEl.appendChild(div);
    });
    (result.side_effects || []).forEach(function (s) {
      var div = document.createElement("div");
      div.className = "diff-row fx";
      div.innerHTML = '<div class="diff-cell" style="color:var(--mut)">' + esc(String(s).split(" ")[0] || "effect") + '</div>' +
        '<div class="diff-cell cur">—</div>' +
        '<div class="diff-cell warn">◆ ' + esc(String(s)) + "</div>";
      rowsEl.appendChild(div);
    });
    var nFx = (result.side_effects || []).length;
    el("preview-footnote").textContent =
      "Approval recorded for this fingerprint · single-use · "
      + nFx + " declared side effect" + (nFx === 1 ? "" : "s")
      + (result.reversible === false ? " · NOT reversible" : "");
    if (result.reversible === false) {
      el("preview-footnote").innerHTML += ' <span style="color:var(--err)">· not reversible</span>';
    }
    state.lastDryRun = { idem: idemInput.value.trim(), tx: txInput.value.trim(), body: payloadEditor.value };
  }
  function discardPreview() {
    previewShell.setAttribute("data-visible", "false");
    state.lastDryRun = null;
    setStatus("Dry-run preview discarded.", "info");
  }

  /* ---------- records / approvals / metrics ---------- */
  function renderApprovals() {
    var list = state.approvals;
    approvalsContainer.textContent = "";
    if (list.length === 0) {
      approvalsContainer.className = "empty-state";
      approvalsContainer.textContent = "No active dry-run approvals for tenant '" + state.currentOrg + "'.";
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
      fp.style.fontSize = "11px";
      fp.textContent = "sha256:" + String(item.request_fingerprint).slice(0, 20) + "…";
      var ttl = document.createElement("span");
      ttl.className = "chip chip-prev";
      ttl.textContent = "TTL " + item.ttl_remaining_seconds + "s";
      row.appendChild(fp);
      row.appendChild(ttl);
      card.appendChild(row);
      approvalsContainer.appendChild(card);
    });
  }
  function statusChip(rec) {
    var eff = rec.rolled_back ? "ROLLED_BACK" : rec.status;
    var cls = eff === "ROLLED_BACK" ? "chip-err" : (eff === "IN_FLIGHT" ? "chip-warn" : "chip-ok");
    var glyph = eff === "ROLLED_BACK" ? "✕ " : (eff === "IN_FLIGHT" ? "◆ " : "● ");
    return '<span class="chip ' + cls + '">' + glyph + eff + "</span>";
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
      left.insertAdjacentHTML("beforeend", statusChip(rec));
      var title = document.createElement("strong");
      title.style.fontFamily = "var(--mono)";
      title.style.fontSize = "12px";
      title.textContent = rec.action_name + " (" + rec.method + " " + rec.path + ")";
      var meta = document.createElement("span");
      meta.className = "mono";
      meta.style.cssText = "font-size:10.5px;color:var(--mut)";
      meta.textContent = "key=" + rec.idempotency_key + (rec.transaction_id ? " tx=" + rec.transaction_id : "");
      left.appendChild(title);
      left.appendChild(meta);
      header.appendChild(left);
      if (!rec.rolled_back && rec.status === "COMMITTED") {
        var btnGroup = document.createElement("div");
        btnGroup.className = "action-row";
        var encKey = encodeURIComponent(rec.idempotency_key);
        var rbBtn = document.createElement("button");
        rbBtn.type = "button"; rbBtn.className = "btn btn-err"; rbBtn.textContent = "Rollback";
        rbBtn.addEventListener("click", function () {
          openRollbackModal("/mcp/rollback/" + encKey, "/mcp/rollback/" + encKey + "/preview", "key '" + rec.idempotency_key + "'");
        });
        btnGroup.appendChild(rbBtn);
        if (rec.transaction_id) {
          var encTx = encodeURIComponent(rec.transaction_id);
          var txBtn = document.createElement("button");
          txBtn.type = "button"; txBtn.className = "btn"; txBtn.textContent = "Rollback tx";
          txBtn.addEventListener("click", function () {
            openRollbackModal("/mcp/transactions/" + encTx + "/rollback", "/mcp/transactions/" + encTx + "/preview-rollback", "transaction '" + rec.transaction_id + "'");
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

  /* ---------- error contract + doctor (UG-0) ---------- */
  function doctor(mark, cls, text) {
    return '<div class="doctor-line"><span class="doctor-mark ' + cls + '">' + mark + '</span><span class="doctor-text">' + esc(text) + "</span></div>";
  }
  function renderDoctor() {
    var lines = el("doctor-lines");
    var mutating = state.tools.filter(function (t) { return !(t.annotations || {}).readOnlyHint; });
    var dryOk = mutating.filter(function (t) { return (t.annotations || {}).supportsDryRun; }).length;
    var rbOk = state.tools.filter(function (t) { return (t.annotations || {}).supportsRollback; }).length;
    var inflight = state.records.filter(function (r) { return r.status === "IN_FLIGHT"; }).length;
    var html = doctor("$", "", "console doctor — " + (state.diagnostics.org_id || "default"));
    html += doctor("✓", "", "manifest reachable — " + state.tools.length + " tools discovered");
    html += doctor(dryOk === mutating.length ? "✓" : "◆", dryOk === mutating.length ? "" : "warn",
      "dry-run supported on " + dryOk + "/" + mutating.length + " mutating tools");
    html += doctor("✓", "", "rollback ledger — " + inflight + " in-flight, " + rbOk + " tools compensatable");
    if (state.probe) {
      var ok = state.probe.contract_ok;
      html += doctor(ok ? "✓" : "✕", ok ? "" : "err",
        "error contract — " + state.probe.error_code + " · field_hints:" + state.probe.hints + " retry_example:" + (state.probe.has_retry ? "yes" : "no"));
    } else {
      html += doctor("…", "warn", "error contract probe pending");
    }
    lines.innerHTML = html;
  }
  async function runContractProbe() {
    var chip = el("contract-status-chip");
    try {
      // Fire a real schema-validation failure against the first mutating tool:
      // every required argument gets a deliberately wrong-typed value so the
      // gateway returns the full agent error contract.
      var probeTool = state.tools.find(function (t) { return !(t.annotations || {}).readOnlyHint; }) || state.tools[0];
      if (!probeTool) { el("probe-name").textContent = "no tools to probe"; return; }
      var badArgs = {};
      ((probeTool.inputSchema || {}).required || []).forEach(function (f) { badArgs[f] = { "__bad_type__": true }; });
      var resp = await fetch("/mcp/rpc", {
        method: "POST",
        headers: buildHeaders({ "Content-Type": "application/json" }),
        body: JSON.stringify({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: probeTool.name, arguments: badArgs, _meta: { "X-Dry-Run": true } } })
      });
      var body = await resp.json().catch(function () { return {}; });
      var result = body.result || {};
      var detail = result.structuredContent || (body.error && body.error.data) || (body.error_code ? body : {});
      var code = detail.error_code || (body.error && body.error.message) || "UNKNOWN";
      var hints = detail.field_hints || [];
      var hasRetry = detail.retry_example != null || detail.recovery_suggestion != null;
      state.probe = {
        error_code: String(code), hints: hints.length, has_retry: hasRetry,
        contract_ok: Boolean(detail.error_code && (hasRetry || hints.length))
      };
      el("probe-status").textContent = String(resp.status) + "/" + String(detail.status || "error").toUpperCase();
      el("probe-name").textContent = String(code);
      var lines = "";
      if (detail.message) {
        lines += '<div class="err-line"><span class="k">"message"</span>: <span class="v">' + esc(String(detail.message)) + "</span></div>";
      }
      if (detail.recovery_suggestion) {
        lines += '<div class="err-line"><span class="k">"fix"</span>: <span class="v">' + esc(String(detail.recovery_suggestion)) + "</span></div>";
      }
      hints.slice(0, 3).forEach(function (h) {
        lines += '<div class="err-line"><span class="k">"hint[' + esc(h.field || "?") + ']"</span>: <span class="v">' + esc(String(h.suggested_fix || h.issue || "")) + "</span></div>";
      });
      lines += '<div class="err-line"><span class="k">"retryable"</span>: <span class="v ' + (hasRetry ? "ok" : "") + '">' + (hasRetry ? "true" : "false") + "</span></div>";
      el("probe-lines").innerHTML = lines;
      chip.textContent = "probe: " + (state.probe.contract_ok ? "contract ok" : "contract gap");
      chip.className = "chip " + (state.probe.contract_ok ? "chip-ok" : "chip-err");
    } catch (err) {
      state.probe = null;
      chip.textContent = "probe: unreachable";
      chip.className = "chip chip-err";
      el("probe-name").textContent = "probe request failed: " + err.message;
    }
  }

  /* ---------- rollback dialog (a149) ---------- */
  async function openRollbackModal(rollbackUrl, previewUrl, label) {
    state.lastFocusedTrigger = document.activeElement;
    state.pendingRollbackUrl = rollbackUrl;
    state.pendingRollbackLabel = label;
    dialogDesc.textContent = "Confirm compensating rollback for " + label + " — LIFO order, executes nothing until confirmed.";
    previewBox.textContent = "Loading rollback preview from " + previewUrl + "…";
    lifoSteps.textContent = "";
    lifoWarnings.style.display = "none";
    if (typeof dialog.showModal === "function") { dialog.showModal(); } else { dialog.setAttribute("open", "open"); }
    dialogCancelBtn.focus();
    try {
      var resp = await fetch(previewUrl, { headers: buildHeaders() });
      var previewData = await resp.json();
      var steps = previewData.steps || [];
      lifoSteps.textContent = "";
      steps.forEach(function (s, i) {
        var div = document.createElement("div");
        div.className = "lifo-step";
        div.innerHTML = '<span class="lifo-num">' + (i + 1) + '</span>' +
          '<div><div class="lifo-name">' + esc(s.action_name || "?") + '</div>' +
          '<div class="lifo-sub">' + esc(s.method || "") + " " + esc(s.path || "") +
          " · " + (s.reversible ? "reversible" : "irreversible") + " · key " + esc(s.idempotency_key || "") + "</div></div>";
        lifoSteps.appendChild(div);
      });
      if (steps.length === 0 && (previewData.lifo_actions || []).length) {
        previewData.lifo_actions.forEach(function (name, i) {
          var div = document.createElement("div");
          div.className = "lifo-step";
          div.innerHTML = '<span class="lifo-num">' + (i + 1) + '</span><div><div class="lifo-name">' + esc(name) + "</div></div>";
          lifoSteps.appendChild(div);
        });
      }
      if (steps.length === 0 && !(previewData.lifo_actions || []).length) {
        lifoSteps.innerHTML = '<div class="lifo-sub">No committed actions in scope — nothing would roll back.</div>';
      }
      var warns = previewData.warnings || [];
      if (previewData.reversible === false) warns = warns.concat(["Transaction contains irreversible effects — compensation restores data state only."]);
      if (warns.length) {
        lifoWarnings.style.display = "";
        lifoWarningsBody.textContent = warns.join(" · ");
      }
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
    if (typeof dialog.close === "function" && dialog.open) { dialog.close(); } else { dialog.removeAttribute("open"); }
    if (state.lastFocusedTrigger && typeof state.lastFocusedTrigger.focus === "function") {
      state.lastFocusedTrigger.focus();
    }
    state.lastFocusedTrigger = null;
  }

  /* ---------- loaders ---------- */
  async function loadTools() {
    var resp = await fetch("/mcp/tools.json", { headers: buildHeaders() });
    if (!resp.ok) return;
    var manifest = await resp.json();
    state.tools = manifest.tools || [];
    toolCountLabel.textContent = "Tools · " + state.tools.length;
    toolCountChip.textContent = "v" + (manifest.app_version || "—") + " · " + state.tools.length + " tools";
    if (!state.selectedTool && state.tools.length > 0) {
      selectToolByName(state.tools[0].name);
    } else {
      renderCatalog();
      renderToolDetail();
    }
  }
  async function loadDiagnostics() {
    var resp = await fetch("/mcp/diagnostics", { headers: buildHeaders() });
    if (!resp.ok) {
      var err = await resp.json().catch(function () { return {}; });
      throw new Error(err.message || ("HTTP " + resp.status));
    }
    state.diagnostics = await resp.json();
    renderKpis();
  }
  async function loadApprovals() {
    var resp = await fetch("/mcp/approvals", { headers: buildHeaders() });
    if (!resp.ok) return;
    var data = await resp.json();
    state.approvals = data.approvals || [];
    renderApprovals();
  }
  async function loadRecords() {
    var resp = await fetch("/mcp/records", { headers: buildHeaders() });
    if (!resp.ok) return;
    var data = await resp.json();
    state.currentOrg = data.org_id || "default";
    state.records = data.records || [];
    renderRecords();
    renderOutcomeChart();
  }
  async function loadMetrics() {
    try {
      var resp = await fetch("/mcp/metrics", { headers: buildHeaders() });
      if (!resp.ok) { el("metrics-tail").textContent = "metrics unavailable (HTTP " + resp.status + ")"; return; }
      var text = await resp.text();
      var lines = text.split("\\n").filter(function (l) { return l.trim(); });
      el("metrics-tail").textContent = lines.slice(-28).join("\\n");
    } catch (err) {
      el("metrics-tail").textContent = "metrics fetch failed: " + err.message;
    }
  }
  async function refreshAll() {
    try {
      await Promise.all([loadTools(), loadDiagnostics(), loadApprovals(), loadRecords(), loadMetrics(), runContractProbe()]);
      renderDoctor();
      setStatus("Synchronized telemetry, approvals, manifest, and LIFO timeline.", "success");
    } catch (err) {
      setStatus("Authentication or refresh error: " + err.message, "error");
    }
  }

  /* ---------- rpc execution ---------- */
  function buildRpcBody(isDryRun) {
    var parsedArgs = JSON.parse(payloadEditor.value || "{}");
    var meta = { "X-Dry-Run": isDryRun };
    var orgVal = (orgInput.value || "").trim();
    if (orgVal) meta["X-Org-Id"] = orgVal;
    if (!isDryRun && idemInput.value.trim()) meta["Idempotency-Key"] = idemInput.value.trim();
    if (txInput.value.trim()) meta["X-Agent-Transaction-Id"] = txInput.value.trim();
    return {
      jsonrpc: "2.0", id: Date.now(), method: "tools/call",
      params: { name: state.selectedTool.name, arguments: parsedArgs, _meta: meta }
    };
  }
  async function copyPlaygroundCurl() {
    if (!state.selectedTool) return;
    var rpcBody;
    try { rpcBody = buildRpcBody(true); }
    catch (err) { setStatus("Invalid JSON in playground editor: " + err.message, "error"); return; }
    var origin = window.location.origin || "http://localhost:8000";
    var orgVal = (orgInput.value || "default").trim();
    var authFlag = state.apiKey ? " -H 'Authorization: Bearer $AGENT_API_KEY'" : "";
    var escapedJson = JSON.stringify(rpcBody).replace(/'/g, "'\\\\''");
    var curlCmd = "curl -X POST '" + origin + "/mcp/rpc' -H 'Content-Type: application/json' -H 'X-Org-Id: " + orgVal + "'" + authFlag + " -d '" + escapedJson + "'";
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      try {
        await navigator.clipboard.writeText(curlCmd);
        setStatus("Copied JSON-RPC cURL command to clipboard.", "success");
        return;
      } catch (_clipErr) { playgroundOut.textContent = curlCmd; }
    } else { playgroundOut.textContent = curlCmd; }
    setStatus("Rendered JSON-RPC cURL command in output pane.", "info");
  }
  async function executePlayground(isDryRun) {
    if (!state.selectedTool) return;
    var rpcBody;
    try { rpcBody = buildRpcBody(isDryRun); }
    catch (err) { setStatus("Invalid JSON in playground editor: " + err.message, "error"); return; }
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
      var result = data.result || data;
      if (result && result.structuredContent) result = result.structuredContent;
      if (isDryRun && result && (result.dry_run || result.status === "dry_run")) {
        renderDryRunPreview(result);
      }
      if (!isDryRun) idemInput.value = freshIdemKey();
      await refreshAll();
      setStatus((isDryRun ? "Dry-run preview" : "Live execution") + " completed for " + state.selectedTool.name + ".", resp.ok ? "success" : "error");
    } finally {
      activeBtn.setAttribute("aria-busy", "false");
    }
  }

  /* ---------- events ---------- */
  keyInput.addEventListener("input", function () { state.apiKey = keyInput.value.trim(); });
  orgInput.addEventListener("change", refreshAll);
  refreshBtn.addEventListener("click", refreshAll);
  searchInput.addEventListener("input", renderCatalog);
  statusFilter.addEventListener("change", renderRecords);
  txFilter.addEventListener("input", renderRecords);
  dryRunBtn.addEventListener("click", function () { executePlayground(true); });
  liveRunBtn.addEventListener("click", function () { executePlayground(false); });
  copyCurlBtn.addEventListener("click", copyPlaygroundCurl);
  discardBtn.addEventListener("click", discardPreview);
  approveBtn.addEventListener("click", function () { executePlayground(false); });
  commitBtn.addEventListener("click", function () { executePlayground(false); });
  filterAll.addEventListener("click", function () {
    state.toolFilter = "all";
    filterAll.setAttribute("data-active", "true");
    filterMut.setAttribute("data-active", "false");
    renderCatalog();
  });
  filterMut.addEventListener("click", function () {
    state.toolFilter = "mut";
    filterMut.setAttribute("data-active", "true");
    filterAll.setAttribute("data-active", "false");
    renderCatalog();
  });
  dialogCancelBtn.addEventListener("click", closeRollbackModal);
  dialogConfirmBtn.addEventListener("click", async function () {
    var targetUrl = state.pendingRollbackUrl;
    var label = state.pendingRollbackLabel;
    if (!targetUrl) { closeRollbackModal(); return; }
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
      if (ev.key === "Escape") { ev.preventDefault(); closeRollbackModal(); return; }
      if (ev.key === "Tab") {
        var focusable = [previewBox, dialogCancelBtn, dialogConfirmBtn];
        var idx = focusable.indexOf(document.activeElement);
        ev.preventDefault();
        if (ev.shiftKey) { focusable[(idx <= 0 ? focusable.length : idx) - 1].focus(); }
        else { focusable[(idx + 1) % focusable.length].focus(); }
      }
      return;
    }
    var active = document.activeElement;
    var tag = active ? active.tagName : "";
    var isTyping = tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || (active && active.isContentEditable);
    if (isTyping || ev.ctrlKey || ev.metaKey || ev.altKey) return;
    if (ev.key === "/") { ev.preventDefault(); searchInput.focus(); }
    else if (ev.key === "r" || ev.key === "R") { ev.preventDefault(); refreshAll(); }
  });
  document.querySelectorAll(".chip[data-active]").forEach(function (chip) {
    chip.addEventListener("click", function () {});
  });

  // spec §5.9 — plane deep-links carry record context (?record=<key> / ?tx=<id>).
  var ctxParams = new URLSearchParams(window.location.search);
  var ctxRecord = ctxParams.get("record") || ctxParams.get("tx");
  if (ctxRecord) txFilter.value = ctxRecord;
  idemInput.value = freshIdemKey();
  refreshAll().then(function () {
    if (ctxRecord) {
      setStatus("You're viewing this cluster's embedded console — deep-linked from the control plane for '" + ctxRecord + "'.", "info");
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
        .replace("%%MAX_BODY_LABEL%%", html.escape(_human_bytes(sdk.max_body_bytes)))
        .replace("%%DRY_RUN_TTL_LABEL%%", html.escape(f"{sdk.dry_run_ttl_seconds:g}s"))
        .replace("%%IN_FLIGHT_TTL_LABEL%%", html.escape(f"{sdk.in_flight_ttl_seconds:g}s"))
        .replace("%%RATE_LIMIT_LABEL%%", html.escape(_rate_limit_label(sdk)))
        .replace("%%STORE_TYPE_LABEL%%", html.escape(_store_label(sdk)))
        .replace("%%KEY_COUNT%%", str(len(sdk.api_keys or {})))
        .replace("%%KEY_ROWS%%", _key_rows_html(sdk))
        .replace("%%KEY_MAP_JSON%%", _key_map_json(sdk))
    )
