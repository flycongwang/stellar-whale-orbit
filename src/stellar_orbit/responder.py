"""Autonomous Stellar on-chain responder: Friendbot, Classic payments, Soroban SAC transfers, and SHA-256 attestations."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set

import aiohttp
from stellar_sdk import (
    Asset,
    Keypair,
    ServerAsync,
    SorobanServerAsync,
    TransactionBuilder,
    scval,
)
from stellar_sdk.client.aiohttp_client import AiohttpClient
from stellar_sdk.soroban_rpc import GetTransactionStatus

from .config import NetworkConfig
from .decoders import STROOPS_PER_UNIT, StellarEvent
from .rpc_pool import HorizonPool
from .storage import Storage

logger = logging.getLogger(__name__)


class PolicyViolationError(RuntimeError):
    """Raised when an autonomous agent transaction violates configured spending guardrails."""


@dataclass(frozen=True)
class SpendingPolicy:
    """Guardrail policy capping autonomous agent spending per transaction and per UTC day."""

    max_xlm_per_tx: float = 25.0
    max_daily_xlm: float = 100.0
    allowlist_destinations: Optional[Set[str]] = None
    testnet_only: bool = True

    def validate(
        self,
        *,
        network_name: str,
        destination: str,
        amount_xlm: float,
        spent_today_xlm: float,
    ) -> None:
        if self.testnet_only and network_name != "testnet":
            raise PolicyViolationError(
                f"Autonomous spending is restricted to testnet (blocked network='{network_name}')."
            )
        if amount_xlm <= 0:
            raise PolicyViolationError("Payment amount must be greater than 0 XLM.")
        if amount_xlm > self.max_xlm_per_tx:
            raise PolicyViolationError(
                f"Amount {amount_xlm:.4f} XLM exceeds per-tx cap of {self.max_xlm_per_tx:.4f} XLM."
            )
        if spent_today_xlm + amount_xlm > self.max_daily_xlm:
            raise PolicyViolationError(
                f"Daily spend cap exceeded ({spent_today_xlm:.4f} + {amount_xlm:.4f} > {self.max_daily_xlm:.4f} XLM)."
            )
        if self.allowlist_destinations is not None and destination not in self.allowlist_destinations:
            raise PolicyViolationError(
                f"Destination {destination} is not in the agent destination allowlist."
            )


@dataclass(frozen=True)
class OnChainTxResult:
    tx_hash: str
    ledger: int
    network: str
    operation_type: str
    source_account: str
    explorer_url: str
    details: Dict[str, Any]


def canonical_alert(event: StellarEvent, insight: str) -> bytes:
    """Encode the exact alert payload committed by both attestation paths."""
    payload = {
        "dedup_key": event.dedup_key,
        "network": event.network,
        "source_layer": event.source_layer,
        "event_type": event.event_type,
        "asset_code": event.asset_code,
        "asset_issuer": event.asset_issuer,
        "amount": round(float(event.amount), 7),
        "from_addr": event.from_addr,
        "to_addr": event.to_addr,
        "tx_hash": event.tx_hash,
        "ledger": int(event.ledger),
        "insight": insight[:180],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def compute_alert_digest(event: StellarEvent, insight: str) -> str:
    return hashlib.sha256(canonical_alert(event, insight)).hexdigest()


class StellarResponder:
    """Executes verifiable Classic & Soroban transactions on Stellar with safety guardrails."""

    def __init__(
        self,
        network: NetworkConfig,
        storage: Storage,
        *,
        horizon_pool: Optional[HorizonPool] = None,
        policy: Optional[SpendingPolicy] = None,
    ) -> None:
        self.network = network
        self.storage = storage
        self.horizon = horizon_pool or HorizonPool(network.name, network.horizon_urls)
        self._owns_horizon = horizon_pool is None
        self.policy = policy or SpendingPolicy()

    async def close(self) -> None:
        if self._owns_horizon:
            await self.horizon.close()

    async def fund_testnet_account(self, public_key: str) -> Dict[str, Any]:
        """Fund a fresh Stellar Testnet account via Friendbot (10,000 test XLM)."""
        if not self.network.friendbot_url:
            raise RuntimeError("Friendbot funding is only available on Stellar Testnet.")
        url = f"{self.network.friendbot_url}?addr={public_key}"
        async with aiohttp.ClientSession() as session:
            for attempt in range(1, 4):
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    data = await resp.json(content_type=None)
                    if resp.status == 200:
                        return data
                    if resp.status == 400 and "createAccountAlreadyExist" in json.dumps(data):
                        return {"status": "already_funded", "account": public_key}
                    if attempt >= 3:
                        raise RuntimeError(f"Friendbot failed ({resp.status}): {data}")
                await asyncio.sleep(1.5 * attempt)
        raise RuntimeError("Friendbot funding failed")

    async def get_account_balances(self, account_id: str) -> List[Dict[str, str]]:
        """Query Horizon for all asset balances of a Stellar G... account."""
        acct = await self.horizon.get_account(account_id)
        out: List[Dict[str, str]] = []
        for bal in acct.get("balances", []):
            if bal.get("asset_type") == "native":
                out.append({"asset": "XLM", "issuer": "native", "balance": str(bal.get("balance", "0"))})
            elif bal.get("asset_type") == "liquidity_pool_shares":
                out.append(
                    {
                        "asset": "LP_SHARES",
                        "issuer": str(bal.get("liquidity_pool_id", "")),
                        "balance": str(bal.get("balance", "0")),
                    }
                )
            else:
                out.append(
                    {
                        "asset": str(bal.get("asset_code", "?")),
                        "issuer": str(bal.get("asset_issuer", "")),
                        "balance": str(bal.get("balance", "0")),
                    }
                )
        return out

    async def send_xlm_payment(
        self,
        signer: Keypair,
        destination: str,
        amount_xlm: float,
        *,
        memo: str = "",
        enforce_policy: bool = True,
        purpose: str = "agent_payment",
    ) -> OnChainTxResult:
        """Submit a real Classic XLM payment transaction to Stellar Horizon."""
        if enforce_policy:
            spent_today = self.storage.get_agent_daily_spend(self.network.name)
            self.policy.validate(
                network_name=self.network.name,
                destination=destination,
                amount_xlm=amount_xlm,
                spent_today_xlm=spent_today,
            )

        amount_str = f"{amount_xlm:.7f}"
        async with AiohttpClient(request_timeout=30) as client:
            server = ServerAsync(self.horizon.active_url, client=client)
            source_account = await server.load_account(signer.public_key)
            base_fee = await server.fetch_base_fee()
            builder = (
                TransactionBuilder(
                    source_account=source_account,
                    network_passphrase=self.network.passphrase,
                    base_fee=max(int(base_fee), 100),
                )
                .append_payment_op(
                    destination=destination,
                    asset=Asset.native(),
                    amount=amount_str,
                )
                .set_timeout(60)
            )
            if memo:
                builder = builder.add_text_memo(memo[:28])
            tx = builder.build()
            tx.sign(signer)
            resp = await server.submit_transaction(tx)

        tx_hash = str(resp["hash"])
        ledger = int(resp["ledger"])
        if enforce_policy:
            self.storage.record_agent_spend(
                network=self.network.name,
                tx_hash=tx_hash,
                destination=destination,
                amount_xlm=amount_xlm,
                purpose=purpose,
            )
        return OnChainTxResult(
            tx_hash=tx_hash,
            ledger=ledger,
            network=self.network.name,
            operation_type="payment",
            source_account=signer.public_key,
            explorer_url=self.network.explorer_tx_url + tx_hash,
            details={
                "destination": destination,
                "amount_xlm": amount_xlm,
                "memo": memo[:28],
            },
        )

    async def send_soroban_sac_transfer(
        self,
        signer: Keypair,
        contract_id: str,
        destination: str,
        amount_units: float,
    ) -> OnChainTxResult:
        """Invoke transfer(from, to, i128) on a Soroban Stellar Asset Contract (SAC) via Soroban RPC."""
        stroops = int(round(amount_units * STROOPS_PER_UNIT))
        if stroops <= 0:
            raise ValueError("Soroban SAC transfer amount must be positive")

        soroban_url = self.network.soroban_urls[0]
        async with AiohttpClient(request_timeout=30) as client:
            soroban = SorobanServerAsync(soroban_url, client=client)
            prepared = None
            last_prep_exc: Optional[Exception] = None
            for attempt in range(1, 5):
                try:
                    source_account = await soroban.load_account(signer.public_key)
                    # Note: Soroban protocol disallows transaction memos on InvokeHostFunction txs
                    tx = (
                        TransactionBuilder(
                            source_account=source_account,
                            network_passphrase=self.network.passphrase,
                            base_fee=1000,
                        )
                        .append_invoke_contract_function_op(
                            contract_id=contract_id,
                            function_name="transfer",
                            parameters=[
                                scval.to_address(signer.public_key),
                                scval.to_address(destination),
                                scval.to_int128(stroops),
                            ],
                        )
                        .set_timeout(60)
                        .build()
                    )
                    prepared = await soroban.prepare_transaction(tx)
                    break
                except Exception as exc:
                    sim_resp = getattr(exc, "simulate_transaction_response", None)
                    detail = getattr(sim_resp, "error", None) or str(exc)
                    last_prep_exc = RuntimeError(detail)
                    if attempt < 4:
                        logger.debug("Soroban prepare retry %d/4: %s", attempt, detail)
                        await asyncio.sleep(2.0 * attempt)
            if prepared is None:
                raise RuntimeError(f"Soroban prepare_transaction failed: {last_prep_exc}") from last_prep_exc

            prepared.sign(signer)
            send_resp = await soroban.send_transaction(prepared)
            tx_hash = send_resp.hash

            if send_resp.status == "ERROR":
                raise RuntimeError(f"Soroban send_transaction failed: {send_resp.error_result_xdr}")

            # Poll Soroban RPC until finality (~5s on Stellar)
            ledger = 0
            for _ in range(30):
                tx_resp = await soroban.get_transaction(tx_hash)
                if tx_resp.status == GetTransactionStatus.SUCCESS:
                    ledger = int(tx_resp.ledger or 0)
                    break
                if tx_resp.status == GetTransactionStatus.FAILED:
                    raise RuntimeError(f"Soroban transaction failed on-chain: {tx_hash}")
                await asyncio.sleep(1.0)
            else:
                raise TimeoutError(f"Timed out waiting for Soroban finality: {tx_hash}")

        return OnChainTxResult(
            tx_hash=tx_hash,
            ledger=ledger,
            network=self.network.name,
            operation_type="soroban_sac_transfer",
            source_account=signer.public_key,
            explorer_url=self.network.explorer_tx_url + tx_hash,
            details={
                "contract_id": contract_id,
                "destination": destination,
                "amount": amount_units,
                "stroops": stroops,
            },
        )

    async def attest_alert_on_chain(
        self,
        signer: Keypair,
        event: StellarEvent,
        insight: str,
    ) -> OnChainTxResult:
        """Anchor a tamper-evident SHA-256 alert attestation onto Stellar via ManageData + MemoText."""
        digest_hex = compute_alert_digest(event, insight)
        digest_bytes = bytes.fromhex(digest_hex)  # exactly 32 bytes (within Stellar 64-byte ManageData limit)
        data_key = f"orbit_{digest_hex[:12]}"

        async with AiohttpClient(request_timeout=30) as client:
            server = ServerAsync(self.horizon.active_url, client=client)
            source_account = await server.load_account(signer.public_key)
            base_fee = await server.fetch_base_fee()
            tx = (
                TransactionBuilder(
                    source_account=source_account,
                    network_passphrase=self.network.passphrase,
                    base_fee=max(int(base_fee), 100),
                )
                .append_manage_data_op(data_name=data_key, data_value=digest_bytes)
                .add_text_memo(f"ORBIT:{event.asset_code}:{event.ledger}"[:28])
                .set_timeout(60)
                .build()
            )
            tx.sign(signer)
            resp = await server.submit_transaction(tx)

        tx_hash = str(resp["hash"])
        ledger = int(resp["ledger"])
        self.storage.record_attestation(
            alert_dedup_key=event.dedup_key,
            network=self.network.name,
            digest_sha256=digest_hex,
            data_key=data_key,
            tx_hash=tx_hash,
            ledger=ledger,
            agent_account=signer.public_key,
        )
        return OnChainTxResult(
            tx_hash=tx_hash,
            ledger=ledger,
            network=self.network.name,
            operation_type="manage_data_attestation",
            source_account=signer.public_key,
            explorer_url=self.network.explorer_tx_url + tx_hash,
            details={
                "data_key": data_key,
                "digest_sha256": digest_hex,
                "alert_dedup_key": event.dedup_key,
            },
        )
