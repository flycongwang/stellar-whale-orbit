"""Submit Soroban transactions and read their finalized, typed return values."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass

from stellar_sdk import (
    FeeBumpTransactionEnvelope, SorobanServerAsync, TransactionBuilder, TransactionEnvelope, scval, xdr,
)
from stellar_sdk.client.aiohttp_client import AiohttpClient
from stellar_sdk.operation import InvokeHostFunction
from stellar_sdk.soroban_rpc import GetTransactionResponse, GetTransactionStatus

from .config import NetworkConfig


def return_value(tx: GetTransactionResponse) -> xdr.SCVal:
    if not tx.result_meta_xdr:
        raise ValueError("Transaction has no result metadata")
    meta = xdr.TransactionMeta.from_xdr(tx.result_meta_xdr)
    versioned_meta = meta.v4 or meta.v3
    soroban_meta = versioned_meta.soroban_meta if versioned_meta else None
    if soroban_meta is None or soroban_meta.return_value is None:
        raise ValueError("Transaction has no Soroban return value")
    return soroban_meta.return_value


@dataclass(frozen=True)
class SorobanResult:
    tx_hash: str
    ledger: int
    explorer_url: str
    value: xdr.SCVal


class SorobanTransactions:
    def __init__(self, network: NetworkConfig) -> None:
        self.network = network

    def _server(self, client: AiohttpClient) -> SorobanServerAsync:
        return SorobanServerAsync(self.network.soroban_urls[0], client=client)

    async def submit(self, signer, build_operation) -> SorobanResult:
        async with AiohttpClient(request_timeout=20) as client:
            server = self._server(client)
            account = await server.load_account(signer.public_key)
            builder = TransactionBuilder(account, self.network.passphrase, base_fee=1000)
            tx = build_operation(builder).set_timeout(60).build()
            prepared = await server.prepare_transaction(tx)
            prepared.sign(signer)
            response = await server.send_transaction(prepared)
            if response.status == "ERROR":
                raise RuntimeError(f"Soroban RPC rejected {response.hash}: {response.error_result_xdr}")
            for _ in range(30):
                finalized = await server.get_transaction(response.hash)
                if finalized.status == GetTransactionStatus.SUCCESS:
                    return SorobanResult(
                        response.hash, finalized.ledger,
                        self.network.explorer_tx_url + response.hash, return_value(finalized),
                    )
                if finalized.status == GetTransactionStatus.FAILED:
                    raise RuntimeError(f"Soroban transaction failed on-chain: {response.hash}")
                await asyncio.sleep(1)
        raise TimeoutError(f"Timed out awaiting Soroban finality: {response.hash}")

    async def invoke(self, signer, contract_id: str, function: str, params) -> SorobanResult:
        return await self.submit(
            signer, lambda builder: builder.append_invoke_contract_function_op(contract_id, function, params)
        )

    async def simulate(self, public_key: str, contract_id: str, function: str, params):
        async with AiohttpClient(request_timeout=20) as client:
            server = self._server(client)
            account = await server.load_account(public_key)
            tx = (
                TransactionBuilder(account, self.network.passphrase, base_fee=1000)
                .append_invoke_contract_function_op(contract_id, function, params)
                .set_timeout(60)
                .build()
            )
            return await server.simulate_transaction(tx)

    async def latest_ledger(self) -> int:
        async with AiohttpClient(request_timeout=20) as client:
            ledger = await self._server(client).get_latest_ledger()
        return ledger.sequence

    async def verified_invocation(self, tx_hash: str, contract_id: str, function: str) -> GetTransactionResponse:
        async with AiohttpClient(request_timeout=20) as client:
            tx = await self._server(client).get_transaction(tx_hash)
        if tx.status != GetTransactionStatus.SUCCESS:
            raise ValueError("Transaction has not finalized successfully")

        envelope = xdr.TransactionEnvelope.from_xdr(tx.envelope_xdr)
        if envelope.type == xdr.EnvelopeType.ENVELOPE_TYPE_TX_FEE_BUMP:
            wrapped = FeeBumpTransactionEnvelope.from_xdr_object(envelope, self.network.passphrase)
            operations = wrapped.transaction.inner_transaction_envelope.transaction.operations
        else:
            operations = TransactionEnvelope.from_xdr_object(envelope, self.network.passphrase).transaction.operations
        if len(operations) != 1 or not isinstance(operations[0], InvokeHostFunction):
            raise ValueError("Expected one Soroban contract invocation")
        invocation = operations[0].host_function.invoke_contract
        if (
            invocation is None
            or invocation.contract_address != scval.to_address(contract_id).address
            or invocation.function_name.sc_symbol != function.encode()
        ):
            raise ValueError("Unexpected Soroban contract or entry point")
        return tx
