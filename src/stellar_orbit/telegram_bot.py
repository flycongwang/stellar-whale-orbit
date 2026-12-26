"""Optional production-grade Telegram Bot for Stellar Whale Orbit alerts & interactive commands."""

from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import List, Optional, Tuple

import aiohttp
from stellar_sdk import Keypair

from .config import AppConfig, default_thresholds_map, is_valid_stellar_address
from .decoders import StellarEvent
from .labels import StellarIntelligenceAnalyzer, short_stellar_addr
from .monitor import StellarSentinel
from .responder import StellarResponder
from .storage import Storage

logger = logging.getLogger(__name__)


def _esc(text: str) -> str:
    return html.escape(str(text), quote=True)


def _fmt_amount(amount: float) -> str:
    if amount >= 100:
        return f"{amount:,.2f}"
    return f"{amount:,.4f}"


def _format_uptime(seconds: float) -> str:
    secs = int(max(0, seconds))
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    if days > 0:
        return f"{days}d {hours}h {mins}m"
    if hours > 0:
        return f"{hours}h {mins}m {secs}s"
    return f"{mins}m {secs}s"


class StellarTelegramBot:
    """Rate-limit-safe Telegram HTML notifier & command controller (optional when creds are unset)."""

    def __init__(
        self,
        config: AppConfig,
        storage: Storage,
        analyzer: StellarIntelligenceAnalyzer,
        sentinel: Optional[StellarSentinel] = None,
        responder: Optional[StellarResponder] = None,
    ) -> None:
        self.config = config
        self.storage = storage
        self.analyzer = analyzer
        self.sentinel = sentinel
        self.responder = responder
        self.enabled = config.telegram_enabled
        self.base_url = f"https://api.telegram.org/bot{config.tg_bot_token}" if self.enabled else ""
        self.allowed_chat_id = str(config.tg_chat_id).strip()
        self._session: Optional[aiohttp.ClientSession] = None
        self._stop_event = asyncio.Event()
        self._started_at = time.monotonic()

    def attach(self, sentinel: StellarSentinel, responder: Optional[StellarResponder] = None) -> None:
        self.sentinel = sentinel
        if responder is not None:
            self.responder = responder

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        return self._session

    def stop(self) -> None:
        self._stop_event.set()

    async def close(self) -> None:
        self.stop()
        if self._session and not self._session.closed:
            await self._session.close()

    async def _api_post(self, method: str, payload: dict, timeout: float = 15.0) -> dict:
        if not self.enabled:
            return {"ok": False, "description": "Telegram not configured"}
        session = await self._get_session()
        url = f"{self.base_url}/{method}"
        for attempt in range(1, 4):
            try:
                async with session.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
                    data = await resp.json(content_type=None)
                    if resp.status == 429:
                        retry_after = float(data.get("parameters", {}).get("retry_after", 3))
                        await asyncio.sleep(min(retry_after, 15.0))
                        continue
                    if not data.get("ok"):
                        raise RuntimeError(f"Telegram API {method} error ({resp.status}): {data.get('description')}")
                    return data
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                if attempt >= 3:
                    raise
                logger.warning("Telegram %s attempt %d failed: %s", method, attempt, exc)
                await asyncio.sleep(1.5 * attempt)
        raise RuntimeError(f"Telegram API {method} failed after retries")

    async def send_message(self, text: str, chat_id: Optional[str] = None) -> dict:
        if not self.enabled:
            return {"ok": False, "skipped": True}
        return await self._api_post(
            "sendMessage",
            {
                "chat_id": chat_id or self.allowed_chat_id,
                "text": text,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )

    async def format_alert(
        self,
        event: StellarEvent,
        *,
        insight: str,
        severity: str,
        from_label: str,
        to_label: str,
        attestation_tx: Optional[str] = None,
    ) -> Tuple[str, str]:
        badge = {"CRITICAL": "🚨", "HIGH": "🔥", "MEDIUM": "🐋", "INFO": "🛰"}.get(severity, "🛰")
        layer_tag = "Soroban SAC" if event.source_layer == "soroban" else "Horizon"
        rwa_tag = " [RWA]" if event.is_rwa else ""
        amt_str = _fmt_amount(event.amount)
        usd_txt = f" (~${event.usd_estimate:,.0f})" if event.usd_estimate else ""
        from_url = (
            (event.explorer_contract_url if event.from_addr.startswith("C") else event.explorer_account_url)
            + event.from_addr
        )
        to_url = (
            (event.explorer_contract_url if event.to_addr.startswith("C") else event.explorer_account_url)
            + event.to_addr
        )
        contract_line = (
            f"📜 <b>SAC Contract:</b> <a href='{_esc(event.explorer_contract_url + event.contract_id)}'>"
            f"<code>{_esc(short_stellar_addr(event.contract_id))}</code></a>\n"
            if event.contract_id
            else ""
        )
        attest_line = (
            f"🛡 <b>On-Chain Attestation:</b> <a href='{_esc(self.config.network.explorer_tx_url + attestation_tx)}'>"
            f"<code>{_esc(attestation_tx[:14])}...</code></a>\n"
            if attestation_tx
            else ""
        )
        msg = (
            f"{badge} <b>[{_esc(event.network_display)} · {_esc(layer_tag)}{rwa_tag}] "
            f"{_esc(event.asset_code)} Alert ({_esc(severity)})</b>\n\n"
            f"💰 <b>Amount:</b> <b>{_esc(amt_str)} {_esc(event.asset_code)}</b>{_esc(usd_txt)}\n"
            f"📤 <b>From:</b> <a href='{_esc(from_url)}'>{_esc(from_label)}</a>\n"
            f"<code>{_esc(event.from_addr)}</code>\n"
            f"📥 <b>To:</b> <a href='{_esc(to_url)}'>{_esc(to_label)}</a>\n"
            f"<code>{_esc(event.to_addr)}</code>\n"
            f"{contract_line}"
            f"🧠 <b>Intelligence:</b> {_esc(insight)}\n"
            f"{attest_line}\n"
            f"📦 Ledger <code>#{event.ledger}</code> | "
            f"🔗 <a href='{_esc(event.explorer_tx_url)}'>View on Stellar Expert</a>"
        )
        summary = f"[{layer_tag}] {amt_str} {event.asset_code} | {from_label} -> {to_label}"
        return msg, summary

    def build_status_message(self) -> str:
        paused = self.storage.is_paused()
        wl = self.storage.get_watchlist()
        defaults = default_thresholds_map(self.config)
        th_parts = [f"{k}: {self.storage.get_threshold(k, v):,.0f}" for k, v in defaults.items()]

        net_block = "• Sentinel not attached"
        if self.sentinel is not None:
            st = self.sentinel.stats
            net_block = (
                f"• <b>{_esc(st.display_name)}</b> ({_esc(self.config.network.caip2_id)})\n"
                f"  Horizon Ledger: <code>#{st.horizon_cursor_ledger}</code> / Head <code>#{st.latest_ledger}</code>\n"
                f"  Soroban Ledger: <code>#{st.soroban_cursor_ledger}</code> (SAC inspected: {st.soroban_events_inspected})\n"
                f"  Horizon RPC: <code>{_esc(self.sentinel.horizon.active_endpoint_masked)}</code>\n"
                f"  Soroban RPC: <code>{_esc(self.sentinel.soroban.active_endpoint_masked)}</code>"
            )
            if st.last_error:
                net_block += f"\n  ⚠️ Last Error: {_esc(st.last_error)}"

        return (
            f"🛰 <b>Stellar Whale Orbit — Telemetry</b>\n\n"
            f"🟢 <b>Status:</b> {'⏸ Paused' if paused else '▶️ Active Monitoring'}\n"
            f"⏱ <b>Uptime:</b> {_format_uptime(time.monotonic() - self._started_at)}\n"
            f"📈 <b>Total Alerts:</b> {self.storage.count_alerts()} | "
            f"🛡 <b>Attestations:</b> {len(self.storage.get_recent_attestations(50))} | "
            f"💳 <b>x402 Paid:</b> {self.storage.count_x402_payments()}\n"
            f"👀 <b>Watchlist Entities:</b> {len(wl)}\n\n"
            f"⛓ <b>Dual-Layer Indexer:</b>\n{net_block}\n\n"
            f"🎯 <b>Thresholds:</b>\n<code>{_esc(' | '.join(th_parts))}</code>"
        )

    def build_help_message(self) -> str:
        return (
            "🛰 <b>Stellar Whale Orbit Commands</b>\n\n"
            "• /status — Dual-layer Horizon & Soroban telemetry\n"
            "• /add <code>G...|C...</code> <code>[Label]</code> — Watch a Stellar account or Soroban contract\n"
            "• /del <code>G...|C...</code> — Remove address from watchlist\n"
            "• /list — List watched addresses\n"
            "• /threshold <code>ASSET VALUE</code> — Update alert threshold (e.g. <code>/threshold USDC 50000</code>)\n"
            "• /balance <code>G...</code> — Check live Stellar account balances\n"
            "• /recent <code>[N]</code> — Show recent whale alerts\n"
            "• /pause / /resume — Pause or resume alert delivery\n"
            "• /test — Check live Horizon & Soroban RPC connectivity"
        )

    async def handle_command(self, text: str) -> str:
        parts = text.strip().split()
        if not parts:
            return self.build_help_message()
        cmd = parts[0].split("@")[0].lower()
        args = parts[1:]

        if cmd in {"/start", "/help"}:
            return self.build_help_message()
        if cmd == "/status":
            return self.build_status_message()
        if cmd == "/pause":
            self.storage.set_paused(True)
            return "⏸ Alerts paused (ledgers continue syncing). Send /resume to resume."
        if cmd == "/resume":
            self.storage.set_paused(False)
            return "▶️ Real-time Stellar whale alerts resumed."

        if cmd == "/add":
            if not args:
                return "❌ Usage: <code>/add G...orC... Label</code>"
            addr = args[0].strip()
            if not is_valid_stellar_address(addr):
                return f"❌ Invalid Stellar G.../C... address: <code>{_esc(addr)}</code>"
            label = " ".join(args[1:]).strip() or f"Entity-{addr[:6]}"
            self.storage.add_watch_address(addr, label)
            return f"✅ Added to watchlist:\n🏷 <b>{_esc(label)}</b>\n<code>{_esc(addr)}</code>"

        if cmd in {"/del", "/remove"}:
            if not args:
                return "❌ Usage: <code>/del G...orC...</code>"
            removed = self.storage.remove_watch_address(args[0].strip())
            if removed:
                return f"🗑 Removed from watchlist: <code>{_esc(args[0].strip())}</code>"
            return f"⚠️ Address not found in watchlist: <code>{_esc(args[0].strip())}</code>"

        if cmd == "/list":
            wl = self.storage.get_watchlist()
            if not wl:
                return "👀 Watchlist is empty. Use <code>/add G... Label</code> to track a wallet or Soroban contract."
            lines = ["👀 <b>Watched Stellar Entities:</b>\n"]
            for i, (addr, label) in enumerate(wl.items(), start=1):
                url = (
                    self.config.network.explorer_contract_url
                    if addr.startswith("C")
                    else self.config.network.explorer_account_url
                ) + addr
                lines.append(f"{i}. <b>{_esc(label)}</b> — <a href='{_esc(url)}'><code>{_esc(short_stellar_addr(addr))}</code></a>")
            return "\n".join(lines)

        if cmd == "/threshold":
            defaults = default_thresholds_map(self.config)
            if not args:
                lines = ["🎯 <b>Current Alert Thresholds:</b>\n"]
                for sym, dv in defaults.items():
                    lines.append(f"• <b>{_esc(sym)}</b>: <code>{self.storage.get_threshold(sym, dv):,.2f}</code>")
                return "\n".join(lines)
            if len(args) < 2:
                return "❌ Usage: <code>/threshold USDC 50000</code>"
            sym = args[0].upper()
            if sym not in defaults:
                return f"❌ Unsupported asset <code>{_esc(sym)}</code>. Supported: <code>{_esc(', '.join(sorted(defaults)))}</code>"
            try:
                val = float(args[1].replace(",", ""))
                if val <= 0:
                    raise ValueError
            except ValueError:
                return "❌ Threshold must be a positive number."
            self.storage.set_threshold(sym, val)
            return f"✅ Updated <b>{_esc(sym)}</b> threshold to <b>{val:,.2f}</b>."

        if cmd == "/balance":
            if not args or not is_valid_stellar_address(args[0]):
                return "❌ Usage: <code>/balance G...</code>"
            if self.responder is None:
                return "⚠️ Responder not initialized."
            try:
                bals = await self.responder.get_account_balances(args[0].strip())
                lines = [f"💼 <b>Balances for</b> <code>{_esc(short_stellar_addr(args[0].strip()))}</code>:\n"]
                for b in bals:
                    lines.append(f"• <b>{_esc(b['asset'])}</b>: <code>{_esc(b['balance'])}</code>")
                return "\n".join(lines)
            except Exception as exc:
                return f"❌ Balance lookup failed: {_esc(str(exc)[:160])}"

        if cmd == "/recent":
            limit = 5
            if args:
                try:
                    limit = max(1, min(15, int(args[0])))
                except ValueError:
                    pass
            recs = self.storage.get_recent_alerts(limit=limit)
            if not recs:
                return "📭 No alerts recorded yet."
            lines = [f"🕘 <b>Recent {len(recs)} Alerts:</b>\n"]
            for r in recs:
                url = self.config.network.explorer_tx_url + r.tx_hash
                lines.append(
                    f"• <b>[{_esc(r.severity)}]</b> {_esc(r.summary)}\n"
                    f"  Ledger #{r.ledger} | <a href='{_esc(url)}'>Tx</a>"
                )
            return "\n".join(lines)

        if cmd == "/test":
            out = ["🧪 <b>Stellar Connectivity Check</b>\n"]
            if self.sentinel is not None:
                try:
                    h_seq = await self.sentinel.horizon.get_latest_ledger()
                    out.append(f"✅ Horizon ({_esc(self.config.network.name)}): Ledger <code>#{h_seq}</code>")
                except Exception as exc:
                    out.append(f"❌ Horizon error: {_esc(str(exc)[:120])}")
                try:
                    s_h = await self.sentinel.soroban.get_health()
                    out.append(f"✅ Soroban RPC: <code>{_esc(s_h.status)}</code> | Ledger <code>#{s_h.latest_ledger}</code>")
                except Exception as exc:
                    out.append(f"❌ Soroban RPC error: {_esc(str(exc)[:120])}")
            out.append("✅ Telegram Bot ready" if self.enabled else "ℹ️ Telegram running in local/dry mode")
            return "\n".join(out)

        return "❓ Unknown command. Send /help for available commands."

    async def register_commands(self) -> None:
        if not self.enabled:
            return
        commands = [
            {"command": "status", "description": "Dual-layer Horizon & Soroban status"},
            {"command": "add", "description": "Watch G.../C... address"},
            {"command": "del", "description": "Unwatch address"},
            {"command": "list", "description": "List watchlist"},
            {"command": "threshold", "description": "View/update asset threshold"},
            {"command": "balance", "description": "Check Stellar account balance"},
            {"command": "recent", "description": "Recent whale alerts"},
            {"command": "pause", "description": "Pause alert delivery"},
            {"command": "resume", "description": "Resume alert delivery"},
            {"command": "test", "description": "Test Horizon & Soroban RPC"},
            {"command": "help", "description": "Show commands"},
        ]
        try:
            await self._api_post("setMyCommands", {"commands": commands})
        except Exception as exc:
            logger.warning("Failed registering Telegram command menu: %s", exc)

    async def run_polling(self) -> None:
        if not self.enabled:
            return
        await self.register_commands()
        offset = self.storage.get_tg_offset()
        logger.info("Telegram polling started (chat_id=%s, offset=%d)", self.allowed_chat_id, offset)
        while not self._stop_event.is_set():
            try:
                data = await self._api_post(
                    "getUpdates",
                    {"offset": offset, "timeout": 20, "allowed_updates": ["message"]},
                    timeout=30.0,
                )
                for upd in data.get("result") or []:
                    offset = max(offset, int(upd["update_id"]) + 1)
                    self.storage.set_tg_offset(offset)
                    msg = upd.get("message") or {}
                    chat_id = str((msg.get("chat") or {}).get("id", ""))
                    text = (msg.get("text") or "").strip()
                    if not text or not text.startswith("/") or chat_id != self.allowed_chat_id:
                        continue
                    reply = await self.handle_command(text)
                    await self.send_message(reply, chat_id=chat_id)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Telegram polling error: %s", exc)
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    pass
