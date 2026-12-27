"""Verify the contents of a public Orbit proof against contract storage on Testnet."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from stellar_sdk import scval

from .config import load_config
from .decoders import STROOPS_PER_UNIT
from .soroban import SorobanTransactions


async def verify_testnet_proof(path: Path) -> dict:
    proof = json.loads(path.read_text(encoding="utf-8"))
    network = load_config(network_override="testnet").network
    rpc = SorobanTransactions(network)
    contract = proof["contracts"]["orbit_sentinel"]
    attestation = proof["transactions"]["on_chain_alert_attestation"]
    canonical = attestation["canonical_alert"]
    digest = hashlib.sha256(canonical.encode("utf-8")).digest()
    alert = json.loads(canonical)
    if digest.hex() != attestation["digest_sha256"]:
        raise ValueError("Alert digest does not match the proof")
    if alert["tx_hash"] != proof["transactions"]["soroban_sac_transfer"]["tx_hash"]:
        raise ValueError("The alert does not reference the recorded SAC transfer")

    reporter = attestation["reporter"]
    result = await rpc.simulate(reporter, contract, "get_attestation", [
        scval.to_address(reporter), scval.to_bytes(digest),
    ])
    record = simulation_value(result)
    if not record or (
        record["asset_code"] != alert["asset_code"]
        or record["amount_stroops"] != round(alert["amount"] * STROOPS_PER_UNIT)
        or record["source_ledger"] != alert["ledger"]
        or record["attested_ledger"] != attestation["ledger"]
    ):
        raise ValueError("The stored attestation does not match the alert")

    payment = proof["transactions"]["x402_intelligence_payment"]
    owner = proof["accounts"]["budget_owner"]
    agent = proof["accounts"]["ai_agent"]
    result = await rpc.simulate(reporter, contract, "get_receipt", [
        scval.to_address(owner), scval.to_address(agent), scval.to_bytes(bytes.fromhex(payment["nonce"])),
    ])
    receipt = simulation_value(result)
    expected_token = next(asset.sac_contract_id for asset in network.assets if asset.code == "XLM")
    if not receipt or (
        receipt["owner"].address != owner
        or receipt["agent"].address != agent
        or receipt["merchant"].address != proof["accounts"]["x402_treasury"]
        or receipt["token"].address != expected_token
        or receipt["amount"] != round(payment["amount_xlm"] * STROOPS_PER_UNIT)
        or receipt["ledger"] != payment["ledger"]
        or receipt["nonce"].hex() != payment["nonce"]
    ):
        raise ValueError("The stored payment receipt does not match the proof")

    return {
        "network": "testnet", "contract_id": contract, "alert_digest": digest.hex(),
        "source_transaction": alert["tx_hash"], "payment_ledger": receipt["ledger"],
        "verified": ["alert attestation", "guarded payment receipt"],
    }


def simulation_value(result):
    if result.error or not result.results:
        raise RuntimeError(f"Soroban read failed: {result.error or 'missing result'}")
    return scval.to_native(result.results[0].xdr)
