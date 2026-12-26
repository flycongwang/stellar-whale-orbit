"""Guarded natural-language Stellar AI Agent supporting Gemini/OpenAI and zero-key deterministic tool execution."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Dict, Optional

import aiohttp
from stellar_sdk import Keypair

from .config import AppConfig, is_valid_stellar_address
from .responder import PolicyViolationError, StellarResponder
from .storage import Storage
from .x402 import X402BuyerClient

logger = logging.getLogger(__name__)

STELLAR_ADDR_RE = re.compile(r"\b([GCM][A-Z2-7]{55})\b")
AMOUNT_RE = re.compile(r"\b(\d+(?:\.\d+)?)\s*(?:xlm|lumens?)\b", re.IGNORECASE)
URL_RE = re.compile(r"(https?://\S+)")


class StellarOrbitAgent:
    """Natural-language Stellar operations & whale intelligence agent with spending guardrails."""

    def __init__(
        self,
        config: AppConfig,
        storage: Storage,
        responder: StellarResponder,
        *,
        signer: Optional[Keypair] = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.responder = responder
        if signer is not None:
            self.signer: Optional[Keypair] = signer
        elif config.agent_secret_key:
            self.signer = Keypair.from_secret(config.agent_secret_key)
        else:
            self.signer = None

    async def execute_tool(self, tool_name: str, args: Dict[str, Any]) -> Dict[str, Any]:
        """Execute one of the structured Stellar tools under safety guardrails."""
        if tool_name == "get_network_status":
            head = await self.responder.horizon.get_latest_ledger()
            return {
                "network": self.config.network.name,
                "caip2": self.config.network.caip2_id,
                "latest_ledger": head,
                "tracked_assets": [a.code for a in self.config.network.assets],
                "total_alerts": self.storage.count_alerts(),
                "watchlist_count": len(self.storage.get_watchlist()),
                "x402_payments_verified": self.storage.count_x402_payments(),
                "agent_daily_spend_xlm": self.storage.get_agent_daily_spend(self.config.network.name),
                "agent_per_tx_cap_xlm": self.responder.policy.max_xlm_per_tx,
                "agent_daily_cap_xlm": self.responder.policy.max_daily_xlm,
            }

        if tool_name == "check_balance":
            address = str(args.get("address", "")).strip()
            if not is_valid_stellar_address(address):
                return {"error": f"Invalid Stellar address: {address}"}
            balances = await self.responder.get_account_balances(address)
            return {
                "network": self.config.network.name,
                "address": address,
                "explorer_url": self.config.network.explorer_account_url + address,
                "balances": balances,
            }

        if tool_name == "get_recent_alerts":
            limit = max(1, min(20, int(args.get("limit", 5))))
            recs = self.storage.get_recent_alerts(limit=limit)
            return {
                "count": len(recs),
                "alerts": [
                    {
                        "id": r.id,
                        "network": r.network,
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
                    for r in recs
                ],
            }

        if tool_name == "get_tracked_assets":
            return {
                "network": self.config.network.name,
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

        if tool_name == "add_watchlist":
            address = str(args.get("address", "")).strip()
            label = str(args.get("label", "Watched Entity")).strip() or "Watched Entity"
            if not is_valid_stellar_address(address):
                return {"error": f"Invalid Stellar address: {address}"}
            self.storage.add_watch_address(address, label)
            return {"status": "added", "address": address, "label": label}

        if tool_name == "pay_xlm_testnet":
            destination = str(args.get("destination", "")).strip()
            amount_xlm = float(args.get("amount_xlm", 0.0))
            memo = str(args.get("memo", "ORBIT-AGENT")).strip()
            if not is_valid_stellar_address(destination):
                return {"error": f"Invalid destination address: {destination}"}
            if self.signer is None:
                return {
                    "error": "No AGENT_SECRET_KEY configured. Run `stellar-orbit demo` for an auto-funded ephemeral Testnet agent or set AGENT_SECRET_KEY in .env."
                }
            try:
                res = await self.responder.send_xlm_payment(
                    self.signer,
                    destination,
                    amount_xlm,
                    memo=memo,
                    enforce_policy=True,
                    purpose="nl_agent_payment",
                )
                return {
                    "status": "settled",
                    "tx_hash": res.tx_hash,
                    "ledger": res.ledger,
                    "amount_xlm": amount_xlm,
                    "destination": destination,
                    "explorer_url": res.explorer_url,
                }
            except PolicyViolationError as exc:
                return {"status": "blocked_by_guardrail", "reason": str(exc)}

        if tool_name == "buy_x402_report":
            url = str(args.get("url", "")).strip() or f"http://{self.config.web_host}:{self.config.web_port}/api/v1/intelligence/report"
            if self.signer is None:
                return {"error": "No AGENT_SECRET_KEY configured for x402 settlement."}
            client = X402BuyerClient(self.responder, self.signer)
            try:
                return await client.fetch_paid_resource(url)
            except PolicyViolationError as exc:
                return {"status": "blocked_by_guardrail", "reason": str(exc)}

        return {"error": f"Unknown tool '{tool_name}'"}

    async def _route_with_llm(self, prompt: str) -> Optional[Dict[str, Any]]:
        """Optionally use Gemini or OpenAI-compatible LLM to map natural language -> tool call JSON."""
        system = (
            "Map the user's Stellar blockchain request into strictly one JSON object: "
            '{"tool": "<name>", "args": {...}}. '
            "Allowed tools: get_network_status (), check_balance (address), get_recent_alerts (limit), "
            "get_tracked_assets (), add_watchlist (address, label), "
            "pay_xlm_testnet (destination, amount_xlm, memo), buy_x402_report (url). "
            "Return JSON only."
        )
        if not self.config.gemini_api_key and not (self.config.llm_api_base and self.config.llm_api_key):
            return None

        async with aiohttp.ClientSession() as session:
            try:
                if self.config.gemini_api_key:
                    url = (
                        f"https://generativelanguage.googleapis.com/v1beta/models/"
                        f"{self.config.gemini_model}:generateContent?key={self.config.gemini_api_key}"
                    )
                    payload = {
                        "contents": [{"parts": [{"text": f"{system}\n\nUser: {prompt}"}]}],
                        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 200},
                    }
                    async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            raw = data["candidates"][0]["content"]["parts"][0]["text"].strip()
                            raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
                            return json.loads(raw)
                elif self.config.llm_api_base and self.config.llm_api_key:
                    url = f"{self.config.llm_api_base.rstrip('/')}/chat/completions"
                    payload = {
                        "model": self.config.llm_model,
                        "temperature": 0.0,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": prompt},
                        ],
                    }
                    headers = {"Authorization": f"Bearer {self.config.llm_api_key}"}
                    async with session.post(
                        url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=8)
                    ) as resp:
                        if resp.status == 200:
                            data = await resp.json()
                            raw = data["choices"][0]["message"]["content"].strip()
                            raw = raw.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
                            return json.loads(raw)
            except Exception as exc:
                logger.debug("LLM agent routing skipped, using deterministic router: %s", exc)
        return None

    def _route_deterministic(self, prompt: str) -> Dict[str, Any]:
        """Zero-API-key deterministic intent router for natural-language Stellar commands."""
        lower = prompt.lower().strip()
        addrs = STELLAR_ADDR_RE.findall(prompt)
        amt_match = AMOUNT_RE.search(prompt)
        url_match = URL_RE.search(prompt)

        if "x402" in lower or ("buy" in lower and "report" in lower):
            return {"tool": "buy_x402_report", "args": {"url": url_match.group(1) if url_match else ""}}

        if any(k in lower for k in ("pay ", "send ", "transfer ")) and addrs and amt_match:
            return {
                "tool": "pay_xlm_testnet",
                "args": {
                    "destination": addrs[0],
                    "amount_xlm": float(amt_match.group(1)),
                    "memo": "ORBIT-NL-PAY",
                },
            }

        if any(k in lower for k in ("watch ", "track ", "add ")) and addrs:
            return {"tool": "add_watchlist", "args": {"address": addrs[0], "label": "Agent Watched"}}

        if any(k in lower for k in ("balance", "holdings", "wallet", "account")) and addrs:
            return {"tool": "check_balance", "args": {"address": addrs[0]}}

        if any(k in lower for k in ("asset", "rwa", "benji", "usdc", "sac", "contract")):
            return {"tool": "get_tracked_assets", "args": {}}

        if any(k in lower for k in ("alert", "whale", "recent", "activity", "feed")):
            return {"tool": "get_recent_alerts", "args": {"limit": 5}}

        return {"tool": "get_network_status", "args": {}}

    async def handle_prompt(self, prompt: str) -> Dict[str, Any]:
        """Interpret natural language, invoke the guarded Stellar tool, and return structured output."""
        plan = await self._route_with_llm(prompt)
        routing_mode = "llm"
        if not plan or "tool" not in plan:
            plan = self._route_deterministic(prompt)
            routing_mode = "deterministic"

        tool = str(plan["tool"])
        args = dict(plan.get("args") or {})
        result = await self.execute_tool(tool, args)
        return {
            "prompt": prompt,
            "routing_mode": routing_mode,
            "tool": tool,
            "args": args,
            "result": result,
        }
