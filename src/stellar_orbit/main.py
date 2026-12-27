"""Unified CLI entrypoint for Stellar Whale Orbit (demo, monitor, web dashboard, AI agent, MCP)."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import signal
import sys
from tempfile import TemporaryDirectory
from pathlib import Path
from typing import List, Optional

from stellar_sdk import Keypair

from .agent import StellarOrbitAgent
from .config import AppConfig, load_config
from .decoders import StellarEvent
from .demo import run_live_testnet_demo
from .evidence import verify_testnet_proof
from .labels import StellarIntelligenceAnalyzer
from .mcp_server import run_mcp_server
from .monitor import StellarSentinel
from .responder import SpendingPolicy, StellarResponder
from .storage import Storage
from .telegram_bot import StellarTelegramBot
from .web_dashboard import MissionControlServer

logger = logging.getLogger("stellar_orbit")


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        stream=sys.stdout,
    )
    logging.getLogger("aiohttp").setLevel(logging.WARNING)
    logging.getLogger("urllib3").setLevel(logging.WARNING)


def seed_watchlist(config: AppConfig, storage: Storage) -> None:
    existing = storage.get_watchlist()
    for addr, label in config.initial_watchlist:
        if addr not in existing:
            storage.add_watch_address(addr, label)
            logger.info("Seeded watchlist entity from .env: %s (%s)", addr, label)


async def run_monitor_service(
    config: AppConfig,
    *,
    run_once: bool = False,
    with_web: bool = False,
    send_test_only: bool = False,
) -> None:
    storage = Storage(config.db_path)
    seed_watchlist(config, storage)

    analyzer = StellarIntelligenceAnalyzer(
        storage=storage,
        enable_expert_lookup=config.enable_stellar_expert_lookup,
        gemini_api_key=config.gemini_api_key,
        gemini_model=config.gemini_model,
        llm_api_base=config.llm_api_base,
        llm_api_key=config.llm_api_key,
        llm_model=config.llm_model,
    )
    policy = SpendingPolicy(
        max_xlm_per_tx=config.agent_max_xlm_per_tx,
        max_daily_xlm=config.agent_max_daily_xlm,
        testnet_only=True,
    )
    bot = StellarTelegramBot(config, storage, analyzer)
    signer = Keypair.from_secret(config.agent_secret_key) if config.agent_secret_key else None

    sentinel: Optional[StellarSentinel] = None
    responder: Optional[StellarResponder] = None

    async def handle_event(ev: StellarEvent) -> None:
        wl = storage.get_watchlist()
        from_info = await analyzer.resolve_address(ev.from_addr, wl, network=ev.network)
        to_info = await analyzer.resolve_address(ev.to_addr, wl, network=ev.network)
        severity = analyzer.assess_severity(ev)
        base_insight = analyzer.analyze_deterministic(ev, from_info, to_info)
        ctx = (
            f"[{ev.network_display}/{ev.source_layer}] {ev.amount:,.2f} {ev.asset_code} "
            f"from {from_info.label} to {to_info.label}"
        )
        insight = await analyzer.maybe_ai_insight(base_insight, ctx)

        attest_tx_hash: Optional[str] = None
        if (
            config.auto_attest_on_chain
            and config.network.name == "testnet"
            and signer is not None
            and responder is not None
            and severity in {"CRITICAL", "HIGH"}
        ):
            try:
                att = await responder.attest_alert_on_chain(signer, ev, insight)
                attest_tx_hash = att.tx_hash
                logger.info("Anchored on-chain attestation tx=%s", attest_tx_hash)
            except Exception as exc:
                logger.warning("On-chain attestation skipped: %s", exc)

        tg_html, summary = await bot.format_alert(
            ev,
            insight=insight,
            severity=severity,
            from_label=from_info.label,
            to_label=to_info.label,
            attestation_tx=attest_tx_hash,
        )
        is_new = storage.record_alert_if_new(
            dedup_key=ev.dedup_key,
            network=ev.network,
            source_layer=ev.source_layer,
            event_type=ev.event_type,
            asset_code=ev.asset_code,
            asset_issuer=ev.asset_issuer,
            amount=ev.amount,
            usd_estimate=ev.usd_estimate,
            from_addr=ev.from_addr,
            to_addr=ev.to_addr,
            tx_hash=ev.tx_hash,
            ledger=ev.ledger,
            severity=severity,
            summary=summary,
            insight=insight,
            attestation_tx=attest_tx_hash,
        )
        if not is_new:
            return

        usd_txt = f" (~${ev.usd_estimate:,.0f})" if ev.usd_estimate else ""
        logger.info(
            "[ALERT][%s][%s] %s%s | Ledger #%d | %s | %s",
            severity,
            ev.source_layer.upper(),
            summary,
            usd_txt,
            ev.ledger,
            insight,
            ev.explorer_tx_url,
        )
        if bot.enabled:
            await bot.send_message(tg_html)

    sentinel = StellarSentinel(config, storage, handle_event)
    responder = StellarResponder(config.network, storage, horizon_pool=sentinel.horizon, policy=policy)
    agent = StellarOrbitAgent(config, storage, responder, signer=signer)
    bot.attach(sentinel, responder)
    web_server: Optional[MissionControlServer] = None

    try:
        await sentinel.initialize_cursors()

        if send_test_only:
            report = await bot.handle_command("/test")
            print(report)
            if bot.enabled:
                await bot.send_message(report)
            return

        if run_once:
            scanned = await sentinel.poll_once()
            logger.info(
                "[%s] One-shot scan finished: %d ledger(s), %d Soroban event(s) inspected, %d whale alert(s) emitted.",
                config.network.name,
                scanned,
                sentinel.stats.soroban_events_inspected,
                sentinel.stats.events_emitted,
            )
            return

        if with_web:
            web_server = MissionControlServer(
                config,
                storage,
                sentinel.horizon,
                sentinel=sentinel,
                agent=agent,
            )
            await web_server.start()

        if bot.enabled:
            try:
                await bot.send_message("🚀 <b>Stellar Whale Orbit started</b>\n\n" + bot.build_status_message())
            except Exception as exc:
                logger.warning("Startup Telegram notification failed: %s", exc)

        loop = asyncio.get_running_loop()
        stop_event = asyncio.Event()

        def _handle_sig(name: str) -> None:
            logger.info("Received %s, shutting down gracefully...", name)
            stop_event.set()
            bot.stop()
            sentinel.stop()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, _handle_sig, sig.name)
            except NotImplementedError:
                pass

        tasks = [asyncio.create_task(sentinel.run(), name="stellar:sentinel")]
        if bot.enabled:
            tasks.append(asyncio.create_task(bot.run_polling(), name="telegram:polling"))

        await stop_event.wait()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    finally:
        if web_server is not None:
            await web_server.stop()
        await responder.close()
        await sentinel.close()
        await bot.close()
        storage.close()
        logger.info("Shutdown complete.")


async def run_agent_cli(config: AppConfig, prompt: str) -> None:
    storage = Storage(config.db_path)
    policy = SpendingPolicy(
        max_xlm_per_tx=config.agent_max_xlm_per_tx,
        max_daily_xlm=config.agent_max_daily_xlm,
        testnet_only=True,
    )
    responder = StellarResponder(config.network, storage, policy=policy)
    agent = StellarOrbitAgent(config, storage, responder)
    try:
        res = await agent.handle_prompt(prompt)
        print(json.dumps(res, indent=2))
    finally:
        await responder.close()
        storage.close()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="stellar-orbit",
        description="Stellar Whale Orbit — Dual-layer Horizon + Soroban AI Sentinel, On-Chain Attestation & x402 API",
    )
    parser.add_argument("--env", type=Path, default=None, help="Path to .env file")
    parser.add_argument("--network", choices=["mainnet", "testnet"], default=None, help="Override STELLAR_NETWORK")
    parser.add_argument("--db", type=Path, default=None, help="Override SQLite DB path")

    sub = parser.add_subparsers(dest="command")

    p_demo = sub.add_parser("demo", help="Run the end-to-end Stellar Testnet showcase")
    deployment = p_demo.add_mutually_exclusive_group()
    deployment.add_argument("--contract-id", help="Use a deployed Orbit Sentinel Testnet contract")
    deployment.add_argument("--wasm", type=Path, help="Deploy a fresh Orbit Sentinel contract from Wasm")
    deployment.add_argument("--classic", action="store_true", help="Use the Classic payment and ManageData demo")
    p_demo.add_argument("--proof", type=Path, default=Path("data/testnet_proof.json"), help="Proof JSON output path")

    p_verify = sub.add_parser("verify", help="Verify a public Orbit Testnet proof")
    p_verify.add_argument("proof", type=Path, help="Path to the proof JSON")

    p_run = sub.add_parser("run", help="Run dual-layer Horizon + Soroban whale monitor")
    p_run.add_argument("--once", action="store_true", help="Scan recent ledgers once and exit")
    p_run.add_argument("--web", action="store_true", help="Also start Mission Control Web Dashboard & x402 API")
    p_run.add_argument("--send-test", action="store_true", help="Verify Horizon & Soroban RPC connectivity (+ Telegram if configured)")

    p_web = sub.add_parser("web", help="Run monitor + Mission Control Web Dashboard + x402 API")
    p_web.add_argument("--host", default=None, help="Bind host (default 127.0.0.1)")
    p_web.add_argument("--port", type=int, default=None, help="Bind port (default 8080)")

    p_agent = sub.add_parser("agent", help="Run a single natural-language query through the guarded Stellar AI Agent")
    p_agent.add_argument("prompt", nargs="+", help="Natural-language instruction")

    sub.add_parser("mcp", help="Run Model Context Protocol (MCP) JSON-RPC 2.0 stdio server")

    return parser.parse_args(argv)


def main(argv: Optional[List[str]] = None) -> None:
    args = parse_args(argv)
    cmd = args.command or "run"

    if cmd == "demo":
        setup_logging("INFO")
        contract_id = args.contract_id or ""
        published_proof = Path(__file__).resolve().parents[2] / "evidence" / "testnet.json"
        if not (contract_id or args.classic or args.wasm) and published_proof.is_file():
            contract_id = json.loads(published_proof.read_text())["contracts"]["orbit_sentinel"]
        with TemporaryDirectory(prefix="stellar-orbit-demo-") as directory:
            asyncio.run(run_live_testnet_demo(
                db_path=args.db or Path(directory) / "demo.db", proof_output_path=args.proof,
                contract_id=contract_id, wasm_path=args.wasm,
            ))
        return

    if cmd == "verify":
        print(json.dumps(asyncio.run(verify_testnet_proof(args.proof)), indent=2))
        return

    config = load_config(env_path=args.env, network_override=args.network, db_path_override=args.db)

    if cmd == "mcp":
        # Keep stdout strictly clean for MCP JSON-RPC frames
        logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
        asyncio.run(run_mcp_server(config))
        return

    setup_logging(config.log_level)

    if cmd == "agent":
        prompt = " ".join(args.prompt)
        asyncio.run(run_agent_cli(config, prompt))
        return

    if cmd == "web":
        if args.host:
            config.web_host = args.host
        if args.port:
            config.web_port = args.port
        try:
            asyncio.run(run_monitor_service(config, with_web=True))
        except KeyboardInterrupt:
            pass
        return

    # default: "run"
    try:
        asyncio.run(
            run_monitor_service(
                config,
                run_once=bool(getattr(args, "once", False)),
                with_web=bool(getattr(args, "web", False)),
                send_test_only=bool(getattr(args, "send_test", False)),
            )
        )
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
