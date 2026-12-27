"""Self-contained live Stellar Testnet end-to-end showcase (zero manual keys required)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

import aiohttp
from stellar_sdk import Keypair, StrKey, scval

from .agent import StellarOrbitAgent
from .config import AppConfig, load_config
from .decoders import STROOPS_PER_UNIT, StellarEvent
from .labels import StellarIntelligenceAnalyzer
from .monitor import StellarSentinel
from .responder import SpendingPolicy, StellarResponder, canonical_alert
from .soroban import SorobanResult, SorobanTransactions
from .storage import Storage
from .web_dashboard import MissionControlServer
from .x402 import GuardedSettlement, X402BuyerClient, guarded_payment_args


async def run_live_testnet_demo(
    *,
    db_path: Path = Path("data/testnet_demo.db"),
    proof_output_path: Path = Path("data/testnet_proof.json"),
    contract_id: str = "",
    wasm_path: Path | None = None,
) -> Dict[str, Any]:
    """Run real Testnet transfers, alert attestation, and a guarded HTTP 402 checkout."""
    config: AppConfig = load_config(network_override="testnet", db_path_override=db_path)
    if wasm_path:
        wasm = wasm_path.read_bytes()
    else:
        wasm = b""
    if contract_id and not StrKey.is_valid_contract(contract_id):
        raise ValueError("Invalid Soroban contract ID")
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
    detected_severity: Dict[str, str] = {}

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
        detected_severity[ev.dedup_key] = sev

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

    server = None
    rpc = SorobanTransactions(config.network)
    owner = Keypair.random()
    contract_evidence = {}

    try:
        # 1. Fund fresh ephemeral Testnet accounts via Friendbot
        print("\n[1/6] Provisioning & funding ephemeral Stellar Testnet accounts via Friendbot...")
        accounts = [whale_source, whale_vault, agent_wallet, x402_treasury]
        if wasm or contract_id:
            accounts.append(owner)
        await asyncio.gather(*(responder.fund_testnet_account(account.public_key) for account in accounts))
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
        for _ in range(6):
            h_events = await sentinel.scan_horizon_ledgers(min_ledger, max_ledger)
            s_events = await sentinel.scan_soroban_ledgers(min_ledger, max_ledger)
            classic_event = next((event for event in h_events if event.tx_hash == classic_tx.tx_hash), None)
            soroban_event = next((event for event in s_events if event.tx_hash == soroban_tx.tx_hash), None)
            if classic_event and soroban_event:
                await on_event(classic_event)
                await on_event(soroban_event)
                break
            await asyncio.sleep(2)
        else:
            raise RuntimeError("The Classic and Soroban detectors did not both observe the demo transfers.")
        horizon_caught = True
        soroban_caught = True
        print(f"      Horizon Classic Whale Detected : {'YES' if horizon_caught else 'NO'}")
        print(f"      Soroban SAC XDR Event Detected : {'YES' if soroban_caught else 'NO'}")
        for ev in detected_events:
            print(f"        -> [{ev.source_layer.upper()}] {ev.amount:,.2f} {ev.asset_code} | {detected_insights[ev.dedup_key]}")

        target_ev = soroban_event
        insight = detected_insights[target_ev.dedup_key]
        print("\n[5/6] Publishing a verifiable alert attestation on Stellar Testnet...")
        if wasm or contract_id:
            contract_id, contract_evidence = await prepare_contract_demo(
                rpc, wasm, contract_id, owner, agent_wallet, x402_treasury.public_key,
                xlm_sac_id, int(round(config.x402_price_xlm * STROOPS_PER_UNIT)),
            )
            report_payload = canonical_alert(target_ev, insight)
            digest = hashlib.sha256(report_payload).digest()
            severity = {"INFO": 1, "MEDIUM": 2, "HIGH": 3, "CRITICAL": 4}[detected_severity[target_ev.dedup_key]]
            attest = await rpc.invoke(agent_wallet, contract_id, "attest_alert", [
                scval.to_address(agent_wallet.public_key), scval.to_bytes(digest),
                scval.to_symbol(target_ev.asset_code),
                scval.to_int128(int(round(target_ev.amount * STROOPS_PER_UNIT))),
                scval.to_uint32(severity), scval.to_uint32(target_ev.ledger),
            ])
            storage.record_attestation(
                alert_dedup_key=target_ev.dedup_key, network=config.network.name,
                digest_sha256=digest.hex(), data_key=f"orbit_{digest.hex()[:12]}",
                tx_hash=attest.tx_hash, ledger=attest.ledger, agent_account=agent_wallet.public_key,
            )
            attestation_evidence = {
                **public_transaction(attest), "contract_id": contract_id,
                "reporter": agent_wallet.public_key, "digest_sha256": digest.hex(),
                "canonical_alert": report_payload.decode("utf-8"),
            }
        else:
            attest = await responder.attest_alert_on_chain(agent_wallet, target_ev, insight)
            attestation_evidence = {
                "tx_hash": attest.tx_hash, "ledger": attest.ledger, "explorer_url": attest.explorer_url,
                "data_key": attest.details["data_key"], "digest_sha256": attest.details["digest_sha256"],
            }
        print(f"      SHA-256  : {attestation_evidence['digest_sha256']}")
        print(f"      Explorer : {attest.explorer_url}")

        # 6. Live x402 HTTP 402 Pay-Per-Insight Flow + Anti-Replay Check
        print("\n[6/6] Running live x402 HTTP 402 Pay-Per-Insight API flow on Stellar Testnet...")
        server = MissionControlServer(
            config, storage, sentinel.horizon, sentinel=sentinel,
            agent=StellarOrbitAgent(config, storage, responder, signer=agent_wallet),
            x402_pay_to=x402_treasury.public_key,
            guarded_settlement=GuardedSettlement(config.network, contract_id) if contract_id else None,
        )
        port = await server.start(host="127.0.0.1", port=0)
        report_url = f"http://127.0.0.1:{port}/api/v1/intelligence/report"
        x402_buyer = X402BuyerClient(
            responder, agent_wallet, settlement_contract=contract_id, treasury_owner=owner.public_key,
        )
        x402_res = await x402_buyer.fetch_paid_resource(report_url)
        pay_info = x402_res["payment_tx"]
        print(f"      HTTP 402 -> Paid {pay_info['amount_xlm']} XLM -> Unlocked HTTP 200 Intelligence Report!")
        print(f"      x402 Tx  : {pay_info['tx_hash']}")
        print(f"      Ledger   : #{pay_info['ledger']}")
        print(f"      Explorer : {pay_info['explorer_url']}")
        print(f"      Report   : {json.dumps(x402_res['data']['executive_summary'])}")

        # Prove x402 replay protection works
        import aiohttp
        terms = x402_res["challenge"]
        replay_headers = {"X-PAYMENT": pay_info["tx_hash"], "X-PAYMENT-MEMO": pay_info["memo"]}
        if contract_id:
            replay_headers["X-ORBIT-EXPIRES"] = str(terms["expiresAtLedger"])
        async with aiohttp.ClientSession() as sess:
            async with sess.get(
                report_url, headers=replay_headers
            ) as replay_resp:
                replay_status = replay_resp.status
                replay_body = await replay_resp.json(content_type=None)
        print(f"      Replay Check : HTTP {replay_status} ({replay_body.get('reason', '')})")

        if replay_status != 402 or "Replay rejected" not in replay_body.get("reason", ""):
            raise RuntimeError("The API did not reject the payment replay")
        if contract_id:
            contract_evidence["checks"] = await verify_contract_rejections(
                rpc, contract_id, owner.public_key, agent_wallet.public_key,
                x402_treasury.public_key, terms,
            )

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
                "on_chain_alert_attestation": attestation_evidence,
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
        if contract_id:
            proof["contracts"]["orbit_sentinel"] = contract_id
            proof["accounts"]["budget_owner"] = owner.public_key
            proof["guarded_settlement"] = contract_evidence
            proof["transactions"]["x402_intelligence_payment"].update({
                "nonce": terms["nonce"], "expires_at_ledger": terms["expiresAtLedger"],
                "report_unlocked_http_status": x402_res["status"],
            })
        proof_output_path.parent.mkdir(parents=True, exist_ok=True)
        proof_output_path.write_text(json.dumps(proof, indent=2), encoding="utf-8")
        print(f"\nProof saved locally to: {proof_output_path}")
        print("=" * 76 + "\n")
        return proof
    finally:
        if server is not None:
            await server.stop()
        await responder.close()
        await sentinel.close()
        storage.close()


def public_transaction(result: SorobanResult) -> dict[str, Any]:
    return {"tx_hash": result.tx_hash, "ledger": result.ledger, "explorer_url": result.explorer_url}


async def prepare_contract_demo(rpc, wasm, contract_id, owner, agent, merchant, token, price):
    proof = {}
    if wasm:
        upload = await rpc.submit(owner, lambda builder: builder.append_upload_contract_wasm_op(wasm))
        wasm_hash = scval.from_bytes(upload.value)
        deploy = await rpc.submit(owner, lambda builder: builder.append_create_contract_op(
            wasm_hash, owner.public_key, constructor_args=[scval.to_address(token)],
        ))
        contract_id = scval.from_address(deploy.value).address
        proof.update({
            "wasm_sha256": wasm_hash.hex(), "upload": public_transaction(upload),
            "deploy": public_transaction(deploy),
        })
    print(f"      Orbit Sentinel: {contract_id}")
    policy = await rpc.invoke(owner, contract_id, "set_spending_policy", [
        scval.to_address(owner.public_key), scval.to_address(agent.public_key), scval.to_address(merchant),
        scval.to_int128(price), scval.to_int128(price), scval.to_uint32(100),
    ])
    head = await rpc.latest_ledger()
    allowance = await rpc.invoke(owner, token, "approve", [
        scval.to_address(owner.public_key), scval.to_address(contract_id),
        scval.to_int128(price * 2), scval.to_uint32(head + 100),
    ])
    proof.update({"policy": public_transaction(policy), "allowance": public_transaction(allowance)})
    return contract_id, proof


async def verify_contract_rejections(rpc, contract_id, owner, agent, merchant, terms):
    amount = int(terms["maxAmountRequired"])
    expiry = int(terms["expiresAtLedger"])
    checks = (
        ("nonce_replay", 4, merchant, amount, bytes.fromhex(terms["nonce"]), expiry),
        ("per_payment_cap", 5, merchant, amount + 1, secrets.token_bytes(32), expiry),
        ("window_cap", 6, merchant, amount, secrets.token_bytes(32), expiry),
        ("expired_quote", 7, merchant, amount, secrets.token_bytes(32), (await rpc.latest_ledger()) - 1),
        ("wrong_merchant", 10, agent, amount, secrets.token_bytes(32), expiry),
    )
    evidence = {}
    for name, code, payee, stroops, nonce, expires in checks:
        response = await rpc.simulate(
            agent, contract_id, "pay_x402_guarded",
            guarded_payment_args(owner, agent, payee, stroops, nonce, expires),
        )
        if not re.search(rf"Error\(Contract, #{code}\)", response.error or ""):
            raise RuntimeError(f"Expected contract error #{code} for {name}: {response.error}")
        print(f"      Contract simulation: {name} rejected (#{code})")
        evidence[name] = {"contract_error": code, "simulation_ledger": response.latest_ledger}
    return evidence
