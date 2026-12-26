"""Verified Stellar entity directory, live Stellar Expert lookup, flow-intent engine, and optional Gemini/OpenAI LLM."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import aiohttp

from .config import (
    MAINNET_AQUA_ISSUER,
    MAINNET_BENJI_ISSUER,
    MAINNET_EURC_ISSUER,
    MAINNET_PYUSD_ISSUER,
    MAINNET_USDC_ISSUER,
    MAINNET_YXLM_ISSUER,
    TESTNET_USDC_ISSUER,
)
from .decoders import StellarEvent
from .storage import Storage

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class EntityInfo:
    address: str
    label: str
    category: str  # cex | issuer | rwa | defi | bridge | custodian | watched | contract | unknown
    is_known: bool
    is_watched: bool = False


# Curated verified Stellar Mainnet & Testnet entity labels (validated via Horizon & Stellar Expert Directory)
KNOWN_STELLAR_ENTITIES: Dict[str, Tuple[str, str]] = {
    # Regulated Stablecoin & RWA Issuers
    MAINNET_USDC_ISSUER: ("Circle USDC Issuer", "issuer"),
    MAINNET_EURC_ISSUER: ("Circle EURC Issuer", "issuer"),
    MAINNET_PYUSD_ISSUER: ("Paxos PYUSD Issuer", "issuer"),
    MAINNET_BENJI_ISSUER: ("Franklin Templeton BENJI (RWA)", "rwa"),
    MAINNET_YXLM_ISSUER: ("Ultra Capital yXLM", "defi"),
    MAINNET_AQUA_ISSUER: ("Aquarius Network (AQUA)", "defi"),
    TESTNET_USDC_ISSUER: ("Circle Testnet USDC Issuer", "issuer"),
    # Circle CCTP & Bridges
    "CACMENFFJPJMSDAJQLX4R7K3SFZIW2LJSE3R2UMLGSWHFHS353FVXAZV": ("Circle CCTP Bridge", "bridge"),
    "CAE2G5Z77UP7GYPYGFOWFGW7C7J6I4YP2AFGSADRKQY62SYUFLPNFTXL": ("Circle CCTP Anchor", "bridge"),
    "CAWGFKEL4XSE7JHVZLFIXSDVK7HNI57VFU4OPVRV7NHECRXCZ3ZNDNTR": ("AllBridge Core", "bridge"),
    # Major Centralized Exchanges (verified from Stellar Expert public directory)
    "GAHK7EEG2WWHVKDNT4CEQFZGKF2LGDSW2IVM4S5DP42RBW3K6BTODB4A": ("Binance Hot", "cex"),
    "GABFQIK63R2NETJM7T673EAMZN4RJLLGP3OFUEJU5SZVTGWUKULZJNL6": ("Binance Deposits", "cex"),
    "GAPQZLGAUN6DOCHGVGTIHW3OCCCAZHGXIRLMKH76Z7764CINF4P7LBD4": ("Binance Withdrawals", "cex"),
    "GBIBK4J7NA6EBCMD3PBSDQ3ATIKBEG3EQUCGNTEZXCW7D7GFNFFXOWNY": ("Binance Custody", "cex"),
    "GA4IRJ52YGZQJDS7XJ375UGSI4FE4KQXHFYUUYNR5QXDVQNAXQTLRJAB": ("Coinbase", "cex"),
    "GA3CINHTGMUMRVPJPVHYJWQJ2EF7EX2PCRAFN4H4ZPO77WB6RHXEHMJT": ("Coinbase Withdrawals", "cex"),
    "GAU5RIRH2V4OQZMUWZ64WCZD4KHJ5RJ2NGTYGDVPUVKRRVXDSZU3IFTL": ("Coinbase Custody", "cex"),
    "GAUKMQKGMYTYEUDQXBZAV4FDH7OCK6EXLR726YKWV3XQOXMNUVQKXXBK": ("Coinbase Cold", "cex"),
    "GA5XIGA5C7QTPTWXQHY6MCJRMTRZDOSHR6EFIBNDQTCQHG262N4GGKTM": ("Kraken", "cex"),
    "GAQZU7Y7GB3E4XOA3ZXEZDOTIEIWQRYOAIVJ6STY2YTUQAGZL3GYJCXG": ("Kraken Hot", "cex"),
    "GBBALM76B5OUPOZCMFCNT5PVIFV3WTUYX3VVGC7FMN4ZPQLGCG2C4X3D": ("Kraken Deposits", "cex"),
    "GA3NTBDIKQVDDM6ZDKJLGXJFESWJ636AGRIW34RH5WL24LUMX3YASKX2": ("Bitstamp", "cex"),
    "GDT7ARDYZRBXXYOCSQ3MUMISTITSSRWZI6KR2A5L5Q3KB4QIZHGYMTIH": ("Bybit", "cex"),
    "GAW4E6NGM4NPNX2LO2BKDPCCTUX3FJLKWHPU4VQPGBIBQGD6JTVF5C7C": ("Upbit", "cex"),
    "GAGL7APMF7BZT6AVGNLBXKCMEHHLKPOL6PADWSLWFVYULGHPQQSIUU2W": ("Upbit Cold Storage", "cex"),
    "GB74KSRBBV4HPPGJCXHN54VEHKWW5DYV2EKBQJAU7TO5NQFMCG2736YX": ("Upbit Withdrawals", "cex"),
    # Soroban DeFi Protocols & Contracts
    "CA4HEQTL2WPEUYKYKCDOHCDNIV4QHNJ7EL4J4NQ6VADP7SYHVRYZ7AW2": ("SoroSwap Protocol", "defi"),
    "CA2TZIB56KYKD46F7IFBF6XPO5TDNK6N2U6BRTGZ5AF4WUSBN6BKZMGF": ("SoroSwap Pool", "defi"),
    "GDJEHTBE6ZHUXSWFI642DCGLUOECLHPF3KSXHPXTSTJ7E3JF6MQ5EZYY": ("Blend Protocol", "defi"),
    "CAE7QVOMBLZ53CDRGK3UNRRHG5EZ5NQA7HHTFASEMYBWHG6MDFZTYHXC": ("Blend Lending Pool", "defi"),
    "CA242XKXANKC46P53M355OPYWMHWPPTKQM5T5DNMOBWJMHOWDLNPJTN4": ("Aquarius AMM Pool", "defi"),
    "CDEXKHTLZ24O7OIKNCUMA6I4KFINHOQQAHZ3RNYUH3THVKAFDLOGAXIS": ("AXIS DEX", "defi"),
    # Sentinel symbolic endpoints
    "MINT_TREASURY": ("Issuer Mint Treasury", "issuer"),
    "BURN_ZERO": ("Token Burn Sink", "issuer"),
}

STABLECOINS = {"USDC", "EURC", "PYUSD", "EURT", "USD"}
RWA_ASSETS = {"BENJI", "OUSG", "USDY"}


def short_stellar_addr(addr: str) -> str:
    if len(addr) <= 14:
        return addr
    return f"{addr[:6]}...{addr[-5:]}"


def _classify_tags(tags: List[str]) -> str:
    tag_set = {t.lower() for t in tags}
    if "exchange" in tag_set:
        return "cex"
    if "custodian" in tag_set:
        return "custodian"
    if "issuer" in tag_set or "anchor" in tag_set:
        return "issuer"
    if "defi" in tag_set:
        return "defi"
    if "infra" in tag_set:
        return "bridge"
    return "unknown"


class StellarIntelligenceAnalyzer:
    """Entity resolution (static + Stellar Expert cache), deterministic intent analysis, and Gemini/OpenAI LLM."""

    def __init__(
        self,
        *,
        storage: Optional[Storage] = None,
        enable_expert_lookup: bool = True,
        gemini_api_key: str = "",
        gemini_model: str = "gemini-2.0-flash",
        llm_api_base: str = "",
        llm_api_key: str = "",
        llm_model: str = "gpt-4o-mini",
    ) -> None:
        self.storage = storage
        self.enable_expert_lookup = enable_expert_lookup
        self.gemini_api_key = gemini_api_key.strip()
        self.gemini_model = gemini_model.strip() or "gemini-2.0-flash"
        self.llm_api_base = llm_api_base.rstrip("/")
        self.llm_api_key = llm_api_key.strip()
        self.llm_model = llm_model.strip() or "gpt-4o-mini"
        self._mem_cache: Dict[str, Optional[Tuple[str, str]]] = {}

    def resolve_address_sync(
        self,
        address: str,
        watchlist: Optional[Dict[str, str]] = None,
    ) -> EntityInfo:
        """Fast synchronous entity resolution from watchlist -> static registry -> local cache."""
        if watchlist and address in watchlist:
            known = KNOWN_STELLAR_ENTITIES.get(address)
            cat = known[1] if known else "watched"
            return EntityInfo(
                address=address,
                label=f"★ {watchlist[address]}",
                category=cat,
                is_known=True,
                is_watched=True,
            )

        known = KNOWN_STELLAR_ENTITIES.get(address)
        if known:
            return EntityInfo(address=address, label=known[0], category=known[1], is_known=True)

        if address in self._mem_cache and self._mem_cache[address] is not None:
            name, cat = self._mem_cache[address]  # type: ignore[misc]
            return EntityInfo(address=address, label=name, category=cat, is_known=True)

        if self.storage is not None:
            cached = self.storage.get_cached_entity(address)
            if cached:
                name, cat, _ = cached
                self._mem_cache[address] = (name, cat)
                if name != "__UNKNOWN__":
                    return EntityInfo(address=address, label=name, category=cat, is_known=True)

        cat = "contract" if address.startswith("C") else "unknown"
        return EntityInfo(address=address, label=short_stellar_addr(address), category=cat, is_known=False)

    async def resolve_address(
        self,
        address: str,
        watchlist: Optional[Dict[str, str]] = None,
        *,
        network: str = "mainnet",
        session: Optional[aiohttp.ClientSession] = None,
    ) -> EntityInfo:
        """Resolve address with optional live lookup against Stellar Expert Public Directory."""
        info = self.resolve_address_sync(address, watchlist)
        if info.is_known or not self.enable_expert_lookup or network != "mainnet":
            return info
        if address in self._mem_cache:
            return info
        if not (address.startswith("G") or address.startswith("C")):
            return info

        url = f"https://api.stellar.expert/explorer/public/directory/{address}"
        owns = session is None
        client = session or aiohttp.ClientSession()
        try:
            async with client.get(url, timeout=aiohttp.ClientTimeout(total=3.5)) as resp:
                if resp.status == 200:
                    data = await resp.json(content_type=None)
                    name = str(data.get("name") or "").strip()
                    tags = list(data.get("tags") or [])
                    if name and "unsafe" not in tags and "malicious" not in tags:
                        cat = _classify_tags(tags)
                        self._mem_cache[address] = (name, cat)
                        if self.storage is not None:
                            self.storage.cache_entity(address, name, cat, tags)
                        return EntityInfo(address=address, label=name, category=cat, is_known=True)
                self._mem_cache[address] = None
                if self.storage is not None:
                    self.storage.cache_entity(address, "__UNKNOWN__", "unknown", [])
        except Exception as exc:
            logger.debug("Stellar Expert directory lookup skipped for %s: %s", address[:8], exc)
        finally:
            if owns:
                await client.close()
        return info

    def assess_severity(self, event: StellarEvent) -> str:
        """Classify alert severity: CRITICAL | HIGH | MEDIUM | INFO."""
        if event.event_type in {"issuer_clawback", "soroban_sac_clawback"}:
            return "CRITICAL"
        usd = event.usd_estimate or 0.0
        if event.is_rwa and usd >= 250_000:
            return "CRITICAL"
        if usd >= 1_000_000 or event.watched_hit:
            return "HIGH"
        if usd >= 100_000 or event.source_layer == "soroban":
            return "MEDIUM"
        return "INFO"

    def analyze_deterministic(
        self,
        event: StellarEvent,
        from_info: EntityInfo,
        to_info: EntityInfo,
    ) -> str:
        """Produce crisp, Stellar-native flow-intent analysis without external API dependencies."""
        sym = event.asset_code.upper()
        is_stable = sym in STABLECOINS
        fc, tc = from_info.category, to_info.category

        if event.event_type in {"issuer_clawback", "soroban_sac_clawback"}:
            return (
                f"Regulated-asset CLAWBACK of {event.amount:,.2f} {event.asset_code} "
                f"from {from_info.label} by {to_info.label} — immediate compliance/freeze alert."
            )

        if event.event_type == "soroban_sac_mint":
            return (
                f"Soroban SAC MINT: {event.amount:,.2f} {event.asset_code} newly minted "
                f"into {to_info.label} — expanding on-chain supply."
            )

        if event.event_type == "soroban_sac_burn":
            return (
                f"Soroban SAC BURN: {event.amount:,.2f} {event.asset_code} burned "
                f"from {from_info.label} — institutional redemption or supply contraction."
            )

        if event.event_type == "path_payment":
            ex = event.extra
            sold_s = str(ex.get("sold_symbol", "?"))
            sold_a = float(ex.get("sold_amount", 0.0))
            bought_s = str(ex.get("bought_symbol", "?"))
            bought_a = float(ex.get("bought_amount", 0.0))
            if sold_s.upper() in STABLECOINS and bought_s.upper() not in STABLECOINS:
                return f"SDEX whale accumulation: swapped {sold_a:,.2f} {sold_s} -> {bought_a:,.2f} {bought_s}."
            if bought_s.upper() in STABLECOINS and sold_s.upper() not in STABLECOINS:
                return f"SDEX whale distribution: sold {sold_a:,.2f} {sold_s} -> {bought_a:,.2f} {bought_s}."
            return f"Large Stellar Path Payment routing {sold_a:,.2f} {sold_s} -> {bought_a:,.2f} {bought_s}."

        if event.event_type == "lp_event":
            action = "added liquidity to" if event.extra.get("op_type") == "liquidity_pool_deposit" else "withdrew liquidity from"
            return f"Native Stellar AMM whale {action} pool ({event.extra.get('legs', '')})."

        # RWA-specific intelligence (e.g. Franklin Templeton BENJI)
        if event.is_rwa or sym in RWA_ASSETS:
            return (
                f"Institutional RWA movement ({event.asset_code}): {event.amount:,.2f} shares "
                f"between {from_info.label} and {to_info.label} — treasury allocation / fund settlement."
            )

        if fc == "bridge" or tc == "bridge":
            return f"Cross-chain bridge settlement via {from_info.label if fc == 'bridge' else to_info.label} (CCTP / AllBridge flow)."

        if fc == "issuer" or tc == "issuer":
            return f"Direct regulated issuer treasury flow ({from_info.label} -> {to_info.label}) — watch mint/redemption liquidity."

        if fc == "cex" and tc == "cex":
            return f"Inter-exchange / internal CEX rebalancing ({from_info.label} -> {to_info.label}) — neutral signal."

        if tc == "cex":
            if is_stable:
                return f"Stablecoin inflow to {to_info.label} — potential dry-powder buying pressure."
            return f"Large {event.asset_code} inflow to {to_info.label} — monitor for potential sell pressure."

        if fc == "cex":
            if is_stable:
                return f"Stablecoin outflow from {from_info.label} — capital rotating on-chain or off-ramping."
            return f"Large {event.asset_code} withdrawal from {from_info.label} — bullish cold-storage accumulation."

        if event.source_layer == "soroban" or fc in {"defi", "contract"} or tc in {"defi", "contract"}:
            return (
                f"Soroban smart-contract settlement ({from_info.label} -> {to_info.label}): "
                f"{event.amount:,.2f} {event.asset_code} via SAC contract."
            )

        return (
            f"Whale wallet-to-wallet {event.asset_code} transfer ({from_info.label} -> {to_info.label}) "
            f"— likely OTC block settlement or institutional custody rotation."
        )

    async def maybe_ai_insight(
        self,
        base_insight: str,
        context_summary: str,
        *,
        session: Optional[aiohttp.ClientSession] = None,
    ) -> str:
        """Optionally enrich deterministic analysis with Gemini or an OpenAI-compatible LLM."""
        if not self.gemini_api_key and not (self.llm_api_base and self.llm_api_key):
            return base_insight

        prompt = (
            "You are a concise Stellar blockchain & RWA risk analyst. "
            "In 1 crisp sentence (max 30 words), explain the market or risk implication of this event. "
            "Do not fabricate numbers.\n\n"
            f"Event: {context_summary}\n"
            f"Baseline assessment: {base_insight}"
        )

        owns = session is None
        client = session or aiohttp.ClientSession()
        try:
            # 1. Prefer Google Gemini API when GEMINI_API_KEY is configured
            if self.gemini_api_key:
                url = (
                    f"https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{self.gemini_model}:generateContent?key={self.gemini_api_key}"
                )
                payload = {
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.2, "maxOutputTokens": 100},
                }
                async with client.post(url, json=payload, timeout=aiohttp.ClientTimeout(total=8)) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        parts = (
                            data.get("candidates", [{}])[0]
                            .get("content", {})
                            .get("parts", [{}])
                        )
                        text = str(parts[0].get("text", "")).strip() if parts else ""
                        if text:
                            return f"{base_insight} | AI (Gemini): {text}"

            # 2. Fallback to OpenAI-compatible endpoint if configured
            if self.llm_api_base and self.llm_api_key:
                url = f"{self.llm_api_base}/chat/completions"
                payload = {
                    "model": self.llm_model,
                    "temperature": 0.2,
                    "max_tokens": 100,
                    "messages": [
                        {"role": "system", "content": "Concise Stellar blockchain analyst (1 sentence, <=30 words)."},
                        {"role": "user", "content": prompt},
                    ],
                }
                headers = {
                    "Authorization": f"Bearer {self.llm_api_key}",
                    "Content-Type": "application/json",
                }
                async with client.post(
                    url, json=payload, headers=headers, timeout=aiohttp.ClientTimeout(total=8)
                ) as resp:
                    if resp.status == 200:
                        data = await resp.json()
                        text = (
                            data.get("choices", [{}])[0]
                            .get("message", {})
                            .get("content", "")
                            .strip()
                        )
                        if text:
                            return f"{base_insight} | AI: {text}"
        except Exception as exc:
            logger.debug("Optional AI enrichment skipped: %s", exc)
        finally:
            if owns:
                await client.close()

        return base_insight
