from __future__ import annotations

from datetime import datetime, timezone
import asyncio
import html
import json
import logging
import os
from pathlib import Path
import re
from typing import Any, Awaitable, Callable

import aiohttp

from bot1_v3_latest.config import TelegramConfig
from bot1_v3_latest.models import SignalEvent

logger = logging.getLogger(__name__)
SOLANA_CA_PATTERN = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b")
SUPPORTED_COMMANDS = {"/start", "/status", "/inspect", "/equity", "/review"}


class TelegramCallScraperAdapter:
    """Wraps an existing scraper, Bot API updates, and public preview scraping for Telegram calls."""

    def __init__(self, config: TelegramConfig, existing_scraper: object | None = None) -> None:
        self.config = config
        self.existing = existing_scraper
        self.token = config.bot_token()
        self.offset = 0
        self.seen: dict[str, float] = {}
        self.seen_public_posts: set[str] = self._load_seen_public_posts()
        self.public_preview_primed = not config.ignore_existing_on_start
        self.command_handler: Callable[[str, dict[str, Any]], Awaitable[str | None]] | None = None
        self.running = False
        self.connected = False

    def set_command_handler(self, handler: Callable[[str, dict[str, Any]], Awaitable[str | None]]) -> None:
        self.command_handler = handler

    async def start(self, on_signal_callback: Callable[[SignalEvent], Awaitable[None]]) -> None:
        if self.existing and hasattr(self.existing, "start"):
            result = self.existing.start(lambda message: self._handle_existing(message, on_signal_callback))
            if hasattr(result, "__await__"):
                await result
            return
        await self._poll_loop(on_signal_callback)

    async def _handle_existing(self, message: object, callback: Callable[[SignalEvent], Awaitable[None]]) -> None:
        signal = self.normalize_existing_message(message)
        if signal:
            await callback(signal)

    def normalize_existing_message(self, message: object) -> SignalEvent | None:
        text = str(getattr(message, "text", None) or getattr(message, "raw_text", None) or getattr(message, "caption", None) or message or "")
        ca = extract_first_ca(text)
        if not ca:
            return None
        return SignalEvent(
            ca=ca,
            source=str(getattr(message, "source", None) or getattr(message, "channelUsername", None) or "existing_telegram_scraper"),
            raw_text=text,
            timestamp=getattr(message, "timestamp", None) or datetime.now(timezone.utc),
            message_id=getattr(message, "message_id", None) or getattr(message, "messageId", None),
        )

    async def _poll_loop(self, callback: Callable[[SignalEvent], Awaitable[None]]) -> None:
        self.running = True
        if self.config.ignore_existing_on_start:
            await self._prime_existing()
        while self.running:
            ok = False
            try:
                if self.token:
                    await self._poll_once(callback)
                await self._poll_public_previews(callback)
                ok = True
            except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError, RuntimeError, ValueError) as exc:
                logger.warning("Telegram polling failed: %s", exc)
            self.connected = ok
            await _sleep(self.config.poll_interval_sec)

    async def _prime_existing(self) -> None:
        """Mark currently visible Telegram updates/posts as seen so only fresh calls are emitted."""
        try:
            if self.token:
                await self._prime_bot_api_updates()
            await self._prime_public_previews()
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError, RuntimeError, ValueError) as exc:
            logger.warning("Telegram fresh-start priming failed: %s", exc)

    async def _prime_bot_api_updates(self) -> None:
        url = f"https://api.telegram.org/bot{self.token}/getUpdates"
        async with aiohttp.ClientSession() as session:
            async with session.get(url, params={"timeout": 0}, timeout=15) as response:
                data = await response.json()
        if data.get("ok") and data.get("result"):
            self.offset = max(int(update["update_id"]) for update in data["result"]) + 1

    async def _prime_public_previews(self) -> None:
        usernames = [item.lower().lstrip("@") for item in self.config.source_channel_usernames]
        for username in usernames:
            posts = await self._fetch_public_preview_posts(username)
            for post in posts:
                self._remember_public_post(username, post, save=False)
        self.public_preview_primed = True
        self._save_seen_public_posts()

    async def _poll_once(self, callback: Callable[[SignalEvent], Awaitable[None]]) -> None:
        url = f"https://api.telegram.org/bot{self.token}/getUpdates"
        params = {"offset": self.offset, "timeout": 0, "allowed_updates": '["channel_post","edited_channel_post","message"]'}
        async with aiohttp.ClientSession() as session:
            async with session.get(url, params=params, timeout=15) as response:
                data = await response.json()
        if not data.get("ok"):
            raise RuntimeError("Telegram getUpdates returned not ok")
        for update in data.get("result", []):
            self.offset = max(self.offset, int(update["update_id"]) + 1)
            post = update.get("channel_post") or update.get("edited_channel_post") or update.get("message") or {}
            text = post.get("text") or post.get("caption") or ""
            if await self._handle_command_message(text, post):
                continue
            if not self._matches_source(post.get("chat") or {}):
                continue
            await self._emit_text_candidates(
                text=text,
                source=str((post.get("chat") or {}).get("username") or (post.get("chat") or {}).get("id") or "telegram"),
                message_id=post.get("message_id"),
                timestamp=datetime.fromtimestamp(post.get("date", 0), tz=timezone.utc) if post.get("date") else datetime.now(timezone.utc),
                callback=callback,
            )

    async def _poll_public_previews(self, callback: Callable[[SignalEvent], Awaitable[None]]) -> None:
        usernames = [item.lower().lstrip("@") for item in self.config.source_channel_usernames]
        if not usernames:
            return
        for username in usernames:
            posts = await self._fetch_public_preview_posts(username)
            if not self.public_preview_primed:
                for post in posts:
                    self._remember_public_post(username, post, save=False)
                self.public_preview_primed = True
                self._save_seen_public_posts()
                continue
            for post in posts[-max(1, int(self.config.public_preview_posts_per_cycle)):]:
                if self._public_post_seen(username, post):
                    continue
                self._remember_public_post(username, post)
                await self._emit_text_candidates(
                    text=str(post.get("text") or ""),
                    source=username,
                    message_id=post.get("message_id") or post.get("messageId"),
                    timestamp=_coerce_datetime(post.get("timestamp") or post.get("date")),
                    callback=callback,
                    candidate_cas=post.get("token_cas") or post.get("tokenCas"),
                    metadata={"transport": post.get("transport") or "PUBLIC_WEB_PREVIEW"},
                )

    async def _fetch_public_preview_posts(self, username: str) -> list[dict]:
        if self.config.use_old_public_preview_bridge:
            try:
                return await self._fetch_old_bridge_public_preview_posts(username)
            except (OSError, RuntimeError, ValueError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
                logger.warning("Old Telegram public preview bridge failed for %s, using Python fallback: %s", username, exc)
        async with aiohttp.ClientSession() as session:
            return await fetch_public_preview_posts(session, username)

    async def _fetch_old_bridge_public_preview_posts(self, username: str) -> list[dict]:
        script = _resolve_path(self.config.old_scraper_bridge_script)
        old_repo = _resolve_path(self.config.old_repo_path)
        env = os.environ.copy()
        env["OBSIDIAN_REPO_PATH"] = str(old_repo)
        env["TELEGRAM_BRIDGE_TIMEOUT_MS"] = str(int(self.config.old_bridge_timeout_sec * 1000))
        process = await asyncio.create_subprocess_exec(
            "node",
            str(script),
            username,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
        )
        stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=self.config.old_bridge_timeout_sec + 5)
        if process.returncode != 0:
            raise RuntimeError(_decode_process_error(stderr, stdout))
        data = json.loads(stdout.decode("utf-8") or "{}")
        if not data.get("ok"):
            raise RuntimeError(str(data.get("error") or "old Telegram scraper bridge returned not ok"))
        return list(data.get("posts") or [])

    async def _emit_text_candidates(
        self,
        text: str,
        source: str,
        message_id: int | str | None,
        timestamp: datetime,
        callback: Callable[[SignalEvent], Awaitable[None]],
        candidate_cas: list[str] | None = None,
        metadata: dict | None = None,
    ) -> None:
        candidates = candidate_cas if candidate_cas else SOLANA_CA_PATTERN.findall(text)
        for ca in _dedupe_candidates(candidates):
            if self._dedup(ca):
                try:
                    await callback(SignalEvent(ca=ca, source=source, raw_text=text, timestamp=timestamp, message_id=message_id, metadata=metadata or {}))
                except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError, RuntimeError, ValueError) as exc:
                    logger.warning("Telegram signal callback failed for %s from %s: %s", ca, source, exc)

    def _matches_source(self, chat: dict) -> bool:
        if not self.config.source_channel_ids and not self.config.source_channel_usernames:
            return True
        chat_id = str(chat.get("id") or "")
        username = str(chat.get("username") or "").lower()
        return chat_id in {str(item) for item in self.config.source_channel_ids} or username in {item.lower().lstrip("@") for item in self.config.source_channel_usernames}

    def _dedup(self, ca: str) -> bool:
        now = datetime.now(timezone.utc).timestamp()
        self.seen = {key: ts for key, ts in self.seen.items() if now - ts < 600}
        if ca in self.seen:
            return False
        self.seen[ca] = now
        return True

    async def _handle_command_message(self, text: str, post: dict[str, Any]) -> bool:
        command = str(text or "").strip().split(maxsplit=1)[0].lower()
        if command.split("@", 1)[0] not in SUPPORTED_COMMANDS:
            return False
        chat_id = (post.get("chat") or {}).get("id")
        if chat_id is None:
            return True
        if not self.command_handler:
            await self._reply_to_chat(chat_id, "BOT1 v3.1 is running, but command handler is not attached.")
            return True
        try:
            reply = await self.command_handler(command, post)
            if reply:
                await self._reply_to_chat(chat_id, reply)
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError, RuntimeError, ValueError) as exc:
            logger.warning("Telegram command handling failed: %s", exc)
            await self._reply_to_chat(chat_id, f"BOT1 command failed: {exc}")
        return True

    async def _reply_to_chat(self, chat_id: int | str, text: str) -> None:
        if not self.token:
            logger.warning("Telegram command reply skipped because token is not configured")
            return
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        data = {
            "chat_id": str(chat_id),
            "text": str(text)[:3900],
            "disable_web_page_preview": "true",
        }
        async with aiohttp.ClientSession() as session:
            async with session.post(url, data=data, timeout=15) as response:
                if response.status >= 300:
                    body = await response.text()
                    raise RuntimeError(f"Telegram command reply failed HTTP {response.status}: {body[:300]}")

    def _public_post_seen(self, username: str, post: dict) -> bool:
        return _post_key(username, post) in self.seen_public_posts

    def _remember_public_post(self, username: str, post: dict, save: bool = True) -> None:
        post_key = _post_key(username, post)
        if post_key.endswith("/None"):
            return
        self.seen_public_posts.add(post_key)
        if len(self.seen_public_posts) > 5000:
            self.seen_public_posts = set(sorted(self.seen_public_posts)[-5000:])
        if save:
            self._save_seen_public_posts()

    def _load_seen_public_posts(self) -> set[str]:
        path = _resolve_path(self.config.seen_posts_path)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return {str(item) for item in data.get("posts", [])}
        except FileNotFoundError:
            return set()
        except (OSError, json.JSONDecodeError, TypeError) as exc:
            logger.warning("Telegram seen-post state could not be loaded from %s: %s", path, exc)
            return set()

    def _save_seen_public_posts(self) -> None:
        path = _resolve_path(self.config.seen_posts_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"version": 1, "posts": sorted(self.seen_public_posts)[-5000:]}
            path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            logger.warning("Telegram seen-post state could not be saved to %s: %s", path, exc)


