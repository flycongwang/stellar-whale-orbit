"""Unit tests for Horizon Classic/DEX/RWA decoders and Soroban RPC SAC XDR decoders."""

from __future__ import annotations

from types import SimpleNamespace

from stellar_sdk import Keypair, scval

from stellar_orbit.config import (
    MAINNET_BENJI_ISSUER,
    MAINNET_USDC_ISSUER,
    build_network_config,
)
from stellar_orbit.decoders import (
    SOROBAN_TOPIC_BURN,
    SOROBAN_TOPIC_MINT,
    SOROBAN_TOPIC_TRANSFER,
    decode_horizon_operation,
    decode_soroban_sac_event,
)


def _mainnet():
    return build_network_config(
        "mainnet",
        th_xlm=250_000.0,
        th_usdc=100_000.0,
        th_eurc=100_000.0,
        th_pyusd=100_000.0,
        th_benji=100_000.0,
        th_yxlm=250_000.0,
        th_aqua=5_000_000.0,
    )


def test_decode_verified_usdc_payment_and_reject_spoofed_issuer():
    net = _mainnet()
    src = Keypair.random().public_key
    dst = Keypair.random().public_key
    tx_hash = "a" * 64

    # Verified Circle USDC passes
    op_real = {
        "id": "101",
        "type": "payment",
        "transaction_successful": True,
        "transaction_hash": tx_hash,
        "asset_type": "credit_alphanum4",
        "asset_code": "USDC",
        "asset_issuer": MAINNET_USDC_ISSUER,
        "from": src,
        "to": dst,
        "amount": "250000.5000000",
    }
    ev = decode_horizon_operation(
        op_real,
        net,
        ledger=66_000_001,
        thresholds={"USDC": 100_000.0},
        usd_equiv_threshold=100_000.0,
        watchlist={},
    )
    assert ev is not None
    assert ev.asset_code == "USDC"
    assert ev.amount == 250000.5
    assert ev.usd_estimate == 250000.5
    assert ev.source_layer == "horizon"

    # Spoofed USDC from attacker issuer MUST be rejected
    op_spoof = dict(op_real, asset_issuer=Keypair.random().public_key, amount="999999999.0")
    ev_spoof = decode_horizon_operation(
        op_spoof,
        net,
        ledger=66_000_001,
        thresholds={"USDC": 100_000.0},
        usd_equiv_threshold=100_000.0,
        watchlist={},
    )
    assert ev_spoof is None


def test_decode_benji_rwa_and_watchlist_sensitivity():
    net = _mainnet()
    watched = Keypair.random().public_key
    other = Keypair.random().public_key

    op = {
        "id": "202",
        "type": "payment",
        "transaction_successful": True,
        "transaction_hash": "b" * 64,
        "asset_type": "credit_alphanum12",
        "asset_code": "BENJI",
        "asset_issuer": MAINNET_BENJI_ISSUER,
        "from": watched,
        "to": other,
        "amount": "2000.0000000",  # Below global 100k, above watch_threshold 500
    }
    ev_no_wl = decode_horizon_operation(
        op, net, ledger=66_000_002, thresholds={"BENJI": 100_000.0}, usd_equiv_threshold=100_000.0, watchlist={}
    )
    assert ev_no_wl is None

    ev_wl = decode_horizon_operation(
        op,
        net,
        ledger=66_000_002,
        thresholds={"BENJI": 100_000.0},
        usd_equiv_threshold=100_000.0,
        watchlist={watched: "Franklin Treasury Desk"},
    )
    assert ev_wl is not None
    assert ev_wl.is_rwa is True
    assert ev_wl.watched_hit is True
    assert ev_wl.amount == 2000.0


