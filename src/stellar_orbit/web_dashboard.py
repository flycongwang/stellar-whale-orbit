"""Built-in aiohttp Orbital Mission Control Web Dashboard, REST API, and x402 Pay-Per-Insight Server."""

from __future__ import annotations

import logging
import re
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from aiohttp import web
from stellar_sdk import StrKey

from .agent import StellarOrbitAgent
from .config import AppConfig, default_thresholds_map, is_valid_stellar_address
from .monitor import StellarSentinel
from .rpc_pool import HorizonPool
from .storage import Storage
from .x402 import GuardedSettlement, build_x402_challenge, parse_x_payment_header, verify_x402_payment

logger = logging.getLogger(__name__)

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>Stellar Whale Orbit — Mission Control</title>
  <style>
    :root {
      --bg: #070b14;
      --surface: #0f172a;
      --surface-2: #15213b;
      --border: #233354;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --accent-2: #818cf8;
      --ok: #34d399;
      --warn: #fbbf24;
      --crit: #f87171;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
      background: radial-gradient(circle at 15% 10%, #101f3d 0%, var(--bg) 55%);
      color: var(--text); min-height: 100vh;
    }
    header {
      border-bottom: 1px solid var(--border); padding: 18px 28px;
      display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 12px;
      background: rgba(15, 23, 42, 0.82); backdrop-filter: blur(8px); position: sticky; top: 0; z-index: 10;
    }
    .brand { display: flex; align-items: center; gap: 12px; }
    .brand h1 { margin: 0; font-size: 1.25rem; letter-spacing: 0.02em; }
    .badge {
      display: inline-block; padding: 3px 9px; border-radius: 999px; font-size: 0.72rem; font-weight: 700;
      background: rgba(56, 189, 248, 0.14); color: var(--accent); border: 1px solid rgba(56, 189, 248, 0.35);
    }
    .badge.soroban { background: rgba(129, 140, 248, 0.18); color: #a5b4fc; border-color: rgba(129, 140, 248, 0.45); }
    .badge.rwa { background: rgba(52, 211, 153, 0.16); color: var(--ok); border-color: rgba(52, 211, 153, 0.45); }
    .badge.crit { background: rgba(248, 113, 113, 0.18); color: var(--crit); border-color: rgba(248, 113, 113, 0.45); }
    .badge.high { background: rgba(251, 191, 36, 0.16); color: var(--warn); border-color: rgba(251, 191, 36, 0.45); }
    main { max-width: 1320px; margin: 0 auto; padding: 24px 20px 60px; display: grid; gap: 20px; }
    .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(195px, 1fr)); gap: 14px; }
    .card {
      background: var(--surface); border: 1px solid var(--border); border-radius: 14px; padding: 16px 18px;
      box-shadow: 0 10px 30px rgba(0, 0, 0, 0.25);
    }
    .kpi-label { font-size: 0.78rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.05em; }
    .kpi-val { font-size: 1.65rem; font-weight: 800; margin-top: 6px; color: #f8fafc; }
    .kpi-sub { font-size: 0.78rem; color: var(--muted); margin-top: 4px; word-break: break-all; }
    .grid-2 { display: grid; grid-template-columns: 1.55fr 1fr; gap: 18px; }
    @media (max-width: 960px) { .grid-2 { grid-template-columns: 1fr; } }
    h2 { margin: 0 0 12px; font-size: 1.02rem; display: flex; justify-content: space-between; align-items: center; }
    .alert-item {
      border: 1px solid var(--border); background: var(--surface-2); border-radius: 10px;
      padding: 12px 14px; margin-bottom: 10px;
    }
    .alert-top { display: flex; justify-content: space-between; gap: 8px; flex-wrap: wrap; align-items: center; }
    .alert-amt { font-weight: 800; font-size: 1rem; color: #f8fafc; }
    .alert-meta { font-size: 0.8rem; color: var(--muted); margin-top: 6px; line-height: 1.5; }
    .alert-insight { font-size: 0.85rem; color: #cbd5e1; margin-top: 8px; padding-left: 10px; border-left: 2px solid var(--accent); }
    a { color: var(--accent); text-decoration: none; }
    a:hover { text-decoration: underline; }
    code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.8rem; background: rgba(15, 23, 42, 0.9); padding: 2px 5px; border-radius: 4px; }
    .row { display: flex; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
    input, button {
      border-radius: 8px; border: 1px solid var(--border); padding: 9px 12px; font-size: 0.86rem;
      background: #0b1222; color: var(--text);
    }
    input { flex: 1; min-width: 140px; }
    button {
      background: linear-gradient(135deg, #0284c7, #4f46e5); border: none; color: white; font-weight: 700; cursor: pointer;
    }
    button:hover { opacity: 0.92; }
    button.secondary { background: #1e293b; border: 1px solid var(--border); }
    pre {
      background: #060a13; border: 1px solid var(--border); border-radius: 10px; padding: 12px;
      overflow-x: auto; font-size: 0.78rem; color: #cbd5e1; max-height: 260px;
    }
    table { width: 100%; border-collapse: collapse; font-size: 0.82rem; }
    th, td { text-align: left; padding: 8px 6px; border-bottom: 1px solid var(--border); }
    th { color: var(--muted); font-weight: 600; }
  </style>
</head>
<body>
  <header>
    <div class="brand">
      <span style="font-size:1.5rem">🛰</span>
      <div>
        <h1>Stellar Whale Orbit — Mission Control</h1>
        <div style="font-size:0.78rem;color:var(--muted)">Dual-Layer Horizon + Soroban SAC Sentinel · RWA Risk · On-Chain Attestation · x402 API</div>
      </div>
    </div>
    <div class="row" style="margin:0">
      <span id="netBadge" class="badge">Loading...</span>
      <button class="secondary" onclick="refreshAll()">Refresh</button>
    </div>
  </header>

  <main>
    <section class="kpis">
      <div class="card">
        <div class="kpi-label">Latest Stellar Ledger</div>
        <div id="kpiLedger" class="kpi-val">-</div>
        <div id="kpiHorizon" class="kpi-sub">Horizon cursor: -</div>
      </div>
      <div class="card">
        <div class="kpi-label">Soroban SAC Indexer</div>
        <div id="kpiSoroban" class="kpi-val">-</div>
        <div id="kpiSorobanMeta" class="kpi-sub">Events inspected: 0</div>
      </div>
      <div class="card">
        <div class="kpi-label">Whale Alerts</div>
        <div id="kpiAlerts" class="kpi-val">0</div>
        <div id="kpiWatchlist" class="kpi-sub">Watched entities: 0</div>
      </div>
      <div class="card">
        <div class="kpi-label">On-Chain Proofs &amp; x402</div>
        <div id="kpiProofs" class="kpi-val">0 / 0</div>
        <div class="kpi-sub">Attestations / x402 Verified</div>
      </div>
    </section>

    <div class="grid-2">
      <section class="card">
        <h2>
          <span>Live Whale &amp; Soroban SAC Feed</span>
          <span class="badge soroban">Horizon + Soroban RPC</span>
        </h2>
        <div id="alertsFeed" style="color:var(--muted)">Loading alerts...</div>
      </section>

      <div style="display:grid;gap:18px;align-content:start">
        <section class="card">
          <h2><span>AI Agent Console</span><span class="badge">Guarded Policy</span></h2>
          <div style="font-size:0.8rem;color:var(--muted);margin-bottom:8px">
            Ask in natural language, e.g. <code>show tracked RWA assets</code>, <code>recent whale alerts</code>, or <code>check balance of G...</code>
          </div>
          <div class="row">
            <input id="agentInput" placeholder="Ask Stellar Whale Orbit Agent..." />
            <button onclick="runAgent()">Ask Agent</button>
          </div>
          <pre id="agentOutput">Ready. Zero API keys required (uses Gemini/OpenAI if configured, or deterministic Stellar router).</pre>
        </section>

        <section class="card">
          <h2><span>x402 HTTP 402 Paid Intelligence API</span><span class="badge rwa">GET /api/v1/intelligence/report</span></h2>
          <div style="font-size:0.8rem;color:var(--muted);margin-bottom:8px">
            Click below to trigger a live <code>HTTP 402 Payment Required</code> Stellar x402 challenge from this server, or supply a paid Stellar tx hash in <code>X-PAYMENT</code>.
          </div>
          <div class="row">
            <input id="x402TxInput" placeholder="Optional paid Stellar tx hash (X-PAYMENT)..." />
            <button onclick="testX402()">Call x402 API</button>
          </div>
          <pre id="x402Output">Click "Call x402 API" to inspect the live Stellar x402 challenge.</pre>
        </section>

        <section class="card">
          <h2><span>Entity Watchlist</span><span class="badge">G... / C...</span></h2>
          <div class="row">
            <input id="wlAddr" placeholder="Stellar G... or Soroban C... address" />
            <input id="wlLabel" placeholder="Label (e.g. Treasury)" style="max-width:170px" />
            <button onclick="addWatch()">Add</button>
          </div>
          <div id="watchlistBox" style="margin-top:10px;font-size:0.82rem;color:var(--muted)">Loading...</div>
        </section>
      </div>
    </div>

    <section class="card">
      <h2><span>Tracked Stellar Assets &amp; Verified Soroban SAC Contracts</span><span class="badge rwa">USDC · EURC · PYUSD · BENJI RWA</span></h2>
      <div style="overflow-x:auto">
        <table>
          <thead><tr><th>Asset</th><th>Category</th><th>Threshold</th><th>Issuer</th><th>Soroban SAC Contract ID</th></tr></thead>
          <tbody id="assetsTable"></tbody>
        </table>
      </div>
    </section>

    <section class="card">
      <h2><span>On-Chain SHA-256 Alert Attestations (Orbit Sentinel &amp; ManageData)</span><span class="badge">Verifiable on Stellar Expert</span></h2>
      <div id="attestBox" style="font-size:0.82rem;color:var(--muted)">No attestations yet. Run <code>./scripts/demo.sh</code> to generate live Testnet proofs!</div>
    </section>
  </main>

  <script>
    function esc(s) {
      return String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
    }
    let explorerTx = "https://stellar.expert/explorer/public/tx/";

    async function refreshAll() {
      const [st, al, at, wl] = await Promise.all([
        fetch("/api/status").then(r => r.json()),
        fetch("/api/alerts?limit=25").then(r => r.json()),
        fetch("/api/attestations?limit=15").then(r => r.json()),
        fetch("/api/watchlist").then(r => r.json()),
      ]);
      explorerTx = st.explorer_tx_url || explorerTx;
      document.getElementById("netBadge").textContent = `${st.network_display} (${st.caip2})`;
      document.getElementById("kpiLedger").textContent = st.latest_ledger ? `#${st.latest_ledger}` : "Ready";
      document.getElementById("kpiHorizon").textContent = `Horizon cursor: #${st.horizon_cursor_ledger || 0}`;
      document.getElementById("kpiSoroban").textContent = st.soroban_cursor_ledger ? `#${st.soroban_cursor_ledger}` : "Ready";
      document.getElementById("kpiSorobanMeta").textContent = `SAC events inspected: ${st.soroban_events_inspected || 0}`;
      document.getElementById("kpiAlerts").textContent = st.total_alerts;
      document.getElementById("kpiWatchlist").textContent = `Watched entities: ${st.watchlist_count}`;
      document.getElementById("kpiProofs").textContent = `${st.attestations_count} / ${st.x402_payments_verified}`;

      const tbody = document.getElementById("assetsTable");
      tbody.innerHTML = (st.assets || []).map(a => `
        <tr>
          <td><strong>${esc(a.code)}</strong><div style="color:var(--muted);font-size:0.75rem">${esc(a.display_name)}</div></td>
          <td><span class="badge ${a.category === 'rwa' ? 'rwa' : ''}">${esc(a.category.toUpperCase())}</span></td>
          <td><code>${Number(a.threshold).toLocaleString()}</code></td>
          <td><code>${esc(a.issuer.slice(0,12))}${a.issuer.length > 12 ? "..." : ""}</code></td>
          <td><code>${esc(a.sac_contract_id)}</code></td>
        </tr>
      `).join("");

      const feed = document.getElementById("alertsFeed");
      if (!al.alerts || !al.alerts.length) {
        feed.innerHTML = `<div style="padding:18px;color:var(--muted)">No whale alerts recorded yet. Run <code>./scripts/demo.sh</code> for a live Stellar Testnet showcase or lower thresholds to capture active Mainnet transfers.</div>`;
      } else {
        feed.innerHTML = al.alerts.map(item => {
          const sevCls = item.severity === "CRITICAL" ? "crit" : (item.severity === "HIGH" ? "high" : "");
          const layerCls = item.source_layer === "soroban" ? "soroban" : "";
          const usd = item.usd_estimate ? ` (~$${Math.round(item.usd_estimate).toLocaleString()})` : "";
          const att = item.attestation_tx
            ? ` · 🛡 <a target="_blank" href="${esc(explorerTx + item.attestation_tx)}">Attested On-Chain</a>`
            : "";
          return `
            <div class="alert-item">
              <div class="alert-top">
                <div class="alert-amt">${Number(item.amount).toLocaleString(undefined, {maximumFractionDigits: 2})} ${esc(item.asset_code)}${esc(usd)}</div>
                <div>
                  <span class="badge ${layerCls}">${esc(item.source_layer.toUpperCase())}</span>
                  <span class="badge ${sevCls}">${esc(item.severity)}</span>
                </div>
              </div>
              <div class="alert-meta">
                From <code>${esc(item.from_addr.slice(0,12))}...</code> → To <code>${esc(item.to_addr.slice(0,12))}...</code><br/>
                Ledger <code>#${esc(item.ledger)}</code> · <a target="_blank" href="${esc(explorerTx + item.tx_hash)}">Tx ${esc(item.tx_hash.slice(0,14))}...</a>${att}
              </div>
              <div class="alert-insight">${esc(item.insight)}</div>
            </div>`;
        }).join("");
      }

      const wlBox = document.getElementById("watchlistBox");
      const entries = Object.entries(wl.watchlist || {});
      wlBox.innerHTML = entries.length
        ? entries.map(([addr, label]) => `<div style="display:flex;justify-content:space-between;align-items:center;padding:5px 0;border-bottom:1px solid var(--border)"><span><strong>${esc(label)}</strong> <code>${esc(addr.slice(0,12))}...</code></span><button class="secondary" style="padding:4px 8px;font-size:0.75rem" onclick="delWatch('${esc(addr)}')">Remove</button></div>`).join("")
        : "Watchlist empty.";

      const attBox = document.getElementById("attestBox");
      attBox.innerHTML = (at.attestations && at.attestations.length)
        ? `<table><thead><tr><th>Ledger</th><th>Attestation Key</th><th>SHA-256 Digest</th><th>Stellar Tx Proof</th></tr></thead><tbody>` +
          at.attestations.map(x => `<tr><td><code>#${esc(x.ledger)}</code></td><td><code>${esc(x.data_key)}</code></td><td><code>${esc(x.digest_sha256.slice(0,22))}...</code></td><td><a target="_blank" href="${esc(explorerTx + x.tx_hash)}">${esc(x.tx_hash.slice(0,18))}...</a></td></tr>`).join("") +
          `</tbody></table>`
        : `No attestations yet. Run <code>./scripts/demo.sh</code> to anchor verifiable SHA-256 proofs on Stellar Testnet.`;
    }

    async function runAgent() {
      const prompt = document.getElementById("agentInput").value.trim();
      if (!prompt) return;
      document.getElementById("agentOutput").textContent = "Thinking & executing guarded Stellar tool...";
      const res = await fetch("/api/agent", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({prompt}),
      }).then(r => r.json());
      document.getElementById("agentOutput").textContent = JSON.stringify(res, null, 2);
      refreshAll();
    }

    async function testX402() {
      const tx = document.getElementById("x402TxInput").value.trim();
      const headers = tx ? {"X-PAYMENT": tx} : {};
      const resp = await fetch("/api/v1/intelligence/report", {headers});
      const body = await resp.json();
      document.getElementById("x402Output").textContent = `HTTP ${resp.status} ${resp.statusText}\n` + JSON.stringify(body, null, 2);
      if (resp.status === 200) refreshAll();
    }

    async function addWatch() {
      const address = document.getElementById("wlAddr").value.trim();
      const label = document.getElementById("wlLabel").value.trim() || "Watched Entity";
      if (!address) return;
      const resp = await fetch("/api/watchlist", {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify({address, label}),
      });
      if (!resp.ok) alert((await resp.json()).error || "Failed");
      else { document.getElementById("wlAddr").value = ""; document.getElementById("wlLabel").value = ""; refreshAll(); }
    }

    async function delWatch(addr) {
      await fetch(`/api/watchlist/${encodeURIComponent(addr)}`, {method: "DELETE"});
      refreshAll();
    }

    refreshAll();
    setInterval(refreshAll, 8000);
  </script>
</body>
</html>
"""


class MissionControlServer:
    """Async HTTP server hosting the Orbital Mission Control Dashboard + x402 Intelligence API."""

    def __init__(
        self,
        config: AppConfig,
        storage: Storage,
        horizon: HorizonPool,
        *,
        sentinel: Optional[StellarSentinel] = None,
        agent: Optional[StellarOrbitAgent] = None,
        x402_pay_to: Optional[str] = None,
        guarded_settlement: Optional[GuardedSettlement] = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.horizon = horizon
        self.sentinel = sentinel
        self.agent = agent
        self.guarded_settlement = guarded_settlement
        pay_to = x402_pay_to or config.x402_pay_to
        self.x402_pay_to = pay_to if StrKey.is_valid_ed25519_public_key(pay_to) else None

        self.app = web.Application()
        self._register_routes()
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None
        self.bound_port: int = config.web_port

    def _register_routes(self) -> None:
        self.app.router.add_get("/", self.handle_index)
        self.app.router.add_get("/health", self.handle_health)
        self.app.router.add_get("/api/status", self.handle_status)
        self.app.router.add_get("/api/alerts", self.handle_alerts)
        self.app.router.add_get("/api/attestations", self.handle_attestations)
        self.app.router.add_get("/api/watchlist", self.handle_get_watchlist)
        self.app.router.add_post("/api/watchlist", self.handle_add_watchlist)
        self.app.router.add_delete("/api/watchlist/{address}", self.handle_del_watchlist)
        self.app.router.add_post("/api/agent", self.handle_agent)
        self.app.router.add_get("/api/v1/intelligence/report", self.handle_x402_report)

    async def start(self, host: Optional[str] = None, port: Optional[int] = None) -> int:
        bind_host = host or self.config.web_host
        bind_port = self.config.web_port if port is None else port
        self._runner = web.AppRunner(self.app)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, bind_host, bind_port)
        await self._site.start()
        sockets = self._site._server.sockets if self._site._server else []  # type: ignore[attr-defined]
        if sockets:
            self.bound_port = int(sockets[0].getsockname()[1])
        else:
            self.bound_port = bind_port
        logger.info("Mission Control Web Dashboard & x402 API listening at http://%s:%d", bind_host, self.bound_port)
        return self.bound_port

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    async def handle_index(self, _request: web.Request) -> web.Response:
        return web.Response(text=DASHBOARD_HTML, content_type="text/html")

    async def handle_health(self, _request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "network": self.config.network.name})

    async def handle_status(self, _request: web.Request) -> web.Response:
        st = self.sentinel.stats if self.sentinel else None
        defaults = default_thresholds_map(self.config)
        return web.json_response(
            {
                "network": self.config.network.name,
                "network_display": self.config.network.display_name,
                "caip2": self.config.network.caip2_id,
                "explorer_tx_url": self.config.network.explorer_tx_url,
                "latest_ledger": st.latest_ledger if st else 0,
                "horizon_cursor_ledger": st.horizon_cursor_ledger if st else 0,
                "soroban_cursor_ledger": st.soroban_cursor_ledger if st else 0,
                "soroban_events_inspected": st.soroban_events_inspected if st else 0,
                "ledgers_scanned": st.ledgers_scanned if st else 0,
                "paused": self.storage.is_paused(),
                "total_alerts": self.storage.count_alerts(),
                "watchlist_count": len(self.storage.get_watchlist()),
                "attestations_count": len(self.storage.get_recent_attestations(50)),
                "x402_payments_verified": self.storage.count_x402_payments(),
                "x402_pay_to": self.x402_pay_to,
                "x402_price_xlm": self.config.x402_price_xlm,
                "thresholds": {k: self.storage.get_threshold(k, v) for k, v in defaults.items()},
                "assets": [
                    {
                        "code": a.code,
                        "display_name": a.display_name,
                        "category": a.category,
                        "issuer": a.issuer or "native",
                        "sac_contract_id": a.sac_contract_id,
                        "threshold": self.storage.get_threshold(a.code, a.threshold),
                    }
                    for a in self.config.network.assets
                ],
            }
        )

    @staticmethod
    def _parse_limit(request: web.Request, default: int, maximum: int = 100) -> int:
        raw = request.query.get("limit", str(default))
        try:
            return max(1, min(maximum, int(raw)))
        except (TypeError, ValueError):
            return default

    async def handle_alerts(self, request: web.Request) -> web.Response:
        limit = self._parse_limit(request, default=25)
        recs = self.storage.get_recent_alerts(limit=limit)
        return web.json_response(
            {
                "alerts": [
                    {
                        "id": r.id,
                        "dedup_key": r.dedup_key,
                        "network": r.network,
                        "source_layer": r.source_layer,
                        "event_type": r.event_type,
                        "asset_code": r.asset_code,
                        "asset_issuer": r.asset_issuer,
                        "amount": r.amount,
                        "usd_estimate": r.usd_estimate,
                        "from_addr": r.from_addr,
                        "to_addr": r.to_addr,
                        "tx_hash": r.tx_hash,
                        "ledger": r.ledger,
                        "severity": r.severity,
                        "summary": r.summary,
                        "insight": r.insight,
                        "attestation_tx": r.attestation_tx,
                        "created_at": r.created_at,
                    }
                    for r in recs
                ]
            }
        )

    async def handle_attestations(self, request: web.Request) -> web.Response:
        limit = self._parse_limit(request, default=20)
        recs = self.storage.get_recent_attestations(limit=limit)
        return web.json_response(
            {
                "attestations": [
                    {
                        "id": r.id,
                        "alert_dedup_key": r.alert_dedup_key,
                        "network": r.network,
                        "digest_sha256": r.digest_sha256,
                        "data_key": r.data_key,
                        "tx_hash": r.tx_hash,
                        "ledger": r.ledger,
                        "agent_account": r.agent_account,
                        "created_at": r.created_at,
                    }
                    for r in recs
                ]
            }
        )

    async def handle_get_watchlist(self, _request: web.Request) -> web.Response:
        return web.json_response({"watchlist": self.storage.get_watchlist()})

    async def handle_add_watchlist(self, request: web.Request) -> web.Response:
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON request body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "JSON object required"}, status=400)
        addr = str(body.get("address", "")).strip()
        label = str(body.get("label", "Watched Entity")).strip() or "Watched Entity"
        if not is_valid_stellar_address(addr):
            return web.json_response({"error": f"Invalid Stellar G.../C... address: {addr}"}, status=400)
        self.storage.add_watch_address(addr, label)
        return web.json_response({"status": "added", "address": addr, "label": label})

    async def handle_del_watchlist(self, request: web.Request) -> web.Response:
        addr = request.match_info["address"].strip()
        removed = self.storage.remove_watch_address(addr)
        return web.json_response({"removed": removed, "address": addr})

    async def handle_agent(self, request: web.Request) -> web.Response:
        if self.agent is None:
            return web.json_response({"error": "Agent not attached"}, status=503)
        try:
            body = await request.json()
        except Exception:
            return web.json_response({"error": "Invalid JSON request body"}, status=400)
        if not isinstance(body, dict):
            return web.json_response({"error": "JSON object required"}, status=400)
        prompt = str(body.get("prompt", "")).strip()
        if not prompt:
            return web.json_response({"error": "prompt is required"}, status=400)
        result = await self.agent.handle_prompt(prompt)
        return web.json_response(result)

    async def handle_x402_report(self, request: web.Request) -> web.Response:
        """x402 HTTP 402 Payment-Gated Whale Intelligence & Risk Report Endpoint."""
        if self.x402_pay_to is None:
            return web.json_response({"error": "Payment recipient is not configured"}, status=503)
        x_payment = request.headers.get("X-PAYMENT", "").strip()
        expected_memo = request.headers.get("X-PAYMENT-MEMO", "").strip() or None

        if not x_payment:
            try:
                head = await (
                    self.guarded_settlement.rpc.latest_ledger()
                    if self.guarded_settlement else self.horizon.get_latest_ledger()
                )
            except Exception:
                if self.guarded_settlement:
                    return web.json_response({"error": "Stellar RPC unavailable"}, status=503)
                head = self.sentinel.stats.latest_ledger if self.sentinel else 0
            challenge = build_x402_challenge(
                network=self.config.network,
                pay_to=self.x402_pay_to,
                price_xlm=self.config.x402_price_xlm,
                resource=str(request.path),
                current_ledger=head,
            )
            if self.guarded_settlement:
                challenge = replace(
                    challenge, settlement_contract=self.guarded_settlement.contract_id,
                    nonce=self.guarded_settlement.nonce_for(challenge).hex(),
                )
            return web.json_response(
                challenge.to_dict(),
                status=402,
                headers={
                    "X-PAYMENT-REQUIRED": challenge.to_header_b64(),
                    "WWW-Authenticate": f'x402 realm="stellar-whale-orbit", network="{self.config.network.caip2_id}"',
                },
            )

        if self.guarded_settlement:
            expiry = request.headers.get("X-ORBIT-EXPIRES", "")
            if not re.fullmatch(r"[0-9]{1,10}", expiry) or not re.fullmatch(r"x402-[0-9a-f]{12}", expected_memo or ""):
                return web.json_response({"error": "Original Orbit challenge terms required"}, status=402)
            challenge = build_x402_challenge(
                network=self.config.network, pay_to=self.x402_pay_to,
                price_xlm=self.config.x402_price_xlm, resource=request.path,
                current_ledger=int(expiry), validity_ledgers=0, memo=expected_memo,
            )
            tx_hash, _ = parse_x_payment_header(x_payment)
            ver = await self.guarded_settlement.verify(tx_hash, challenge, self.storage)
        else:
            ver = await verify_x402_payment(
                x_payment,
                expected_pay_to=self.x402_pay_to,
                min_amount_xlm=self.config.x402_price_xlm,
                expected_memo=expected_memo,
                horizon=self.horizon,
                storage=self.storage,
                network_name=self.config.network.name,
                endpoint=str(request.path),
            )
        if not ver.valid:
            return web.json_response(
                {"error": "Payment verification failed", "reason": ver.reason, "tx_hash": ver.tx_hash},
                status=402,
            )

        recent = self.storage.get_recent_alerts(limit=15)
        attestations = self.storage.get_recent_attestations(limit=10)
        total_usd = sum(float(r.usd_estimate or 0.0) for r in recent)
        by_layer = {
            "horizon": sum(1 for r in recent if r.source_layer == "horizon"),
            "soroban": sum(1 for r in recent if r.source_layer == "soroban"),
        }
        report: Dict[str, Any] = {
            "report_type": "stellar_whale_orbit_intelligence_v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "network": self.config.network.name,
            "caip2": self.config.network.caip2_id,
            "x402_receipt": {
                "tx_hash": ver.tx_hash,
                "payer": ver.payer,
                "amount_xlm": ver.amount_xlm,
                "memo": ver.memo,
                "ledger": ver.ledger,
                "explorer_url": self.config.network.explorer_tx_url + ver.tx_hash,
            },
            "executive_summary": {
                "alerts_analyzed": len(recent),
                "estimated_volume_usd": round(total_usd, 2),
                "events_by_layer": by_layer,
                "on_chain_attestations": len(attestations),
                "risk_posture": "ELEVATED" if any(r.severity == "CRITICAL" for r in recent) else "NOMINAL",
            },
            "recent_whale_events": [
                {
                    "layer": r.source_layer,
                    "severity": r.severity,
                    "asset": r.asset_code,
                    "amount": r.amount,
                    "usd_estimate": r.usd_estimate,
                    "summary": r.summary,
                    "insight": r.insight,
                    "tx_hash": r.tx_hash,
                    "ledger": r.ledger,
                    "attestation_tx": r.attestation_tx,
                }
                for r in recent
            ],
        }
        return web.json_response(
            report,
            status=200,
            headers={"X-PAYMENT-RESPONSE": ver.tx_hash},
        )