async def fetch_public_preview_posts(session: aiohttp.ClientSession, username: str) -> list[dict]:
    url = f"https://t.me/s/{username}"
    async with session.get(url, timeout=15) as response:
        if response.status >= 300:
            raise RuntimeError(f"Telegram public preview returned HTTP {response.status}")
        text = await response.text()
    return parse_public_preview(text, username)


def parse_public_preview(page_html: str, username: str) -> list[dict]:
    escaped = re.escape(username)
    blocks = re.findall(rf'data-post="{escaped}/[\s\S]*?(?=data-post="{escaped}/|$)', page_html)
    posts: list[dict] = []
    for block in blocks:
        post_id = _match(block, rf'^data-post="{escaped}/(\d+)"')
        body = _match(block, r'<div class="tgme_widget_message_text[^\"]*"[^>]*>([\s\S]*?)</div>') or ""
        published_at = _match(block, r'<time[^>]+datetime="([^"]+)"')
        if not post_id:
            continue
        embedded_cas = " ".join(extract_token_cas_from_block(block))
        full_text = "\n".join(part for part in [decode_html(strip_tags(body)), embedded_cas] if part)
        posts.append({
            "message_id": post_id,
            "timestamp": _parse_datetime(published_at),
            "text": full_text,
        })
    return posts


