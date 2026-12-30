"""Unit & integration tests for x402 HTTP 402 flow, anti-replay, SpendingPolicy, AI Agent, and MCP server."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import aiohttp
import pytest
from stellar_sdk import Keypair

from stellar_orbit.agent import StellarOrbitAgent
from stellar_orbit.config import load_config
from stellar_orbit.mcp_server import StellarMCPServer
from stellar_orbit.responder import PolicyViolationError, SpendingPolicy, StellarResponder
from stellar_orbit.storage import Storage
from stellar_orbit.web_dashboard import MissionControlServer
from stellar_orbit.x402 import build_x402_challenge, parse_x_payment_header


class _FakeHorizonPool:
    def __init__(self, pay_to: str, valid_tx_hash: str, memo: str, amount: str = "1.0000000") -> None:
        self.pay_to = pay_to
        self.valid_tx_hash = valid_tx_hash
        self.memo = memo
        self.amount = amount
        self.active_endpoint_masked = "https://horizon-testnet.stellar.org"

    async def get_latest_ledger(self) -> int:
        return 6_450_000

    async def get_transaction(self, tx_hash: str) -> dict:
        if tx_hash != self.valid_tx_hash:
            raise ValueError("Horizon 404: Resource Missing")
        return {
            "hash": tx_hash,
            "successful": True,
            "ledger": 6_450_005,
            "memo": self.memo,
            "source_account": "GPAYER111111111111111111111111111111111111111111111111111",
        }

    async def get_transaction_operations(self, tx_hash: str) -> list:
        return [
            {
                "type": "payment",
                "asset_type": "native",
                "from": "GPAYER111111111111111111111111111111111111111111111111111",
                "to": self.pay_to,
                "amount": self.amount,
            }
        ]

    async def close(self) -> None:
        pass


def test_spending_policy_guardrails():
    dest = Keypair.random().public_key
    policy = SpendingPolicy(max_xlm_per_tx=10.0, max_daily_xlm=25.0, allowlist_destinations={dest}, testnet_only=True)

    # Passes within bounds
    policy.validate(network_name="testnet", destination=dest, amount_xlm=5.0, spent_today_xlm=10.0)

    # Blocks mainnet
    with pytest.raises(PolicyViolationError, match="testnet"):
        policy.validate(network_name="mainnet", destination=dest, amount_xlm=1.0, spent_today_xlm=0.0)

    # Blocks per-tx cap
    with pytest.raises(PolicyViolationError, match="per-tx cap"):
        policy.validate(network_name="testnet", destination=dest, amount_xlm=15.0, spent_today_xlm=0.0)

    # Blocks daily cap
    with pytest.raises(PolicyViolationError, match="Daily spend cap"):
        policy.validate(network_name="testnet", destination=dest, amount_xlm=8.0, spent_today_xlm=20.0)

    # Blocks unknown destination
    with pytest.raises(PolicyViolationError, match="allowlist"):
        policy.validate(network_name="testnet", destination=Keypair.random().public_key, amount_xlm=1.0, spent_today_xlm=0.0)


@pytest.mark.asyncio
async def test_x402_http_402_to_200_and_replay_protection(tmp_path: Path):
    cfg = load_config(network_override="testnet", db_path_override=tmp_path / "x402.db")
    storage = Storage(cfg.db_path)
    pay_to = Keypair.random().public_key
    valid_hash = "9" * 64
    memo = "x402-testnonce"
    fake_horizon = _FakeHorizonPool(pay_to=pay_to, valid_tx_hash=valid_hash, memo=memo)

    responder = StellarResponder(cfg.network, storage, horizon_pool=fake_horizon)  # type: ignore[arg-type]
    agent = StellarOrbitAgent(cfg, storage, responder)
    server = MissionControlServer(cfg, storage, fake_horizon, agent=agent, x402_pay_to=pay_to)  # type: ignore[arg-type]
    port = await server.start(host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{port}"

    try:
        async with aiohttp.ClientSession() as session:
            # 1. Unpaid request -> HTTP 402 Payment Required with x402 challenge
            async with session.get(f"{base_url}/api/v1/intelligence/report") as resp:
                assert resp.status == 402
                assert "X-PAYMENT-REQUIRED" in resp.headers
                body = await resp.json()
                assert body["x402Version"] == 1
                assert body["accepts"][0]["network"] == "stellar:testnet"
                assert body["accepts"][0]["payTo"] == pay_to

            # 2. Paid request with base64 X-PAYMENT proof -> HTTP 200 OK
            proof = base64.b64encode(json.dumps({"txHash": valid_hash, "memo": memo}).encode()).decode()
            async with session.get(
                f"{base_url}/api/v1/intelligence/report",
                headers={"X-PAYMENT": proof, "X-PAYMENT-MEMO": memo},
            ) as resp2:
                assert resp2.status == 200
                assert resp2.headers.get("X-PAYMENT-RESPONSE") == valid_hash
                report = await resp2.json()
                assert report["x402_receipt"]["tx_hash"] == valid_hash

            # 3. Replay with the same tx hash -> HTTP 402 rejected!
            async with session.get(
                f"{base_url}/api/v1/intelligence/report",
                headers={"X-PAYMENT": valid_hash, "X-PAYMENT-MEMO": memo},
            ) as resp3:
                assert resp3.status == 402
                err = await resp3.json()
                assert "replay" in err["reason"].lower()

            # 4. Agent REST endpoint works deterministically with zero API keys
            async with session.post(f"{base_url}/api/agent", json={"prompt": "show tracked RWA assets"}) as resp4:
                assert resp4.status == 200
                ag = await resp4.json()
                assert ag["tool"] == "get_tracked_assets"
                assert any(a["code"] == "XLM" for a in ag["result"]["assets"])
    finally:
        await server.stop()
        storage.close()


@pytest.mark.asyncio
async def test_mcp_jsonrpc_server(tmp_path: Path):
    cfg = load_config(network_override="mainnet", db_path_override=tmp_path / "mcp.db")
    storage = Storage(cfg.db_path)
    fake_horizon = _FakeHorizonPool(pay_to="G", valid_tx_hash="0" * 64, memo="")
    responder = StellarResponder(cfg.network, storage, horizon_pool=fake_horizon)  # type: ignore[arg-type]
    agent = StellarOrbitAgent(cfg, storage, responder)
    mcp = StellarMCPServer(agent)
    try:
        init = await mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init["result"]["serverInfo"]["name"] == "stellar-whale-orbit"

        listed = await mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
        tool_names = [t["name"] for t in listed["result"]["tools"]]
        assert "stellar_tracked_assets" in tool_names
        assert "stellar_guarded_pay_testnet" in tool_names

        call = await mcp.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "stellar_tracked_assets", "arguments": {}}}
        )
        parsed = json.loads(call["result"]["content"][0]["text"])
        codes = [a["code"] for a in parsed["assets"]]
        assert "USDC" in codes and "BENJI" in codes
        assert "stellar_verify_proof" in tool_names

        bad_proof = await mcp.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "stellar_verify_proof", "arguments": {"proof_path": str(tmp_path / "missing.json")}},
            }
        )
        assert bad_proof["result"]["isError"] is True
    finally:
        storage.close()


@pytest.mark.asyncio
async def test_verify_testnet_proof_valid_and_tamper_detection(tmp_path: Path, monkeypatch):
    import hashlib
    from types import SimpleNamespace
    from stellar_sdk import scval
    from stellar_orbit import evidence

    cfg = load_config(network_override="testnet")
    xlm_sac = next(a.sac_contract_id for a in cfg.network.assets if a.code == "XLM")
    contract_id = "CDFPSVBB377PAXWHI2I4LHAIIXCG7PU6GYPABVGRKZEMM3YDY4K47EOE"
    reporter = Keypair.random().public_key
    owner = Keypair.random().public_key
    agent = Keypair.random().public_key
    treasury = Keypair.random().public_key
    sac_tx_hash = "8" * 64
    nonce_hex = "ab" * 32

    canonical = json.dumps(
        {
            "amount": 750.0,
            "asset_code": "XLM",
            "asset_issuer": "native",
            "ledger": 6469666,
            "tx_hash": sac_tx_hash,
        },
        separators=(",", ":"),
        sort_keys=True,
    )
    digest_hex = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

    proof_obj = {
        "network": "testnet",
        "contracts": {"orbit_sentinel": contract_id},
        "accounts": {
            "budget_owner": owner,
            "ai_agent": agent,
            "x402_treasury": treasury,
        },
        "transactions": {
            "soroban_sac_transfer": {"tx_hash": sac_tx_hash},
            "on_chain_alert_attestation": {
                "contract_id": contract_id,
                "reporter": reporter,
                "ledger": 6469671,
                "digest_sha256": digest_hex,
                "canonical_alert": canonical,
            },
            "x402_intelligence_payment": {
                "amount_xlm": 1.0,
                "ledger": 6469672,
                "nonce": nonce_hex,
            },
        },
    }
    proof_file = tmp_path / "proof.json"
    proof_file.write_text(json.dumps(proof_obj), encoding="utf-8")

    attestation_val = scval.to_struct(
        {
            "asset_code": scval.to_symbol("XLM"),
            "amount_stroops": scval.to_int128(750 * 10_000_000),
            "severity": scval.to_uint32(3),
            "source_ledger": scval.to_uint32(6469666),
            "attested_ledger": scval.to_uint32(6469671),
        }
    )
    receipt_val = scval.to_struct(
        {
            "owner": scval.to_address(owner),
            "agent": scval.to_address(agent),
            "merchant": scval.to_address(treasury),
            "token": scval.to_address(xlm_sac),
            "amount": scval.to_int128(10_000_000),
            "nonce": scval.to_bytes(bytes.fromhex(nonce_hex)),
            "ledger": scval.to_uint32(6469672),
        }
    )

    class _FakeSorobanRpc:
        def __init__(self, _network) -> None:
            pass

        async def simulate(self, _caller, _cid, fn_name, _params):
            payload = attestation_val if fn_name == "get_attestation" else receipt_val
            return SimpleNamespace(error=None, results=[SimpleNamespace(xdr=payload.to_xdr())])

    monkeypatch.setattr(evidence, "SorobanTransactions", _FakeSorobanRpc)

    res = await evidence.verify_testnet_proof(proof_file)
    assert res["verified"] == ["alert attestation", "guarded payment receipt"]
    assert res["alert_digest"] == digest_hex

    # Tampered canonical payload must fail SHA-256 digest verification
    tampered = json.loads(proof_file.read_text(encoding="utf-8"))
    tampered["transactions"]["on_chain_alert_attestation"]["canonical_alert"] = canonical.replace("750.0", "999.0")
    tampered_file = tmp_path / "tampered.json"
    tampered_file.write_text(json.dumps(tampered), encoding="utf-8")
    with pytest.raises(ValueError, match="digest does not match"):
        await evidence.verify_testnet_proof(tampered_file)


@pytest.mark.asyncio
async def test_dashboard_defensive_input_handling(tmp_path: Path):
    cfg = load_config(network_override="testnet", db_path_override=tmp_path / "dash.db")
    storage = Storage(cfg.db_path)
    fake_horizon = _FakeHorizonPool(pay_to=Keypair.random().public_key, valid_tx_hash="1" * 64, memo="")
    responder = StellarResponder(cfg.network, storage, horizon_pool=fake_horizon)  # type: ignore[arg-type]
    agent = StellarOrbitAgent(cfg, storage, responder)
    server = MissionControlServer(cfg, storage, fake_horizon, agent=agent)  # type: ignore[arg-type]
    port = await server.start(host="127.0.0.1", port=0)
    base_url = f"http://127.0.0.1:{port}"
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{base_url}/api/alerts?limit=notanint") as r1:
                assert r1.status == 200
            async with session.post(f"{base_url}/api/watchlist", data="not-json") as r2:
                assert r2.status == 400
            async with session.post(f"{base_url}/api/agent", data="not-json") as r3:
                assert r3.status == 400
    finally:
        await server.stop()
        storage.close()


def test_parse_x_payment_header_variants():
    tx = "a" * 64
    assert parse_x_payment_header(tx) == (tx, None)
    b64 = base64.b64encode(json.dumps({"txHash": tx, "memo": "m1"}).encode()).decode()
    assert parse_x_payment_header(b64) == (tx, "m1")
    ch = build_x402_challenge(
        network=load_config(network_override="testnet").network,
        pay_to=Keypair.random().public_key,
        price_xlm=1.5,
        resource="/api/v1/intelligence/report",
        current_ledger=6_000_000,
    )
    assert ch.amount_stroops == 15_000_000
    assert ch.expires_at_ledger == 6_000_024


@pytest.mark.asyncio
async def test_guarded_receipt_binds_quote_before_redemption(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from stellar_sdk import scval
    from stellar_orbit.x402 import GuardedSettlement

    cfg = load_config(network_override="testnet", db_path_override=tmp_path / "guarded.db")
    merchant = Keypair.random().public_key
    owner = Keypair.random().public_key
    contract = "CDFPSVBB377PAXWHI2I4LHAIIXCG7PU6GYPABVGRKZEMM3YDY4K47EOE"
    guarded = GuardedSettlement(cfg.network, contract)
    tx_hash = "a" * 64
    ledger = 12345
    receipt = {}

    async def latest_ledger():
        return ledger

    async def verified_invocation(tx, contract_id, function):
        assert (tx, contract_id, function) == (tx_hash, contract, "pay_x402_guarded")
        return SimpleNamespace(ledger=ledger)

    monkeypatch.setattr(guarded.rpc, "latest_ledger", latest_ledger)
    monkeypatch.setattr(guarded.rpc, "verified_invocation", verified_invocation)
    monkeypatch.setattr("stellar_orbit.x402.return_value", lambda tx: scval.to_struct(receipt))
    storage = Storage(cfg.db_path)
    horizon = _FakeHorizonPool(merchant, tx_hash, "")
    server = MissionControlServer(cfg, storage, horizon, x402_pay_to=merchant, guarded_settlement=guarded)
    port = await server.start(host="127.0.0.1", port=0)
    url = f"http://127.0.0.1:{port}/api/v1/intelligence/report"

    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(url) as response:
                assert response.status == 402
                terms = (await response.json())["accepts"][0]
            assert terms["settlementContract"] == contract
            receipt.update({
                "merchant": scval.to_address(merchant),
                "token": scval.to_address(terms["sacContractId"]),
                "amount": scval.to_int128(int(terms["maxAmountRequired"])),
                "nonce": scval.to_bytes(bytes.fromhex(terms["nonce"])),
                "ledger": scval.to_uint32(ledger),
                "owner": scval.to_address(owner),
            })
            headers = {
                "X-PAYMENT": tx_hash,
                "X-PAYMENT-MEMO": terms["memo"],
                "X-ORBIT-EXPIRES": str(terms["expiresAtLedger"]),
            }
            modified = {**headers, "X-ORBIT-EXPIRES": str(terms["expiresAtLedger"] + 1)}
            async with session.get(url, headers=modified) as response:
                assert response.status == 402
                assert "does not match" in (await response.json())["reason"]

            async with session.get(url, headers=headers) as response:
                assert response.status == 200
                assert (await response.json())["x402_receipt"]["payer"] == owner

            async with session.get(url, headers=headers) as response:
                assert response.status == 402
                assert "Replay rejected" in (await response.json())["reason"]
    finally:
        await server.stop()
        storage.close()
