"""Operator-facing status surface (spec §7.8).

``GET /v1/status`` returns a coarse, unauthenticated component rollup —
status pages are meant to be reachable without a session, so the payload
carries component states and counts only (no org ids, no cluster ids,
no rows). ``GET /status`` serves a small self-contained page that polls
it. Everything is derived live from the store; nothing is cached or
synthesized.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final

from fastapi import APIRouter, Request, Response

from agent_native_control_plane import __version__
from agent_native_control_plane.alerts import INGEST_OUTAGE_SECONDS

_CSP: Final[str] = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'none'; "
    "form-action 'none'"
)

_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>plane status &middot; agent-native control plane</title>
<style>
:root{--bg:#0B100E;--surface:#141C18;--surface2:#1C2620;--line:#26332C;
--ink:#E8EDE9;--ink2:#B7C2BB;--mut:#8B9890;--accent:#3FB6D4;
--ok:#3FB97F;--warn:#E0A04B;--err:#F26D6D;--r-md:10px;--r-sm:6px}
*{box-sizing:border-box;margin:0}
body{background:var(--bg);color:var(--ink);font:14px/1.55 "IBM Plex Sans",
system-ui,-apple-system,"Segoe UI",sans-serif;display:flex;
justify-content:center;padding:48px 20px 72px}
.wrap{width:100%;max-width:560px}
h1{font-size:17px;font-weight:600;letter-spacing:-.02em;margin-bottom:4px}
.sub{color:var(--mut);font-size:12px;margin-bottom:22px}
.banner{display:flex;align-items:center;gap:10px;background:var(--surface);
border:1px solid var(--line);border-radius:var(--r-md);padding:14px 18px;
margin-bottom:14px}
.dot{width:9px;height:9px;border-radius:50%;background:var(--mut);flex:none}
.dot.ok{background:var(--ok)}.dot.warn{background:var(--warn)}
.dot.err{background:var(--err)}
.banner b{font-size:14.5px;font-weight:600;text-transform:capitalize}
.rows{display:flex;flex-direction:column;gap:8px}
.row{display:flex;align-items:center;justify-content:space-between;
background:var(--surface);border:1px solid var(--line);
border-radius:var(--r-md);padding:12px 16px}
.row .name{font-weight:600;font-size:13.5px}
.row .detail{color:var(--mut);font-size:12px;margin-top:2px}
.state{font-family:ui-monospace,"SF Mono",Menlo,monospace;font-size:12px;
color:var(--ink2)}
.state.ok{color:var(--ok)}.state.degraded{color:var(--warn)}
.state.outage{color:var(--err)}.state.unknown{color:var(--mut)}
.foot{color:var(--mut);font-size:12px;margin-top:16px;
font-family:ui-monospace,"SF Mono",Menlo,monospace}
a{color:var(--accent)}
</style>
</head>
<body>
<main class="wrap">
<h1>agent-native control plane</h1>
<p class="sub">operator status &middot; derived live, refreshes every 30s</p>
<section class="banner" id="banner" aria-live="polite">
<span class="dot" id="dot"></span><b id="overall">checking&hellip;</b>
</section>
<div class="rows" id="rows"></div>
<p class="foot" id="foot">v__PLANE_VERSION__ &middot;
<a href="/v1/status">/v1/status</a></p>
</main>
<script>
const rows = document.getElementById("rows");
const LABEL = {store:"store", ingest:"ingest", pull:"pull federation"};
async function poll() {
  try {
    const r = await fetch("/v1/status", {cache:"no-store"});
    const s = await r.json();
    const d = document.getElementById("dot");
    d.className = "dot " + (s.status === "operational" ? "ok"
      : s.status === "outage" ? "err" : "warn");
    document.getElementById("overall").textContent = s.status;
    rows.innerHTML = "";
    for (const [k, c] of Object.entries(s.components)) {
      const div = document.createElement("div");
      div.className = "row";
      const left = document.createElement("div");
      const nm = document.createElement("div");
      nm.className = "name"; nm.textContent = LABEL[k] || k;
      left.appendChild(nm);
      if (c.detail) {
        const det = document.createElement("div");
        det.className = "detail"; det.textContent = c.detail;
        left.appendChild(det);
      }
      const st = document.createElement("span");
      st.className = "state " + c.state; st.textContent = c.state;
      div.appendChild(left); div.appendChild(st);
      rows.appendChild(div);
    }
    document.getElementById("foot").innerHTML =
      "v__PLANE_VERSION__ &middot; checked " +
      (s.generated_at || "").slice(11, 19) + "Z &middot; " +
      '<a href="/v1/status">/v1/status</a>';
  } catch (e) {
    document.getElementById("dot").className = "dot err";
    document.getElementById("overall").textContent = "unreachable";
  }
}
poll(); setInterval(poll, 30000);
</script>
</body>
</html>
"""

_HEADERS: Final[dict[str, str]] = {
    "Content-Security-Policy": _CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _cluster_staleness(last_event_at: str | None, now_ts: float) -> float:
    if not last_event_at:
        return 0.0
    try:
        ts = datetime.fromisoformat(
            last_event_at.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0
    return now_ts - ts


def create_status_router() -> APIRouter:
    router = APIRouter()

    @router.get("/v1/status")
    async def status(request: Request) -> dict[str, Any]:
        store = request.app.state.store
        now = datetime.now(UTC)
        now_ts = now.timestamp()
        components: dict[str, dict[str, Any]] = {}
        overall = "operational"

        try:
            pulls = store.list_pull_clusters()
            clusters = store.list_clusters(
                org_id=None, quarantine_before=now.isoformat())
            components["store"] = {"state": "operational"}
        except Exception:  # store down — status must say so, not 500
            components["store"] = {"state": "outage",
                                   "detail": "store unreachable"}
            components["ingest"] = {"state": "unknown",
                                    "detail": "not derivable"}
            components["pull"] = {"state": "unknown",
                                  "detail": "not derivable"}
            return {
                "status": "outage",
                "generated_at": now.isoformat(),
                "components": components,
            }

        stale = [
            c for c in clusters
            if _cluster_staleness(c.last_event_at, now_ts)
            > INGEST_OUTAGE_SECONDS
        ]
        if stale:
            overall = "degraded"
            components["ingest"] = {
                "state": "degraded",
                "detail": f"{len(stale)} cluster(s) with no events "
                          "for over 15 minutes",
            }
        else:
            components["ingest"] = {"state": "operational"}

        bad_pulls = [p for p in pulls
                     if p.status != "active" or p.last_error]
        if bad_pulls:
            overall = "degraded"
            components["pull"] = {
                "state": "degraded",
                "detail": f"{len(bad_pulls)} pull registration(s) "
                          "not active",
            }
        else:
            components["pull"] = {"state": "operational"}

        return {
            "status": overall,
            "generated_at": now.isoformat(),
            "components": components,
        }

    @router.get("/status", include_in_schema=False)
    async def status_page() -> Response:
        return Response(
            content=_PAGE.replace("__PLANE_VERSION__", __version__),
            media_type="text/html",
            headers=_HEADERS,
        )

    return router


__all__ = ["create_status_router"]
