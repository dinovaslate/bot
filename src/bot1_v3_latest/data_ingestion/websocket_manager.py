from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from datetime import datetime, timezone
import json
import logging
from typing import Awaitable, Callable, Any

import aiohttp
import websockets

from bot1_v3_latest.config import HeliusConfig
from bot1_v3_latest.models import Transaction, TxType

logger = logging.getLogger(__name__)

DEX_PROGRAM_IDS = {
    "675kPX9MHTjS2zt1qLsDVkwQTBppG1uTH1qaJWZTHfr": "RAYDIUM_AMM",
    "whirLbMiicVdio4KfQ7N0xrKDkwraxZhoD9KEtQTqKA": "ORCA_CLMM",
    "SSwpMgqNQFcqTrVida2CHQ8tm6tcQsdCqyZjhxKqw9v": "ORCA_LEGACY",
}
WSOL_MINT = "So11111111111111111111111111111111111111112"


class HeliusTransactionParser:
    """Parses Helius transaction notifications into normalized swap transactions."""

    def parse_transaction(self, raw_dict: dict[str, Any], tracked_ca: str | None = None) -> Transaction | None:
        try:
            value = (((raw_dict.get("params") or {}).get("result") or {}).get("value") or raw_dict.get("value") or raw_dict)
            tx_node = value.get("transaction") or {}
            message = tx_node.get("message") or value.get("message") or {}
            meta = value.get("meta") or {}
            account_keys = _account_keys(message.get("accountKeys") or [])
            if not tracked_ca and not self._has_known_dex(message.get("instructions") or [], account_keys):
                return None
            signature_list = tx_node.get("signatures") or value.get("signatures") or []
            tx_hash = str(signature_list[0] if signature_list else value.get("signature") or "")
            sender = account_keys[0] if account_keys else "unknown"
            if tracked_ca:
                ca = tracked_ca
                owner_changes = self._owner_token_changes(meta, sender)
                token_delta = owner_changes.get(ca, 0.0)
                sol_delta = owner_changes.get(WSOL_MINT, 0.0) or self._native_sol_delta(meta)
            else:
                changes = self._token_changes(meta)
                ca = self._largest_non_sol_token(changes)
                if not ca or ca not in changes:
                    return None
                token_delta = changes[ca]
                sol_delta = changes.get(WSOL_MINT, 0.0) or self._native_sol_delta(meta)
            if not ca:
                return None
            if token_delta == 0 or sol_delta == 0:
                return None
            if token_delta > 0 and sol_delta < 0:
                tx_type = TxType.BUY
                sol_amount = abs(sol_delta)
                token_amount = abs(token_delta)
            elif token_delta < 0 and sol_delta > 0:
                tx_type = TxType.SELL
                sol_amount = abs(sol_delta)
                token_amount = abs(token_delta)
            else:
                return None
            price = sol_amount / token_amount if token_amount > 0 else 0.0
            block_time = value.get("blockTime") or value.get("block_time")
            timestamp_us = int(float(block_time) * 1_000_000) if block_time else int(datetime.now(timezone.utc).timestamp() * 1_000_000)
            return Transaction(
                ca=ca,
                tx_hash=tx_hash,
                timestamp_us=timestamp_us,
                sender=sender,
                tx_type=tx_type,
                amount_in=sol_amount,
                amount_out=token_amount,
                price=price,
                price_impact_pct=float(value.get("priceImpactPct") or value.get("price_impact_pct") or 0.0),
            )
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("Failed to parse Helius tx: %s", exc)
            return None

    @staticmethod
    def _has_known_dex(instructions: list[dict[str, Any]], account_keys: list[str]) -> bool:
        for instruction in instructions:
            program_id = instruction.get("programId")
            index = instruction.get("programIdIndex")
            if program_id in DEX_PROGRAM_IDS:
                return True
            if isinstance(index, int) and 0 <= index < len(account_keys) and account_keys[index] in DEX_PROGRAM_IDS:
                return True
        return False

    @staticmethod
    def _token_changes(meta: dict[str, Any]) -> dict[str, float]:
        pre = _balance_map(meta.get("preTokenBalances") or [])
        post = _balance_map(meta.get("postTokenBalances") or [])
        return {mint: post.get(mint, 0.0) - pre.get(mint, 0.0) for mint in set(pre) | set(post)}

    @staticmethod
    def _owner_token_changes(meta: dict[str, Any], owner: str) -> dict[str, float]:
        pre = _balance_map(meta.get("preTokenBalances") or [], owner=owner)
        post = _balance_map(meta.get("postTokenBalances") or [], owner=owner)
        return {mint: post.get(mint, 0.0) - pre.get(mint, 0.0) for mint in set(pre) | set(post)}

    @staticmethod
    def _largest_non_sol_token(changes: dict[str, float]) -> str | None:
        candidates = {mint: abs(delta) for mint, delta in changes.items() if mint != WSOL_MINT and abs(delta) > 0}
        return max(candidates, key=candidates.get) if candidates else None

    @staticmethod
    def _native_sol_delta(meta: dict[str, Any]) -> float:
        pre = meta.get("preBalances") or []
        post = meta.get("postBalances") or []
        if not pre or not post:
            return 0.0
        return (float(post[0]) - float(pre[0])) / 1_000_000_000


