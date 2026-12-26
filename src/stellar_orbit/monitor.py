"""Dual-layer async Stellar Sentinel: Horizon Ledger Indexer + Soroban RPC SAC Event Indexer."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Awaitable, Callable, Dict, List, Optional, Sequence

from stellar_sdk.soroban_rpc import EventFilter, EventFilterType

from .config import AppConfig
from .decoders import (
    SOROBAN_TOPIC_BURN,
    SOROBAN_TOPIC_CLAWBACK,
    SOROBAN_TOPIC_MINT,
    SOROBAN_TOPIC_TRANSFER,
    StellarEvent,
    decode_horizon_operation,
    decode_soroban_sac_event,
)
from .rpc_pool import HorizonPool, SorobanPool
from .storage import Storage

logger = logging.getLogger(__name__)

EventCallback = Callable[[StellarEvent], Awaitable[None]]


def consolidate_stellar_events(events: Sequence[StellarEvent]) -> List[StellarEvent]:
    """Deduplicate/collapse overlapping alerts within the same transaction.

    Preserves watchlist hits and clawbacks. When the same transaction triggers both a
    Soroban SAC event and a Horizon op, prefers the richer Soroban SAC event or larger USD flow.
    """
    preserved: List[StellarEvent] = []
    best_by_tx_asset: Dict[tuple[str, str], StellarEvent] = {}

    for ev in events:
        if ev.watched_hit or ev.event_type in {"issuer_clawback", "soroban_sac_clawback"}:
            preserved.append(ev)
            continue

        key = (ev.tx_hash, ev.asset_code)
        existing = best_by_tx_asset.get(key)
        if existing is None:
            best_by_tx_asset[key] = ev
            continue

        ev_rank = (
            1 if ev.source_layer == "soroban" else 0,
            float(ev.usd_estimate or 0.0),
            ev.amount,
        )
        ex_rank = (
            1 if existing.source_layer == "soroban" else 0,
            float(existing.usd_estimate or 0.0),
            existing.amount,
        )
        if ev_rank > ex_rank:
            best_by_tx_asset[key] = ev

    result = preserved + list(best_by_tx_asset.values())
    result.sort(key=lambda e: (e.ledger, e.tx_hash, e.event_seq))
    return result


@dataclass
class MonitorStats:
    network: str
    display_name: str
    horizon_cursor_ledger: int = 0
    soroban_cursor_ledger: int = 0
    latest_ledger: int = 0
    ledgers_scanned: int = 0
    soroban_events_inspected: int = 0
    events_emitted: int = 0
    last_poll_utc: str = "-"
    last_error: str = ""


class StellarSentinel:
    """Monitors Stellar Horizon ledgers and Soroban RPC SAC events concurrently with SQLite recovery."""

    def __init__(
        self,
        config: AppConfig,
        storage: Storage,
        on_event: EventCallback,
        *,
        horizon_pool: Optional[HorizonPool] = None,
        soroban_pool: Optional[SorobanPool] = None,
    ) -> None:
        self.config = config
        self.network = config.network
        self.storage = storage
        self.on_event = on_event
        self.horizon = horizon_pool or HorizonPool(self.network.name, self.network.horizon_urls)
        self.soroban = soroban_pool or SorobanPool(self.network.name, self.network.soroban_urls)
        self.stats = MonitorStats(network=self.network.name, display_name=self.network.display_name)
        self._stop_event = asyncio.Event()

    def stop(self) -> None:
        self._stop_event.set()

    async def close(self) -> None:
        self.stop()
        await self.horizon.close()
        await self.soroban.close()

    def _current_thresholds(self) -> Dict[str, float]:
        out: Dict[str, float] = {}
        for asset in self.network.assets:
            out[asset.code.upper()] = self.storage.get_threshold(asset.code, asset.threshold)
        return out

    async def initialize_cursors(self) -> int:
        """Load persisted Horizon & Soroban cursors or initialize near current ledger head."""
        latest_horizon = await self.horizon.get_latest_ledger()
        self.stats.latest_ledger = latest_horizon

        h_key = f"{self.network.name}:horizon"
        h_state = self.storage.get_cursor(h_key)
        if h_state is None:
            start_h = max(1, latest_horizon - self.config.start_lookback_ledgers)
            self.storage.set_cursor(h_key, start_h)
            self.stats.horizon_cursor_ledger = start_h
        else:
            cursor_h = h_state.last_ledger
            if latest_horizon - cursor_h > self.config.max_catchup_ledgers:
                cursor_h = latest_horizon - self.config.max_catchup_ledgers
                self.storage.set_cursor(h_key, cursor_h)
                logger.warning(
                    "[%s] Horizon downtime gap exceeded max_catchup=%d; fast-forwarding to ledger %d",
                    self.network.name,
                    self.config.max_catchup_ledgers,
                    cursor_h,
                )
            self.stats.horizon_cursor_ledger = cursor_h

        if self.config.monitor_soroban_sac:
            s_key = f"{self.network.name}:soroban"
            try:
                health = await self.soroban.get_health()
                s_head = int(health.latest_ledger)
                s_oldest = int(health.oldest_ledger)
                s_state = self.storage.get_cursor(s_key)
                if s_state is None:
                    start_s = max(s_oldest, s_head - self.config.start_lookback_ledgers)
                    self.storage.set_cursor(s_key, start_s)
                    self.stats.soroban_cursor_ledger = start_s
                else:
                    cursor_s = max(s_oldest, s_state.last_ledger)
                    if s_head - cursor_s > self.config.max_catchup_ledgers:
                        cursor_s = s_head - self.config.max_catchup_ledgers
                    self.storage.set_cursor(s_key, cursor_s)
                    self.stats.soroban_cursor_ledger = cursor_s
            except Exception as exc:
                logger.warning("[%s] Soroban health init failed (will retry on poll): %s", self.network.name, exc)

        logger.info(
            "[%s] Cursors ready | Horizon=#%d (head=#%d) | Soroban=#%d",
            self.network.name,
            self.stats.horizon_cursor_ledger,
            latest_horizon,
            self.stats.soroban_cursor_ledger,
        )
        return latest_horizon

    async def scan_horizon_ledgers(self, from_ledger: int, to_ledger: int) -> List[StellarEvent]:
        """Scan Horizon operations across [from_ledger, to_ledger] inclusive."""
        watchlist = self.storage.get_watchlist()
        thresholds = self._current_thresholds()
        usd_th = self.storage.get_threshold("USD_EQUIV", self.config.threshold_usd_equiv)
        events: List[StellarEvent] = []

        sem = asyncio.Semaphore(4)

        async def _fetch_ledger(seq: int) -> tuple[int, List[Dict]]:
            async with sem:
                ops = await self.horizon.get_ledger_operations(seq)
                return seq, ops

        results = await asyncio.gather(*[_fetch_ledger(seq) for seq in range(from_ledger, to_ledger + 1)])
        for seq, ops in results:
            for op in ops:
                ev = decode_horizon_operation(
                    op,
                    self.network,
                    ledger=seq,
                    thresholds=thresholds,
                    usd_equiv_threshold=usd_th,
                    watchlist=watchlist,
                    monitor_classic=self.config.monitor_classic_payments,
                    monitor_path_payments=self.config.monitor_dex_path_payments,
                    monitor_issuer_risk=self.config.monitor_issuer_risk_ops,
                )
                if ev:
                    events.append(ev)

        self.storage.set_cursor(f"{self.network.name}:horizon", to_ledger)
        self.stats.horizon_cursor_ledger = to_ledger
        self.stats.ledgers_scanned += (to_ledger - from_ledger + 1)
        return events

    async def scan_soroban_ledgers(self, start_ledger: int, end_ledger: int) -> List[StellarEvent]:
        """Query Soroban RPC getEvents for tracked SAC contracts across [start_ledger, end_ledger]."""
        if not self.config.monitor_soroban_sac or start_ledger > end_ledger:
            return []

        sac_ids = [a.sac_contract_id for a in self.network.assets if a.sac_contract_id]
        if not sac_ids:
            return []

        watchlist = self.storage.get_watchlist()
        thresholds = self._current_thresholds()
        # Soroban RPC caps each EventFilter to at most 5 contract IDs; chunk cleanly
        topics_spec = [
            [SOROBAN_TOPIC_TRANSFER, "**"],
            [SOROBAN_TOPIC_MINT, "**"],
            [SOROBAN_TOPIC_BURN, "**"],
            [SOROBAN_TOPIC_CLAWBACK, "**"],
        ]
        filters = [
            EventFilter(
                event_type=EventFilterType.CONTRACT,
                contract_ids=sac_ids[i : i + 5],
                topics=topics_spec,
            )
            for i in range(0, len(sac_ids), 5)
        ]

        events: List[StellarEvent] = []
        resp = await self.soroban.get_events(
            start_ledger=start_ledger,
            end_ledger=end_ledger + 1,  # Soroban RPC end_ledger is exclusive in Protocol 22+
            filters=filters,
            limit=200,
        )
        raw_events = resp.events or []
        self.stats.soroban_events_inspected += len(raw_events)
        for raw_ev in raw_events:
            ev = decode_soroban_sac_event(
                raw_ev,
                self.network,
                thresholds=thresholds,
                watchlist=watchlist,
            )
            if ev:
                events.append(ev)

        self.storage.set_cursor(f"{self.network.name}:soroban", end_ledger)
        self.stats.soroban_cursor_ledger = end_ledger
        return events

    async def poll_once(self) -> int:
        """Advance both Horizon and Soroban indexers up to current ledger head."""
        head = await self.horizon.get_latest_ledger()
        self.stats.latest_ledger = head
        self.stats.last_poll_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")

        h_state = self.storage.get_cursor(f"{self.network.name}:horizon")
        h_cursor = h_state.last_ledger if h_state else max(1, head - self.config.start_lookback_ledgers)

        collected: List[StellarEvent] = []
        scanned_ledgers = 0

        if head > h_cursor:
            # Cap single poll batch to avoid overwhelming public Horizon
            to_ledger = min(head, h_cursor + 12)
            collected.extend(await self.scan_horizon_ledgers(h_cursor + 1, to_ledger))
            scanned_ledgers = to_ledger - h_cursor

        if self.config.monitor_soroban_sac:
            try:
                health = await self.soroban.get_health()
                s_head = int(health.latest_ledger)
                s_oldest = int(health.oldest_ledger)
                s_state = self.storage.get_cursor(f"{self.network.name}:soroban")
                s_cursor = s_state.last_ledger if s_state else max(s_oldest, s_head - self.config.start_lookback_ledgers)
                s_start = max(s_oldest, s_cursor + 1)
                if s_head >= s_start:
                    s_end = min(s_head, s_start + 15)
                    collected.extend(await self.scan_soroban_ledgers(s_start, s_end))
            except Exception as exc:
                logger.warning("[%s] Soroban poll error (Horizon still active): %s", self.network.name, exc)

        consolidated = consolidate_stellar_events(collected)
        for ev in consolidated:
            if self.storage.is_paused():
                continue
            if self.storage.has_alert(ev.dedup_key):
                continue
            try:
                await self.on_event(ev)
                self.stats.events_emitted += 1
            except Exception as exc:
                logger.exception("[%s] Event handler failed for %s: %s", self.network.name, ev.dedup_key, exc)

        self.stats.last_error = ""
        return scanned_ledgers

    async def run(self) -> None:
        """Continuous dual-layer polling loop until gracefully stopped."""
        if self.stats.latest_ledger == 0:
            await self.initialize_cursors()
        logger.info(
            "[%s] Stellar Sentinel started | poll=%ds | Horizon=%s | Soroban=%s",
            self.network.name,
            self.config.poll_interval_seconds,
            self.horizon.active_endpoint_masked,
            self.soroban.active_endpoint_masked,
        )
        while not self._stop_event.is_set():
            try:
                scanned = await self.poll_once()
                if scanned > 0:
                    logger.info(
                        "[%s] Indexed %d ledger(s) -> Horizon=#%d Soroban=#%d (alerts=%d)",
                        self.network.name,
                        scanned,
                        self.stats.horizon_cursor_ledger,
                        self.stats.soroban_cursor_ledger,
                        self.stats.events_emitted,
                    )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.stats.last_error = str(exc)[:200]
                logger.error("[%s] Sentinel poll error: %s", self.network.name, exc)

            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.config.poll_interval_seconds)
            except asyncio.TimeoutError:
                pass
