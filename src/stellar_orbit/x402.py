"""Stellar x402 HTTP 402 Payment-Required protocol: challenges, Horizon finality verification, anti-replay, and client."""

from __future__ import annotations

import base64
import hmac
import json
import re
import secrets
from dataclasses import dataclass
from typing import Any, Dict, Optional

import aiohttp
from stellar_sdk import Keypair, scval
from stellar_sdk.exceptions import BaseRequestError

from .config import NetworkConfig
from .decoders import STROOPS_PER_UNIT
from .responder import StellarResponder
from .rpc_pool import HorizonPool
from .storage import Storage
from .soroban import SorobanTransactions, return_value


@dataclass(frozen=True)
class X402Challenge:
    """Structured Stellar x402 payment requirement returned with HTTP 402 Payment Required."""

    x402_version: int
    scheme: str
    network: str  # CAIP-2, e.g., "stellar:testnet"
    asset_code: str
    asset_issuer: str
    sac_contract_id: str
    pay_to: str
    amount_xlm: float
    amount_stroops: int
    memo: str
    resource: str
    expires_at_ledger: int
    description: str
    settlement_contract: str = ""
    nonce: str = ""

    def to_dict(self) -> Dict[str, Any]:
        body = {
            "x402Version": self.x402_version,
            "accepts": [
                {
                    "scheme": self.scheme,
                    "network": self.network,
                    "asset": f"{self.asset_code}:{self.asset_issuer}",
                    "sacContractId": self.sac_contract_id,
                    "payTo": self.pay_to,
                    "maxAmountRequired": str(self.amount_stroops),
                    "amountXlm": f"{self.amount_xlm:.7f}",
                    "memo": self.memo,
                    "resource": self.resource,
                    "expiresAtLedger": self.expires_at_ledger,
                    "description": self.description,
                }
            ],
        }

        if self.settlement_contract:
            body["accepts"][0].update({
                "settlementContract": self.settlement_contract,
                "nonce": self.nonce,
            })
        return body

    def to_header_b64(self) -> str:
        raw = json.dumps(self.to_dict(), separators=(",", ":")).encode("utf-8")
        return base64.b64encode(raw).decode("ascii")


@dataclass(frozen=True)
class X402VerificationResult:
    valid: bool
    reason: str
    tx_hash: str = ""
    payer: str = ""
    amount_xlm: float = 0.0
    memo: str = ""
    ledger: int = 0


def build_x402_challenge(
    *,
    network: NetworkConfig,
    pay_to: str,
    price_xlm: float,
    resource: str,
    current_ledger: int,
    validity_ledgers: int = 24,
    memo: Optional[str] = None,
    description: str = "Stellar Whale Orbit AI Intelligence & Risk Report",
) -> X402Challenge:
    xlm_sac = next((a.sac_contract_id for a in network.assets if a.code == "XLM"), "")
    nonce_memo = memo or f"x402-{secrets.token_hex(6)}"
    return X402Challenge(
        x402_version=1,
        scheme="exact",
        network=network.caip2_id,
        asset_code="XLM",
        asset_issuer="native",
        sac_contract_id=xlm_sac,
        pay_to=pay_to,
        amount_xlm=price_xlm,
        amount_stroops=int(round(price_xlm * STROOPS_PER_UNIT)),
        memo=nonce_memo[:28],
        resource=resource,
        expires_at_ledger=int(current_ledger) + validity_ledgers,
        description=description,
    )


def parse_x_payment_header(header_value: str) -> tuple[str, Optional[str]]:
    """Parse X-PAYMENT header: accepts raw 64-hex tx hash, JSON, or base64-encoded JSON receipt."""
    cleaned = header_value.strip()
    if not cleaned:
        return "", None
    # Raw 64-char hex Stellar transaction hash
    if len(cleaned) == 64 and all(c in "0123456789abcdefABCDEF" for c in cleaned):
        return cleaned.lower(), None
    # Try plain JSON or base64 JSON
    for candidate in (cleaned,):
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return str(obj.get("txHash") or obj.get("tx_hash") or "").strip().lower(), obj.get("memo")
        except Exception:
            pass
    try:
        decoded = base64.b64decode(cleaned).decode("utf-8")
        obj = json.loads(decoded)
        if isinstance(obj, dict):
            return str(obj.get("txHash") or obj.get("tx_hash") or "").strip().lower(), obj.get("memo")
    except Exception:
        pass
    return cleaned.lower(), None