class HeliusWebSocketManager:
    """Tracks CA subscriptions over Helius WebSocket and falls back to HTTP polling after repeated failures."""

    def __init__(self, config: HeliusConfig, parser: HeliusTransactionParser | None = None) -> None:
        self.config = config
        self.parser = parser or HeliusTransactionParser()
        self.callbacks: dict[str, Callable[[str, Transaction], Awaitable[None]]] = {}
        self.ca_mentions: dict[str, set[str]] = defaultdict(set)
        self.ws: Any | None = None
        self.next_request_id = 1
        self.pending_subscription_requests: dict[int, tuple[str, str]] = {}
        self.subscription_to_ca: dict[int, str] = {}
        self.subscribed_mentions: set[str] = set()
        self.inflight_signatures: set[str] = set()
        self.seen_signatures: dict[str, float] = {}
        self.failure_times: deque[float] = deque(maxlen=10)
        self.running = False
        self.connected = False
        self.last_connected_at = 0.0

    def track_ca(self, ca: str, callback: Callable[[str, Transaction], Awaitable[None]], mention_addresses: list[str] | None = None) -> None:
        self.callbacks[ca] = callback
        mentions = {ca, *(mention_addresses or [])}
        self.ca_mentions[ca].update(item for item in mentions if item)
        if self.ws and self.connected:
            asyncio.create_task(self._subscribe_ca_mentions(self.ws, ca))

    def untrack_ca(self, ca: str) -> None:
        self.callbacks.pop(ca, None)
        self.ca_mentions.pop(ca, None)

    async def start(self) -> None:
        self.running = True
        backoff = 1.0
        while self.running:
            try:
                await self._connect_once()
                backoff = 1.0
            except (OSError, TimeoutError, asyncio.TimeoutError, websockets.WebSocketException, RuntimeError, AttributeError) as exc:
                self.connected = False
                logger.warning("Helius websocket disconnected: %s", exc)
                now_ts = datetime.now(timezone.utc).timestamp()
                connected_for = now_ts - self.last_connected_at if self.last_connected_at else 0.0
                self.failure_times.append(now_ts)
                if self._should_http_fallback():
                    await self._http_poll_once()
                reconnect_delay = 1.0 if connected_for >= 10.0 else backoff
                await asyncio.sleep(reconnect_delay)
                backoff = 1.0 if connected_for >= 10.0 else min(backoff * 2.0, self.config.max_reconnect_backoff_sec)

    async def _connect_once(self) -> None:
        api_key = self.config.api_key()
        if not api_key:
            logger.warning("Helius websocket disabled because HELIUS_API_KEY is missing")
            await asyncio.sleep(60)
            return
        url = f"{self.config.websocket_base_url}/?api-key={api_key}"
        try:
            async with websockets.connect(
                url,
                ping_interval=float(self.config.websocket_ping_interval_sec),
                ping_timeout=float(self.config.websocket_ping_timeout_sec),
            ) as ws:
                self.ws = ws
                self.connected = True
                self.last_connected_at = datetime.now(timezone.utc).timestamp()
                self.subscription_to_ca.clear()
                self.pending_subscription_requests.clear()
                self.subscribed_mentions.clear()
                await self._subscribe_all(ws)
                async for message in ws:
                    raw = json.loads(message)
                    await self._handle_ws_message(raw)
        finally:
            self.ws = None
            self.connected = False

    async def _subscribe_all(self, ws: websockets.WebSocketClientProtocol) -> None:
        for ca in list(self.callbacks):
            await self._subscribe_ca_mentions(ws, ca)

    async def _subscribe_ca_mentions(self, ws: websockets.WebSocketClientProtocol, ca: str) -> None:
        for mention in sorted(self.ca_mentions.get(ca) or {ca}):
            await self._subscribe_mention(ws, ca, mention)

    async def _subscribe_mention(self, ws: websockets.WebSocketClientProtocol, ca: str, mention: str) -> None:
        if mention in self.subscribed_mentions:
            return
        request_id = self.next_request_id
        self.next_request_id += 1
        self.pending_subscription_requests[request_id] = (ca, mention)
        request = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "logsSubscribe",
            "params": [{"mentions": [mention]}, {"commitment": "processed"}],
        }
        await ws.send(json.dumps(request))
        self.subscribed_mentions.add(mention)
        logger.info("Helius subscribed to logs mention %s for CA %s", mention, ca)

    async def _handle_ws_message(self, raw: dict[str, Any]) -> None:
        request_id = raw.get("id")
        result = raw.get("result")
        if isinstance(request_id, int) and isinstance(result, int):
            pending = self.pending_subscription_requests.pop(request_id, None)
            ca = pending[0] if pending else None
            if ca:
                self.subscription_to_ca[result] = ca
            return
        if raw.get("method") != "logsNotification":
            return
        params = raw.get("params") or {}
        value = (params.get("result") or {}).get("value") or {}
        if value.get("err"):
            return
        signature = value.get("signature")
        if not signature:
            return
        signature = str(signature)
        self._prune_seen_signatures()
        if signature in self.seen_signatures or signature in self.inflight_signatures:
            return
        ca = self.subscription_to_ca.get(int(params.get("subscription") or 0))
        if not ca or ca not in self.callbacks:
            return
        self.inflight_signatures.add(signature)
        try:
            tx_data = await self._fetch_transaction(signature)
            if not tx_data:
                return
            tx = self.parser.parse_transaction(tx_data, tracked_ca=ca)
            if tx:
                self.seen_signatures[signature] = datetime.now(timezone.utc).timestamp()
                callback = self.callbacks.get(ca)
                if callback is None:
                    return
                await callback(ca, tx)
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            logger.warning("Helius transaction fetch/parse failed for %s: %s", signature, exc)
        finally:
            self.inflight_signatures.discard(signature)

    async def _fetch_transaction(self, signature: str) -> dict[str, Any] | None:
        api_key = self.config.api_key()
        if not api_key:
            return None
        url = f"{self.config.http_base_url}/?api-key={api_key}"
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getTransaction",
            "params": [
                signature,
                {
                    "encoding": "jsonParsed",
                    "commitment": "confirmed",
                    "maxSupportedTransactionVersion": 0,
                },
            ],
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(url, json=payload, timeout=15) as response:
                data = await response.json()
        if data.get("error"):
            raise RuntimeError(str(data["error"]))
        return data.get("result")

    def _prune_seen_signatures(self) -> None:
        now = datetime.now(timezone.utc).timestamp()
        self.seen_signatures = {sig: ts for sig, ts in self.seen_signatures.items() if now - ts < 300}

    def _should_http_fallback(self) -> bool:
        now = datetime.now(timezone.utc).timestamp()
        recent = [ts for ts in self.failure_times if now - ts <= 60]
        return len(recent) > 3

    async def _http_poll_once(self) -> None:
        logger.info("Helius HTTP fallback placeholder active for %s tracked CAs", len(self.callbacks))
        await asyncio.sleep(1)


def _account_keys(items: list[Any]) -> list[str]:
    keys: list[str] = []
    for item in items:
        if isinstance(item, str):
            keys.append(item)
        elif isinstance(item, dict):
            keys.append(str(item.get("pubkey") or item.get("account") or ""))
    return keys


def _balance_map(items: list[dict[str, Any]], owner: str | None = None) -> dict[str, float]:
    result: dict[str, float] = defaultdict(float)
    for item in items:
        if owner is not None and str(item.get("owner") or "") != owner:
            continue
        mint = item.get("mint")
        amount_info = item.get("uiTokenAmount") or {}
        amount = amount_info.get("uiAmount")
        if amount is None:
            amount = float(amount_info.get("amount") or 0) / (10 ** int(amount_info.get("decimals") or 0))
        if mint:
            result[str(mint)] += float(amount or 0)
    return dict(result)
