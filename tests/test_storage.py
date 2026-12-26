"""Unit tests for SQLite WAL Storage (cursors, watchlist, alerts dedup, attestations, x402 anti-replay)."""

from __future__ import annotations

from pathlib import Path

from stellar_sdk import Keypair

from stellar_orbit.storage import Storage


def test_storage_lifecycle(tmp_path: Path):
    db = Storage(tmp_path / "orbit.db")
    try:
        # Cursors
        assert db.get_cursor("mainnet:horizon") is None
        db.set_cursor("mainnet:horizon", 66_000_010, "tok_1")
        cur = db.get_cursor("mainnet:horizon")
        assert cur is not None and cur.last_ledger == 66_000_010 and cur.last_token == "tok_1"

        # Watchlist
        addr = Keypair.random().public_key
        db.add_watch_address(addr, "Treasury Alpha")
        assert db.get_watchlist() == {addr: "Treasury Alpha"}
        assert db.remove_watch_address(addr) is True
        assert db.remove_watch_address(addr) is False

        # Dynamic thresholds & pause
        assert db.is_paused() is False
        db.set_paused(True)
        assert db.is_paused() is True
        db.set_threshold("USDC", 42_500.0)
        assert db.get_threshold("USDC", 100_000.0) == 42_500.0

        # Idempotent alerts & attestation link
        first = db.record_alert_if_new(
            dedup_key="testnet:soroban:transfer:abc:1",
            network="testnet",
            source_layer="soroban",
            event_type="soroban_sac_transfer",
            asset_code="XLM",
            asset_issuer="native",
            amount=750.0,
            usd_estimate=187.5,
            from_addr="GFROM",
            to_addr="GTO",
            tx_hash="a" * 64,
            ledger=6_448_700,
            severity="HIGH",
            summary="750 XLM SAC",
            insight="Soroban SAC settlement",
        )
        dup = db.record_alert_if_new(
            dedup_key="testnet:soroban:transfer:abc:1",
            network="testnet",
            source_layer="soroban",
            event_type="soroban_sac_transfer",
            asset_code="XLM",
            asset_issuer="native",
            amount=750.0,
            usd_estimate=187.5,
            from_addr="GFROM",
            to_addr="GTO",
            tx_hash="a" * 64,
            ledger=6_448_700,
            severity="HIGH",
            summary="750 XLM SAC",
            insight="Soroban SAC settlement",
        )
        assert first is True
        assert dup is False
        assert db.count_alerts() == 1

        att_tx = "b" * 64
        db.record_attestation(
            alert_dedup_key="testnet:soroban:transfer:abc:1",
            network="testnet",
            digest_sha256="c" * 64,
            data_key="orbit_cccccccccccc",
            tx_hash=att_tx,
            ledger=6_448_701,
            agent_account="GAGENT",
        )
        recent = db.get_recent_alerts(limit=5)
        assert recent[0].attestation_tx == att_tx
        assert len(db.get_recent_attestations()) == 1

        # x402 anti-replay
        pay_tx = "d" * 64
        assert db.is_x402_tx_consumed(pay_tx) is False
        assert db.record_x402_payment(
            tx_hash=pay_tx,
            network="testnet",
            payer="GPAYER",
            pay_to="GTREASURY",
            amount_xlm=1.0,
            memo="x402-1234",
            endpoint="/api/v1/intelligence/report",
        ) is True
        assert db.is_x402_tx_consumed(pay_tx) is True
        assert db.record_x402_payment(
            tx_hash=pay_tx,
            network="testnet",
            payer="GPAYER",
            pay_to="GTREASURY",
            amount_xlm=1.0,
            memo="x402-1234",
            endpoint="/api/v1/intelligence/report",
        ) is False

        # Agent spend ledger
        assert db.get_agent_daily_spend("testnet") == 0.0
        db.record_agent_spend(
            network="testnet", tx_hash="e" * 64, destination="GDEST", amount_xlm=3.5, purpose="x402"
        )
        assert db.get_agent_daily_spend("testnet") == 3.5
    finally:
        db.close()