def test_decode_path_payment_and_issuer_clawback():
    net = _mainnet()
    trader = Keypair.random().public_key

    path_op = {
        "id": "303",
        "type": "path_payment_strict_send",
        "transaction_successful": True,
        "transaction_hash": "c" * 64,
        "from": trader,
        "to": trader,
        "source_asset_type": "credit_alphanum4",
        "source_asset_code": "USDC",
        "source_asset_issuer": MAINNET_USDC_ISSUER,
        "source_amount": "150000.0000000",
        "asset_type": "native",
        "amount": "600000.0000000",
    }
    ev_path = decode_horizon_operation(
        path_op, net, ledger=66_000_003, thresholds={}, usd_equiv_threshold=100_000.0, watchlist={}
    )
    assert ev_path is not None
    assert ev_path.event_type == "path_payment"
    assert ev_path.asset_code == "USDC->XLM"
    assert ev_path.usd_estimate == 150_000.0

    clawback_op = {
        "id": "304",
        "type": "clawback",
        "transaction_successful": True,
        "transaction_hash": "d" * 64,
        "asset_type": "credit_alphanum4",
        "asset_code": "USDC",
        "asset_issuer": MAINNET_USDC_ISSUER,
        "from": trader,
        "amount": "25000.0000000",
    }
    ev_cb = decode_horizon_operation(
        clawback_op, net, ledger=66_000_004, thresholds={"USDC": 100_000.0}, usd_equiv_threshold=100_000.0, watchlist={}
    )
    assert ev_cb is not None
    assert ev_cb.event_type == "issuer_clawback"
    assert ev_cb.amount == 25_000.0


def test_decode_soroban_sac_i128_and_cap67_map_and_mint_burn():
    net = _mainnet()
    usdc_sac = next(a.sac_contract_id for a in net.assets if a.code == "USDC")
    from_acct = Keypair.random().public_key
    to_acct = Keypair.random().public_key

    # 1. Standard SCV_I128 SAC transfer (4 topics CAP-46 layout)
    raw_transfer = SimpleNamespace(
        id="0284305557727227904-0000000001",
        ledger=66_195_100,
        contract_id=usdc_sac,
        transaction_hash="e" * 64,
        topic=[
            SOROBAN_TOPIC_TRANSFER,
            scval.to_address(from_acct).to_xdr(),
            scval.to_address(to_acct).to_xdr(),
            scval.to_string(f"USDC:{MAINNET_USDC_ISSUER}").to_xdr(),
        ],
        value=scval.to_int128(500_000 * 10_000_000).to_xdr(),
    )
    ev = decode_soroban_sac_event(raw_transfer, net, thresholds={"USDC": 100_000.0}, watchlist={})
    assert ev is not None
    assert ev.source_layer == "soroban"
    assert ev.event_type == "soroban_sac_transfer"
    assert ev.amount == 500_000.0
    assert ev.from_addr == from_acct
    assert ev.to_addr == to_acct

    # 2. CAP-67 muxed SCV_MAP({amount: i128, to_muxed_id: u64}) transfer
    cap67_val = scval.to_struct(
        {
            "amount": scval.to_int128(250_000 * 10_000_000),
            "to_muxed_id": scval.to_uint64(123456789),
        }
    )
    raw_muxed = SimpleNamespace(
        id="0284305557727227904-0000000002",
        ledger=66_195_101,
        contract_id=usdc_sac,
        transaction_hash="f" * 64,
        topic=[
            SOROBAN_TOPIC_TRANSFER,
            scval.to_address(from_acct).to_xdr(),
            scval.to_address(to_acct).to_xdr(),
        ],
        value=cap67_val.to_xdr(),
    )
    ev_mux = decode_soroban_sac_event(raw_muxed, net, thresholds={"USDC": 100_000.0}, watchlist={})
    assert ev_mux is not None
    assert ev_mux.amount == 250_000.0

    # 3. Soroban SAC mint & burn
    raw_mint = SimpleNamespace(
        id="0284305557727227904-0000000003",
        ledger=66_195_102,
        contract_id=usdc_sac,
        transaction_hash="1" * 64,
        topic=[SOROBAN_TOPIC_MINT, scval.to_address(to_acct).to_xdr()],
        value=scval.to_int128(1_000_000 * 10_000_000).to_xdr(),
    )
    ev_mint = decode_soroban_sac_event(raw_mint, net, thresholds={"USDC": 100_000.0}, watchlist={})
    assert ev_mint is not None
    assert ev_mint.event_type == "soroban_sac_mint"
    assert ev_mint.to_addr == to_acct

    raw_burn = SimpleNamespace(
        id="0284305557727227904-0000000004",
        ledger=66_195_103,
        contract_id=usdc_sac,
        transaction_hash="2" * 64,
        topic=[SOROBAN_TOPIC_BURN, scval.to_address(from_acct).to_xdr()],
        value=scval.to_int128(300_000 * 10_000_000).to_xdr(),
    )
    ev_burn = decode_soroban_sac_event(raw_burn, net, thresholds={"USDC": 100_000.0}, watchlist={})
    assert ev_burn is not None
    assert ev_burn.event_type == "soroban_sac_burn"
    assert ev_burn.from_addr == from_acct