async def verify_x402_payment(
    x_payment_header: str,
    *,
    expected_pay_to: str,
    min_amount_xlm: float,
    expected_memo: Optional[str],
    horizon: HorizonPool,
    storage: Storage,
    network_name: str,
    endpoint: str,
) -> X402VerificationResult:
    """Verify a Stellar x402 payment on-chain via Horizon and enforce SQLite anti-replay."""
    tx_hash, _ = parse_x_payment_header(x_payment_header)
    if len(tx_hash) != 64:
        return X402VerificationResult(valid=False, reason="Invalid X-PAYMENT transaction hash format.")

    if storage.is_x402_tx_consumed(tx_hash):
        return X402VerificationResult(
            valid=False,
            reason="Replay rejected: transaction hash was already redeemed for an x402 request.",
            tx_hash=tx_hash,
        )

    try:
        tx = await horizon.get_transaction(tx_hash)
    except Exception as exc:
        return X402VerificationResult(
            valid=False,
            reason=f"Transaction not found or not yet finalized on Horizon: {exc}",
            tx_hash=tx_hash,
        )

    if not tx.get("successful", False):
        return X402VerificationResult(valid=False, reason="On-chain transaction did not succeed.", tx_hash=tx_hash)

    tx_memo = str(tx.get("memo") or "").strip()
    if expected_memo and tx_memo != expected_memo:
        return X402VerificationResult(
            valid=False,
            reason=f"Memo mismatch (expected '{expected_memo}', got '{tx_memo}').",
            tx_hash=tx_hash,
        )

    try:
        ops = await horizon.get_transaction_operations(tx_hash)
    except Exception as exc:
        return X402VerificationResult(valid=False, reason=f"Failed to inspect tx operations: {exc}", tx_hash=tx_hash)

    matched_amount = 0.0
    payer = str(tx.get("source_account") or "")
    for op in ops:
        if op.get("type") == "payment" and op.get("asset_type") == "native":
            if str(op.get("to") or "") == expected_pay_to:
                matched_amount += float(op.get("amount") or 0.0)
                payer = str(op.get("from") or payer)

    if matched_amount + 1e-7 < min_amount_xlm:
        return X402VerificationResult(
            valid=False,
            reason=f"Insufficient payment to {expected_pay_to}: received {matched_amount:.7f} XLM, required {min_amount_xlm:.7f} XLM.",
            tx_hash=tx_hash,
        )

    recorded = storage.record_x402_payment(
        tx_hash=tx_hash,
        network=network_name,
        payer=payer,
        pay_to=expected_pay_to,
        amount_xlm=matched_amount,
        memo=tx_memo,
        endpoint=endpoint,
    )
    if not recorded:
        return X402VerificationResult(
            valid=False,
            reason="Replay rejected during atomic receipt commit.",
            tx_hash=tx_hash,
        )

    return X402VerificationResult(
        valid=True,
        reason="Verified on Stellar Horizon with replay protection.",
        tx_hash=tx_hash,
        payer=payer,
        amount_xlm=matched_amount,
        memo=tx_memo,
        ledger=int(tx.get("ledger") or 0),
    )


class GuardedSettlement:
    """Verify a finalized Orbit contract payment against this server's HTTP challenge."""

    def __init__(self, network: NetworkConfig, contract_id: str) -> None:
        if network.name != "testnet":
            raise ValueError("Orbit guarded settlement runs on Stellar Testnet")
        self.rpc = SorobanTransactions(network)
        self.contract_id = contract_id
        self._key = secrets.token_bytes(32)

    def nonce_for(self, challenge: X402Challenge) -> bytes:
        payload = json.dumps(challenge.to_dict()["accepts"][0], sort_keys=True).encode()
        return hmac.digest(self._key, payload, "sha256")

    async def verify(
        self, tx_hash: str, challenge: X402Challenge, storage: Storage,
    ) -> X402VerificationResult:
        if not re.fullmatch(r"[0-9a-f]{64}", tx_hash):
            return X402VerificationResult(False, "Invalid X-PAYMENT transaction hash.")
        if storage.is_x402_tx_consumed(tx_hash):
            return X402VerificationResult(False, "Replay rejected: transaction already redeemed.", tx_hash)
        try:
            tx = await self.rpc.verified_invocation(tx_hash, self.contract_id, "pay_x402_guarded")
            receipt = scval.to_native(return_value(tx))
            if (
                receipt["merchant"].address != challenge.pay_to
                or receipt["token"].address != challenge.sac_contract_id
                or receipt["amount"] != challenge.amount_stroops
                or receipt["nonce"] != self.nonce_for(challenge)
                or receipt["ledger"] != tx.ledger
                or tx.ledger > challenge.expires_at_ledger
            ):
                return X402VerificationResult(False, "Receipt does not match this challenge.", tx_hash)
            payer = receipt["owner"].address
        except (ValueError, TypeError, KeyError, AttributeError, aiohttp.ClientError, BaseRequestError, TimeoutError):
            return X402VerificationResult(False, "Unable to verify a finalized Orbit contract receipt.", tx_hash)

        recorded = storage.record_x402_payment(
            tx_hash=tx_hash, network=self.rpc.network.name, payer=payer,
            pay_to=challenge.pay_to, amount_xlm=challenge.amount_xlm,
            memo=challenge.memo, endpoint=challenge.resource,
        )
        if not recorded:
            return X402VerificationResult(False, "Replay rejected during atomic receipt commit.", tx_hash)
        return X402VerificationResult(
            True, "Finalized Orbit contract receipt.", tx_hash, payer,
            challenge.amount_xlm, challenge.memo, tx.ledger,
        )


