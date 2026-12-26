"""Dual-layer Stellar decoders: Horizon Classic/DEX/RWA ops + Soroban RPC SAC XDR contract events."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Tuple

from stellar_sdk import scval, xdr

from .config import NetworkConfig, StellarAssetConfig

STROOPS_PER_UNIT = 10_000_000.0  # Stellar uses 7 decimal places (10^7 stroops = 1 unit)

# Base64-encoded XDR ScVal symbols for SEP-41 / SAC token events
SOROBAN_TOPIC_TRANSFER = scval.to_symbol("transfer").to_xdr()
SOROBAN_TOPIC_MINT = scval.to_symbol("mint").to_xdr()
SOROBAN_TOPIC_BURN = scval.to_symbol("burn").to_xdr()
SOROBAN_TOPIC_CLAWBACK = scval.to_symbol("clawback").to_xdr()


@dataclass
class StellarEvent:
    """Normalized high-signal Stellar on-chain event from either Horizon or Soroban RPC."""

    dedup_key: str
    network: str
    network_display: str
    source_layer: str  # "horizon" or "soroban"
    event_type: str  # payment | path_payment | soroban_sac_transfer | soroban_sac_mint | soroban_sac_burn | soroban_sac_clawback | issuer_clawback | trustline_flag | lp_event
    asset_code: str
    asset_issuer: str  # "native" or G... issuer
    amount: float
    from_addr: str
    to_addr: str
    tx_hash: str
    ledger: int
    event_seq: str
    explorer_tx_url: str
    explorer_account_url: str
    explorer_contract_url: str
    usd_estimate: Optional[float] = None
    watched_hit: bool = False
    is_rwa: bool = False
    contract_id: Optional[str] = None
    extra: Dict[str, Any] = field(default_factory=dict)


def _safe_float(val: Any) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def _asset_key_from_horizon(asset_type: Optional[str], asset_code: Optional[str], asset_issuer: Optional[str]) -> str:
    if asset_type == "native" or not asset_issuer:
        return "XLM:native"
    return f"{asset_code}:{asset_issuer}"


def _build_asset_index(network: NetworkConfig) -> Tuple[Dict[str, StellarAssetConfig], Dict[str, StellarAssetConfig]]:
    by_canonical: Dict[str, StellarAssetConfig] = {}
    by_sac: Dict[str, StellarAssetConfig] = {}
    for asset in network.assets:
        by_canonical[asset.canonical_key] = asset
        by_sac[asset.sac_contract_id] = asset
    return by_canonical, by_sac


def decode_horizon_operation(
    op: Mapping[str, Any],
    network: NetworkConfig,
    *,
    ledger: int,
    thresholds: Mapping[str, float],
    usd_equiv_threshold: float,
    watchlist: Mapping[str, str],
    monitor_classic: bool = True,
    monitor_path_payments: bool = True,
    monitor_issuer_risk: bool = True,
) -> Optional[StellarEvent]:
    """Decode a single Horizon operation into a StellarEvent if it meets global/watchlist thresholds."""
    if op.get("transaction_successful") is False:
        return None

    by_canonical, _ = _build_asset_index(network)
    op_type = str(op.get("type", ""))
    op_id = str(op.get("id", "0"))
    tx_hash = str(op.get("transaction_hash", ""))
    if not tx_hash:
        return None

    # 1. Classic payment / create_account
    if monitor_classic and op_type in {"payment", "create_account"}:
        if op_type == "create_account":
            asset_key = "XLM:native"
            from_addr = str(op.get("funder") or op.get("source_account") or "")
            to_addr = str(op.get("account") or "")
            amount = _safe_float(op.get("starting_balance"))
        else:
            asset_key = _asset_key_from_horizon(
                op.get("asset_type"), op.get("asset_code"), op.get("asset_issuer")
            )
            from_addr = str(op.get("from") or op.get("source_account") or "")
            to_addr = str(op.get("to") or "")
            amount = _safe_float(op.get("amount"))

        asset = by_canonical.get(asset_key)
        if asset is None or amount <= 0:
            return None

        watched_hit = (from_addr in watchlist) or (to_addr in watchlist)
        global_th = float(thresholds.get(asset.code.upper(), asset.threshold))
        min_amt = asset.watch_threshold if watched_hit else global_th
        if amount < min_amt:
            return None

        usd_est = amount * asset.ref_usd_price
        return StellarEvent(
            dedup_key=f"{network.name}:horizon:{op_type}:{tx_hash}:{op_id}",
            network=network.name,
            network_display=network.display_name,
            source_layer="horizon",
            event_type="payment",
            asset_code=asset.code,
            asset_issuer=asset.issuer or "native",
            amount=amount,
            from_addr=from_addr,
            to_addr=to_addr,
            tx_hash=tx_hash,
            ledger=ledger,
            event_seq=op_id,
            explorer_tx_url=network.explorer_tx_url + tx_hash,
            explorer_account_url=network.explorer_account_url,
            explorer_contract_url=network.explorer_contract_url,
            usd_estimate=usd_est,
            watched_hit=watched_hit,
            is_rwa=asset.is_rwa,
            contract_id=asset.sac_contract_id,
            extra={
                "op_type": op_type,
                "asset_display": asset.display_name,
                "asset_category": asset.category,
            },
        )

    # 2. Classic DEX Path Payments (atomic cross-asset swaps across SDEX orderbook & AMMs)
    if monitor_path_payments and op_type in {"path_payment_strict_send", "path_payment_strict_receive"}:
        from_addr = str(op.get("from") or op.get("source_account") or "")
        to_addr = str(op.get("to") or "")
        src_key = _asset_key_from_horizon(
            op.get("source_asset_type"), op.get("source_asset_code"), op.get("source_asset_issuer")
        )
        dst_key = _asset_key_from_horizon(
            op.get("asset_type"), op.get("asset_code"), op.get("asset_issuer")
        )
        src_amt = _safe_float(op.get("source_amount"))
        dst_amt = _safe_float(op.get("amount"))
        src_asset = by_canonical.get(src_key)
        dst_asset = by_canonical.get(dst_key)
        if not src_asset and not dst_asset:
            return None

        usd_candidates: List[float] = []
        if src_asset and src_amt > 0:
            usd_candidates.append(src_amt * src_asset.ref_usd_price)
        if dst_asset and dst_amt > 0:
            usd_candidates.append(dst_amt * dst_asset.ref_usd_price)
        usd_est = max(usd_candidates) if usd_candidates else 0.0

        watched_hit = (from_addr in watchlist) or (to_addr in watchlist)
        min_usd = min(2_500.0, usd_equiv_threshold * 0.1) if watched_hit else usd_equiv_threshold
        if usd_est < min_usd:
            return None

        primary = dst_asset or src_asset
        assert primary is not None
        src_code = src_asset.code if src_asset else str(op.get("source_asset_code") or "XLM")
        dst_code = dst_asset.code if dst_asset else str(op.get("asset_code") or "XLM")
        return StellarEvent(
            dedup_key=f"{network.name}:horizon:path:{tx_hash}:{op_id}",
            network=network.name,
            network_display=network.display_name,
            source_layer="horizon",
            event_type="path_payment",
            asset_code=f"{src_code}->{dst_code}",
            asset_issuer=primary.issuer or "native",
            amount=dst_amt if dst_asset else src_amt,
            from_addr=from_addr,
            to_addr=to_addr,
            tx_hash=tx_hash,
            ledger=ledger,
            event_seq=op_id,
            explorer_tx_url=network.explorer_tx_url + tx_hash,
            explorer_account_url=network.explorer_account_url,
            explorer_contract_url=network.explorer_contract_url,
            usd_estimate=usd_est,
            watched_hit=watched_hit,
            is_rwa=bool((src_asset and src_asset.is_rwa) or (dst_asset and dst_asset.is_rwa)),
            extra={
                "op_type": op_type,
                "sold_symbol": src_code,
                "sold_amount": src_amt,
                "bought_symbol": dst_code,
                "bought_amount": dst_amt,
            },
        )

    # 3. Stellar Regulated-Asset / RWA Issuer Risk Operations (Clawback & Trustline Freeze)
    if monitor_issuer_risk and op_type == "clawback":
        asset_key = _asset_key_from_horizon(
            op.get("asset_type"), op.get("asset_code"), op.get("asset_issuer")
        )
        asset = by_canonical.get(asset_key)
        if asset is None:
            return None
        from_addr = str(op.get("from") or "")
        issuer_addr = str(op.get("asset_issuer") or op.get("source_account") or "")
        amount = _safe_float(op.get("amount"))
        if amount <= 0:
            return None
        usd_est = amount * asset.ref_usd_price
        watched_hit = (from_addr in watchlist) or (issuer_addr in watchlist)
        # Clawbacks on regulated assets (USDC/EURC/PYUSD/BENJI) are high-signal even at lower size
        min_amt = asset.watch_threshold if watched_hit else min(asset.threshold * 0.1, 10_000.0)
        if amount < min_amt:
            return None
        return StellarEvent(
            dedup_key=f"{network.name}:horizon:clawback:{tx_hash}:{op_id}",
            network=network.name,
            network_display=network.display_name,
            source_layer="horizon",
            event_type="issuer_clawback",
            asset_code=asset.code,
            asset_issuer=asset.issuer or "native",
            amount=amount,
            from_addr=from_addr,
            to_addr=issuer_addr,
            tx_hash=tx_hash,
            ledger=ledger,
            event_seq=op_id,
            explorer_tx_url=network.explorer_tx_url + tx_hash,
            explorer_account_url=network.explorer_account_url,
            explorer_contract_url=network.explorer_contract_url,
            usd_estimate=usd_est,
            watched_hit=watched_hit,
            is_rwa=asset.is_rwa,
            extra={"op_type": "clawback", "asset_display": asset.display_name},
        )

    # 4. Native Stellar AMM Liquidity Pool Deposit / Withdraw
    if monitor_path_payments and op_type in {"liquidity_pool_deposit", "liquidity_pool_withdraw"}:
        reserves = op.get("reserves_deposited") or op.get("reserves_received") or []
        source_acct = str(op.get("source_account") or "")
        pool_id = str(op.get("liquidity_pool_id") or "")
        total_usd = 0.0
        leg_parts: List[str] = []
        primary_asset: Optional[StellarAssetConfig] = None
        for r in reserves:
            raw_asset = str(r.get("asset") or "native")
            amt = _safe_float(r.get("amount"))
            key = "XLM:native" if raw_asset == "native" else raw_asset
            matched = by_canonical.get(key)
            if matched:
                total_usd += amt * matched.ref_usd_price
                leg_parts.append(f"{amt:,.2f} {matched.code}")
                if primary_asset is None:
                    primary_asset = matched
        if primary_asset is None or total_usd <= 0:
            return None
        watched_hit = source_acct in watchlist
        min_usd = min(5_000.0, usd_equiv_threshold * 0.1) if watched_hit else usd_equiv_threshold
        if total_usd < min_usd:
            return None
        return StellarEvent(
            dedup_key=f"{network.name}:horizon:{op_type}:{tx_hash}:{op_id}",
            network=network.name,
            network_display=network.display_name,
            source_layer="horizon",
            event_type="lp_event",
            asset_code=primary_asset.code,
            asset_issuer=primary_asset.issuer or "native",
            amount=total_usd,
            from_addr=source_acct,
            to_addr=pool_id,
            tx_hash=tx_hash,
            ledger=ledger,
            event_seq=op_id,
            explorer_tx_url=network.explorer_tx_url + tx_hash,
            explorer_account_url=network.explorer_account_url,
            explorer_contract_url=network.explorer_contract_url,
            usd_estimate=total_usd,
            watched_hit=watched_hit,
            extra={"op_type": op_type, "pool_id": pool_id, "legs": " + ".join(leg_parts)},
        )

    return None


def _extract_soroban_amount_stroops(value_xdr: str) -> Optional[int]:
    """Decode Soroban SAC event value supporting both SCV_I128 and CAP-67 muxed SCV_MAP({amount: i128})."""
    try:
        val = xdr.SCVal.from_xdr(value_xdr)
    except Exception:
        return None
    if val.type == xdr.SCValType.SCV_I128:
        return int(scval.from_int128(val))
    if val.type == xdr.SCValType.SCV_MAP:
        mapping = scval.from_map(val)
        for k, v in mapping.items():
            if k.type == xdr.SCValType.SCV_SYMBOL and scval.from_symbol(k) == "amount":
                if v.type == xdr.SCValType.SCV_I128:
                    return int(scval.from_int128(v))
    return None


def _decode_sc_address(sc_val: xdr.SCVal) -> Optional[str]:
    if sc_val.type == xdr.SCValType.SCV_ADDRESS:
        return scval.from_address(sc_val).address
    return None


def decode_soroban_sac_event(
    raw_event: Any,
    network: NetworkConfig,
    *,
    thresholds: Mapping[str, float],
    watchlist: Mapping[str, str],
) -> Optional[StellarEvent]:
    """Decode a Soroban RPC getEvents record emitted by a tracked Stellar Asset Contract (SAC).

    Supports CAP-46 / Protocol 22-23 SAC topic layouts:
    - transfer: ["transfer", from_addr, to_addr, asset_str?] -> i128 | {amount: i128, to_muxed_id?: u64}
    - mint:     ["mint", admin_or_to_addr, to_addr_or_asset, asset_str?] -> i128 | map
    - burn:     ["burn", from_addr, asset_str?] -> i128
    - clawback: ["clawback", admin_or_from, from_or_asset, asset_str?] -> i128
    """
    _, by_sac = _build_asset_index(network)
    contract_id = getattr(raw_event, "contract_id", None) or (
        raw_event.get("contract_id") if isinstance(raw_event, Mapping) else None
    )
    if not contract_id or contract_id not in by_sac:
        return None
    asset = by_sac[contract_id]

    raw_topics = (
        getattr(raw_event, "topic", None)
        if not isinstance(raw_event, Mapping)
        else raw_event.get("topic")
    ) or []
    raw_value = (
        getattr(raw_event, "value", None)
        if not isinstance(raw_event, Mapping)
        else raw_event.get("value")
    )
    if not raw_topics or not raw_value:
        return None

    try:
        topics = [xdr.SCVal.from_xdr(t) for t in raw_topics]
    except Exception:
        return None

    if topics[0].type != xdr.SCValType.SCV_SYMBOL:
        return None
    action = scval.from_symbol(topics[0]).lower()
    if action not in {"transfer", "mint", "burn", "clawback"}:
        return None

    stroops = _extract_soroban_amount_stroops(raw_value)
    if stroops is None or stroops <= 0:
        return None
    amount = stroops / STROOPS_PER_UNIT

    # Extract addresses from remaining topic slots
    addrs = [a for a in (_decode_sc_address(t) for t in topics[1:]) if a]
    if action == "transfer":
        if len(addrs) < 2:
            return None
        from_addr, to_addr = addrs[0], addrs[1]
        event_type = "soroban_sac_transfer"
    elif action == "mint":
        from_addr = asset.issuer or "MINT_TREASURY"
        to_addr = addrs[-1] if addrs else "UNKNOWN"
        event_type = "soroban_sac_mint"
    elif action == "burn":
        from_addr = addrs[0] if addrs else "UNKNOWN"
        to_addr = "BURN_ZERO"
        event_type = "soroban_sac_burn"
    else:  # clawback
        from_addr = addrs[-1] if addrs else "UNKNOWN"
        to_addr = asset.issuer or "ISSUER"
        event_type = "soroban_sac_clawback"

    watched_hit = (from_addr in watchlist) or (to_addr in watchlist) or (contract_id in watchlist)
    global_th = float(thresholds.get(asset.code.upper(), asset.threshold))
    if action == "clawback":
        min_amt = asset.watch_threshold if watched_hit else min(global_th * 0.1, 10_000.0)
    else:
        min_amt = asset.watch_threshold if watched_hit else global_th

    if amount < min_amt:
        return None

    event_id = str(
        getattr(raw_event, "id", None)
        if not isinstance(raw_event, Mapping)
        else raw_event.get("id", "0")
    )
    tx_hash = str(
        getattr(raw_event, "transaction_hash", None)
        if not isinstance(raw_event, Mapping)
        else raw_event.get("transaction_hash", "")
    )
    ledger = int(
        getattr(raw_event, "ledger", 0)
        if not isinstance(raw_event, Mapping)
        else raw_event.get("ledger", 0)
    )
    usd_est = amount * asset.ref_usd_price

    return StellarEvent(
        dedup_key=f"{network.name}:soroban:{action}:{tx_hash}:{event_id}",
        network=network.name,
        network_display=network.display_name,
        source_layer="soroban",
        event_type=event_type,
        asset_code=asset.code,
        asset_issuer=asset.issuer or "native",
        amount=amount,
        from_addr=from_addr,
        to_addr=to_addr,
        tx_hash=tx_hash,
        ledger=ledger,
        event_seq=event_id,
        explorer_tx_url=network.explorer_tx_url + tx_hash,
        explorer_account_url=network.explorer_account_url,
        explorer_contract_url=network.explorer_contract_url,
        usd_estimate=usd_est,
        watched_hit=watched_hit,
        is_rwa=asset.is_rwa,
        contract_id=contract_id,
        extra={
            "soroban_action": action,
            "contract_id": contract_id,
            "asset_display": asset.display_name,
            "asset_category": asset.category,
        },
    )
