"""SQLite WAL persistence for Stellar ledger cursors, alerts, watchlist, attestations, and x402 receipts."""

from __future__ import annotations

import json
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _utc_today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


@dataclass(frozen=True)
class LedgerCursor:
    stream_key: str
    last_ledger: int
    last_token: Optional[str]
    updated_at: str


@dataclass(frozen=True)
class AlertRecord:
    id: int
    dedup_key: str
    network: str
    source_layer: str  # horizon | soroban
    event_type: str
    asset_code: str
    asset_issuer: str
    amount: float
    usd_estimate: Optional[float]
    from_addr: str
    to_addr: str
    tx_hash: str
    ledger: int
    severity: str
    summary: str
    insight: str
    attestation_tx: Optional[str]
    created_at: str


@dataclass(frozen=True)
class AttestationRecord:
    id: int
    alert_dedup_key: str
    network: str
    digest_sha256: str
    data_key: str
    tx_hash: str
    ledger: int
    agent_account: str
    created_at: str


class Storage:
    """Thread-safe SQLite WAL store for crash recovery, dedup idempotency, and x402 anti-replay."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=30.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.executescript(
                """
                CREATE TABLE IF NOT EXISTS ledger_cursors (
                    stream_key TEXT PRIMARY KEY,
                    last_ledger INTEGER NOT NULL,
                    last_token TEXT,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watchlist (
                    address TEXT PRIMARY KEY,
                    label TEXT NOT NULL,
                    added_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedup_key TEXT UNIQUE NOT NULL,
                    network TEXT NOT NULL,
                    source_layer TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    asset_code TEXT NOT NULL,
                    asset_issuer TEXT NOT NULL,
                    amount REAL NOT NULL,
                    usd_estimate REAL,
                    from_addr TEXT NOT NULL,
                    to_addr TEXT NOT NULL,
                    tx_hash TEXT NOT NULL,
                    ledger INTEGER NOT NULL,
                    severity TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    insight TEXT NOT NULL,
                    attestation_tx TEXT,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS attestations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    alert_dedup_key TEXT NOT NULL,
                    network TEXT NOT NULL,
                    digest_sha256 TEXT NOT NULL,
                    data_key TEXT NOT NULL,
                    tx_hash TEXT UNIQUE NOT NULL,
                    ledger INTEGER NOT NULL,
                    agent_account TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS x402_payments (
                    tx_hash TEXT PRIMARY KEY,
                    network TEXT NOT NULL,
                    payer TEXT NOT NULL,
                    pay_to TEXT NOT NULL,
                    amount_xlm REAL NOT NULL,
                    memo TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    verified_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS entity_cache (
                    address TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS agent_spend_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    spend_date TEXT NOT NULL,
                    network TEXT NOT NULL,
                    tx_hash TEXT NOT NULL,
                    destination TEXT NOT NULL,
                    amount_xlm REAL NOT NULL,
                    purpose TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_alerts_created_at ON alerts(created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_alerts_network_ledger ON alerts(network, ledger);
                CREATE INDEX IF NOT EXISTS idx_spend_date ON agent_spend_log(spend_date, network);
                """
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # --- Ledger Cursors ---

    def get_cursor(self, stream_key: str) -> Optional[LedgerCursor]:
        with self._lock:
            row = self._conn.execute(
                "SELECT stream_key, last_ledger, last_token, updated_at FROM ledger_cursors WHERE stream_key = ?",
                (stream_key,),
            ).fetchone()
            if not row:
                return None
            return LedgerCursor(
                stream_key=row["stream_key"],
                last_ledger=int(row["last_ledger"]),
                last_token=row["last_token"],
                updated_at=row["updated_at"],
            )

    def set_cursor(self, stream_key: str, last_ledger: int, last_token: Optional[str] = None) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO ledger_cursors (stream_key, last_ledger, last_token, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(stream_key) DO UPDATE SET
                    last_ledger = excluded.last_ledger,
                    last_token = excluded.last_token,
                    updated_at = excluded.updated_at
                """,
                (stream_key, int(last_ledger), last_token, _utc_now_iso()),
            )
            self._conn.commit()

    # --- Watchlist ---

    def add_watch_address(self, address: str, label: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO watchlist (address, label, added_at)
                VALUES (?, ?, ?)
                ON CONFLICT(address) DO UPDATE SET
                    label = excluded.label
                """,
                (address.strip(), label.strip(), _utc_now_iso()),
            )
            self._conn.commit()

    def remove_watch_address(self, address: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM watchlist WHERE address = ?",
                (address.strip(),),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def get_watchlist(self) -> Dict[str, str]:
        """Return mapping of Stellar G.../C... address -> custom label."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT address, label FROM watchlist ORDER BY added_at ASC"
            ).fetchall()
            return {r["address"]: r["label"] for r in rows}

    # --- Dynamic Settings ---

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self._lock:
            row = self._conn.execute(
                "SELECT value FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    updated_at = excluded.updated_at
                """,
                (key, str(value), _utc_now_iso()),
            )
            self._conn.commit()

    def is_paused(self) -> bool:
        return self.get_setting("paused", "false") == "true"

    def set_paused(self, paused: bool) -> None:
        self.set_setting("paused", "true" if paused else "false")

    def get_threshold(self, symbol: str, default: float) -> float:
        raw = self.get_setting(f"threshold:{symbol.upper()}")
        if raw is None:
            return default
        try:
            return float(raw)
        except ValueError:
            return default

    def set_threshold(self, symbol: str, value: float) -> None:
        self.set_setting(f"threshold:{symbol.upper()}", f"{value:.8f}".rstrip("0").rstrip("."))

    def get_tg_offset(self) -> int:
        raw = self.get_setting("tg_update_offset", "0")
        try:
            return int(raw or "0")
        except ValueError:
            return 0

    def set_tg_offset(self, offset: int) -> None:
        self.set_setting("tg_update_offset", str(int(offset)))

    # --- Alerts ---

    def has_alert(self, dedup_key: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM alerts WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()
            return row is not None

    def record_alert_if_new(
        self,
        *,
        dedup_key: str,
        network: str,
        source_layer: str,
        event_type: str,
        asset_code: str,
        asset_issuer: str,
        amount: float,
        usd_estimate: Optional[float],
        from_addr: str,
        to_addr: str,
        tx_hash: str,
        ledger: int,
        severity: str,
        summary: str,
        insight: str,
        attestation_tx: Optional[str] = None,
    ) -> bool:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO alerts (
                    dedup_key, network, source_layer, event_type, asset_code, asset_issuer,
                    amount, usd_estimate, from_addr, to_addr, tx_hash, ledger,
                    severity, summary, insight, attestation_tx, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dedup_key,
                    network,
                    source_layer,
                    event_type,
                    asset_code,
                    asset_issuer,
                    float(amount),
                    float(usd_estimate) if usd_estimate is not None else None,
                    from_addr,
                    to_addr,
                    tx_hash,
                    int(ledger),
                    severity,
                    summary,
                    insight,
                    attestation_tx,
                    _utc_now_iso(),
                ),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def attach_attestation(self, dedup_key: str, attestation_tx: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE alerts SET attestation_tx = ? WHERE dedup_key = ?",
                (attestation_tx, dedup_key),
            )
            self._conn.commit()

    def get_recent_alerts(self, limit: int = 20, network: Optional[str] = None) -> List[AlertRecord]:
        with self._lock:
            lim = max(1, min(limit, 100))
            if network:
                rows = self._conn.execute(
                    """
                    SELECT * FROM alerts WHERE network = ? ORDER BY id DESC LIMIT ?
                    """,
                    (network, lim),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM alerts ORDER BY id DESC LIMIT ?",
                    (lim,),
                ).fetchall()
            return [
                AlertRecord(
                    id=r["id"],
                    dedup_key=r["dedup_key"],
                    network=r["network"],
                    source_layer=r["source_layer"],
                    event_type=r["event_type"],
                    asset_code=r["asset_code"],
                    asset_issuer=r["asset_issuer"],
                    amount=r["amount"],
                    usd_estimate=r["usd_estimate"],
                    from_addr=r["from_addr"],
                    to_addr=r["to_addr"],
                    tx_hash=r["tx_hash"],
                    ledger=r["ledger"],
                    severity=r["severity"],
                    summary=r["summary"],
                    insight=r["insight"],
                    attestation_tx=r["attestation_tx"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    def count_alerts(self, network: Optional[str] = None) -> int:
        with self._lock:
            if network:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM alerts WHERE network = ?",
                    (network,),
                ).fetchone()
            else:
                row = self._conn.execute("SELECT COUNT(*) AS cnt FROM alerts").fetchone()
            return int(row["cnt"]) if row else 0

    # --- On-Chain Attestations ---

    def record_attestation(
        self,
        *,
        alert_dedup_key: str,
        network: str,
        digest_sha256: str,
        data_key: str,
        tx_hash: str,
        ledger: int,
        agent_account: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR IGNORE INTO attestations (
                    alert_dedup_key, network, digest_sha256, data_key,
                    tx_hash, ledger, agent_account, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alert_dedup_key,
                    network,
                    digest_sha256,
                    data_key,
                    tx_hash,
                    int(ledger),
                    agent_account,
                    _utc_now_iso(),
                ),
            )
            self._conn.commit()
        self.attach_attestation(alert_dedup_key, tx_hash)

    def get_recent_attestations(self, limit: int = 20) -> List[AttestationRecord]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM attestations ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 50)),),
            ).fetchall()
            return [
                AttestationRecord(
                    id=r["id"],
                    alert_dedup_key=r["alert_dedup_key"],
                    network=r["network"],
                    digest_sha256=r["digest_sha256"],
                    data_key=r["data_key"],
                    tx_hash=r["tx_hash"],
                    ledger=r["ledger"],
                    agent_account=r["agent_account"],
                    created_at=r["created_at"],
                )
                for r in rows
            ]

    # --- x402 Anti-Replay Receipt Ledger ---

    def is_x402_tx_consumed(self, tx_hash: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM x402_payments WHERE tx_hash = ?",
                (tx_hash.strip().lower(),),
            ).fetchone()
            return row is not None

    def record_x402_payment(
        self,
        *,
        tx_hash: str,
        network: str,
        payer: str,
        pay_to: str,
        amount_xlm: float,
        memo: str,
        endpoint: str,
    ) -> bool:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT OR IGNORE INTO x402_payments (
                    tx_hash, network, payer, pay_to, amount_xlm, memo, endpoint, verified_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tx_hash.strip().lower(),
                    network,
                    payer,
                    pay_to,
                    float(amount_xlm),
                    memo,
                    endpoint,
                    _utc_now_iso(),
                ),
            )
            self._conn.commit()
            return cur.rowcount > 0

    def count_x402_payments(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS cnt FROM x402_payments").fetchone()
            return int(row["cnt"]) if row else 0

    # --- Entity Directory Cache ---

    def get_cached_entity(self, address: str) -> Optional[Tuple[str, str, List[str]]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT name, category, tags_json FROM entity_cache WHERE address = ?",
                (address.strip(),),
            ).fetchone()
            if not row:
                return None
            try:
                tags = json.loads(row["tags_json"])
            except Exception:
                tags = []
            return (row["name"], row["category"], tags)

    def cache_entity(self, address: str, name: str, category: str, tags: List[str]) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO entity_cache (address, name, category, tags_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(address) DO UPDATE SET
                    name = excluded.name,
                    category = excluded.category,
                    tags_json = excluded.tags_json,
                    updated_at = excluded.updated_at
                """,
                (address.strip(), name, category, json.dumps(tags), _utc_now_iso()),
            )
            self._conn.commit()

    # --- Autonomous Agent Spending Guardrail Log ---

    def get_agent_daily_spend(self, network: str, date_str: Optional[str] = None) -> float:
        day = date_str or _utc_today()
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(amount_xlm), 0.0) AS total FROM agent_spend_log WHERE spend_date = ? AND network = ?",
                (day, network),
            ).fetchone()
            return float(row["total"]) if row else 0.0

    def record_agent_spend(
        self,
        *,
        network: str,
        tx_hash: str,
        destination: str,
        amount_xlm: float,
        purpose: str,
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO agent_spend_log (
                    spend_date, network, tx_hash, destination, amount_xlm, purpose, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    _utc_today(),
                    network,
                    tx_hash,
                    destination,
                    float(amount_xlm),
                    purpose,
                    _utc_now_iso(),
                ),
            )
            self._conn.commit()