def extract_first_ca(text: str) -> str | None:
    match = SOLANA_CA_PATTERN.search(text or "")
    return match.group(0) if match else None


def extract_token_cas_from_block(block: str) -> list[str]:
    """Extract likely token CAs from Telegram preview links while ignoring wallet/account links."""
    result: list[str] = []
    hrefs = [decode_html(match) for match in re.findall(r'href="([^"]+)"', block)]
    for href in hrefs:
        lower = href.lower()
        if "/account/" in lower:
            continue
        if "/token/" not in lower and "t.me/" not in lower and "dexscreener.com" not in lower:
            continue
        for ca in SOLANA_CA_PATTERN.findall(href):
            if ca not in result:
                result.append(ca)
    return result


def strip_tags(value: str) -> str:
    return re.sub(r"<[^>]+>", "", re.sub(r"<br\s*/?>", "\n", value, flags=re.I))


def decode_html(value: str) -> str:
    previous = str(value or "")
    for _ in range(3):
        current = html.unescape(previous)
        if current == previous:
            return current
        previous = current
    return previous


def _match(value: str, pattern: str) -> str | None:
    match = re.search(pattern, value, flags=re.I)
    return match.group(1) if match else None


def _parse_datetime(value: str | None) -> datetime:
    if not value:
        return datetime.now(timezone.utc)
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return datetime.now(timezone.utc)


def _coerce_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    return _parse_datetime(str(value) if value else None)


def _dedupe_candidates(candidates: list[str]) -> list[str]:
    result: list[str] = []
    for ca in candidates:
        text = str(ca)
        if not SOLANA_CA_PATTERN.fullmatch(text):
            continue
        if text not in result:
            result.append(text)
    return result


def _post_key(username: str, post: dict) -> str:
    return f"{username}/{post.get('message_id') or post.get('messageId')}"


def _resolve_path(value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (Path.cwd() / path).resolve()


def _decode_process_error(stderr: bytes, stdout: bytes) -> str:
    text = (stderr or stdout or b"").decode("utf-8", errors="replace").strip()
    return text[:500] or "old Telegram bridge process failed"


async def _sleep(seconds: float) -> None:
    import asyncio
    await asyncio.sleep(seconds)