def guarded_payment_args(owner, agent, merchant, amount, nonce, expiry):
    return [
        scval.to_address(owner), scval.to_address(agent), scval.to_address(merchant),
        scval.to_int128(amount), scval.to_bytes(nonce), scval.to_uint32(expiry),
    ]


class X402BuyerClient:
    """Autonomous HTTP client that transparently settles HTTP 402 challenges on Stellar."""

    def __init__(
        self, responder: StellarResponder, signer: Keypair, *,
        settlement_contract: str = "", treasury_owner: str = "",
    ) -> None:
        self.responder = responder
        self.signer = signer
        self.settlement_contract = settlement_contract
        self.treasury_owner = treasury_owner

    async def fetch_paid_resource(self, url: str) -> Dict[str, Any]:
        """Request an x402 URL, settle any HTTP 402 Stellar challenge under policy, and return payload + receipt."""
        async with aiohttp.ClientSession() as session:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as first_resp:
                if first_resp.status == 200:
                    return {
                        "paid": False,
                        "status": 200,
                        "data": await first_resp.json(content_type=None),
                    }
                if first_resp.status != 402:
                    body = await first_resp.text()
                    raise RuntimeError(f"Unexpected HTTP {first_resp.status} from {url}: {body[:200]}")
                challenge_body = await first_resp.json(content_type=None)

            accepts = challenge_body.get("accepts") or []
            if not accepts:
                raise RuntimeError("HTTP 402 response missing 'accepts' payment terms.")
            terms = accepts[0]
            pay_to = str(terms["payTo"])
            amount_xlm = float(terms.get("amountXlm") or int(terms["maxAmountRequired"]) / STROOPS_PER_UNIT)
            memo = str(terms.get("memo") or "")

            headers = {"X-PAYMENT-MEMO": memo}
            if self.settlement_contract:
                network = self.responder.network
                if (
                    network.name != "testnet"
                    or terms.get("network") != network.caip2_id
                    or terms.get("settlementContract") != self.settlement_contract
                ):
                    raise ValueError("Quote does not use the configured Testnet settlement contract")
                amount = int(terms["maxAmountRequired"])
                amount_xlm = amount / STROOPS_PER_UNIT
                self.responder.policy.validate(
                    network_name=network.name, destination=pay_to, amount_xlm=amount_xlm,
                    spent_today_xlm=self.responder.storage.get_agent_daily_spend(network.name),
                )
                expiry = int(terms["expiresAtLedger"])
                params = guarded_payment_args(
                    self.treasury_owner, self.signer.public_key, pay_to,
                    amount, bytes.fromhex(terms["nonce"]), expiry,
                )
                tx_res = await SorobanTransactions(network).invoke(
                    self.signer, self.settlement_contract, "pay_x402_guarded", params,
                )
                self.responder.storage.record_agent_spend(
                    network=network.name, tx_hash=tx_res.tx_hash, destination=pay_to,
                    amount_xlm=amount_xlm, purpose=f"x402:{url}",
                )
                headers["X-ORBIT-EXPIRES"] = str(expiry)
            else:
                if terms.get("settlementContract"):
                    raise ValueError("Quote requires a configured Orbit settlement contract")
                tx_res = await self.responder.send_xlm_payment(
                    self.signer, pay_to, amount_xlm, memo=memo,
                    enforce_policy=True, purpose=f"x402:{url}",
                )

            payment_proof = base64.b64encode(
                json.dumps(
                    {
                        "x402Version": 1,
                        "scheme": "exact",
                        "network": self.responder.network.caip2_id,
                        "txHash": tx_res.tx_hash,
                        "memo": memo,
                    }
                ).encode("utf-8")
            ).decode("ascii")

            headers["X-PAYMENT"] = payment_proof
            async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=20)) as paid_resp:
                body = await paid_resp.json(content_type=None)
                if paid_resp.status != 200:
                    raise RuntimeError(f"x402 payment rejected ({paid_resp.status}): {body}")
                return {
                    "paid": True,
                    "status": 200,
                    "challenge": terms,
                    "payment_tx": {
                        "tx_hash": tx_res.tx_hash,
                        "ledger": tx_res.ledger,
                        "amount_xlm": amount_xlm,
                        "pay_to": pay_to,
                        "memo": memo,
                        "explorer_url": tx_res.explorer_url,
                    },
                    "data": body,
                }
