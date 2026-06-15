from __future__ import annotations

import asyncio
import os
from pathlib import Path

import aiohttp
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]


async def main() -> None:
    load_dotenv(ROOT / ".env.local", override=True)
    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        raise SystemExit("TELEGRAM_BOT_TOKEN is missing. Run scripts/import_local_secrets.py first.")
    print("Invite link configured:", os.getenv("TELEGRAM_CHAT_INVITE_LINK", "N/A"))
    print("Bot API cannot send to a private invite link directly.")
    print("Steps: add the bot to that group/channel, send any message in the chat, then run this script again.")
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    async with aiohttp.ClientSession() as session:
        async with session.get(url, params={"allowed_updates": '["message","channel_post","my_chat_member"]'}, timeout=20) as response:
            data = await response.json()
    if not data.get("ok"):
        raise SystemExit(f"Telegram getUpdates failed: {data}")
    chats = []
    for update in data.get("result", []):
        for key in ("message", "channel_post", "my_chat_member"):
            item = update.get(key)
            chat = item.get("chat") if isinstance(item, dict) else None
            if chat and chat.get("id") is not None:
                chats.append(chat)
    unique = {str(chat["id"]): chat for chat in chats}
    if not unique:
        print("No chats found in getUpdates yet.")
        print("If the bot was just added, send a normal message in the target chat and rerun this script.")
        return
    print("Found chats:")
    for chat_id, chat in unique.items():
        title = chat.get("title") or chat.get("username") or chat.get("first_name") or "N/A"
        print(f"TELEGRAM_CHAT_ID={chat_id}  title={title}  type={chat.get('type')}")


if __name__ == "__main__":
    asyncio.run(main())

