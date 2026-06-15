from __future__ import annotations

from datetime import datetime, timezone
import logging
from typing import Any

import aiohttp

from bot1_v3_latest.config import GoPlusConfig
from bot1_v3_latest.models import DexScreenerPair

logger = logging.getLogger(__name__)


class DexScreenerFetcher:
    """Fetches pair metadata from DexScreener and Solana token security from GoPlus."""

    def __init__(self, goplus_config: GoPlusConfig | None = None) -> None:
        self.goplus_config = goplus_config or GoPlusConfig()

    async def fetch_pair(self, ca: str) -> DexScreenerPair | None:
        url = f"https://api.dexscreener.com/latest/dex/tokens/{ca}"
        for attempt in range(3):
            try:
                async with aiohttp.ClientSession() as session:
                    async with session.get(url, timeout=15) as response:
                        if response.status >= 300:
                            raise RuntimeError(f"HTTP {response.status}")
                        data = await response.json()
                pairs = data.get("pairs") or []
                if not pairs:
                    return None
                pair = max(pairs, key=_pair_selection_score)
                raw_liquidity = float((pair.get("liquidity") or {}).get("usd") or 0)
                market_cap = float(pair.get("marketCap") or pair.get("fdv") or 0)
                liquidity = raw_liquidity if raw_liquidity > 0 else _pumpfun_effective_liquidity(pair, market_cap)
                return DexScreenerPair(
                    ca=ca,
                    pair_address=str(pair.get("pairAddress") or ""),
                    liquidity_usd=liquidity,
                    market_cap_usd=market_cap,
                    price_usd=float(pair.get("priceUsd") or 0),
                    volume_24h_usd=float((pair.get("volume") or {}).get("h24") or 0),
                    pair_created_at=_millis_to_datetime(pair.get("pairCreatedAt")),
                    creator_wallet=(pair.get("info") or {}).get("creator"),
                    renounced=bool((pair.get("info") or {}).get("renounced", False)),
                    dex_id=pair.get("dexId"),
                    url=pair.get("url"),
                )
            except (aiohttp.ClientError, TimeoutError, ValueError, RuntimeError) as exc:
                logger.warning("DexScreener fetch failed for %s attempt %s: %s", ca, attempt + 1, exc)
                if attempt < 2:
                    await _sleep(2)
        return None

    async def check_honeypot_goplus(self, ca: str) -> float:
        url = f"https://api.gopluslabs.io/api/v1/token_security/solana?contract_addresses={ca}"
        headers = {}
        if self.goplus_config.app_key():
            headers["X-API-KEY"] = self.goplus_config.app_key() or ""
        if self.goplus_config.app_secret():
            headers["X-API-SECRET"] = self.goplus_config.app_secret() or ""
        try:
            async with aiohttp.ClientSession(headers=headers) as session:
                async with session.get(url, timeout=15) as response:
                    if response.status >= 300:
                        raise RuntimeError(f"HTTP {response.status}")
                    data = await response.json()
            result = data.get("result") or {}
            token_data = result.get(ca) or next(iter(result.values()), {}) if isinstance(result, dict) else {}
            if str(token_data.get("is_honeypot", "0")) == "1":
                return 0.8
            suspicious_fields = ["can_take_back_ownership", "is_blacklisted", "is_proxy", "cannot_sell_all"]
            if any(str(token_data.get(field, "0")) == "1" for field in suspicious_fields):
                return 0.3
            return 0.0
        except (aiohttp.ClientError, TimeoutError, ValueError, RuntimeError) as exc:
            logger.warning("GoPlus honeypot check failed for %s: %s", ca, exc)
            return 0.1


def _millis_to_datetime(value: Any) -> datetime:
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(float(value) / 1000.0, tz=timezone.utc)
    return datetime.now(timezone.utc)


def _pair_selection_score(pair: dict[str, Any]) -> tuple[int, float]:
    raw_liquidity = float((pair.get("liquidity") or {}).get("usd") or 0)
    market_cap = float(pair.get("marketCap") or pair.get("fdv") or 0)
    effective = raw_liquidity if raw_liquidity > 0 else _pumpfun_effective_liquidity(pair, market_cap)
    # Prefer real pool liquidity over pumpfun virtual/fallback liquidity when both exist.
    return (1 if raw_liquidity > 0 else 0, effective)


def _pumpfun_effective_liquidity(pair: dict[str, Any], market_cap: float) -> float:
    dex_id = str(pair.get("dexId") or "").lower()
    price = float(pair.get("priceUsd") or 0)
    if dex_id == "pumpfun" and market_cap > 0 and price > 0:
        return market_cap
    return 0.0


async def _sleep(seconds: float) -> None:
    import asyncio
    await asyncio.sleep(seconds)
