"""Self-contained live Stellar Testnet end-to-end showcase (zero manual keys required)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from stellar_sdk import Keypair

from .agent import StellarOrbitAgent
from .config import AppConfig, load_config
from .decoders import StellarEvent
from .labels import StellarIntelligenceAnalyzer
from .monitor import StellarSentinel
from .responder import SpendingPolicy, StellarResponder
from .storage import Storage
from .web_dashboard import MissionControlServer
from .x402 import X402BuyerClient

logger = logging.getLogger(__name__)


async def run_live_testnet_demo(
    *,
    db_path: Path = Path("data/testnet_demo.db"),
    proof_output_path: Path = Path("data/testnet_proof.json"),
) -> Dict[str, Any]:
    """Execute a complete live Stellar Testnet verification flow producing real on-chain proofs.

    Stages executed live on Stellar Testnet:
    1. Auto-generate & Friendbot-fund 3 ephemeral Testnet accounts (Whale Source, Whale Vault, AI Agent).
    2. Submit a real Classic XLM whale payment (1,500 XLM) -> detected live by Horizon Sentinel.
    3. Submit a real Soroban SAC smart contract `transfer` (750 XLM) on the Native XLM SAC ->
       detected live by Soroban RPC `getEvents` XDR decoder.
    4. Analyze both events with Stellar Intelligence Analyzer (+ optional Gemini/OpenAI) & store in SQLite.
    5. Autonomous Responder anchors a verifiable SHA-256 Alert Attestation onto Stellar Testnet via ManageData.
    6. Boot local Mission Control x402 API, verify HTTP 402 Payment Required challenge, settle 1.0 XLM live
       on Stellar Testnet under Agent SpendingPolicy, unlock HTTP 200 AI Intelligence Report, and verify
       anti-replay rejects a duplicate submission.
    """
    config: AppConfig = load_config(network_override="testnet", db_path_override=db_path)
    storage = Storage(config.db_path)
    analyzer = StellarIntelligenceAnalyzer(
        storage=storage,
        enable_expert_lookup=False,
        gemini_api_key=config.gemini_api_key,
        gemini_model=config.gemini_model,
        llm_api_base=config.llm_api_base,
        llm_api_key=config.llm_api_key,
        llm_model=config.llm_model,
    )
    policy = SpendingPolicy(
        max_xlm_per_tx=config.agent_max_xlm_per_tx,
        max_daily_xlm=config.agent_max_daily_xlm,
        testnet_only=True,
    )

    detected_events: List[StellarEvent] = []
    detected_insights: Dict[str, str] = {}

    async def on_event(ev: StellarEvent) -> None:
        wl = storage.get_watchlist()
        from_info = analyzer.resolve_address_sync(ev.from_addr, wl)
        to_info = analyzer.resolve_address_sync(ev.to_addr, wl)
        sev = analyzer.assess_severity(ev)
        base_insight = analyzer.analyze_deterministic(ev, from_info, to_info)
        ctx = f"[{ev.network_display}/{ev.source_layer}] {ev.amount:,.2f} {ev.asset_code} {from_info.label} -> {to_info.label}"
        insight = await analyzer.maybe_ai_insight(base_insight, ctx)
        summary = f"[{ev.source_layer.upper()}] {ev.amount:,.2f} {ev.asset_code} | {from_info.label} -> {to_info.label}"
        storage.record_alert_if_new(
            dedup_key=ev.dedup_key,
            network=ev.network,
            source_layer=ev.source_layer,
            event_type=ev.event_type,
            asset_code=ev.asset_code,
            asset_issuer=ev.asset_issuer,
            amount=ev.amount,
            usd_estimate=ev.usd_estimate,
            from_addr=ev.from_addr,
            to_addr=ev.to_addr,
            tx_hash=ev.tx_hash,
            ledger=ev.ledger,
            severity=sev,
            summary=summary,
            insight=insight,
        )
        detected_events.append(ev)
        detected_insights[ev.dedup_key] = insight

    sentinel = StellarSentinel(config, storage, on_event)
    responder = StellarResponder(config.network, storage, horizon_pool=sentinel.horizon, policy=policy)

    xlm_sac_id = next(a.sac_contract_id for a in config.network.assets if a.code == "XLM")

    whale_source = Keypair.random()
    whale_vault = Keypair.random()
    agent_wallet = Keypair.random()
    x402_treasury = Keypair.random()

    print("\n" + "=" * 76)
    print("  STELLAR WHALE ORBIT — LIVE STELLAR TESTNET END-TO-END DEMO")
    print("=" * 76)

    server = MissionControlServer(
        config,
        storage,
        sentinel.horizon,
        sentinel=sentinel,
        agent=StellarOrbitAgent(config, storage, responder, signer=agent_wallet),
        x402_pay_to=x402_treasury.public_key,
    )

    try:
        # 1. Fund fresh ephemeral Testnet accounts via Friendbot
        print("\n[1/6] Provisioning & funding ephemeral Stellar Testnet accounts via Friendbot...")
        await asyncio.gather(
            responder.fund_testnet_account(whale_source.public_key),
            responder.fund_testnet_account(whale_vault.public_key),
            responder.fund_testnet_account(agent_wallet.public_key),
            responder.fund_testnet_account(x402_treasury.public_key),
        )
        storage.add_watch_address(whale_vault.public_key, "Demo Institutional Vault")
        print(f"      Whale Source  : {whale_source.public_key}")
        print(f"      Whale Vault   : {whale_vault.public_key} (watchlisted)")
        print(f"      AI Agent      : {agent_wallet.public_key}")
        print(f"      x402 Treasury : {x402_treasury.public_key}")
        print(f"      XLM SAC ID    : {xlm_sac_id}")

        # 2. Submit real Classic Horizon whale payment (1,500 XLM)
        print("\n[2/6] Submitting REAL Classic Whale Payment (1,500 XLM) on Stellar Testnet...")
        classic_tx = await responder.send_xlm_payment(
            whale_source,
            whale_vault.public_key,
            1500.0,
            memo="ORBIT-WHALE-CLASSIC",
            enforce_policy=False,
        )
        print(f"      Tx Hash  : {classic_tx.tx_hash}")
        print(f"      Ledger   : #{classic_tx.ledger}")
        print(f"      Explorer : {classic_tx.explorer_url}")

        # 3. Submit real Soroban Smart Contract (SAC) transfer (750 XLM)
        print("\n[3/6] Invoking REAL Soroban Native XLM SAC `transfer` (750 XLM) via Soroban RPC...")
        soroban_tx = await responder.send_soroban_sac_transfer(
            whale_source,
            xlm_sac_id,
            whale_vault.public_key,
            750.0,
        )
        print(f"      Tx Hash  : {soroban_tx.tx_hash}")
        print(f"      Ledger   : #{soroban_tx.ledger}")
        print(f"      Contract : {xlm_sac_id}")
        print(f"      Explorer : {soroban_tx.explorer_url}")

        # 4. Run Dual-Layer Horizon + Soroban RPC Sentinel across the exact ledgers
        print("\n[4/6] Running Dual-Layer Horizon + Soroban RPC Sentinel over live ledgers...")
        min_ledger = min(classic_tx.ledger, soroban_tx.ledger)
        max_ledger = max(classic_tx.ledger, soroban_tx.ledger)
        # Wait briefly for Horizon & Soroban RPC indexing consistency
        await asyncio.sleep(2.0)

        h_events = await sentinel.scan_horizon_ledgers(min_ledger, max_ledger)
        s_events = await sentinel.scan_soroban_ledgers(min_ledger, max_ledger)
        for ev in h_events + s_events:
            if ev.tx_hash in {classic_tx.tx_hash, soroban_tx.tx_hash}:
                await on_event(ev)

        horizon_caught = any(e.tx_hash == classic_tx.tx_hash and e.source_layer == "horizon" for e in detected_events)
        soroban_caught = any(e.tx_hash == soroban_tx.tx_hash and e.source_layer == "soroban" for e in detected_events)
        print(f"      Horizon Classic Whale Detected : {'YES' if horizon_caught else 'NO'}")
        print(f"      Soroban SAC XDR Event Detected : {'YES' if soroban_caught else 'NO'}")
        for ev in detected_events:
            print(f"        -> [{ev.source_layer.upper()}] {ev.amount:,.2f} {ev.asset_code} | {detected_insights[ev.dedup_key]}")

        # 5. Autonomous On-Chain SHA-256 Alert Attestation via ManageData
        print("\n[5/6] Anchoring verifiable SHA-256 Alert Attestation on Stellar Testnet (ManageData)...")
        target_ev = next((e for e in detected_events if e.source_layer == "soroban"), detected_events[0])
        attest_tx = await responder.attest_alert_on_chain(
            agent_wallet,
            target_ev,
            detected_insights[target_ev.dedup_key],
        )
        print(f"      Data Key : {attest_tx.details['data_key']}")
        print(f"      SHA-256  : {attest_tx.details['digest_sha256']}")
        print(f"      Tx Hash  : {attest_tx.tx_hash}")
        print(f"      Ledger   : #{attest_tx.ledger}")
        print(f"      Explorer : {attest_tx.explorer_url}")

        # 6. Live x402 HTTP 402 Pay-Per-Insight Flow + Anti-Replay Check
        print("\n[6/6] Running live x402 HTTP 402 Pay-Per-Insight API flow on Stellar Testnet...")
        port = await server.start(host="127.0.0.1", port=0)
        report_url = f"http://127.0.0.1:{port}/api/v1/intelligence/report"
        x402_buyer = X402BuyerClient(responder, agent_wallet)
        x402_res = await x402_buyer.fetch_paid_resource(report_url)
        pay_info = x402_res["payment_tx"]
        print(f"      HTTP 402 -> Paid {pay_info['amount_xlm']} XLM -> Unlocked HTTP 200 Intelligence Report!")
        print(f"      x402 Tx  : {pay_info['tx_hash']}")
        print(f"      Ledger   : #{pay_info['ledger']}")
        print(f"      Explorer : {pay_info['explorer_url']}")
        print(f"      Report   : {json.dumps(x402_res['data']['executive_summary'])}")

        # Prove x402 replay protection works
        import aiohttp
        async with aiohttp.ClientSession() as sess:
            async with sess.get(
                report_url, headers={"X-PAYMENT": pay_info["tx_hash"]}
            ) as replay_resp:
                replay_status = replay_resp.status
                replay_body = await replay_resp.json(content_type=None)
        print(f"      Replay Check : HTTP {replay_status} ({replay_body.get('reason', '')})")

        proof: Dict[str, Any] = {
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "network": "testnet",
            "caip2": config.network.caip2_id,
            "contracts": {
                "testnet_native_xlm_sac": xlm_sac_id,
                "testnet_usdc_sac": next(a.sac_contract_id for a in config.network.assets if a.code == "USDC"),
            },
            "accounts": {
                "whale_source": whale_source.public_key,
                "whale_vault": whale_vault.public_key,
                "ai_agent": agent_wallet.public_key,
                "x402_treasury": x402_treasury.public_key,
            },
            "transactions": {
                "classic_whale_payment": {
                    "tx_hash": classic_tx.tx_hash,
                    "ledger": classic_tx.ledger,
                    "amount_xlm": 1500.0,
                    "explorer_url": classic_tx.explorer_url,
                    "detected_by_horizon_sentinel": horizon_caught,
                },
                "soroban_sac_transfer": {
                    "tx_hash": soroban_tx.tx_hash,
                    "ledger": soroban_tx.ledger,
                    "contract_id": xlm_sac_id,
                    "amount_xlm": 750.0,
                    "explorer_url": soroban_tx.explorer_url,
                    "detected_by_soroban_sentinel": soroban_caught,
                },
                "on_chain_alert_attestation": {
                    "tx_hash": attest_tx.tx_hash,
                    "ledger": attest_tx.ledger,
                    "data_key": attest_tx.details["data_key"],
                    "digest_sha256": attest_tx.details["digest_sha256"],
                    "explorer_url": attest_tx.explorer_url,
                },
                "x402_intelligence_payment": {
                    "tx_hash": pay_info["tx_hash"],
                    "ledger": pay_info["ledger"],
                    "amount_xlm": pay_info["amount_xlm"],
                    "memo": pay_info["memo"],
                    "explorer_url": pay_info["explorer_url"],
                    "replay_blocked_http_status": replay_status,
                },
            },
        }
        proof_output_path.parent.mkdir(parents=True, exist_ok=True)
        proof_output_path.write_text(json.dumps(proof, indent=2), encoding="utf-8")
        print(f"\nProof saved locally to: {proof_output_path}")
        print("=" * 76 + "\n")
        return proof
    finally:
        await server.stop()
        await responder.close()
        await sentinel.close()
        storage.close()
