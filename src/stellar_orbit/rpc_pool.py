"""Resilient async Stellar Horizon & Soroban RPC failover pools with cooldown and URL redaction."""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Callable, Coroutine, Dict, List, Optional, Sequence, TypeVar
from urllib.parse import urlparse

import aiohttp
from stellar_sdk import SorobanServerAsync
from stellar_sdk.client.aiohttp_client import AiohttpClient
from stellar_sdk.soroban_rpc import EventFilter, GetEventsResponse, GetHealthResponse

logger = logging.getLogger(__name__)
T = TypeVar("T")


def mask_endpoint_url(url: str) -> str:
    """Redact API keys or query tokens from RPC/Horizon URLs before logging."""
    parsed = urlparse(url)
    host = parsed.netloc or url
    path_parts = [p for p in parsed.path.split("/") if p]
    if not path_parts:
        return f"{parsed.scheme}://{host}"
    if len(path_parts) == 1:
        return f"{parsed.scheme}://{host}/***"
    return f"{parsed.scheme}://{host}/{path_parts[0]}/***"


@dataclass
class _EndpointState:
    url: str
    masked: str
    consecutive_failures: int = 0
    cooldown_until: float = 0.0
    total_requests: int = 0
    total_errors: int = 0


class HorizonPool:
    """Prioritized async HTTP pool for Stellar Horizon API with automatic failover & retries."""

    def __init__(
        self,
        network_name: str,
        horizon_urls: Sequence[str],
        request_timeout: float = 20.0,
        max_retries_per_endpoint: int = 2,
    ) -> None:
        if not horizon_urls:
            raise ValueError(f"At least one Horizon URL is required for {network_name}")
        self.network_name = network_name
        self.request_timeout = request_timeout
        self.max_retries_per_endpoint = max_retries_per_endpoint
        self._endpoints = [
            _EndpointState(url=u.rstrip("/"), masked=mask_endpoint_url(u)) for u in horizon_urls
        ]
        self._active_idx = 0
        self._session: Optional[aiohttp.ClientSession] = None

    @property
    def active_endpoint_masked(self) -> str:
        return self._endpoints[self._active_idx].masked

    @property
    def active_url(self) -> str:
        return self._endpoints[self._active_idx].url

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                headers={"User-Agent": "stellar-whale-orbit/1.0", "Accept": "application/json"}
            )
        return self._session

    async def close(self) -> None:
        if self._session and not self._session.closed:
            await self._session.close()

    def _ordered_candidates(self) -> List[int]:
        now = time.monotonic()
        ready = [i for i in range(len(self._endpoints)) if self._endpoints[i].cooldown_until <= now]
        cooling = [i for i in range(len(self._endpoints)) if self._endpoints[i].cooldown_until > now]
        if 0 in ready:
            ordered_ready = [0] + [i for i in ready if i != 0]
        else:
            ordered_ready = ready
        cooling.sort(key=lambda i: self._endpoints[i].cooldown_until)
        return ordered_ready + cooling

    async def get_json(self, path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """GET a Horizon JSON resource across the failover pool."""
        session = await self._get_session()
        last_exc: Optional[Exception] = None
        rel = path if path.startswith("/") else f"/{path}"

        for idx in self._ordered_candidates():
            ep = self._endpoints[idx]
            url = f"{ep.url}{rel}"
            for attempt in range(1, self.max_retries_per_endpoint + 1):
                ep.total_requests += 1
                try:
                    async with session.get(
                        url,
                        params=params,
                        timeout=aiohttp.ClientTimeout(total=self.request_timeout),
                    ) as resp:
                        if resp.status == 429:
                            raise RuntimeError("HTTP 429 rate limited")
                        if resp.status >= 500:
                            raise RuntimeError(f"HTTP {resp.status} server error")
                        data = await resp.json(content_type=None)
                        if resp.status >= 400:
                            detail = data.get("detail") or data.get("title") or f"HTTP {resp.status}"
                            raise ValueError(f"Horizon {resp.status}: {detail}")
                        if idx != self._active_idx:
                            logger.info("[%s] Switched active Horizon -> %s", self.network_name, ep.masked)
                        self._active_idx = idx
                        ep.consecutive_failures = 0
                        ep.cooldown_until = 0.0
                        return data
                except ValueError:
                    # 4xx errors (e.g. 404 account/tx not found) should not trigger failover cooldown
                    raise
                except Exception as exc:
                    last_exc = exc
                    ep.consecutive_failures += 1
                    ep.total_errors += 1
                    is_rl = "429" in str(exc) or "rate" in str(exc).lower()
                    logger.warning(
                        "[%s] Horizon %s failed on %s (attempt %d/%d): %s",
                        self.network_name,
                        ep.masked,
                        rel,
                        attempt,
                        self.max_retries_per_endpoint,
                        str(exc)[:200],
                    )
                    if is_rl:
                        ep.cooldown_until = time.monotonic() + min(120.0, 15.0 * ep.consecutive_failures)
                        break
                    if attempt < self.max_retries_per_endpoint:
                        await asyncio.sleep(0.5 * attempt)
            else:
                ep.cooldown_until = time.monotonic() + min(60.0, 10.0 * ep.consecutive_failures)

        raise RuntimeError(f"[{self.network_name}] All Horizon endpoints failed for {rel}: {last_exc}") from last_exc

    async def get_latest_ledger(self) -> int:
        data = await self.get_json("/ledgers", params={"order": "desc", "limit": 1})
        records = data.get("_embedded", {}).get("records", [])
        if not records:
            raise RuntimeError("Horizon returned no ledger records")
        return int(records[0]["sequence"])

    async def get_ledger_operations(self, ledger_seq: int, limit: int = 200) -> List[Dict[str, Any]]:
        """Fetch all operations in a closed Stellar ledger (auto-paginating up to safety cap)."""
        all_ops: List[Dict[str, Any]] = []
        cursor: Optional[str] = None
        for _ in range(5):
            params: Dict[str, Any] = {"limit": limit, "order": "asc", "include_failed": "false"}
            if cursor:
                params["cursor"] = cursor
            data = await self.get_json(f"/ledgers/{ledger_seq}/operations", params=params)
            records = data.get("_embedded", {}).get("records", [])
            if not records:
                break
            all_ops.extend(records)
            if len(records) < limit:
                break
            cursor = records[-1].get("paging_token")
            if not cursor:
                break
        return all_ops

    async def get_account(self, account_id: str) -> Dict[str, Any]:
        return await self.get_json(f"/accounts/{account_id}")

    async def get_transaction(self, tx_hash: str) -> Dict[str, Any]:
        return await self.get_json(f"/transactions/{tx_hash}")

    async def get_transaction_operations(self, tx_hash: str) -> List[Dict[str, Any]]:
        data = await self.get_json(f"/transactions/{tx_hash}/operations", params={"limit": 100})
        return data.get("_embedded", {}).get("records", [])

    def health_summary(self) -> str:
        now = time.monotonic()
        parts: List[str] = []
        for idx, ep in enumerate(self._endpoints):
            marker = "*" if idx == self._active_idx else " "
            status = "OK" if ep.cooldown_until <= now else f"cooldown {int(ep.cooldown_until - now)}s"
            parts.append(f"{marker}{ep.masked} [{status}, req={ep.total_requests}, err={ep.total_errors}]")
        return "; ".join(parts)


class SorobanPool:
    """Prioritized async Soroban RPC pool with failover for smart contract event indexing."""

    def __init__(
        self,
        network_name: str,
        soroban_urls: Sequence[str],
        request_timeout: float = 20.0,
        max_retries_per_endpoint: int = 2,
    ) -> None:
        if not soroban_urls:
            raise ValueError(f"At least one Soroban RPC URL is required for {network_name}")
        self.network_name = network_name
        self.request_timeout = request_timeout
        self.max_retries_per_endpoint = max_retries_per_endpoint
        self._client = AiohttpClient(request_timeout=request_timeout)
        self._endpoints = [
            _EndpointState(url=u.rstrip("/"), masked=mask_endpoint_url(u)) for u in soroban_urls
        ]
        self._servers = [
            SorobanServerAsync(u.rstrip("/"), client=self._client) for u in soroban_urls
        ]
        self._active_idx = 0

    @property
    def active_endpoint_masked(self) -> str:
        return self._endpoints[self._active_idx].masked

    @property
    def active_url(self) -> str:
        return self._endpoints[self._active_idx].url

    async def close(self) -> None:
        await self._client.close()

    def _ordered_candidates(self) -> List[int]:
        now = time.monotonic()
        ready = [i for i in range(len(self._endpoints)) if self._endpoints[i].cooldown_until <= now]
        cooling = [i for i in range(len(self._endpoints)) if self._endpoints[i].cooldown_until > now]
        if 0 in ready:
            ordered_ready = [0] + [i for i in ready if i != 0]
        else:
            ordered_ready = ready
        cooling.sort(key=lambda i: self._endpoints[i].cooldown_until)
        return ordered_ready + cooling

    async def call(
        self,
        op_name: str,
        fn: Callable[[SorobanServerAsync], Coroutine[Any, Any, T]],
    ) -> T:
        last_exc: Optional[Exception] = None
        for idx in self._ordered_candidates():
            ep = self._endpoints[idx]
            srv = self._servers[idx]
            for attempt in range(1, self.max_retries_per_endpoint + 1):
                ep.total_requests += 1
                try:
                    res = await fn(srv)
                    if idx != self._active_idx:
                        logger.info("[%s] Switched active Soroban RPC -> %s", self.network_name, ep.masked)
                    self._active_idx = idx
                    ep.consecutive_failures = 0
                    ep.cooldown_until = 0.0
                    return res
                except Exception as exc:
                    last_exc = exc
                    ep.consecutive_failures += 1
                    ep.total_errors += 1
                    logger.warning(
                        "[%s] Soroban RPC %s failed on %s (attempt %d/%d): %s",
                        self.network_name,
                        ep.masked,
                        op_name,
                        attempt,
                        self.max_retries_per_endpoint,
                        str(exc)[:200],
                    )
                    if "429" in str(exc) or "rate" in str(exc).lower():
                        ep.cooldown_until = time.monotonic() + min(120.0, 15.0 * ep.consecutive_failures)
                        break
                    if attempt < self.max_retries_per_endpoint:
                        await asyncio.sleep(0.5 * attempt)
            else:
                ep.cooldown_until = time.monotonic() + min(60.0, 10.0 * ep.consecutive_failures)

        raise RuntimeError(f"[{self.network_name}] All Soroban RPCs failed for {op_name}: {last_exc}") from last_exc

    async def get_health(self) -> GetHealthResponse:
        return await self.call("getHealth", lambda srv: srv.get_health())

    async def get_events(
        self,
        *,
        start_ledger: Optional[int] = None,
        end_ledger: Optional[int] = None,
        filters: Optional[Sequence[EventFilter]] = None,
        cursor: Optional[str] = None,
        limit: int = 100,
    ) -> GetEventsResponse:
        return await self.call(
            f"getEvents({start_ledger}..{end_ledger})",
            lambda srv: srv.get_events(
                start_ledger=start_ledger,
                end_ledger=end_ledger,
                filters=filters,
                cursor=cursor,
                limit=limit,
            ),
        )

    def health_summary(self) -> str:
        now = time.monotonic()
        parts: List[str] = []
        for idx, ep in enumerate(self._endpoints):
            marker = "*" if idx == self._active_idx else " "
            status = "OK" if ep.cooldown_until <= now else f"cooldown {int(ep.cooldown_until - now)}s"
            parts.append(f"{marker}{ep.masked} [{status}, req={ep.total_requests}, err={ep.total_errors}]")
        return "; ".join(parts)
