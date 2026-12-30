"""Pure-Python Model Context Protocol (MCP) JSON-RPC 2.0 stdio server for Stellar Whale Orbit."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

from .agent import StellarOrbitAgent
from .config import AppConfig, load_config
from .evidence import verify_testnet_proof
from .responder import SpendingPolicy, StellarResponder
from .storage import Storage

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOL_DEFINITIONS: List[Dict[str, Any]] = [
    {
        "name": "stellar_get_status",
        "description": "Get live Stellar network head ledger, tracked assets/SAC IDs, alert counts, and guardrail limits.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "stellar_get_balance",
        "description": "Query live Stellar Horizon asset balances for a G... account address.",
        "inputSchema": {
            "type": "object",
            "properties": {"address": {"type": "string", "description": "Stellar G... public key"}},
            "required": ["address"],
        },
    },
    {
        "name": "stellar_recent_whales",
        "description": "Fetch recent Stellar Horizon & Soroban SAC whale alerts stored in SQLite.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "default": 5}},
            "required": [],
        },
    },
    {
        "name": "stellar_tracked_assets",
        "description": "List verified Stellar assets (XLM, USDC, EURC, PYUSD, BENJI RWA, yXLM, AQUA) and their Soroban SAC contract IDs.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "stellar_watchlist_add",
        "description": "Add a Stellar G... account or Soroban C... contract to the sensitive whale watchlist.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "address": {"type": "string"},
                "label": {"type": "string"},
            },
            "required": ["address"],
        },
    },
    {
        "name": "stellar_guarded_pay_testnet",
        "description": "Execute a spending-policy-capped XLM payment on Stellar Testnet (requires AGENT_SECRET_KEY).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "destination": {"type": "string"},
                "amount_xlm": {"type": "number"},
                "memo": {"type": "string"},
            },
            "required": ["destination", "amount_xlm"],
        },
    },
    {
        "name": "stellar_verify_proof",
        "description": "Verify a public Orbit Sentinel Testnet proof JSON (alert attestation + guarded x402 payment receipt) against live Soroban contract storage.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "proof_path": {
                    "type": "string",
                    "default": "evidence/testnet.json",
                    "description": "Path to the Orbit Testnet proof JSON file",
                }
            },
            "required": [],
        },
    },
]

TOOL_NAME_MAP = {
    "stellar_get_status": "get_network_status",
    "stellar_get_balance": "check_balance",
    "stellar_recent_whales": "get_recent_alerts",
    "stellar_tracked_assets": "get_tracked_assets",
    "stellar_watchlist_add": "add_watchlist",
    "stellar_guarded_pay_testnet": "pay_xlm_testnet",
}


class StellarMCPServer:
    """Minimal zero-dependency MCP stdio server for AI coding agents & LLM hosts."""

    def __init__(self, agent: StellarOrbitAgent) -> None:
        self.agent = agent

    async def handle_jsonrpc(self, msg: Dict[str, Any]) -> Dict[str, Any] | None:
        req_id = msg.get("id")
        method = str(msg.get("method", ""))
        params = msg.get("params") or {}

        if method == "notifications/initialized":
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "stellar-whale-orbit", "version": "1.0.0"},
                },
            }

        if method == "tools/list":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOL_DEFINITIONS}}

        if method == "tools/call":
            name = str(params.get("name", ""))
            args = dict(params.get("arguments") or {})
            if name == "stellar_verify_proof":
                raw_path = str(args.get("proof_path") or "").strip()
                if raw_path:
                    target = Path(raw_path)
                else:
                    default_rel = Path("evidence/testnet.json")
                    repo_default = Path(__file__).resolve().parents[2] / "evidence" / "testnet.json"
                    target = default_rel if default_rel.is_file() else repo_default
                try:
                    res = await verify_testnet_proof(target)
                except Exception as exc:
                    res = {"error": str(exc)}
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": json.dumps(res, indent=2)}],
                        "isError": "error" in res,
                    },
                }
            internal = TOOL_NAME_MAP.get(name)
            if not internal:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Unknown tool: {name}"},
                }
            res = await self.agent.execute_tool(internal, args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(res, indent=2)}],
                    "isError": "error" in res,
                },
            }

        if req_id is None:
            return None
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    async def serve_stdio(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                resp = await self.handle_jsonrpc(req)
                if resp is not None:
                    sys.stdout.write(json.dumps(resp) + "\n")
                    sys.stdout.flush()
            except Exception as exc:
                err_resp = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": str(exc)},
                }
                sys.stdout.write(json.dumps(err_resp) + "\n")
                sys.stdout.flush()


async def run_mcp_server(config: AppConfig) -> None:
    storage = Storage(config.db_path)
    policy = SpendingPolicy(
        max_xlm_per_tx=config.agent_max_xlm_per_tx,
        max_daily_xlm=config.agent_max_daily_xlm,
        testnet_only=True,
    )
    responder = StellarResponder(config.network, storage, policy=policy)
    agent = StellarOrbitAgent(config, storage, responder)
    server = StellarMCPServer(agent)
    try:
        await server.serve_stdio()
    finally:
        await responder.close()
        storage.close()


if __name__ == "__main__":
    cfg = load_config()
    asyncio.run(run_mcp_server(cfg))
