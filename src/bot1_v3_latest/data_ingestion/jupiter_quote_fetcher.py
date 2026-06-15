from __future__ import annotations

import asyncio
from dataclasses import dataclass
import base64
import logging
import math
from typing import Any

import aiohttp

from bot1_v3_latest.config import HeliusConfig, JupiterConfig

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class JupiterPaperQuote:
    """Executable paper quote normalized to USD accounting values."""

    side: str
    input_mint: str
    output_mint: str
    input_amount: float
    output_amount: float
    effective_price_usd: float
    expected_output_amount: float
    slippage_bps: int
    price_impact_pct: float
    route_labels: list[str]
    source: str
    other_amount_threshold: float | None = None

    def to_payload(self) -> dict[str, Any]:
        payload = {
            "side": self.side,
            "inputMint": self.input_mint,
            "outputMint": self.output_mint,
            "inputAmount": self.input_amount,
            "outputAmount": self.output_amount,
            "expectedOutputAmount": self.expected_output_amount,
            "effectivePriceUsd": self.effective_price_usd,
            "slippageBps": self.slippage_bps,
            "priceImpactPct": self.price_impact_pct,
            "routeLabels": self.route_labels,
            "source": self.source,
        }
        if self.other_amount_threshold is not None:
            payload["otherAmountThreshold"] = self.other_amount_threshold
        return payload


