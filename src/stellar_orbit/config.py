"""Configuration loader and verified Stellar Mainnet/Testnet asset & SAC contract registries."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from dotenv import load_dotenv
from stellar_sdk import Asset, Network, StrKey


@dataclass(frozen=True)
class StellarAssetConfig:
    """Tracked Stellar asset (native XLM or verified Classic + Soroban SAC asset)."""

    code: str
    issuer: Optional[str]  # None for native XLM
    display_name: str
    category: str  # native | stablecoin | rwa | defi | yield
    sac_contract_id: str
    threshold: float
    watch_threshold: float
    ref_usd_price: float
    is_stablecoin: bool = False
    is_rwa: bool = False

    @property
    def canonical_key(self) -> str:
        if not self.issuer:
            return "XLM:native"
        return f"{self.code}:{self.issuer}"


@dataclass(frozen=True)
class NetworkConfig:
    """Stellar network endpoints, passphrase, explorers, and tracked assets."""

    name: str  # "mainnet" or "testnet"
    display_name: str
    passphrase: str
    caip2_id: str  # "stellar:pubnet" or "stellar:testnet"
    horizon_urls: List[str]
    soroban_urls: List[str]
    explorer_tx_url: str
    explorer_account_url: str
    explorer_contract_url: str
    friendbot_url: Optional[str]
    assets: List[StellarAssetConfig] = field(default_factory=list)


@dataclass
class AppConfig:
    network: NetworkConfig
    monitor_classic_payments: bool
    monitor_dex_path_payments: bool
    monitor_issuer_risk_ops: bool
    monitor_soroban_sac: bool
    enable_stellar_expert_lookup: bool
    poll_interval_seconds: int
    max_catchup_ledgers: int
    start_lookback_ledgers: int
    db_path: Path
    log_level: str
    initial_watchlist: List[Tuple[str, str]]
    threshold_usd_equiv: float
    web_host: str
    web_port: int
    x402_price_xlm: float
    x402_pay_to: str
    agent_secret_key: str
    agent_max_xlm_per_tx: float
    agent_max_daily_xlm: float
    auto_attest_on_chain: bool
    tg_bot_token: str = ""
    tg_chat_id: str = ""
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.0-flash"
    llm_api_base: str = ""
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.tg_bot_token and self.tg_chat_id)


# Verified Mainnet Issuers (validated directly against horizon.stellar.org & official stellar.toml)
MAINNET_USDC_ISSUER = "GA5ZSEJYB37JRC5AVCIA5MOP4RHTM335X2KGX3IHOJAPP5RE34K4KZVN"  # Circle
MAINNET_EURC_ISSUER = "GDHU6WRG4IEQXM5NZ4BMPKOXHW76MZM4Y2IEMFDVXBSDP6SJY4ITNPP2"  # Circle
MAINNET_PYUSD_ISSUER = "GDQE7IXJ4HUHV6RQHIUPRJSEZE4DRS5WY577O2FY6YQ5LVWZ7JZTU2V5"  # Paxos
MAINNET_BENJI_ISSUER = "GBHNGLLIE3KWGKCHIKMHJ5HVZHYIK7WTBE4QF5PLAKL4CJGSEU7HZIW5"  # Franklin Templeton RWA
MAINNET_YXLM_ISSUER = "GARDNV3Q7YGT4AKSDF25LT32YSCCW4EV22Y2TV3I2PU2MMXJTEDL5T55"  # Ultra Capital
MAINNET_AQUA_ISSUER = "GBNZILSTVQZ4R7IKQDGHYGY2QXL5QOFJYQMXPKWRRM5PAV7Y4M67AQUA"  # Aquarius

# Verified Testnet Circle USDC Issuer
TESTNET_USDC_ISSUER = "GBBD47IF6LWK7P7MDEVSCWR7DPUWV3NY3DTQEVFL4NAT4AQH3ZLLFLA5"


def is_valid_stellar_address(addr: str) -> bool:
    """Validate a Stellar account (G...), muxed account (M...), or Soroban contract (C...) address."""
    cleaned = addr.strip()
    if not cleaned:
        return False
    return (
        StrKey.is_valid_ed25519_public_key(cleaned)
        or StrKey.is_valid_contract(cleaned)
        or StrKey.is_valid_med25519_public_key(cleaned)
    )


def compute_sac_contract_id(code: str, issuer: Optional[str], passphrase: str) -> str:
    """Deterministically compute the Stellar Asset Contract (SAC) C... ID."""
    asset = Asset.native() if not issuer else Asset(code, issuer)
    return asset.contract_id(passphrase)


def _parse_bool(val: Optional[str], default: bool) -> bool:
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in {"1", "true", "yes", "y", "on"}


def _parse_float(val: Optional[str], default: float) -> float:
    if val is None or val.strip() == "":
        return default
    return float(val.strip())


def _parse_int(val: Optional[str], default: int) -> int:
    if val is None or val.strip() == "":
        return default
    return int(val.strip())


def _parse_csv(val: Optional[str], default: List[str]) -> List[str]:
    if not val or not val.strip():
        return list(default)
    parsed = [item.strip() for item in val.split(",") if item.strip()]
    return parsed or list(default)


def _parse_watchlist(val: Optional[str]) -> List[Tuple[str, str]]:
    items: List[Tuple[str, str]] = []
    if not val:
        return items
    for raw in val.split(","):
        raw = raw.strip()
        if not raw:
            continue
        if ":" in raw:
            addr, label = raw.split(":", 1)
            addr = addr.strip()
            label = label.strip() or "Watched Entity"
        else:
            addr, label = raw, "Watched Entity"
        if is_valid_stellar_address(addr):
            items.append((addr, label))
    return items


def build_network_config(
    network_name: str,
    *,
    th_xlm: float,
    th_usdc: float,
    th_eurc: float,
    th_pyusd: float,
    th_benji: float,
    th_yxlm: float,
    th_aqua: float,
    horizon_urls: Optional[List[str]] = None,
    soroban_urls: Optional[List[str]] = None,
) -> NetworkConfig:
    """Build verified Stellar Mainnet or Testnet configuration with SAC IDs."""
    net = network_name.strip().lower()
    if net in {"pubnet", "public", "mainnet"}:
        passphrase = Network.PUBLIC_NETWORK_PASSPHRASE
        assets = [
            StellarAssetConfig(
                code="XLM",
                issuer=None,
                display_name="Stellar Lumens (XLM)",
                category="native",
                sac_contract_id=compute_sac_contract_id("XLM", None, passphrase),
                threshold=th_xlm,
                watch_threshold=1_000.0,
                ref_usd_price=0.25,
            ),
            StellarAssetConfig(
                code="USDC",
                issuer=MAINNET_USDC_ISSUER,
                display_name="Circle USD Coin (USDC)",
                category="stablecoin",
                sac_contract_id=compute_sac_contract_id("USDC", MAINNET_USDC_ISSUER, passphrase),
                threshold=th_usdc,
                watch_threshold=1_000.0,
                ref_usd_price=1.0,
                is_stablecoin=True,
            ),
            StellarAssetConfig(
                code="EURC",
                issuer=MAINNET_EURC_ISSUER,
                display_name="Circle Euro Coin (EURC)",
                category="stablecoin",
                sac_contract_id=compute_sac_contract_id("EURC", MAINNET_EURC_ISSUER, passphrase),
                threshold=th_eurc,
                watch_threshold=1_000.0,
                ref_usd_price=1.08,
                is_stablecoin=True,
            ),
            StellarAssetConfig(
                code="PYUSD",
                issuer=MAINNET_PYUSD_ISSUER,
                display_name="PayPal USD (PYUSD / Paxos)",
                category="stablecoin",
                sac_contract_id=compute_sac_contract_id("PYUSD", MAINNET_PYUSD_ISSUER, passphrase),
                threshold=th_pyusd,
                watch_threshold=1_000.0,
                ref_usd_price=1.0,
                is_stablecoin=True,
            ),
            StellarAssetConfig(
                code="BENJI",
                issuer=MAINNET_BENJI_ISSUER,
                display_name="Franklin OnChain U.S. Gov Money Fund (BENJI RWA)",
                category="rwa",
                sac_contract_id=compute_sac_contract_id("BENJI", MAINNET_BENJI_ISSUER, passphrase),
                threshold=th_benji,
                watch_threshold=500.0,
                ref_usd_price=1.0,
                is_stablecoin=True,
                is_rwa=True,
            ),
            StellarAssetConfig(
                code="yXLM",
                issuer=MAINNET_YXLM_ISSUER,
                display_name="Ultra Capital Yield XLM (yXLM)",
                category="yield",
                sac_contract_id=compute_sac_contract_id("yXLM", MAINNET_YXLM_ISSUER, passphrase),
                threshold=th_yxlm,
                watch_threshold=1_000.0,
                ref_usd_price=0.25,
            ),
            StellarAssetConfig(
                code="AQUA",
                issuer=MAINNET_AQUA_ISSUER,
                display_name="Aquarius Network (AQUA)",
                category="defi",
                sac_contract_id=compute_sac_contract_id("AQUA", MAINNET_AQUA_ISSUER, passphrase),
                threshold=th_aqua,
                watch_threshold=50_000.0,
                ref_usd_price=0.002,
            ),
        ]
        return NetworkConfig(
            name="mainnet",
            display_name="Stellar Mainnet",
            passphrase=passphrase,
            caip2_id="stellar:pubnet",
            horizon_urls=horizon_urls or ["https://horizon.stellar.org"],
            soroban_urls=soroban_urls or ["https://mainnet.sorobanrpc.com"],
            explorer_tx_url="https://stellar.expert/explorer/public/tx/",
            explorer_account_url="https://stellar.expert/explorer/public/account/",
            explorer_contract_url="https://stellar.expert/explorer/public/contract/",
            friendbot_url=None,
            assets=assets,
        )

    # Testnet configuration (lower default thresholds so Testnet whales & demos trigger cleanly)
    passphrase = Network.TESTNET_NETWORK_PASSPHRASE
    assets = [
        StellarAssetConfig(
            code="XLM",
            issuer=None,
            display_name="Stellar Testnet Lumens (XLM)",
            category="native",
            sac_contract_id=compute_sac_contract_id("XLM", None, passphrase),
            threshold=min(th_xlm, 500.0),
            watch_threshold=10.0,
            ref_usd_price=0.25,
        ),
        StellarAssetConfig(
            code="USDC",
            issuer=TESTNET_USDC_ISSUER,
            display_name="Testnet Circle USDC",
            category="stablecoin",
            sac_contract_id=compute_sac_contract_id("USDC", TESTNET_USDC_ISSUER, passphrase),
            threshold=min(th_usdc, 500.0),
            watch_threshold=10.0,
            ref_usd_price=1.0,
            is_stablecoin=True,
        ),
    ]
    return NetworkConfig(
        name="testnet",
        display_name="Stellar Testnet",
        passphrase=passphrase,
        caip2_id="stellar:testnet",
        horizon_urls=horizon_urls or ["https://horizon-testnet.stellar.org"],
        soroban_urls=soroban_urls or ["https://soroban-testnet.stellar.org"],
        explorer_tx_url="https://stellar.expert/explorer/testnet/tx/",
        explorer_account_url="https://stellar.expert/explorer/testnet/account/",
        explorer_contract_url="https://stellar.expert/explorer/testnet/contract/",
        friendbot_url="https://friendbot.stellar.org",
        assets=assets,
    )


def load_config(
    env_path: Optional[Path] = None,
    *,
    network_override: Optional[str] = None,
    db_path_override: Optional[Path] = None,
) -> AppConfig:
    """Load configuration from `.env` and environment variables (zero required keys!)."""
    if env_path is not None:
        load_dotenv(dotenv_path=env_path, override=False)
    else:
        load_dotenv(override=False)

    net_name = (network_override or os.getenv("STELLAR_NETWORK", "mainnet")).strip().lower()
    is_mainnet = net_name in {"mainnet", "public", "pubnet"}

    horizon_urls = (
        _parse_csv(os.getenv("HORIZON_MAINNET_URLS"), ["https://horizon.stellar.org"])
        if is_mainnet
        else _parse_csv(os.getenv("HORIZON_TESTNET_URLS"), ["https://horizon-testnet.stellar.org"])
    )
    soroban_urls = (
        _parse_csv(os.getenv("SOROBAN_MAINNET_URLS"), ["https://mainnet.sorobanrpc.com"])
        if is_mainnet
        else _parse_csv(os.getenv("SOROBAN_TESTNET_URLS"), ["https://soroban-testnet.stellar.org"])
    )

    th_xlm = _parse_float(os.getenv("THRESHOLD_XLM"), 250_000.0 if is_mainnet else 500.0)
    th_usdc = _parse_float(os.getenv("THRESHOLD_USDC"), 100_000.0 if is_mainnet else 500.0)
    th_eurc = _parse_float(os.getenv("THRESHOLD_EURC"), 100_000.0)
    th_pyusd = _parse_float(os.getenv("THRESHOLD_PYUSD"), 100_000.0)
    th_benji = _parse_float(os.getenv("THRESHOLD_BENJI"), 100_000.0)
    th_yxlm = _parse_float(os.getenv("THRESHOLD_YXLM"), 250_000.0)
    th_aqua = _parse_float(os.getenv("THRESHOLD_AQUA"), 5_000_000.0)
    th_usd_equiv = _parse_float(os.getenv("THRESHOLD_USD_EQUIV"), 100_000.0 if is_mainnet else 100.0)

    network = build_network_config(
        net_name,
        th_xlm=th_xlm,
        th_usdc=th_usdc,
        th_eurc=th_eurc,
        th_pyusd=th_pyusd,
        th_benji=th_benji,
        th_yxlm=th_yxlm,
        th_aqua=th_aqua,
        horizon_urls=horizon_urls,
        soroban_urls=soroban_urls,
    )

    db_path = db_path_override or Path(os.getenv("DB_PATH", "data/stellar_orbit.db"))
    return AppConfig(
        network=network,
        monitor_classic_payments=_parse_bool(os.getenv("MONITOR_CLASSIC_PAYMENTS"), True),
        monitor_dex_path_payments=_parse_bool(os.getenv("MONITOR_DEX_PATH_PAYMENTS"), True),
        monitor_issuer_risk_ops=_parse_bool(os.getenv("MONITOR_ISSUER_RISK_OPS"), True),
        monitor_soroban_sac=_parse_bool(os.getenv("MONITOR_SOROBAN_SAC"), True),
        enable_stellar_expert_lookup=_parse_bool(os.getenv("ENABLE_STELLAR_EXPERT_LOOKUP"), True),
        poll_interval_seconds=max(2, _parse_int(os.getenv("POLL_INTERVAL_SECONDS"), 6)),
        max_catchup_ledgers=max(1, _parse_int(os.getenv("MAX_CATCHUP_LEDGERS"), 40)),
        start_lookback_ledgers=max(0, _parse_int(os.getenv("START_LOOKBACK_LEDGERS"), 6)),
        db_path=db_path,
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        initial_watchlist=_parse_watchlist(os.getenv("WATCH_LIST", "")),
        threshold_usd_equiv=th_usd_equiv,
        web_host=os.getenv("WEB_HOST", "127.0.0.1").strip() or "127.0.0.1",
        web_port=_parse_int(os.getenv("WEB_PORT"), 8080),
        x402_price_xlm=max(0.0001, _parse_float(os.getenv("X402_PRICE_XLM"), 1.0)),
        x402_pay_to=os.getenv("X402_PAY_TO", "").strip(),
        agent_secret_key=os.getenv("AGENT_SECRET_KEY", "").strip(),
        agent_max_xlm_per_tx=max(0.01, _parse_float(os.getenv("AGENT_MAX_XLM_PER_TX"), 25.0)),
        agent_max_daily_xlm=max(0.01, _parse_float(os.getenv("AGENT_MAX_DAILY_XLM"), 100.0)),
        auto_attest_on_chain=_parse_bool(os.getenv("AUTO_ATTEST_ON_CHAIN"), False),
        tg_bot_token=os.getenv("TG_BOT_TOKEN", "").strip(),
        tg_chat_id=os.getenv("TG_CHAT_ID", "").strip(),
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash").strip() or "gemini-2.0-flash",
        llm_api_base=os.getenv("LLM_API_BASE", "").strip(),
        llm_api_key=os.getenv("LLM_API_KEY", "").strip(),
        llm_model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini",
    )


def default_thresholds_map(config: AppConfig) -> Dict[str, float]:
    """Return asset_code -> default threshold mapping for dynamic management."""
    result: Dict[str, float] = {"USD_EQUIV": config.threshold_usd_equiv}
    for asset in config.network.assets:
        result.setdefault(asset.code.upper(), asset.threshold)
    return result
