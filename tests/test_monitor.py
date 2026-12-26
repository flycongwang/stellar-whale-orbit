"""Unit tests for dual-layer StellarSentinel cursor recovery, consolidation, and polling."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from stellar_sdk import Keypair, scval

from stellar_orbit.config import load_config
from stellar_orbit.decoders import SOROBAN_TOPIC_TRANSFER, StellarEvent
from stellar_orbit.monitor import StellarSentinel, consolidate_stellar_events
from stellar_orbit.storage import Storage


class _MockHorizon:
    active_endpoint_masked = "https://horizon-testnet.stellar.org"

    def __init__(self, head: int, ops_by_ledger: dict) -> None:
        self.head = head
        self.ops_by_ledger = ops_by_ledger

    async def get_latest_ledger(self) -> int:
        return self.head

    async def get_ledger_operations(self, ledger_seq: int, limit: int = 200) -> list:
        return list(self.ops_by_ledger.get(ledger_seq, []))

    async def close(self) -> None:
        pass


class _MockSoroban:
    active_endpoint_masked = "https://soroban-testnet.stellar.org"

    def __init__(self, head: int, events: list) -> None:
        self.head = head
        self.events = events

    async def get_health(self):
        return SimpleNamespace(status="healthy", latest_ledger=self.head, oldest_ledger=self.head - 10_000)

    async def get_events(self, **kwargs):
        self.last_filters = kwargs.get("filters") or []
        return SimpleNamespace(events=self.events, latest_ledger=self.head)

    async def close(self) -> None:
        pass


def test_consolidate_prefers_soroban_over_duplicate_horizon():
    tx = "1" * 64
    h_ev = StellarEvent(
        dedup_key=f"testnet:horizon:payment:{tx}:1",
        network="testnet",
        network_display="Stellar Testnet",
        source_layer="horizon",
        event_type="payment",
        asset_code="XLM",
        asset_issuer="native",
        amount=1000.0,
        from_addr="GA",
        to_addr="GB",
        tx_hash=tx,
        ledger=100,
        event_seq="1",
        explorer_tx_url="",
        explorer_account_url="",
        explorer_contract_url="",
        usd_estimate=250.0,
    )
    s_ev = StellarEvent(
        dedup_key=f"testnet:soroban:transfer:{tx}:2",
        network="testnet",
        network_display="Stellar Testnet",
        source_layer="soroban",
        event_type="soroban_sac_transfer",
        asset_code="XLM",
        asset_issuer="native",
        amount=1000.0,
        from_addr="GA",
        to_addr="GB",
        tx_hash=tx,
        ledger=100,
        event_seq="2",
        explorer_tx_url="",
        explorer_account_url="",
        explorer_contract_url="",
        usd_estimate=250.0,
    )
    out = consolidate_stellar_events([h_ev, s_ev])
    assert len(out) == 1
    assert out[0].source_layer == "soroban"


@pytest.mark.asyncio
async def test_sentinel_dual_layer_poll_once(tmp_path: Path):
    cfg = load_config(network_override="testnet", db_path_override=tmp_path / "sent.db")
    cfg.start_lookback_ledgers = 2
    storage = Storage(cfg.db_path)

    xlm_sac = next(a.sac_contract_id for a in cfg.network.assets if a.code == "XLM")
    src = Keypair.random().public_key
    dst = Keypair.random().public_key

    ops_by_ledger = {
        5002: [
            {
                "id": "9001",
                "type": "payment",
                "transaction_successful": True,
                "transaction_hash": "a" * 64,
                "asset_type": "native",
                "from": src,
                "to": dst,
                "amount": "1500.0000000",
            }
        ]
    }
    soroban_events = [
        SimpleNamespace(
            id="evt-1",
            ledger=5002,
            contract_id=xlm_sac,
            transaction_hash="b" * 64,
            topic=[
                SOROBAN_TOPIC_TRANSFER,
                scval.to_address(src).to_xdr(),
                scval.to_address(dst).to_xdr(),
                scval.to_string("native").to_xdr(),
            ],
            value=scval.to_int128(900 * 10_000_000).to_xdr(),
        )
    ]

    emitted: list[StellarEvent] = []

    async def on_ev(ev: StellarEvent) -> None:
        emitted.append(ev)

    sentinel = StellarSentinel(
        cfg,
        storage,
        on_ev,
        horizon_pool=_MockHorizon(5002, ops_by_ledger),  # type: ignore[arg-type]
        soroban_pool=_MockSoroban(5002, soroban_events),  # type: ignore[arg-type]
    )
    try:
        await sentinel.initialize_cursors()
        assert sentinel.stats.horizon_cursor_ledger == 5000
        scanned = await sentinel.poll_once()
        assert scanned == 2
        layers = {e.source_layer for e in emitted}
        assert layers == {"horizon", "soroban"}
    finally:
        await sentinel.close()
        storage.close()


@pytest.mark.asyncio
async def test_sentinel_chunks_mainnet_sac_filters_max_5(tmp_path: Path):
    cfg = load_config(network_override="mainnet", db_path_override=tmp_path / "m5.db")
    storage = Storage(cfg.db_path)
    mock_soroban = _MockSoroban(66_200_010, [])

    async def noop(_ev: StellarEvent) -> None:
        pass

    sentinel = StellarSentinel(
        cfg,
        storage,
        noop,
        horizon_pool=_MockHorizon(66_200_010, {}),  # type: ignore[arg-type]
        soroban_pool=mock_soroban,  # type: ignore[arg-type]
    )
    try:
        await sentinel.scan_soroban_ledgers(66_200_005, 66_200_010)
        assert len(mock_soroban.last_filters) == 2
        assert all(len(f.contract_ids) <= 5 for f in mock_soroban.last_filters)
        total_ids = sum(len(f.contract_ids) for f in mock_soroban.last_filters)
        assert total_ids == len(cfg.network.assets)
    finally:
        await sentinel.close()
        storage.close()