class JupiterQuoteFetcher:
    """Fetches Jupiter quotes for paper-only entry and exit accounting."""

    def __init__(self, config: JupiterConfig, helius: HeliusConfig) -> None:
        self.config = config
        self.helius = helius
        self._decimals_cache: dict[str, int] = {
            config.usdc_mint: config.usdc_decimals,
            "So11111111111111111111111111111111111111112": 9,
        }
        self._request_lock = asyncio.Lock()
        self._next_request_at = 0.0
        self._rate_limited_until = 0.0

    async def quote_entry(self, output_mint: str, size_usd: float) -> JupiterPaperQuote | None:
        """Quote USDC -> token and return the worst acceptable fill for paper entry."""
        if not self.config.enabled or size_usd <= 0:
            return None
        amount_raw = int(round(float(size_usd) * 10 ** self.config.usdc_decimals))
        quote = await self._quote_exact_in(self.config.usdc_mint, output_mint, amount_raw)
        if quote is None:
            return None
        token_decimals = await self.token_decimals(output_mint)
        if token_decimals is None:
            logger.warning("Jupiter entry quote skipped; token decimals unavailable mint=%s", output_mint)
            return None
        expected_raw = _positive_int(quote.get("outAmount"))
        threshold_raw = _positive_int(quote.get("otherAmountThreshold")) or expected_raw
        if expected_raw is None or threshold_raw is None:
            return None
        expected_output = expected_raw / 10 ** token_decimals
        threshold_output = threshold_raw / 10 ** token_decimals
        used_raw = min(expected_raw, threshold_raw) if self.config.use_other_amount_threshold_for_paper else expected_raw
        output_amount = used_raw / 10 ** token_decimals
        if output_amount <= 0:
            return None
        source = "JUPITER_QUOTE_USDC_TO_TOKEN_THRESHOLD" if self.config.use_other_amount_threshold_for_paper else "JUPITER_QUOTE_USDC_TO_TOKEN_EXPECTED"
        return JupiterPaperQuote(
            side="ENTRY_USDC_TO_TOKEN",
            input_mint=self.config.usdc_mint,
            output_mint=output_mint,
            input_amount=size_usd,
            output_amount=output_amount,
            expected_output_amount=expected_output,
            effective_price_usd=size_usd / output_amount,
            slippage_bps=int(self.config.slippage_bps),
            price_impact_pct=_float_or_zero(quote.get("priceImpactPct")),
            route_labels=_route_labels(quote),
            source=source,
            other_amount_threshold=threshold_output,
        )

    async def quote_exit(self, input_mint: str, token_amount: float) -> JupiterPaperQuote | None:
        """Quote token -> USDC and return the worst acceptable fill for paper exit."""
        if not self.config.enabled or token_amount <= 0:
            return None
        token_decimals = await self.token_decimals(input_mint)
        if token_decimals is None:
            logger.warning("Jupiter exit quote skipped; token decimals unavailable mint=%s", input_mint)
            return None
        amount_raw = int(math.floor(float(token_amount) * 10 ** token_decimals))
        if amount_raw <= 0:
            return None
        quote = await self._quote_exact_in(input_mint, self.config.usdc_mint, amount_raw)
        if quote is None:
            return None
        expected_raw = _positive_int(quote.get("outAmount"))
        threshold_raw = _positive_int(quote.get("otherAmountThreshold")) or expected_raw
        if expected_raw is None or threshold_raw is None:
            return None
        sold_amount = amount_raw / 10 ** token_decimals
        expected_output_usd = expected_raw / 10 ** self.config.usdc_decimals
        threshold_output_usd = threshold_raw / 10 ** self.config.usdc_decimals
        used_raw = min(expected_raw, threshold_raw) if self.config.use_other_amount_threshold_for_paper else expected_raw
        output_usd = used_raw / 10 ** self.config.usdc_decimals
        if sold_amount <= 0:
            return None
        source = "JUPITER_QUOTE_TOKEN_TO_USDC_THRESHOLD" if self.config.use_other_amount_threshold_for_paper else "JUPITER_QUOTE_TOKEN_TO_USDC_EXPECTED"
        return JupiterPaperQuote(
            side="EXIT_TOKEN_TO_USDC",
            input_mint=input_mint,
            output_mint=self.config.usdc_mint,
            input_amount=sold_amount,
            output_amount=output_usd,
            expected_output_amount=expected_output_usd,
            effective_price_usd=output_usd / sold_amount if output_usd > 0 else 0.0,
            slippage_bps=int(self.config.slippage_bps),
            price_impact_pct=_float_or_zero(quote.get("priceImpactPct")),
            route_labels=_route_labels(quote),
            source=source,
            other_amount_threshold=threshold_output_usd,
        )

    async def token_decimals(self, mint: str) -> int | None:
        if mint in self._decimals_cache:
            return self._decimals_cache[mint]
        api_key = self.helius.api_key()
        if not api_key:
            return None
        url = f"{self.helius.http_base_url.rstrip('/')}/?api-key={api_key}"
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [mint, {"encoding": "base64"}],
        }
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.config.timeout_sec)) as session:
                async with session.post(url, json=body) as response:
                    if response.status >= 300:
                        logger.warning("Helius mint decimals lookup failed status=%s mint=%s", response.status, mint)
                        return None
                    data = await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            logger.warning("Helius mint decimals lookup failed mint=%s error=%s", mint, exc)
            return None
        encoded = (((data.get("result") or {}).get("value") or {}).get("data") or [None])[0]
        if not encoded:
            return None
        try:
            raw = base64.b64decode(encoded)
        except (TypeError, ValueError):
            return None
        if len(raw) <= 44:
            return None
        decimals = int(raw[44])
        self._decimals_cache[mint] = decimals
        return decimals

    async def _quote_exact_in(self, input_mint: str, output_mint: str, amount_raw: int) -> dict[str, Any] | None:
        if amount_raw <= 0:
            return None
        params = {
            "inputMint": input_mint,
            "outputMint": output_mint,
            "amount": str(int(amount_raw)),
            "slippageBps": str(int(self.config.slippage_bps)),
            "swapMode": "ExactIn",
            "restrictIntermediateTokens": str(bool(self.config.restrict_intermediate_tokens)).lower(),
        }
        headers = {"Accept": "application/json"}
        api_key = self.config.api_key()
        if api_key:
            headers["x-api-key"] = api_key
        async with self._request_lock:
            loop = asyncio.get_running_loop()
            wait_until = max(self._next_request_at, self._rate_limited_until)
            wait_sec = wait_until - loop.time()
            if wait_sec > 0:
                await asyncio.sleep(wait_sec)
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.config.timeout_sec)) as session:
                    async with session.get(self.config.quote_url, params=params, headers=headers) as response:
                        if response.status >= 300:
                            body = await response.text()
                            if response.status == 429:
                                self._rate_limited_until = loop.time() + max(0.0, float(self.config.rate_limit_cooldown_sec))
                            logger.warning(
                                "Jupiter quote failed status=%s input=%s output=%s body=%s",
                                response.status,
                                input_mint,
                                output_mint,
                                body[:240],
                            )
                            return None
                        data = await response.json()
            except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
                logger.warning("Jupiter quote failed input=%s output=%s error=%s", input_mint, output_mint, exc)
                return None
            finally:
                self._next_request_at = loop.time() + max(0.0, float(self.config.min_request_interval_sec))
        return data if isinstance(data, dict) else None


def _positive_int(value: object) -> int | None:
    try:
        number = int(str(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _float_or_zero(value: object) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _route_labels(quote: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for item in quote.get("routePlan") or []:
        if not isinstance(item, dict):
            continue
        swap_info = item.get("swapInfo") or {}
        if not isinstance(swap_info, dict):
            continue
        label = swap_info.get("label") or swap_info.get("ammKey")
        if label:
            labels.append(str(label))
    return labels
