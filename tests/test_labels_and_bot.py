"""Unit tests for Stellar entity labeling, flow-intent engine, and Telegram command handler."""

from __future__ import annotations

from pathlib import Path

import pytest
from stellar_sdk import Keypair

from stellar_orbit.config import MAINNET_BENJI_ISSUER, load_config
from stellar_orbit.decoders import StellarEvent
from stellar_orbit.labels import StellarIntelligenceAnalyzer
from stellar_orbit.storage import Storage
from stellar_orbit.telegram_bot import StellarTelegramBot


def _make_event(**kwargs) -> StellarEvent:
    base = dict(
        dedup_key="mainnet:horizon:payment:tx1:1",
        network="mainnet",
        network_display="Stellar Mainnet",
        source_layer="horizon",
        event_type="payment",
        asset_code="USDC",
        asset_issuer="GA5ZSEJYB37JRC5AVCIA5MOP4RHTM335X2KGX3IHOJAPP5RE34K4KZVN",
        amount=500_000.0,
        from_addr=Keypair.random().public_key,
        to_addr="GAHK7EEG2WWHVKDNT4CEQFZGKF2LGDSW2IVM4S5DP42RBW3K6BTODB4A",  # Binance Hot
        tx_hash="a" * 64,
        ledger=66_100_000,
        event_seq="1",
        explorer_tx_url="https://stellar.expert/explorer/public/tx/" + "a" * 64,
        explorer_account_url="https://stellar.expert/explorer/public/account/",
        explorer_contract_url="https://stellar.expert/explorer/public/contract/",
        usd_estimate=500_000.0,
        watched_hit=False,
        is_rwa=False,
    )
    base.update(kwargs)
    return StellarEvent(**base)


def test_entity_labels_and_intent_engine():
    analyzer = StellarIntelligenceAnalyzer(enable_expert_lookup=False)

    # Stablecoin inflow to Binance
    ev_in = _make_event()
    from_info = analyzer.resolve_address_sync(ev_in.from_addr)
    to_info = analyzer.resolve_address_sync(ev_in.to_addr)
    assert to_info.label == "Binance Hot"
    assert to_info.category == "cex"
    insight = analyzer.analyze_deterministic(ev_in, from_info, to_info)
    assert "buying pressure" in insight.lower()

    # RWA BENJI movement -> CRITICAL severity at >= 250k
    ev_rwa = _make_event(
        asset_code="BENJI",
        asset_issuer=MAINNET_BENJI_ISSUER,
        from_addr=MAINNET_BENJI_ISSUER,
        to_addr=Keypair.random().public_key,
        amount=400_000.0,
        usd_estimate=400_000.0,
        is_rwa=True,
    )
    assert analyzer.assess_severity(ev_rwa) == "CRITICAL"
    rwa_insight = analyzer.analyze_deterministic(
        ev_rwa,
        analyzer.resolve_address_sync(ev_rwa.from_addr),
        analyzer.resolve_address_sync(ev_rwa.to_addr),
    )
    assert "rwa" in rwa_insight.lower()

    # Clawback -> CRITICAL
    ev_cb = _make_event(event_type="issuer_clawback")
    assert analyzer.assess_severity(ev_cb) == "CRITICAL"


@pytest.mark.asyncio
async def test_telegram_commands_without_token(tmp_path: Path):
    cfg = load_config(network_override="testnet", db_path_override=tmp_path / "tg.db")
    storage = Storage(cfg.db_path)
    analyzer = StellarIntelligenceAnalyzer(storage=storage, enable_expert_lookup=False)
    bot = StellarTelegramBot(cfg, storage, analyzer)
    try:
        addr = Keypair.random().public_key
        assert "Added to watchlist" in await bot.handle_command(f"/add {addr} Institutional Whale")
        assert "Institutional Whale" in await bot.handle_command("/list")
        assert "Invalid Stellar" in await bot.handle_command("/add not_a_valid_key")

        assert "Updated" in await bot.handle_command("/threshold USDC 25000")
        assert storage.get_threshold("USDC", 500.0) == 25000.0

        assert "paused" in (await bot.handle_command("/pause")).lower()
        assert storage.is_paused() is True
        assert "resumed" in (await bot.handle_command("/resume")).lower()
        assert storage.is_paused() is False

        assert "Removed" in await bot.handle_command(f"/del {addr}")
        assert "Telemetry" in await bot.handle_command("/status")
    finally:
        await bot.close()
        storage.close()
